"""Read-only NetEase Cloud Music 3.x local log (`cloudmusic.elog`) metadata for Windows.

Stock NetEase Cloud Music 3.x on Windows publishes title, artist and play/pause to Windows SMTC,
but leaves timeline properties (`StartTime`, `EndTime`, `Position`, `LastUpdatedTime`) unset.
Meanwhile, the client continuously appends millisecond-timestamped playback events (track duration,
playback start, pause/resume state, seek position) to `%LOCALAPPDATA%\\NetEase\\CloudMusic\\cloudmusic.elog`,
even when minimized to the system tray with no open window.

This reader is strictly read-only: no DLL injection, no cross-process memory reading, no UI automation.
Only the active NetEase session uses this reader. Album metadata can supplement SMTC even
when a plugin already supplies a timeline.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import sys
import time

# Bijective byte substitution used by NetEase Cloud Music 3.x `.elog` files.
DECODE_TABLE = bytes(
    (((b // 16) ^ ((b % 16) + 8)) % 16) * 16 + (b // 64) * 4 + (~(b // 16) & 3)
    for b in range(256)
)
ENCODE_TABLE = bytes(DECODE_TABLE.index(i) for i in range(256))
_ENCODED_NL = ENCODE_TABLE[ord("\n")]

_HEADER_RE = re.compile(
    r"^\[(\d+):(\d+):(\d{4})/(\d{6}):(\d+):([A-Z]+):([\w.-]+)\((\d+)\)\]"
    r"(?:\s+\[(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})\])?"
)
_TAG_RE = re.compile(r"^\s*(?:【[^】]*】)?\s*")
_PROC_EXIT_RE = re.compile(r"Process\s+(\d+)\s+exited")
_ID_RE = re.compile(r'"id"\s*:\s*"?(\d+)"?')
_NAME_RE = re.compile(r'"name"\s*:\s*"((?:[^"\\]|\\.)*)"')
_DURATION_RE = re.compile(r'"duration"\s*:\s*"?(\d+)"?')
_SONG_ID_RE = re.compile(r'"songId"\s*:\s*"?(\d+)"?')
_SONG_DURATION_RE = re.compile(r'"songDuration"\s*:\s*"?(\d+)"?')
_STATE_FLAG_RE = re.compile(r'^\s*,\s*(\d+)')
_STATE_SONG_ID_RE = re.compile(r'"(\d+)_[^"]*"')
_SEEK_SEC_RE = re.compile(r'^\s*,\s*(-?\d+(?:\.\d+)?)')
_WHITESPACE_RE = re.compile(r"\s+")

_MARK_TRACK_PLAY = '"playOneTrackInPlayingList"'
_MARK_TRACK_PRIV = '"checkPlayPrivilege"'
_MARK_META_PLAY = '"nativePlay"'
_MARK_META_CUR = '"refreshCurPlaying"'
_MARK_STARTED = "native播放资源load完成，开始播放"
_MARK_STATE = '"native播放state"'
_MARK_SEEK = '"setPlayingPosition"'
_MARK_END = '"onPlayEnd handle reason"'
_MARK_EXIT_APP = "exitApp"

_CHUNK_BYTES = 1024 * 1024
_MAX_SCAN_BYTES = 16 * 1024 * 1024
_MAX_CARRY_BYTES = 1024 * 1024
_BOUNDARY_FP_BYTES = 64
_UPTIME_WALL_DRIFT_S = 5.0
_DUP_TRACK_WINDOW_S = 1.5


def default_elog_path() -> Path | None:
    if sys.platform != "win32":
        return None
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        return None
    return Path(base) / "NetEase" / "CloudMusic" / "cloudmusic.elog"


def decode_elog(raw: bytes) -> str:
    return raw.translate(DECODE_TABLE).decode("utf-8", errors="replace")


def encode_elog(text: str) -> bytes:
    return text.encode("utf-8").translate(ENCODE_TABLE)


def _default_uptime_ms() -> int:
    if sys.platform == "win32":
        try:
            k32 = ctypes.windll.kernel32
            k32.GetTickCount64.restype = ctypes.c_uint64
            return int(k32.GetTickCount64())
        except Exception:  # noqa: BLE001
            pass
    return int(time.monotonic() * 1000)


def _unescape_json_str(raw: str) -> str:
    if not raw or "\\" not in raw:
        return raw
    try:
        return str(json.loads(f'"{raw}"'))
    except ValueError:
        return raw


def _norm_title(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text.strip()).casefold()


def _titles_compatible(smtc_title: str, elog_title: str) -> bool:
    a, b = _norm_title(smtc_title), _norm_title(elog_title)
    if not a or not b:
        return True
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if longer.startswith(shorter):
        rest = longer[len(shorter):].lstrip()
        if rest and rest[0] in ("(", "（", "[", "【", "-", "—"):
            return True
    return False


@dataclass
class _Track:
    song_id: str
    title: str
    dur: float
    album: str = ""
    artists: tuple[str, ...] = ()
    picture: str = ""

    def fill_from(self, other: _Track) -> None:
        """The same song may be reported by multiple events with partial metadata."""
        if self.song_id != other.song_id:
            return
        self.title = self.title or other.title
        self.dur = self.dur or other.dur
        self.album = self.album or other.album
        self.artists = self.artists or other.artists
        self.picture = self.picture or other.picture


def _extract_track(text: str) -> _Track | None:
    brace = text.find("{")
    if brace < 0:
        return None
    head = text[brace:brace + 32768]
    # `playOneTrackInPlayingList` wraps the song inside `"track":{...}`; unwrap it so the
    # first `"id"`, `"name"`, `"duration"` belong to the song rather than the playlist wrapper.
    track_idx = head.find('"track":{')
    if 0 <= track_idx < 1000:
        head = head[track_idx + len('"track":'):]
    # Cut before `"artists"` / `"album"` if present so nested IDs/names are never mistaken for the song.
    cut_candidates = [i for key in ('"artists":[', '"album":{') if (i := head.find(key)) > 0]
    song_slice = head[:min(cut_candidates)] if cut_candidates else head

    id_m = _ID_RE.search(song_slice)
    if not id_m:
        return None
    name_m = _NAME_RE.search(song_slice)
    dur_m = _DURATION_RE.search(song_slice) or _DURATION_RE.search(head)
    title = _unescape_json_str(name_m.group(1)) if name_m else ""
    dur = int(dur_m.group(1)) / 1000.0 if dur_m else 0.0
    track = _Track(song_id=id_m.group(1), title=title, dur=dur if dur > 0 else 0.0)
    # Only trust the song's own album, never a playlist cover or an artist picture.
    # Incomplete log lines still give us the original timeline fields above.
    try:
        data, _ = json.JSONDecoder().raw_decode(head)
    except (ValueError, RecursionError):
        return track
    if not isinstance(data, dict) or str(data.get("id")) != track.song_id:
        return track
    album = data.get("album")
    if isinstance(album, dict):
        track.album = str(album.get("name") or "")
        if isinstance(album.get("picUrl"), str):
            track.picture = album["picUrl"]
    artists = data.get("artists")
    if isinstance(artists, list):
        track.artists = tuple(a["name"] for a in artists if isinstance(a, dict) and isinstance(a.get("name"), str))
    return track


def _parse_header(line: str) -> tuple[int, int, float | None, str] | None:
    if len(line) < 20 or line[0] != "[":
        return None
    m = _HEADER_RE.match(line)
    if not m:
        return None
    pid = int(m.group(1))
    uptime_ms = int(m.group(5))
    wall_s: float | None = None
    if m.group(9):
        try:
            dt = datetime(int(m.group(9)), int(m.group(10)), int(m.group(11)),
                          int(m.group(12)), int(m.group(13)), int(m.group(14)))
            wall_s = dt.timestamp()
        except (OSError, OverflowError, ValueError):
            wall_s = None
    rest = _TAG_RE.sub("", line[m.end():], count=1)
    return pid, uptime_ms, wall_s, rest


def _classify(rest: str) -> str | None:
    if not rest:
        return None
    if _MARK_TRACK_PLAY in rest or _MARK_TRACK_PRIV in rest:
        return "track"
    if _MARK_STARTED in rest:
        return "started"
    if _MARK_META_PLAY in rest or _MARK_META_CUR in rest:
        return "trackmeta"
    if _MARK_STATE in rest:
        return "state"
    if _MARK_SEEK in rest:
        return "seek"
    if _MARK_END in rest:
        return "end"
    if _MARK_EXIT_APP in rest:
        return "exit-app"
    if _PROC_EXIT_RE.search(rest):
        return "exit-process"
    return None


class NetEaseElogReader:
    """Incremental read-only state machine for NetEase Cloud Music 3.x `cloudmusic.elog`."""

    def __init__(self, path: str | Path | None = None, *, now_wall=time.time,
                 uptime_ms=None, max_scan_bytes: int = _MAX_SCAN_BYTES) -> None:
        self.path: Path | None = Path(path) if path is not None else default_elog_path()
        self._now_wall = now_wall
        self._uptime_ms = uptime_ms or _default_uptime_ms
        self._max_scan_bytes = max(4096, int(max_scan_bytes))
        self._loaded = False
        self._offset = 0
        self._carry = b""
        self._file_id: tuple[int, int] | None = None
        self._mtime_ns = 0
        self._boundary_fp: tuple[int, bytes] = (0, b"")
        self._app_pid = 0
        self._track: _Track | None = None
        self._pending_meta: _Track | None = None
        self._anchor_at: float | None = None
        self._anchor_pos: float = 0.0
        self._pausing = True
        self._ended = False
        self._last_track_start_at = 0.0
        self._last_event_at = 0.0
        # Guard against applying an untitled `started` track across an SMTC title change.
        self._untitled_binding: tuple[str, str] | None = None
        # Hold position steady while SMTC reports a transient pause/resume ahead of elog flush.
        self._smtc_override: tuple[bool, float, float] | None = None  # (smtc_playing, at_wall, pos)

    def _reset_state(self) -> None:
        self._track = None
        self._pending_meta = None
        self._anchor_at = None
        self._anchor_pos = 0.0
        self._pausing = True
        self._ended = False
        self._last_track_start_at = 0.0
        self._untitled_binding = None
        self._smtc_override = None

    def _event_time(self, uptime_ms: int, wall_s: float | None, now_wall: float, uptime_now_ms: int) -> float:
        base = now_wall - (uptime_now_ms - uptime_ms) / 1000.0
        if wall_s is not None and abs(wall_s - base) > _UPTIME_WALL_DRIFT_S:
            return wall_s
        return base

    def _position_at(self, t: float) -> float:
        if self._anchor_at is None:
            return 0.0
        delta = 0.0 if self._pausing else max(0.0, t - self._anchor_at)
        pos = self._anchor_pos + delta
        dur = self._track.dur if self._track else 0.0
        if dur > 0.0:
            return min(dur, max(0.0, pos))
        return max(0.0, pos)

    def _reset_file_cursor(self) -> None:
        self._loaded = False
        self._offset = 0
        self._carry = b""
        self._file_id = None
        self._mtime_ns = 0
        self._boundary_fp = (0, b"")

    def _record_boundary(self, fh, offset: int) -> None:
        if offset <= 0:
            self._boundary_fp = (0, b"")
            return
        fp_start = max(0, offset - _BOUNDARY_FP_BYTES)
        fh.seek(fp_start)
        self._boundary_fp = (fp_start, fh.read(offset - fp_start))

    def _preload(self) -> None:
        if self.path is None:
            return
        try:
            st = self.path.stat()
        except OSError:
            self._reset_file_cursor()
            self._reset_state()
            return

        size = st.st_size
        self._reset_state()
        limit = min(size, self._max_scan_bytes)
        scanned = 0
        chunks: list[bytes] = []
        started_at_zero = False
        try:
            with self.path.open("rb") as fh:
                while scanned < limit:
                    read_size = min(_CHUNK_BYTES, limit - scanned)
                    start = size - scanned - read_size
                    if start <= 0:
                        started_at_zero = True
                    fh.seek(start)
                    chunk = fh.read(read_size)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    scanned += len(chunk)
                    text = decode_elog(chunk)
                    if (_MARK_STARTED in text or _MARK_TRACK_PLAY in text or _MARK_TRACK_PRIV in text):
                        break
                self._record_boundary(fh, size)
        except OSError:
            return

        raw = b"".join(reversed(chunks))
        self._file_id = (st.st_dev, st.st_ino)
        self._mtime_ns = st.st_mtime_ns
        self._offset = size
        self._loaded = True
        last_nl = raw.rfind(_ENCODED_NL)
        if last_nl < 0:
            self._carry = raw if len(raw) <= _MAX_CARRY_BYTES else b""
            return

        complete = raw[:last_nl + 1]
        self._carry = raw[last_nl + 1:]
        if not started_at_zero:
            first_nl = complete.find(_ENCODED_NL)
            if first_nl >= 0:
                complete = complete[first_nl + 1:]
        self._replay(decode_elog(complete))

    def poll(self) -> None:
        if self.path is None:
            return
        if not self._loaded:
            self._preload()
            return
        try:
            st = self.path.stat()
        except OSError:
            self._reset_file_cursor()
            self._reset_state()
            return
        size = st.st_size
        file_id = (st.st_dev, st.st_ino)
        if size < self._offset or (self._file_id is not None and file_id != self._file_id):
            self._preload()
            return
        if size == self._offset and st.st_mtime_ns == self._mtime_ns:
            return
        # Backlog larger than max_scan_bytes: re-tail cleanly to cap peak memory.
        if size - self._offset > self._max_scan_bytes:
            self._preload()
            return
        try:
            with self.path.open("rb") as fh:
                # Detect in-place rotation where the new file is already >= previous offset.
                fp_start, fp_bytes = self._boundary_fp
                if fp_bytes:
                    fh.seek(fp_start)
                    if fh.read(len(fp_bytes)) != fp_bytes:
                        self._preload()
                        return
                if size == self._offset:
                    self._mtime_ns = st.st_mtime_ns
                    return
                fh.seek(self._offset)
                remaining = size - self._offset
                while remaining > 0:
                    chunk = fh.read(min(_CHUNK_BYTES, remaining))
                    if not chunk:
                        break
                    self._offset += len(chunk)
                    remaining -= len(chunk)
                    merged = self._carry + chunk
                    last_nl = merged.rfind(_ENCODED_NL)
                    if last_nl < 0:
                        self._carry = merged if len(merged) <= _MAX_CARRY_BYTES else b""
                        continue
                    complete = merged[:last_nl + 1]
                    self._carry = merged[last_nl + 1:]
                    self._replay(decode_elog(complete))
                self._record_boundary(fh, self._offset)
        except OSError:
            return
        self._file_id = file_id
        self._mtime_ns = st.st_mtime_ns

    def _replay(self, text: str) -> None:
        if not text:
            return
        now_wall = float(self._now_wall())
        uptime_now_ms = int(self._uptime_ms())
        for line in text.splitlines():
            header = _parse_header(line)
            if header is None:
                continue
            pid, up_ms, wall_s, rest = header
            kind = _classify(rest)
            if kind is None:
                continue
            t = self._event_time(up_ms, wall_s, now_wall, uptime_now_ms)
            self._apply(kind, rest, t, pid)

    def _apply(self, kind: str, rest: str, t: float, pid: int) -> None:
        if kind == "exit-app":
            self._reset_state()
            return

        if kind == "exit-process":
            m = _PROC_EXIT_RE.search(rest)
            if m and self._app_pid and int(m.group(1)) == self._app_pid:
                self._reset_state()
            return

        if kind == "state":
            idx = rest.find(_MARK_STATE)
            after = rest[idx + len(_MARK_STATE):]
            m = _STATE_FLAG_RE.match(after)
            if not m:
                return
            id_m = _STATE_SONG_ID_RE.search(after)
            if (id_m is not None and self._track is not None
                    and self._track.song_id and id_m.group(1) != self._track.song_id):
                # Ignore stale pause/stop callback from a previously playing track.
                return
            self._smtc_override = None
            if pid:
                self._app_pid = pid
            flag = int(m.group(1))
            pos_at_t = self._position_at(t)
            self._anchor_at = t
            self._anchor_pos = pos_at_t
            self._pausing = (flag != 1)
            if not self._pausing:
                self._ended = False
            if id_m and self._track is not None and not self._track.song_id:
                self._track.song_id = id_m.group(1)
            self._last_event_at = t
            return

        self._smtc_override = None
        if pid:
            self._app_pid = pid

        if kind == "track":
            track = _extract_track(rest)
            if track is None:
                return
            same_song = self._track is not None and self._track.song_id == track.song_id
            duplicate = (same_song and self._last_track_start_at > 0.0
                         and abs(t - self._last_track_start_at) < _DUP_TRACK_WINDOW_S)
            if self._track:
                track.fill_from(self._track)
            self._track = track
            self._untitled_binding = None
            if not duplicate:
                self._anchor_at = t
                self._anchor_pos = 0.0
                self._pausing = False
                self._ended = False
            self._last_track_start_at = t
            self._last_event_at = t
            return

        if kind == "trackmeta":
            meta = _extract_track(rest)
            if meta is None:
                return
            if self._track is not None and self._track.song_id == meta.song_id:
                if not self._track.title and meta.title:
                    self._untitled_binding = None
                self._track.fill_from(meta)
            else:
                self._pending_meta = meta
            self._last_event_at = t
            return

        if kind == "started":
            id_m = _SONG_ID_RE.search(rest)
            dur_m = _SONG_DURATION_RE.search(rest)
            song_id = id_m.group(1) if id_m else ""
            song_dur = int(dur_m.group(1)) / 1000.0 if dur_m else 0.0
            pm = self._pending_meta
            if song_id and (self._track is None or self._track.song_id != song_id):
                if pm is not None and pm.song_id == song_id:
                    self._track = pm
                else:
                    self._track = _Track(song_id=song_id, title="", dur=song_dur if song_dur > 0 else 0.0)
                self._untitled_binding = None
            if pm is not None and self._track is not None:
                self._track.fill_from(pm)
            if song_dur > 0.0 and self._track is not None:
                self._track.dur = song_dur
            self._pending_meta = None
            self._anchor_at = t
            self._anchor_pos = 0.0
            self._pausing = False
            self._ended = False
            self._last_event_at = t
            return

        if kind == "seek":
            idx = rest.find(_MARK_SEEK)
            m = _SEEK_SEC_RE.match(rest[idx + len(_MARK_SEEK):])
            if not m:
                return
            sec = float(m.group(1))
            if not math.isfinite(sec) or sec < 0.0:
                return
            self._anchor_at = t
            self._anchor_pos = sec
            self._ended = False
            self._last_event_at = t
            return

        if kind == "end":
            dur = self._track.dur if self._track else 0.0
            self._anchor_at = t
            self._anchor_pos = dur
            self._pausing = True
            self._ended = True
            self._last_event_at = t

    def album_image(self, title: str, artist: str, album: str) -> str:
        """Match the most recent poll to SMTC. Never infer an image from an untitled event."""
        track = self._track
        if not track or not track.picture or not title or _norm_title(title) != _norm_title(track.title):
            return ""
        if album and track.album and _norm_title(album) != _norm_title(track.album):
            return ""
        if artist and track.artists:
            names = {_norm_title(artist), *(_norm_title(a) for a in re.split(r"[/,，、&;]", artist))}
            if not any(_norm_title(a) in names for a in track.artists if a):
                return ""
        return track.picture

    def timeline_for(self, title: str, playing: bool) -> tuple[float, float] | None:
        """Return `(pos_s, dur_s)` matching the active SMTC `cloudmusic.exe` track, or None."""
        self.poll()
        track = self._track
        if track is None or track.dur <= 0.0 or self._anchor_at is None:
            return None

        if track.title:
            if title and not _titles_compatible(title, track.title):
                return None
        elif title:
            norm = _norm_title(title)
            if self._untitled_binding is None or self._untitled_binding[0] != track.song_id:
                self._untitled_binding = (track.song_id, norm)
            elif self._untitled_binding[1] != norm:
                # SMTC switched to a different song before elog logged the new track.
                return None

        now = float(self._now_wall())
        elog_playing = not self._pausing and not self._ended
        if playing == elog_playing:
            self._smtc_override = None
            pos = self._position_at(now)
        else:
            # SMTC reports play/pause immediately while elog may flush a fraction of a second later.
            ov = self._smtc_override
            if ov is None or ov[0] != playing:
                base = self._position_at(now)
                self._smtc_override = (playing, now, base)
                pos = base
            else:
                _, ov_at, ov_pos = ov
                pos = ov_pos + (max(0.0, now - ov_at) if playing else 0.0)
        pos = min(track.dur, max(0.0, pos))
        return pos, track.dur
