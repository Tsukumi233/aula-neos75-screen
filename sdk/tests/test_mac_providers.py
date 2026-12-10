"""Offline widget regressions. No port, audio device, Apple Event or HID handle is opened."""
import io
import json
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from neos75screen.live import platform_mac as mac
from neos75screen.live._spectrum import SpectrumAnalyzer, unpack_audio_frames
from neos75screen.live.providers import ExternalMedia, MediaProvider, SpectrumProvider, SystemProvider
from neos75screen.service.engine import Engine
from neos75screen.service.server import Service, _handler


def frame(magic, payload):
    if magic == b"N75J":
        payload = json.dumps(payload).encode()
    return struct.pack("<4sI", magic, len(payload)) + payload


def fmt(device="speakers", rate=48000):
    return frame(b"N75J", {"type": "format", "sample_rate": rate, "channels": 2,
                           "sample_fmt": "f32", "device_id": device})


def test_fragmented_pcm_device_change_and_eof():
    capture = mac.MacAudioCapture()
    tone = [0.08 * math.sin(2 * math.pi * 1000 * i / 48000) for i in range(2048)]
    raw = struct.pack("<4096f", *(v for s in tone for v in (s, s / 2)))
    wire = fmt() + frame(b"N75A", raw)
    assert capture._parse(wire[:3]) == []
    assert capture._parse(wire[3:-1]) == []
    packets = capture._parse(wire[-1:] + fmt("headphones", 44100) + frame(b"N75A", bytes(16)))
    assert (capture.device_id, capture.sample_rate, capture.generation) == ("speakers", 48000, 1)
    assert packets == [(raw, 2048)]
    (data, _), = packets
    win, pl, pr = unpack_audio_frames(raw, 2, "f32")
    mono, left, right = unpack_audio_frames(data, capture.channels, capture.sample_fmt)
    levels = SpectrumAnalyzer(capture.sample_rate).push_mono(mono)
    assert levels == SpectrumAnalyzer(48000).push_mono(win)
    assert 11 <= levels.index(max(levels)) <= 13
    assert (left, right) == (pl, pr) == pytest.approx((0.08, 0.04))
    assert capture._parse(None) == [(bytes(16), 2)]
    assert (capture.device_id, capture.sample_rate, capture.generation) == ("headphones", 44100, 2)
    with pytest.raises(EOFError, match="ended"):
        capture._parse(b"")


@pytest.mark.parametrize("bad", [b"N75A\x04", fmt() + b"N75A\x80\x00\x00\x00abc"])
def test_truncated_frame(bad):
    capture = mac.MacAudioCapture()
    assert capture._parse(bad) == []
    with pytest.raises(EOFError, match="Truncated"):
        capture._parse(b"")


def test_invalid_frame():
    for message in (frame(b"BAD!", b""), frame(b"N75A", bytes(8)), fmt() + frame(b"N75A", bytes(7))):
        with pytest.raises(ValueError):
            mac.MacAudioCapture()._parse(message)


def test_capture_error_reaches_status_without_retry():
    class Denied(mac.MacAudioCapture):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read_packets(self):
            return self._parse(frame(b"N75J", {"type": "error", "code": "permission_denied", "message": "denied"}))

    factory = Mock(side_effect=Denied)
    provider = SpectrumProvider(capture_factory=factory).start()
    provider._thread.join(1)
    try:
        assert provider.status["state"] == "permission_denied"
        assert provider.status["error"] == "denied"
        assert not provider.status["signal_active"]
        factory.assert_called_once()
    finally:
        provider.stop()


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("xcrun"), reason="needs macOS Swift")
def test_apple_music_and_spotify_normalization(tmp_path):
    # Exercise the actual Swift adapter with synthetic Apple Event descriptors. No sendEvent call.
    import hashlib
    import os

    source = Path(__file__).resolve().parents[2] / "native/macos/MediaPlayer.swift"
    harness = """
import Foundation
for spotify in [false, true] {
    let row = try trackSnapshot(spotify: spotify) { key, _ in
        switch key {
        case "pPlS": return AE(enumCode: fourCC("kPSP"))
        case "pPos": return AE(double: 12.5)
        case "pDur": return AE(double: spotify ? 185500 : 185.5)
        default: return AE(string: key)
        }
    }
    print(String(decoding: try JSONSerialization.data(withJSONObject: row), as: UTF8.self))
}
"""
    digest = hashlib.sha256(source.read_bytes() + b"\0" + harness.encode("utf-8")).hexdigest()[:16]
    cache_dir = Path(tempfile.gettempdir()) / "neos75-swift-test-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    exe = cache_dir / f"media-player-{digest}"
    if not exe.is_file():
        main = tmp_path / "main.swift"
        main.write_text(harness)
        built = cache_dir / f"media-player-{digest}.{os.getpid()}.tmp"
        subprocess.run(["xcrun", "swiftc", "-module-cache-path", Path(tempfile.gettempdir()) / "neos75-swift-modules",
                        main, source, "-o", built], check=True)
        os.replace(built, exe)
    rows = [json.loads(line) for line in subprocess.check_output([exe]).splitlines()]
    assert [row["app"] for row in rows] == ["Apple Music", "Spotify"]
    for row in rows:
        assert (row["dur"], row["pos"], row["status"], row["playing"]) == (185.5, 12.5, "ok", True)
        assert (row["title"], row["artist"], row["album"]) == ("pnam", "pArt", "pAlb")


def test_media_watch_updates_native_clock(monkeypatch):
    stop = threading.Event()
    now = [0.0]
    provider = MediaProvider(now=lambda: now[0])
    stream = Mock()
    monkeypatch.setattr(mac, "_JsonLines", lambda *_: stream)

    def sample(row):
        stop.clear()
        def receive(_timeout):
            stop.set()
            return [row]
        stream.read.side_effect = receive
        mac.MacMediaSource().run(stop, 1, provider._publish)
        assert provider.status["native_state"] == row["status"]

    song = {"status": "ok", "title": "Song", "playing": True, "has_media": True}
    sample(song)
    now[0] += 2
    assert provider.snapshot()["pos"] == 2
    sample({**song, "playing": False})
    now[0] += 5
    assert provider.snapshot()["pos"] == 2
    for state in ("permission_denied", "not_running"):
        sample({"status": state})
        assert not provider.snapshot()["has_media"]
    assert stream.close.call_count == 4


def test_now_playing_http_auth_ttl_clear_and_clock():
    # Dispatch via the real handler and engine API. No HTTPServer construction or bind.
    engine = Engine.__new__(Engine)
    engine._runner = None
    now = [10.0]
    engine.external_media = ExternalMedia(now=lambda: now[0])
    provider = MediaProvider(external=engine.external_media, now=lambda: now[0])
    provider._publish({"title": "Native", "source": "smtc", "playing": True}, "ok")
    svc = Service.__new__(Service)
    svc.engine, svc.token = engine, "test-token"

    def request(method, body=None, token=None, query=""):
        cls = _handler(svc)
        handler = cls.__new__(cls)
        handler.path = "/api/media/now-playing" + query
        payload = json.dumps(body).encode()
        handler.headers = {"Host": "localhost", "Content-Length": str(len(payload))}
        if token:
            handler.headers["X-Neos75-Token"] = token
        handler.rfile, handler._json = io.BytesIO(payload), Mock()
        handler._dispatch(method)
        return handler._json.call_args.args[0]

    track = {"title": "Push", "app": "IINA", "source": "plugin", "pos": 4, "playing": True, "dur": 10}
    for method in ("POST", "DELETE"):
        assert request(method, track, query="?token=test-token") == 401
        assert request(method, track, "wrong") == 401
    assert request("POST", track, svc.token) == 200
    assert engine.provider_status()["media"]["source"] == provider.status["source"] == "plugin"
    assert request("POST", {**track, "dur": float("nan")}, svc.token) == 400
    now[0] += 12
    assert provider.snapshot()["title"] == "Push" and provider.snapshot()["pos"] == 10
    assert request("POST", {**track, "pos": 1}, svc.token) == 200
    now[0] += 14.99
    assert provider.snapshot()["title"] == "Push"
    now[0] += 0.02
    assert provider.snapshot()["title"] == "Native"
    assert provider.snapshot()["pos"] == pytest.approx(now[0] - 10)
    assert not engine.external_media.snapshot()["has_media"]
    assert request("POST", track, svc.token) == 200
    assert request("DELETE", token=svc.token) == 200
    assert provider.status["source"] == "smtc"


@pytest.mark.parametrize("gpu,gpu_t,soc_t,state,expected", [
    (0, 58, 71, "fair", (0, 58, 71, "gpu", 58, "fair")),
    (73, None, 55, "serious", (73, None, 55, "soc", 55, "serious")),
    (120, 115.1, 9.9, "bad", (None, None, None, None, None, None)),
])
def test_system_sensor_snapshot(monkeypatch, gpu, gpu_t, soc_t, state, expected):
    stream = Mock()
    stream.read.return_value = [{"gpu": gpu, "gpu_temp_c": gpu_t, "soc_temp_c": soc_t, "thermal_state": state}]
    monkeypatch.setattr(mac, "_JsonLines", lambda *_: stream)
    provider = SystemProvider(interval=0.01, sensors=mac.MacSystemSensors()).start()
    try:
        deadline = time.monotonic() + 2
        while not stream.read.called and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        provider.stop()
    stream.close.assert_called_once()
    row = provider.snapshot()
    assert tuple(row[k] for k in ("gpu", "gpu_temp_c", "soc_temp_c", "temp_source", "temp", "thermal_state")) == expected


@pytest.mark.parametrize("gpu", [None, 0, 88])
def test_missing_helper_falls_back_to_iokit(monkeypatch, gpu):
    monkeypatch.setattr(mac, "_iokit_gpu", lambda: gpu)
    assert mac.MacSystemSensors().read() == {"gpu": gpu, "temp": None, "temp_source": None, "gpu_temp_c": None,
                                            "soc_temp_c": None, "thermal_state": None}
