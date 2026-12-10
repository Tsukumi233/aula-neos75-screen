from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent))

from fake_device import FakeScreen  # noqa: E402

from neos75screen import MockTransport, Screen, Timeouts  # noqa: E402

FAST = Timeouts(reply=0.5, hello=0.05, ack=0.5, frame_done=0.3)

Connect = Callable[..., tuple[Screen, FakeScreen, MockTransport]]


@pytest.fixture
def connect() -> Iterator[Connect]:
    """Open a Screen on a fake device built with the given FakeScreen options (plus `keepalive`)."""
    opened: list[tuple[Screen, FakeScreen]] = []

    def factory(keepalive: bool = True, **options: object) -> tuple[Screen, FakeScreen, MockTransport]:
        fake = FakeScreen(**options)  # type: ignore[arg-type]
        transport = MockTransport(fake)
        fake.attach(transport)
        screen = Screen.open(transport, FAST, keepalive=keepalive)
        opened.append((screen, fake))
        return screen, fake, transport

    yield factory
    for screen, fake in opened:
        screen.close()
        fake.stop()


from functools import lru_cache


@lru_cache(maxsize=32)
def _gradient_cached(size: tuple[int, int]) -> Image.Image:
    width, height = size
    r_row = bytes(x * 255 // width for x in range(width))
    rows = bytearray()
    for y in range(height):
        g = y * 255 // height
        row = bytearray(width * 3)
        row[0::3] = r_row
        row[1::3] = bytes([g]) * width
        row[2::3] = b"\x80" * width
        rows += row
    return Image.frombytes("RGB", size, bytes(rows))


def gradient(size: tuple[int, int] = (320, 320)) -> Image.Image:
    """A smooth test image."""
    return _gradient_cached(size).copy()


@lru_cache(maxsize=32)
def _noise_cached(size: tuple[int, int], seed: int) -> Image.Image:
    import random
    rng = random.Random(seed)
    return Image.frombytes("RGB", size, rng.randbytes(size[0] * size[1] * 3))


def noise(size: tuple[int, int] = (320, 320), seed: int = 1) -> Image.Image:
    """A hard-to-compress test image (large JPEGs exercise the block ACK path)."""
    return _noise_cached(size, seed).copy()


@lru_cache(maxsize=16)
def _detail_cached(size: tuple[int, int]) -> Image.Image:
    return _noise_cached((size[0] // 4, size[1] // 4), 1).resize(size, Image.Resampling.BICUBIC)


def detail(size: tuple[int, int] = (320, 320)) -> Image.Image:
    """Moderately compressible test image (smoothed noise)."""
    return _detail_cached(size).copy()


@pytest.fixture(autouse=True)
def offline_mac_widget_streams(monkeypatch):
    from neos75screen.live import platform_mac

    def offline(*args):
        raise FileNotFoundError("native widget stream disabled in unit tests")

    monkeypatch.setattr(platform_mac, "_open", offline)
