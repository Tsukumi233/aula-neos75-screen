"""Tests for pure-Python real FFT, 24-band spectrum analyzer, PCM unpacker, and Windows WASAPI loopback."""
from __future__ import annotations

import math
import random
import struct
import sys
import time

import numpy as np
import pytest

from neos75screen.live import providers
from neos75screen.live._spectrum import (
    RealFFT,
    SpectrumAnalyzer,
    WasapiDeviceChanged,
    WasapiError,
    WasapiLoopback,
    compute_band_ranges,
    hann_window,
    unpack_audio_frames,
)


@pytest.mark.parametrize("size", [8, 16, 64, 1024, 2048, 4096])
def test_real_fft_matches_numpy(size: int):
    rng = random.Random(1234 + size)
    fft = RealFFT(size)
    signals = [
        [rng.uniform(-1.0, 1.0) for _ in range(size)],
        [1.0] * size,  # DC
        [1.0 if i % 2 == 0 else -1.0 for i in range(size)],  # Nyquist
        [1.0 if i == 0 else 0.0 for i in range(size)],  # impulse
        [
            0.4 * math.sin(2.0 * math.pi * 3 * i / size)
            + 0.3 * math.cos(2.0 * math.pi * (size // 4) * i / size)
            for i in range(size)
        ],
    ]
    for sig in signals:
        got = fft.magnitudes(sig)
        ref = np.abs(np.fft.rfft(np.array(sig, dtype=np.float64))).tolist()
        assert len(got) == len(ref) == size // 2 + 1
        assert max(abs(a - b) for a, b in zip(got, ref)) < 1e-10


def test_real_fft_windowed_matches_numpy_hanning():
    rng = random.Random(99)
    sig = [rng.uniform(-1.0, 1.0) for _ in range(2048)]
    win = hann_window(2048)
    np_win = np.hanning(2048)
    assert max(abs(a - b) for a, b in zip(win, np_win.tolist())) < 1e-12
    got = RealFFT(2048).magnitudes_windowed(sig, win)
    ref = np.abs(np.fft.rfft(np.array(sig, dtype=np.float64) * np_win)).tolist()
    assert max(abs(a - b) for a, b in zip(got, ref)) < 1e-10


def test_spectrum_analyzer_matches_numpy_reference():
    rate, size, bands = 48000, 2048, 24
    floor_db, top_db = -78.0, -18.0
    sig = [
        0.25 * math.sin(2.0 * math.pi * 120.0 * i / rate)
        + 0.15 * math.sin(2.0 * math.pi * 1000.0 * i / rate)
        + 0.05 * math.sin(2.0 * math.pi * 8000.0 * i / rate)
        for i in range(size)
    ]

    # Reference computation matching the legacy numpy SpectrumProvider implementation.
    window = np.hanning(size)
    scale = 2.0 / window.sum()
    freqs = np.fft.rfftfreq(size, 1 / rate)
    edges = np.geomspace(60, 16000, bands + 1)
    mag = np.abs(np.fft.rfft(np.array(sig) * window)) * scale
    ref_levels = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        idx = np.nonzero((freqs >= lo) & (freqs < hi))[0]
        if not len(idx):
            idx = np.array([int(np.argmin(np.abs(freqs - math.sqrt(lo * hi))))])
        db = 20.0 * math.log10(max(1e-9, float(mag[idx].max())))
        ref_levels.append(max(0.0, min(1.0, (db - floor_db) / (top_db - floor_db))))

    analyzer = SpectrumAnalyzer(rate=rate, size=size, bands=bands, floor_db=floor_db, top_db=top_db)
    got_frame = analyzer.analyze_frame(sig)
    assert len(got_frame) == bands
    assert max(abs(a - b) for a, b in zip(got_frame, ref_levels)) < 1e-10

    # Pushing 2048 samples fills the rolling ring identically to `sig`.
    got_push = analyzer.push_mono(sig)
    assert got_push is not None and len(got_push) == bands
    assert max(abs(a - b) for a, b in zip(analyzer.analyze_frame(analyzer._ring), ref_levels)) < 1e-10


@pytest.mark.parametrize("rate,expected_decim", [(44100, 1), (48000, 1), (96000, 2), (192000, 4)])
def test_spectrum_analyzer_high_rates_peak_in_same_band(rate: int, expected_decim: int):
    analyzer = SpectrumAnalyzer(rate=rate)
    assert analyzer.decim == expected_decim
    n = 2048 * expected_decim
    tone_1k = [0.4 * math.sin(2.0 * math.pi * 1000.0 * i / rate) for i in range(n)]
    levels = analyzer.push_mono(tone_1k)
    assert levels is not None
    peak_band = max(range(len(levels)), key=lambda i: levels[i])
    assert levels[peak_band] > 0.75
    # 1 kHz lies in band 12 (0-indexed) of 24 log-spaced bands from 60 Hz to 16 kHz.
    assert 11 <= peak_band <= 13


def test_spectrum_analyzer_silence_skips_fft_and_decays():
    analyzer = SpectrumAnalyzer(rate=48000)
    assert analyzer.push_mono([0.0] * 1024) is None
    tone = [0.3 * math.sin(2.0 * math.pi * 1000.0 * i / 48000) for i in range(2048)]
    lvl = analyzer.push_mono(tone)
    assert lvl is not None and max(lvl) > 0.5
    analyzer.push_silence(2048)
    assert analyzer.push_mono([0.0] * 512) is None


def test_band_ranges_cover_low_sample_rates_safely():
    ranges = compute_band_ranges(2048, 22050.0, bands=24)
    assert len(ranges) == 24
    assert all(0 <= lo < hi <= 1025 for lo, hi in ranges)


def test_unpack_audio_frames_formats_and_channels():
    # Stereo float32 with out-of-range and NaN guard
    raw_f32 = struct.pack("<6f", 0.5, -0.25, 1.5, float("nan"), -0.5, 0.25)
    mono, pl, pr = unpack_audio_frames(raw_f32, 2, "f32")
    assert len(mono) == 3
    assert pl == pytest.approx(1.0)
    assert pr == pytest.approx(0.25)
    assert mono[0] == pytest.approx(0.125)
    assert mono[2] == pytest.approx(-0.125)

    # Mono s16
    raw_s16 = struct.pack("<2h", 16384, -32768)
    mono, pl, pr = unpack_audio_frames(raw_s16, 1, "s16")
    assert pl == pytest.approx(1.0)
    assert pr == pytest.approx(1.0)
    assert mono[0] == pytest.approx(0.5)
    assert mono[1] == pytest.approx(-1.0)

    # Stereo s32
    raw_s32 = struct.pack("<2i", 1073741824, -536870912)
    mono, pl, pr = unpack_audio_frames(raw_s32, 2, "s32")
    assert pl == pytest.approx(0.5)
    assert pr == pytest.approx(0.25)
    assert mono[0] == pytest.approx(0.125)

    # Stereo s24 (little-endian signed 24-bit)
    s_pos = (4194304).to_bytes(3, "little", signed=True)   # +0.5
    s_neg = (-2097152).to_bytes(3, "little", signed=True)  # -0.25
    mono, pl, pr = unpack_audio_frames(s_pos + s_neg, 2, "s24")
    assert pl == pytest.approx(0.5)
    assert pr == pytest.approx(0.25)
    assert mono[0] == pytest.approx(0.125)

    # 6-channel surround float32
    raw_6ch = struct.pack("<6f", 0.6, 0.3, 0.3, 0.0, 0.0, 0.0)
    mono, pl, pr = unpack_audio_frames(raw_6ch, 6, "f32")
    assert pl == pytest.approx(0.6)
    assert pr == pytest.approx(0.3)
    assert mono[0] == pytest.approx(0.2)

    # Empty / short
    assert unpack_audio_frames(b"", 2, "f32") == ([], 0.0, 0.0)
    assert unpack_audio_frames(b"\x00\x01", 2, "f32") == ([], 0.0, 0.0)


def test_spectrum_provider_end_to_end_and_device_switch(monkeypatch):
    """SpectrumProvider consumes packets, updates levels/peaks, recovers on device switch, and stops cleanly."""
    rate = 48000
    tone_samples = [0.5 * math.sin(2.0 * math.pi * 1000.0 * i / rate) for i in range(2048)]
    stereo_raw = struct.pack(f"<{len(tone_samples) * 2}f", *[v for s in tone_samples for v in (s, s * 0.5)])

    opened: list[str] = []

    class FakeLoopback:
        def __init__(self) -> None:
            self.idx = len(opened)
            self.device_id = f"dev-{self.idx}"
            self.sample_rate = rate
            self.channels = 2
            self.block_align = 8
            self.sample_fmt = "f32"
            self.calls = 0

        def __enter__(self) -> FakeLoopback:
            opened.append(self.device_id)
            return self

        def __exit__(self, *_exc: object) -> None:
            pass

        def read_packets(self) -> list[tuple[bytes | None, int]]:
            self.calls += 1
            if self.idx == 0 and self.calls == 2:
                raise WasapiDeviceChanged("simulated unplug")
            if self.calls == 1:
                return [(stereo_raw, 2048)]
            return [(None, 480)]

        def default_device_id(self) -> str:
            return self.device_id

    monkeypatch.setattr(providers, "WasapiLoopback", FakeLoopback)
    sp = providers.SpectrumProvider()
    sp.POLL_S = 0.005
    sp.RETRY_S = 0.01
    sp.DEVICE_CHECK_S = 0.02
    sp._thread.start()
    try:
        deadline = time.monotonic() + 3.0
        snap = sp.snapshot()
        while (max(snap["spec"]) < 0.5 or len(opened) < 2) and time.monotonic() < deadline:
            time.sleep(0.02)
            cur = sp.snapshot()
            if max(cur["spec"]) > max(snap["spec"]):
                snap = cur
        assert len(snap["spec"]) == 24
        assert max(snap["spec"]) > 0.7
        assert snap["lvl_l"] == pytest.approx(0.5, abs=0.05)
        assert snap["lvl_r"] == pytest.approx(0.25, abs=0.05)
        assert len(opened) >= 2, "expected automatic reconnect after WasapiDeviceChanged"
    finally:
        sp.stop()
        sp._thread.join(timeout=2.0)
    assert not sp._thread.is_alive()


@pytest.mark.skipif(sys.platform != "win32", reason="WASAPI loopback is Windows-only")
def test_windows_wasapi_loopback_open_read_close():
    """Live smoke test against Windows WASAPI COM loopback (skips if host has no playback endpoint)."""
    try:
        with WasapiLoopback() as cap:
            assert cap.sample_rate > 0
            assert cap.channels >= 1
            assert cap.sample_fmt in ("f32", "f64", "s16", "s24", "s32")
            assert isinstance(cap.device_id, str)
            time.sleep(0.03)
            packets = cap.read_packets()
            assert isinstance(packets, list)
            cur_id = cap.default_device_id()
            assert cur_id is None or isinstance(cur_id, str)
    except WasapiError as exc:
        pytest.skip(f"no active Windows playback endpoint in test host: {exc}")
