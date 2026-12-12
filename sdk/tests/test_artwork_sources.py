"""Native cover upgrades, including slow players, local thumbnails and the CDN boundary."""
from __future__ import annotations

import base64
from email.message import Message
import io
from pathlib import Path
import threading
import time
from unittest.mock import MagicMock

import pytest
from PIL import Image

from neos75screen.live import _artwork, netease_artwork as netease
from neos75screen.live.artwork_sources import ArtworkRequest
from neos75screen.live.providers import MediaProvider


def _picture(side, *, reverse=False):
    image = Image.new("RGB", (side, side), "#13213d")
    x = side // 2 if reverse else 0
    image.paste("#f9b75c", (x, 0, x + side // 2, side))
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def _wait_for_art(provider, artwork_id):
    deadline = time.monotonic() + 3
    while provider.snapshot()["artwork_id"] != artwork_id:
        assert time.monotonic() < deadline, "cover upgrade did not arrive"
        time.sleep(0.005)


def test_native_source_coalesces_changes_and_keeps_playback_clock():
    now = [10.0]
    started, release = threading.Event(), threading.Event()
    next_started, next_release = threading.Event(), threading.Event()
    calls = []
    small, large = _picture(100), _picture(600)
    original = _artwork.normalize_artwork_bytes(small)
    hd = _artwork.normalize_artwork_bytes(large)

    def source(row, thumbnail):
        assert thumbnail is original
        album = row["album"]

        def load():
            calls.append(album)
            if album == "A":
                started.set()
                release.wait(3)
                return _picture(500, reverse=True)
            next_started.set()
            next_release.wait(3)
            return large

        return ArtworkRequest("test:" + album, load)

    provider = MediaProvider(now=lambda: now[0], artwork_sources=(source,))

    def play(album):
        provider._publish({"title": "Track", "album": album, "playing": True, "pos": 30,
                           "rate": 1.5, "artwork_bytes": small}, "ok")

    try:
        play("A")
        assert started.wait(2)
        assert provider.snapshot()["artwork_id"] == original.artwork_id
        play("B")
        play("C")
        now[0] += 2
        release.set()
        assert next_started.wait(2)
        assert provider.snapshot()["artwork_id"] == original.artwork_id
        next_release.set()
        _wait_for_art(provider, hd.artwork_id)
        assert provider.snapshot()["pos"] == pytest.approx(33)
        assert provider.snapshot()["artwork_color"] == hd.color
        provider._publish({"title": "Track", "album": "C", "playing": False}, "ok")
        assert provider.snapshot()["artwork_id"] == hd.artwork_id
        provider._publish(None, "idle")
        assert not provider.snapshot()["artwork"]
        play("C")
        assert provider.snapshot()["artwork_id"] == hd.artwork_id
        assert calls == ["A", "C"]
    finally:
        release.set()
        next_release.set()
        provider.stop()


def test_native_cover_never_downgrades_or_overrides_external_media():
    small, larger = _picture(100), _picture(320)
    provider = MediaProvider(artwork_sources=(lambda *_: ArtworkRequest("test", lambda: small),))
    try:
        provider._publish({"title": "Song"}, "ok")
        _wait_for_art(provider, _artwork.normalize_artwork_bytes(small).artwork_id)
        provider._publish({"title": "Song", "artwork_bytes": larger}, "ok")
        assert provider.snapshot()["artwork_id"] == _artwork.normalize_artwork_bytes(larger).artwork_id
        provider.external.push({"title": "Song", "source": "smtc", "_netease_album_image": "ignored",
                                "artwork_b64": base64.b64encode(small).decode("ascii")})
        assert not provider.snapshot()["artwork"]
    finally:
        provider.stop()


def test_netease_local_cache_matches_pixels_not_just_palette(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "Library"
    cache = root / "Application Support/com.netease.163music/Caches/orpheus_cache"
    cache.mkdir(parents=True)
    original = _artwork.normalize_artwork_bytes(_picture(100))
    assert netease.netease_artwork({"source": "other"}, original) is None
    assert netease.netease_artwork({"source": "com.netease.163music"}, None) is None
    request = netease.netease_artwork({"source": "com.netease.163music"}, original)
    (cache / "bad.jpg").write_bytes(b"corrupt")
    (cache / "other.jpg").write_bytes(_picture(600, reverse=True))
    (cache / "smaller.jpg").write_bytes(_picture(80))
    assert request.load() is None
    medium = _picture(320)
    (cache / "right.jpg").write_bytes(medium)
    assert request.load() == medium
    system_cache = root / "Caches/com.netease.163music/fsCachedData"
    system_cache.mkdir(parents=True)
    large = _picture(600)
    (system_cache / "no-extension").write_bytes(large)
    assert request.load() == large


_IMAGE_PATH = "/abcXYZ_0123456789-==/123456789.jpg"


@pytest.mark.parametrize("url", [
    "https://p1.music.126.net.evil.invalid" + _IMAGE_PATH,
    "https://p2.music.126.net@other.invalid" + _IMAGE_PATH,
    "https://p3.music.126.net:443" + _IMAGE_PATH,
    "https://p3.music.126.net/other/../image",
    "file:///art.jpg",
])
def test_windows_rejects_unrecognized_album_links(url):
    assert netease.netease_artwork({"source": "smtc", "_netease_album_image": url}, None) is None


def test_windows_fetches_only_bounded_album_image_over_https(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(netease, "HTTPSConnection", factory)
    response = factory.return_value.getresponse.return_value.__enter__.return_value
    response.status, response.length = 200, None
    response.headers = Message()
    response.headers["Content-Type"] = "image/jpeg"
    response.read.return_value = _picture(480)
    url = "http://p4.music.126.net" + _IMAGE_PATH + "?param=100y100&extra=ignored"
    request = netease.netease_artwork({"source": "smtc", "_netease_album_image": url}, None)
    assert request.load() == response.read.return_value
    factory.assert_called_once_with("p4.music.126.net", timeout=3)
    factory.return_value.request.assert_called_once_with("GET", _IMAGE_PATH + "?param=480y480")
    response.read.assert_called_once_with(_artwork.MAX_ARTWORK_RAW_BYTES + 1)
    response.status = 302
    assert request.load() is None
    response.status, response.length = 200, _artwork.MAX_ARTWORK_RAW_BYTES + 1
    assert request.load() is None
    assert response.read.call_count == 1
