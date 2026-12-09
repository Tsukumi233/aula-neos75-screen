"""Tests for generalized media decoding, persistent Page 5 uploads (B0/FC), and live PC-RAM `neos_media`."""
from __future__ import annotations

import json
import os
import struct
import time
import warnings
import zlib
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from fake_device import FakeScreen
from neos75screen import FlashWriteWarning, MockTransport, Screen
from neos75screen import constants as c
from neos75screen import media
from neos75screen import protocol as p
from neos75screen.imaging import encode_jpeg
from neos75screen.live import cdp, library, media_source
from neos75screen.live.runner import WidgetRunner
from neos75screen.service.client import ApiFailure, Client
from neos75screen.service.engine import Engine
from neos75screen.service.paths import Settings
from neos75screen.service.preview import Previewer
from neos75screen.service.server import Service


def _make_frames(count: int, size: tuple[int, int] = (120, 120)) -> list[Image.Image]:
    frames: list[Image.Image] = []
    for i in range(count):
        img = Image.new("RGB", size, (10, 12, 16))
        draw = ImageDraw.Draw(img)
        x = 8 + (i * 19) % max(16, size[0] - 32)
        y = 8 + (i * 13) % max(16, size[1] - 32)
        color = ((40 + i * 37) % 255, (90 + i * 53) % 255, (180 + i * 29) % 255)
        draw.rectangle((x, y, x + 22, y + 22), fill=color)
        frames.append(img)
    return frames


def _save_gif(path: Path, count: int = 4, duration_ms: int = 80, size: tuple[int, int] = (120, 120)) -> Path:
    frames = _make_frames(count, size)
    frames[0].save(path, format="GIF", save_all=True, append_images=frames[1:], duration=duration_ms, loop=0)
    return path


def _save_webp(path: Path, count: int = 4, duration_ms: int = 90) -> Path:
    frames = _make_frames(count)
    frames[0].save(path, format="WEBP", save_all=True, append_images=frames[1:], duration=duration_ms, loop=0)
    return path


def _save_apng(path: Path, count: int = 3, duration_ms: int = 100) -> Path:
    frames = _make_frames(count)
    frames[0].save(path, format="PNG", save_all=True, append_images=frames[1:], duration=duration_ms, loop=0)
    return path


def _save_static(path: Path, fmt: str = "PNG") -> Path:
    _make_frames(1)[0].save(path, format=fmt)
    return path


# --- protocol: UB multi-frame container & stock exact-4096 ACK boundary ----------------------------

def test_build_gif_stream_layout() -> None:
    jpegs = [encode_jpeg(f.resize((320, 320)), quality=75) for f in _make_frames(3)]
    delays = [8, 12, 25]
    stream = p.build_gif_stream(jpegs, delays, 320, 320)
    assert stream[:2] == b"UB"
    w, h, n = struct.unpack_from(">HHH", stream, 2)
    assert (w, h, n) == (320, 320, 3)
    assert list(stream[8:11]) == delays
    lens = [struct.unpack_from(">I", stream, 11 + 4 * i)[0] for i in range(3)]
    assert lens == [len(j) for j in jpegs]
    assert stream[11 + 12:] == b"".join(jpegs)


def test_build_gif_stream_validation() -> None:
    j = encode_jpeg(_make_frames(1)[0].resize((320, 320)), quality=70)
    with pytest.raises(ValueError):
        p.build_gif_stream([j], [10], 320, 320)                  # < 2 frames
    with pytest.raises(ValueError):
        p.build_gif_stream([j] * 257, [10] * 257, 320, 320)      # > 256 frames
    with pytest.raises(ValueError):
        p.build_gif_stream([j, j], [0, 10], 320, 320)            # delay < 1
    with pytest.raises(ValueError):
        p.build_gif_stream([j, j], [10, 10], 321, 320)           # odd width


@pytest.mark.parametrize("stream_type", [c.STREAM_WALLPAPER, c.STREAM_GIF])
@pytest.mark.parametrize("length", [4096, 8192])
def test_split_ba_packets_stock_exact_block_multiple_omits_final_ack(stream_type: int, length: int) -> None:
    """Stock 0x31A6C only ACKs full 4096-byte blocks while received < total; final exact block has CRC but no ACK."""
    stream = os.urandom(length)
    packets = p.split_ba_packets(stream_type, stream)
    assert packets[0].needs_ack is True
    last = packets[-1]
    assert last.needs_ack is False
    n = last.report[1]
    assert struct.unpack_from("<I", last.report, 2 + n)[0] == zlib.crc32(stream[-4096:])
    ack_count = sum(1 for pkt in packets if pkt.needs_ack)
    assert ack_count == 1 + (length // 4096 - 1)


def test_split_ba_packets_realtime_exact_block_multiple_keeps_final_ack() -> None:
    stream = os.urandom(8192)
    packets = p.split_ba_packets(c.STREAM_JPEG, stream)
    assert packets[-1].needs_ack is True
    assert sum(1 for pkt in packets if pkt.needs_ack) == 1 + 2


# --- generalized media loader & stock container packaging ------------------------------------------

@pytest.mark.parametrize("kind, maker", [
    ("gif", lambda d: _save_gif(d / "anim.gif", count=5, duration_ms=70)),
    ("webp", lambda d: _save_webp(d / "anim.webp", count=4, duration_ms=90)),
    ("apng", lambda d: _save_apng(d / "anim.png", count=3, duration_ms=100)),
])
def test_prepare_stock_media_animated_formats(tmp_path: Path, kind: str, maker) -> None:  # noqa: ANN001
    src = maker(tmp_path)
    payload = media.prepare_stock_media(src, size=(320, 320), fit="cover", quality=80, gif_space=5_000_000)
    assert payload.stream_type == c.STREAM_GIF
    assert payload.kind == "animated"
    assert payload.frames >= 2
    assert (payload.width, payload.height) == (320, 320)
    assert payload.stream[:2] == b"UB"


def test_prepare_stock_media_static_and_require_animated(tmp_path: Path) -> None:
    src = _save_static(tmp_path / "still.png")
    payload = media.prepare_stock_media(src, size=(320, 320), image_space=520_192)
    assert payload.stream_type == c.STREAM_WALLPAPER
    assert payload.frames == 1 and payload.kind == "static"
    with pytest.raises(ValueError, match="1 帧"):
        media.prepare_stock_media(src, require_animated=True)


def test_prepare_stock_media_subsamples_over_256_frames_preserving_duration(tmp_path: Path) -> None:
    src = _save_gif(tmp_path / "long.gif", count=280, duration_ms=50, size=(32, 32))
    payload = media.prepare_stock_media(src, size=(320, 320), max_frames=256, gif_space=10_000_000)
    assert payload.frames == 256
    assert payload.source_frames == 280
    # 280 * 50 ms = 14,000 ms (allowing 10 ms rounding slack per frame)
    assert 13_000 <= payload.duration_ms <= 15_000


def test_prepare_stock_media_respects_tight_gif_space_budget(tmp_path: Path) -> None:
    src = _save_gif(tmp_path / "dense.gif", count=20, duration_ms=80, size=(160, 160))
    unconstrained = media.prepare_stock_media(src, size=(320, 320), quality=90)
    tight_budget = max(12_000, unconstrained.total_bytes // 3)
    fitted = media.prepare_stock_media(src, size=(320, 320), quality=90, gif_space=tight_budget)
    assert fitted.total_bytes <= tight_budget
    assert fitted.frames >= 2


def test_video_schedule_and_http_range_server(tmp_path: Path) -> None:
    import http.server
    import threading
    import urllib.request

    # 1. Schedule math: normal clip, clipped long video, 2x speed, 0.5x slow-mo.
    clip_s, n, delay_ms, clipped = media._compute_video_schedule(8.0, 0.0, 15.0, 256, 1.0, 15.0)
    assert clip_s == pytest.approx(8.0) and n == 120 and delay_ms == 67 and clipped is False

    clip_s, n, delay_ms, clipped = media._compute_video_schedule(45.0, 0.0, 15.0, 256, 1.0, 15.0)
    assert clip_s == pytest.approx(15.0) and n == 225 and clipped is True

    clip_s, n, delay_ms, clipped = media._compute_video_schedule(10.0, 0.0, 15.0, 256, 2.0, 15.0)
    assert clip_s == pytest.approx(10.0) and n == 75 and delay_ms == 67 and clipped is False

    clip_s, n, delay_ms, clipped = media._compute_video_schedule(20.0, 0.0, 20.0, 256, 1.0, 20.0)
    assert n == 256 and delay_ms >= 75

    # 2. Range-capable localhost handler used by the zero-dependency CDP video extractor.
    blob = tmp_path / "sample.bin"
    raw = bytes(range(256)) * 4
    blob.write_bytes(raw)
    handler = media._make_media_http_handler("tok123", blob, b"<html>ok</html>", "video/mp4")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with urllib.request.urlopen(f"{base}/tok123/extract.html", timeout=5) as resp:
            assert resp.status == 200 and resp.read() == b"<html>ok</html>"
        req = urllib.request.Request(f"{base}/tok123/media", headers={"Range": "bytes=10-29"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 206
            assert resp.headers["Content-Range"] == f"bytes 10-29/{len(raw)}"
            assert resp.read() == raw[10:30]
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)


# --- Screen.upload_media / upload_gif on FakeScreen ------------------------------------------------

def test_screen_upload_gif_and_static_on_fake_device(tmp_path: Path) -> None:
    fake = FakeScreen(profile="v2-knob", host_pages=True)
    transport = MockTransport(fake)
    fake.attach(transport)
    gif_path = _save_gif(tmp_path / "loop.gif", count=4, duration_ms=100)
    png_path = _save_static(tmp_path / "still.png")
    progress: list[tuple[int, int]] = []
    try:
        with Screen.open(transport) as screen:
            screen.enter()
            assert fake.realtime is True
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                res = screen.upload_gif(gif_path, persistent=True, settle_s=0, on_progress=lambda a, b: progress.append((a, b)))
            assert any(issubclass(w.category, FlashWriteWarning) for w in caught)
            assert fake.realtime is False
            assert res["mode"] == "animated" and res["frames"] == 4
            assert fake.page5_mode == "animated" and len(fake.gif_frames) == 4
            assert fake.gif_delays_ms == [100, 100, 100, 100]
            assert progress and progress[-1][0] == progress[-1][1]

            with warnings.catch_warnings(record=True):
                warnings.simplefilter("always")
                res2 = screen.upload_media(png_path, persistent=True, settle_s=0)
            assert res2["mode"] == "static" and fake.page5_mode == "static" and fake.wallpaper is not None
    finally:
        fake.stop()


def test_screen_upload_gif_works_on_stock_firmware(tmp_path: Path) -> None:
    fake = FakeScreen(patched=False)
    transport = MockTransport(fake)
    fake.attach(transport)
    webp_path = _save_webp(tmp_path / "loop.webp", count=3, duration_ms=80)
    try:
        with Screen.open(transport) as screen:
            assert screen.realtime is False
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FlashWriteWarning)
                res = screen.upload_media(webp_path, persistent=True, settle_s=0)
            assert res["mode"] == "animated" and len(fake.gif_frames) == 3
    finally:
        fake.stop()


def test_screen_upload_exact_4096_multiple_does_not_timeout(tmp_path: Path) -> None:
    """Directly send an exact 8192-byte UB animation stream over Screen._send_stream to verify the ACK boundary."""
    fake = FakeScreen(patched=False)
    transport = MockTransport(fake)
    fake.attach(transport)
    j1 = encode_jpeg(_make_frames(1, (320, 320))[0], quality=50)
    j2 = encode_jpeg(_make_frames(2, (320, 320))[1], quality=50)
    base = p.build_gif_stream([j1, j2], [10, 10], 320, 320)
    # Pad JPEG #2 with a valid COM segment so the whole stream is an exact multiple of 4096 bytes.
    rem = (4096 - len(base) % 4096) % 4096
    if rem < 4:
        rem += 4096
    com_len = rem - 2  # FF FE <len16> <payload>
    com = b"\xff\xfe" + struct.pack(">H", com_len) + bytes(com_len - 2)
    j2_padded = j2[:-2] + com + j2[-2:]
    exact_stream = p.build_gif_stream([j1, j2_padded], [10, 10], 320, 320)
    assert len(exact_stream) % 4096 == 0
    try:
        with Screen.open(transport) as screen:
            screen._send_stream(c.STREAM_GIF, exact_stream, persistent=True)
        assert fake.gif_stream == exact_stream and len(fake.gif_frames) == 2
    finally:
        fake.stop()


# --- live PC-RAM MediaSource + WidgetRunner fast-path + Previewer ----------------------------------

def test_media_source_ram_frames_and_hot_reload(tmp_path: Path) -> None:
    gif = _save_gif(tmp_path / "ram.gif", count=4, duration_ms=60)
    entry = f"neos_media?src={gif.as_posix()}&full=1&fit=cover&fps=20"
    widget = library.resolve([entry])[0]
    src_path = media_source.resolve_local_src(widget)
    assert src_path == gif
    source = media_source.MediaSource(widget, src_path)
    assert source.animated is True

    f0, k0, w0 = source.current(10.0, "Page 7")
    assert f0.size == (480, 360) and w0 > 0
    f1, k1, _ = source.current(10.07, "Page 7")
    assert k1 != k0
    # Skipping ahead by 180 ms jumps cleanly without crashing or locking up.
    f3, k3, _ = source.current(10.25, "Page 7")
    assert f3.size == (480, 360) and k3[0] == k0[0]

    # Overwrite file with a 2-frame GIF and verify hot-reload detects it.
    time.sleep(0.02)
    _save_gif(gif, count=2, duration_ms=100)
    assert source.file_changed() is True
    source.reload()
    assert len(source._base_frames) == 2


def test_widget_runner_ram_media_skips_chrome_and_caches_regions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gif = _save_gif(tmp_path / "fast.gif", count=3, duration_ms=50)
    entry = f"neos_media?src={gif.as_posix()}&full=1&fps=20"
    widget = library.resolve([entry])[0]

    def _forbid_chrome(*_a, **_kw):  # noqa: ANN002, ANN003
        raise AssertionError("cdp.launch must not be called for local raster neos_media pages")

    monkeypatch.setattr(cdp, "launch", _forbid_chrome)
    fake = FakeScreen(profile="v2-knob", host_pages=True)
    transport = MockTransport(fake)
    fake.attach(transport)
    try:
        with Screen.open(transport) as screen:
            runner = WidgetRunner([widget], screen=screen, quality=85, log=lambda *_: None)
            runner.run(seconds=0.45)
            assert runner.frames >= 1
            assert runner.frames + runner.regions >= 3
            assert len(runner._media_encode_cache) >= 1
    finally:
        fake.stop()


def test_previewer_renders_local_neos_media_without_chrome(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gif = _save_gif(tmp_path / "thumb.gif", count=3, duration_ms=80)
    monkeypatch.setattr(cdp, "launch", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("no chrome")))
    previewer = Previewer(cache=tmp_path / "cache", log=lambda *_: None)
    try:
        png = previewer.render(f"neos_media?src={gif.as_posix()}", label="Page 7")
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
    finally:
        previewer.close()


# --- Service API POST /api/screen/page5 ------------------------------------------------------------

def test_service_page5_upload_and_flash_lock_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # noqa: ANN001
    from neos75screen.service import cli as ctl

    monkeypatch.setenv("NEOS75_HOME", str(tmp_path))
    cfg = tmp_path / "pages.json"
    settings_path = tmp_path / "settings.json"
    engine = Engine(Settings(run_on_start=False), fake=True, config=cfg, settings_path=settings_path, log_stdout=False)
    svc = Service(engine, port=0, discovery=tmp_path / "service.json")
    thread = svc.start_background()
    try:
        for _ in range(100):
            if (tmp_path / "service.json").exists():
                break
            time.sleep(0.02)
        api = Client.discover(tmp_path / "service.json", timeout=10)
        # Ensure neos_media appears in the widget catalog.
        names = {w["name"] for w in api.get("/api/widgets")}
        assert "neos_media" in names

        gif = _save_gif(tmp_path / "svc.gif", count=3, duration_ms=90)
        res = api.post("/api/screen/page5", {"path": str(gif), "fit": "cover", "quality": 82, "speed": 1.0})
        assert res["ok"] is True and res["mode"] == "animated" and res["frames"] == 3

        # Alias /api/screen/gif works identically, and pauses/resumes an active runner seamlessly.
        api.put("/api/pages", {"pages": [f"neos_media?src={gif.as_posix()}&full=1"]})
        api.post("/api/runner/start")
        for _ in range(100):
            if api.get("/api/status")["runner"]["frames"] > 0:
                break
            time.sleep(0.05)
        assert api.get("/api/status")["runner"]["state"] == "running"

        webp = _save_webp(tmp_path / "svc.webp", count=3, duration_ms=90)
        res2 = api.post("/api/screen/gif", {"path": str(webp)})
        assert res2["ok"] is True and res2["mode"] == "animated" and res2["frames"] == 3
        for _ in range(100):
            if api.get("/api/status")["runner"]["state"] == "running":
                break
            time.sleep(0.05)
        assert api.get("/api/status")["runner"]["state"] == "running"
        api.post("/api/runner/stop")

        # CLI `neos75ctl page5 --json` works end-to-end.
        capsys.readouterr()
        assert ctl.main(["page5", str(gif), "--json"]) == 0
        cli_out = json.loads(capsys.readouterr().out)
        assert cli_out["ok"] is True and cli_out["frames"] == 3

        # Missing file returns 400.
        with pytest.raises(ApiFailure) as exc:
            api.post("/api/screen/page5", {"path": str(tmp_path / "nope.gif")})
        assert exc.value.status == 400

        # Non-fake engine refuses upload when flashing.lock is active.
        real_engine = Engine(Settings(run_on_start=False), fake=False, config=cfg, settings_path=settings_path, log_stdout=False)
        try:
            (tmp_path / "flashing.lock").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
            with pytest.raises(PermissionError):
                real_engine.upload_page5_media(str(gif))
        finally:
            real_engine.close()
    finally:
        svc.shutdown()
        thread.join(10)
