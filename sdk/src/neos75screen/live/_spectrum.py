"""Pure-stdlib audio spectrum analysis (radix-4/2 real FFT) and Windows WASAPI loopback capture.

Replaces `numpy` (and OpenBLAS) + `soundcard` (and `cffi`) for `SpectrumProvider` without losing
any functionality: captures the Windows default playback device via `ctypes` COM calls, measures
per-channel output peaks, and computes 24 log-spaced dBFS bands (60 Hz..16 kHz) at <1 ms/frame.
"""
from __future__ import annotations

import cmath
import ctypes
import math
import struct
import sys
from collections.abc import Sequence

# ---------------------------------------------------------------------------
# Pure-Python real FFT (half-size complex radix-4/2 + exact real-FFT unpack)
# ---------------------------------------------------------------------------


def _is_power_of_two(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def _is_power_of_four(n: int) -> bool:
    return _is_power_of_two(n) and (n.bit_length() & 1) == 1


class RealFFT:
    """Fast pure-Python real-input FFT magnitude calculator for any power-of-two `size >= 4`.

    Packs `N` real samples into `N/2` complex values `z[k] = x[2k] + j*x[2k+1]`, transforms
    using radix-4 when `N/2` is an exact power of 4 (including `N = 2048` where `N/2 = 4**5`),
    or radix-2 otherwise, then unpacks all `N/2 + 1` real-FFT bin magnitudes exactly.
    """

    def __init__(self, size: int) -> None:
        if size < 4 or not _is_power_of_two(size):
            raise ValueError(f"FFT size must be a power of 2 >= 4, got {size}")
        self.size = size
        m = size // 2
        self._m = m
        self._use_radix4 = _is_power_of_four(m)
        if self._use_radix4:
            p = (m.bit_length() - 1) // 2
            rev: list[int] = []
            for i in range(m):
                v, r = i, 0
                for _ in range(p):
                    r = (r << 2) | (v & 3)
                    v >>= 2
                rev.append(r)
            self._rev = rev
            stages4: list[tuple[int, int, list[complex], list[complex], list[complex]]] = []
            q = 1
            while q < m:
                step = q * 4
                w1 = [cmath.exp(-2j * math.pi * k / step) for k in range(q)]
                w2 = [cmath.exp(-4j * math.pi * k / step) for k in range(q)]
                w3 = [cmath.exp(-6j * math.pi * k / step) for k in range(q)]
                stages4.append((q, step, w1, w2, w3))
                q = step
            self._stages4 = stages4
            self._stages2: list[tuple[int, int, list[complex]]] = []
        else:
            bits = m.bit_length() - 1
            self._rev = [int(f"{i:0{bits}b}"[::-1], 2) for i in range(m)] if bits else [0]
            stages2: list[tuple[int, int, list[complex]]] = []
            half = 1
            while half < m:
                step = half * 2
                ws = [cmath.exp(-2j * math.pi * k / step) for k in range(half)]
                stages2.append((half, step, ws))
                half = step
            self._stages2 = stages2
            self._stages4 = []
        self._unpack = [-0.5j * cmath.exp(-2j * math.pi * k / size) for k in range(m)]
        # Precomputed index pairs for direct packing without inner arithmetic.
        self._pairs = [(2 * r, 2 * r + 1) for r in self._rev]

    def _transform_and_unpack(self, a: list[complex]) -> list[float]:
        m = self._m
        if self._use_radix4:
            for q, step, w1, w2, w3 in self._stages4:
                if q == 1:
                    for i in range(0, m, 4):
                        x0, x1, x2, x3 = a[i], a[i + 1], a[i + 2], a[i + 3]
                        t0 = x0 + x2
                        t1 = x0 - x2
                        t2 = x1 + x3
                        t3 = (x1 - x3) * -1j
                        a[i] = t0 + t2
                        a[i + 1] = t1 + t3
                        a[i + 2] = t0 - t2
                        a[i + 3] = t1 - t3
                else:
                    q2 = q * 2
                    q3 = q * 3
                    for start in range(0, m, step):
                        for k in range(q):
                            i0 = start + k
                            i1 = i0 + q
                            i2 = i0 + q2
                            i3 = i0 + q3
                            x0 = a[i0]
                            x1 = a[i1] * w1[k]
                            x2 = a[i2] * w2[k]
                            x3 = a[i3] * w3[k]
                            t0 = x0 + x2
                            t1 = x0 - x2
                            t2 = x1 + x3
                            t3 = (x1 - x3) * -1j
                            a[i0] = t0 + t2
                            a[i1] = t1 + t3
                            a[i2] = t0 - t2
                            a[i3] = t1 - t3
        else:
            for half, step, ws in self._stages2:
                for start in range(0, m, step):
                    for k in range(half):
                        i = start + k
                        j = i + half
                        u = a[i]
                        v = a[j] * ws[k]
                        a[i] = u + v
                        a[j] = u - v

        out = [0.0] * (m + 1)
        z0 = a[0]
        out[0] = abs(z0.real + z0.imag)
        out[m] = abs(z0.real - z0.imag)
        half_m = m // 2
        unpack = self._unpack
        for k in range(1, half_m):
            zk = a[k]
            zm = a[m - k].conjugate()
            even = 0.5 * (zk + zm)
            odd = (zk - zm) * unpack[k]
            out[k] = abs(even + odd)
            out[m - k] = abs(even - odd)
        if half_m > 0:
            out[half_m] = abs(a[half_m])
        return out

    def magnitudes(self, samples: Sequence[float]) -> list[float]:
        """Return `size // 2 + 1` real-FFT magnitudes matching `np.abs(np.fft.rfft(samples))`."""
        if len(samples) != self.size:
            raise ValueError(f"expected {self.size} samples, got {len(samples)}")
        a = [complex(samples[i0], samples[i1]) for i0, i1 in self._pairs]
        return self._transform_and_unpack(a)

    def magnitudes_windowed(self, samples: Sequence[float], window: Sequence[float]) -> list[float]:
        """Apply `window` during packing and return `size // 2 + 1` real-FFT magnitudes."""
        if len(samples) != self.size or len(window) != self.size:
            raise ValueError(f"expected {self.size} samples and window entries")
        a = [complex(samples[i0] * window[i0], samples[i1] * window[i1]) for i0, i1 in self._pairs]
        return self._transform_and_unpack(a)


# ---------------------------------------------------------------------------
# PCM unpacking & 24-band dBFS spectrum analyzer
# ---------------------------------------------------------------------------


def _clamp_peak(val: float) -> float:
    if not math.isfinite(val) or val <= 0.0:
        return 0.0
    return 1.0 if val >= 1.0 else val


def unpack_audio_frames(raw: bytes, channels: int, sample_fmt: str) -> tuple[list[float], float, float]:
    """Unpack interleaved WASAPI frames into `(mono_samples, peak_left, peak_right)`.

    Supports `f32`, `f64`, `s16`, `s32`, and packed 24-bit signed PCM (`s24`).
    Peaks are clamped to `0..1` and guard against non-finite floats.
    """
    if not raw or channels <= 0:
        return [], 0.0, 0.0

    if sample_fmt == "f32":
        sample_bytes, fmt_char, scale = 4, "f", 1.0
    elif sample_fmt == "s16":
        sample_bytes, fmt_char, scale = 2, "h", 1.0 / 32768.0
    elif sample_fmt == "s32":
        sample_bytes, fmt_char, scale = 4, "i", 1.0 / 2147483648.0
    elif sample_fmt == "f64":
        sample_bytes, fmt_char, scale = 8, "d", 1.0
    elif sample_fmt == "s24":
        frame_bytes = 3 * channels
        n_frames = len(raw) // frame_bytes
        if n_frames <= 0:
            return [], 0.0, 0.0
        scale = 1.0 / 8388608.0
        vals: list[float] = []
        mv = memoryview(raw)
        for off in range(0, n_frames * frame_bytes, 3):
            vals.append(int.from_bytes(mv[off:off + 3], "little", signed=True) * scale)
        return _mix_and_peaks(vals, channels, 1.0)
    else:
        raise ValueError(f"unsupported audio sample format: {sample_fmt!r}")

    frame_bytes = sample_bytes * channels
    n_frames = len(raw) // frame_bytes
    if n_frames <= 0:
        return [], 0.0, 0.0
    total_samples = n_frames * channels
    vals_t = struct.unpack_from(f"<{total_samples}{fmt_char}", raw, 0)
    return _mix_and_peaks(vals_t, channels, scale)


def _peak_of(seq: Sequence[float], scale: float) -> float:
    lo = min(seq)
    hi = max(seq)
    if not (math.isfinite(lo) and math.isfinite(hi)):
        best = 0.0
        for v in seq:
            if math.isfinite(v):
                av = abs(v)
                if av > best:
                    best = av
        return _clamp_peak(best * scale)
    return _clamp_peak(max(hi, -lo) * scale)


def _mix_and_peaks(vals: Sequence[float], channels: int, scale: float) -> tuple[list[float], float, float]:
    if channels == 1:
        peak = _peak_of(vals, scale)
        mono = [v * scale for v in vals] if scale != 1.0 else list(vals)
        return mono, peak, peak
    if channels == 2:
        ls = vals[0::2]
        rs = vals[1::2]
        pl = _peak_of(ls, scale)
        pr = _peak_of(rs, scale)
        half_scale = 0.5 * scale
        mono = [(l + r) * half_scale for l, r in zip(ls, rs)]
        return mono, pl, pr
    ls = vals[0::channels]
    rs = vals[1::channels]
    pl = _peak_of(ls, scale)
    pr = _peak_of(rs, scale)
    inv_ch = scale / channels
    n = len(vals)
    mono = [sum(vals[i:i + channels]) * inv_ch for i in range(0, n, channels)]
    return mono, pl, pr


def compute_band_ranges(
    size: int,
    rate: float,
    bands: int = 24,
    f_min: float = 60.0,
    f_max: float = 16000.0,
) -> list[tuple[int, int]]:
    """Return contiguous FFT bin slices `(start, stop)` for `bands` log-spaced bands."""
    n_bins = size // 2 + 1
    df = rate / size
    freqs = [i * df for i in range(n_bins)]
    ratio = f_max / f_min
    edges = [f_min * (ratio ** (k / bands)) for k in range(bands + 1)]
    ranges: list[tuple[int, int]] = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        idx = [i for i, f in enumerate(freqs) if lo <= f < hi]
        if idx:
            ranges.append((idx[0], idx[-1] + 1))
        else:
            mid = math.sqrt(lo * hi)
            nearest = min(range(n_bins), key=lambda i: abs(freqs[i] - mid))
            ranges.append((nearest, nearest + 1))
    return ranges


def hann_window(size: int) -> list[float]:
    """Symmetric Hann window matching `numpy.hanning(size)`."""
    if size <= 1:
        return [1.0] * size
    denom = size - 1
    two_pi = 2.0 * math.pi
    return [0.5 - 0.5 * math.cos(two_pi * i / denom) for i in range(size)]


class SpectrumAnalyzer:
    """Rolling Hann-windowed 2048-point FFT -> 24 log-spaced dBFS bars (`0..1`).

    High sample rates (e.g. 96 kHz, 192 kHz) are boxcar-decimated by a power of 2 down into
    the 44.1..48 kHz range before FFT so frequency resolution (~23 Hz/bin) and CPU load stay
    consistent across DAC configurations (the analyzed spectrum ends at 16 kHz).
    """

    def __init__(
        self,
        rate: int,
        size: int = 2048,
        bands: int = 24,
        floor_db: float = -78.0,
        top_db: float = -18.0,
    ) -> None:
        self.rate = rate
        self.size = size
        self.bands = bands
        self.floor_db = floor_db
        self.top_db = top_db
        self._inv_span = 1.0 / (top_db - floor_db)
        decim = 1
        eff_rate = float(rate)
        while eff_rate > 64000.0:
            decim *= 2
            eff_rate *= 0.5
        self.decim = decim
        self.effective_rate = eff_rate
        self._fft = RealFFT(size)
        self._window = hann_window(size)
        self._scale = 2.0 / sum(self._window)
        self._band_ranges = compute_band_ranges(size, eff_rate, bands)
        self._ring = [0.0] * size
        self._decim_rem: list[float] = []
        self._silent_samples = size

    def reset(self) -> None:
        self._ring = [0.0] * self.size
        self._decim_rem.clear()
        self._silent_samples = self.size

    def _decimate(self, mono: list[float]) -> list[float]:
        d = self.decim
        if d == 1:
            return mono
        if self._decim_rem:
            data = self._decim_rem + mono
            self._decim_rem = []
        else:
            data = mono
        n = len(data)
        usable = n - (n % d)
        if usable < n:
            self._decim_rem = data[usable:]
        if usable == 0:
            return []
        if d == 2:
            return [(data[i] + data[i + 1]) * 0.5 for i in range(0, usable, 2)]
        inv_d = 1.0 / d
        return [sum(data[i:i + d]) * inv_d for i in range(0, usable, d)]

    def push_silence(self, num_frames: int) -> None:
        if num_frames <= 0 or self._silent_samples >= self.size:
            return
        decimated = (num_frames + len(self._decim_rem)) // self.decim
        self._decim_rem.clear()
        if decimated <= 0:
            return
        if decimated >= self.size:
            self._ring = [0.0] * self.size
            self._silent_samples = self.size
        else:
            self._ring = self._ring[decimated:] + [0.0] * decimated
            self._silent_samples = min(self.size, self._silent_samples + decimated)

    def analyze_frame(self, samples: Sequence[float]) -> list[float]:
        """Compute `bands` normalized dBFS levels (`0..1`) for a full `size`-sample frame."""
        mag = self._fft.magnitudes_windowed(samples, self._window)
        scale = self._scale
        floor_db = self.floor_db
        inv_span = self._inv_span
        log10 = math.log10
        levels: list[float] = []
        for lo, hi in self._band_ranges:
            val = max(mag[lo:hi]) * scale
            if val <= 1e-9:
                levels.append(0.0)
                continue
            lvl = (20.0 * log10(val) - floor_db) * inv_span
            if lvl <= 0.0:
                levels.append(0.0)
            elif lvl >= 1.0:
                levels.append(1.0)
            else:
                levels.append(lvl)
        return levels

    def _bands_from_ring(self) -> list[float]:
        return self.analyze_frame(self._ring)

    def push_mono(self, mono: list[float]) -> list[float] | None:
        """Feed mono samples into the rolling buffer and return peak band levels (`0..1`) or `None`."""
        samples = self._decimate(mono)
        if not samples:
            return None
        # Check if chunk is strictly silent (all zeros).
        if min(samples) == 0.0 and max(samples) == 0.0:
            n = len(samples)
            if self._silent_samples >= self.size:
                return None
            if n >= self.size:
                self._ring = [0.0] * self.size
                self._silent_samples = self.size
                return None
            self._ring = self._ring[n:] + [0.0] * n
            self._silent_samples = min(self.size, self._silent_samples + n)
            if self._silent_samples >= self.size:
                return None
            return self._bands_from_ring()

        self._silent_samples = 0
        size = self.size
        hop = size // 2
        offset = max(0, len(samples) - size)
        merged: list[float] | None = None
        for start in range(offset, len(samples), hop):
            block = samples[start:start + hop]
            n = len(block)
            if n >= size:
                self._ring = list(block[-size:])
            else:
                self._ring = self._ring[n:] + list(block)
            level = self._bands_from_ring()
            if merged is None:
                merged = level
            else:
                merged = [a if a >= b else b for a, b in zip(merged, level)]
        return merged


# ---------------------------------------------------------------------------
# Windows WASAPI loopback capture via raw ctypes COM vtables (no comtypes/cffi)
# ---------------------------------------------------------------------------


class WasapiError(OSError):
    """Base error for Windows WASAPI loopback operations."""

    def __init__(self, msg: str, hresult: int = 0) -> None:
        super().__init__(msg)
        self.hresult = hresult


class WasapiDeviceChanged(WasapiError):
    """Raised when the loopback audio endpoint is invalidated or disconnected."""


if sys.platform == "win32":
    from ctypes import POINTER, Structure, WINFUNCTYPE, byref, c_int, c_int64, c_long, c_ubyte, c_uint16, c_uint32, c_void_p

    _COINIT_MULTITHREADED = 0x0
    _CLSCTX_ALL = 23
    _E_RENDER = 0
    _E_CONSOLE = 0
    _E_MULTIMEDIA = 1
    _AUDCLNT_SHAREMODE_SHARED = 0
    _AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
    _AUDCLNT_BUFFERFLAGS_SILENT = 0x2
    _AUDCLNT_S_BUFFER_EMPTY = 0x08890001
    _RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
    _WAVE_FORMAT_PCM = 0x0001
    _WAVE_FORMAT_IEEE_FLOAT = 0x0003
    _WAVE_FORMAT_EXTENSIBLE = 0xFFFE
    _BUFFER_DURATION_100NS = 1_000_000  # 100 ms ring buffer in audio engine

    class _GUID(Structure):
        _fields_ = [
            ("Data1", c_uint32),
            ("Data2", c_uint16),
            ("Data3", c_uint16),
            ("Data4", c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, text: str) -> _GUID:
            h = text.strip("{}").replace("-", "")
            return cls(
                int(h[0:8], 16),
                int(h[8:12], 16),
                int(h[12:16], 16),
                (c_ubyte * 8)(*[int(h[16 + 2 * i:18 + 2 * i], 16) for i in range(8)]),
            )

        def to_str(self) -> str:
            d4 = bytes(self.Data4)
            return f"{{{self.Data1:08x}-{self.Data2:04x}-{self.Data3:04x}-{d4[:2].hex()}-{d4[2:].hex()}}}"

    class _WAVEFORMATEX(Structure):
        _pack_ = 1
        _fields_ = [
            ("wFormatTag", c_uint16),
            ("nChannels", c_uint16),
            ("nSamplesPerSec", c_uint32),
            ("nAvgBytesPerSec", c_uint32),
            ("nBlockAlign", c_uint16),
            ("wBitsPerSample", c_uint16),
            ("cbSize", c_uint16),
        ]

    class _WAVEFORMATEXTENSIBLE(Structure):
        _pack_ = 1
        _fields_ = [
            ("Format", _WAVEFORMATEX),
            ("wValidBitsPerSample", c_uint16),
            ("dwChannelMask", c_uint32),
            ("SubFormat", _GUID),
        ]

    _CLSID_MMDEVICE_ENUMERATOR = _GUID.from_str("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
    _IID_IMMDEVICE_ENUMERATOR = _GUID.from_str("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _IID_IAUDIO_CLIENT = _GUID.from_str("{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}")
    _IID_IAUDIO_CAPTURE_CLIENT = _GUID.from_str("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
    _SUBTYPE_PCM = "{00000001-0000-0010-8000-00aa00389b71}"
    _SUBTYPE_IEEE_FLOAT = "{00000003-0000-0010-8000-00aa00389b71}"

    _OLE32 = ctypes.WinDLL("ole32")
    _OLE32.CoInitializeEx.argtypes = [c_void_p, c_uint32]
    _OLE32.CoInitializeEx.restype = c_long
    _OLE32.CoUninitialize.argtypes = []
    _OLE32.CoUninitialize.restype = None
    _OLE32.CoCreateInstance.argtypes = [POINTER(_GUID), c_void_p, c_uint32, POINTER(_GUID), POINTER(c_void_p)]
    _OLE32.CoCreateInstance.restype = c_long
    _OLE32.CoTaskMemFree.argtypes = [c_void_p]
    _OLE32.CoTaskMemFree.restype = None

    def _vtbl_fn(ptr: c_void_p, index: int, restype, *argtypes):  # noqa: ANN001, ANN202
        vtbl = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
        return WINFUNCTYPE(restype, c_void_p, *argtypes)(vtbl[index])

    def _release_com(ptr: c_void_p) -> None:
        if ptr.value:
            try:
                _vtbl_fn(ptr, 2, c_uint32)(ptr)
            except Exception:  # noqa: BLE001
                pass
            ptr.value = None

    def _check_hr(hr: int, action: str, *, device_error: bool = False) -> None:
        if hr < 0:
            cls = WasapiDeviceChanged if device_error else WasapiError
            raise cls(f"{action} failed (HRESULT=0x{hr & 0xFFFFFFFF:08X})", hr)

    def _parse_mix_format(pwfx_addr: int) -> tuple[int, int, int, str]:
        wfx = _WAVEFORMATEX.from_address(pwfx_addr)
        tag = int(wfx.wFormatTag)
        channels = int(wfx.nChannels)
        rate = int(wfx.nSamplesPerSec)
        bits = int(wfx.wBitsPerSample)
        block_align = int(wfx.nBlockAlign)
        is_float = tag == _WAVE_FORMAT_IEEE_FLOAT
        is_pcm = tag == _WAVE_FORMAT_PCM
        if tag == _WAVE_FORMAT_EXTENSIBLE and int(wfx.cbSize) >= 22:
            wfxe = _WAVEFORMATEXTENSIBLE.from_address(pwfx_addr)
            sub = wfxe.SubFormat.to_str()
            is_float = sub == _SUBTYPE_IEEE_FLOAT
            is_pcm = sub == _SUBTYPE_PCM
        if is_float and bits == 32:
            sample_fmt = "f32"
        elif is_float and bits == 64:
            sample_fmt = "f64"
        elif is_pcm and bits == 16:
            sample_fmt = "s16"
        elif is_pcm and bits == 32:
            sample_fmt = "s32"
        elif is_pcm and bits == 24:
            sample_fmt = "s24"
        else:
            raise WasapiError(f"unsupported WASAPI mix format: tag={tag:#x} bits={bits}")
        if channels <= 0 or rate <= 0 or block_align <= 0:
            raise WasapiError(f"invalid WASAPI mix format: ch={channels} rate={rate} align={block_align}")
        return rate, channels, block_align, sample_fmt

    class WasapiLoopback:
        """Shared-mode WASAPI loopback capturer for the Windows default playback device.

        Must be created, read, and closed on the same background thread (COM apartment ownership).
        """

        def __init__(self) -> None:
            self._co_init = False
            self._enum = c_void_p()
            self._device = c_void_p()
            self._client = c_void_p()
            self._capture = c_void_p()
            self._started = False
            self._next_pkt = None
            self._get_buf = None
            self._rel_buf = None
            self.device_id: str = ""
            self.sample_rate: int = 48000
            self.channels: int = 2
            self.block_align: int = 8
            self.sample_fmt: str = "f32"

        def __enter__(self) -> WasapiLoopback:
            self.open()
            return self

        def __exit__(self, *_exc: object) -> None:
            self.close()

        def _get_default_endpoint(self) -> c_void_p:
            get_def = _vtbl_fn(self._enum, 4, c_long, c_int, c_int, POINTER(c_void_p))
            dev = c_void_p()
            hr = get_def(self._enum, _E_RENDER, _E_CONSOLE, byref(dev))
            if hr < 0:
                hr = get_def(self._enum, _E_RENDER, _E_MULTIMEDIA, byref(dev))
            _check_hr(hr, "IMMDeviceEnumerator::GetDefaultAudioEndpoint")
            return dev

        @staticmethod
        def _read_device_id(dev: c_void_p) -> str:
            get_id = _vtbl_fn(dev, 5, c_long, POINTER(c_void_p))
            id_ptr = c_void_p()
            hr = get_id(dev, byref(id_ptr))
            if hr < 0 or not id_ptr.value:
                return ""
            try:
                return ctypes.wstring_at(id_ptr.value)
            finally:
                _OLE32.CoTaskMemFree(id_ptr)

        def open(self) -> None:
            pwfx = c_void_p()
            try:
                co_hr = _OLE32.CoInitializeEx(None, _COINIT_MULTITHREADED)
                if co_hr in (0, 1):
                    self._co_init = True
                elif co_hr != _RPC_E_CHANGED_MODE:
                    _check_hr(co_hr, "CoInitializeEx")

                hr = _OLE32.CoCreateInstance(
                    byref(_CLSID_MMDEVICE_ENUMERATOR),
                    None,
                    _CLSCTX_ALL,
                    byref(_IID_IMMDEVICE_ENUMERATOR),
                    byref(self._enum),
                )
                _check_hr(hr, "CoCreateInstance(MMDeviceEnumerator)")

                self._device = self._get_default_endpoint()
                self.device_id = self._read_device_id(self._device)

                activate = _vtbl_fn(self._device, 3, c_long, POINTER(_GUID), c_uint32, c_void_p, POINTER(c_void_p))
                hr = activate(self._device, byref(_IID_IAUDIO_CLIENT), _CLSCTX_ALL, None, byref(self._client))
                _check_hr(hr, "IMMDevice::Activate(IAudioClient)")

                get_mix = _vtbl_fn(self._client, 8, c_long, POINTER(c_void_p))
                hr = get_mix(self._client, byref(pwfx))
                _check_hr(hr, "IAudioClient::GetMixFormat")
                if not pwfx.value:
                    raise WasapiError("IAudioClient::GetMixFormat returned NULL")

                self.sample_rate, self.channels, self.block_align, self.sample_fmt = _parse_mix_format(pwfx.value)

                init_fn = _vtbl_fn(self._client, 3, c_long, c_int, c_uint32, c_int64, c_int64, c_void_p, c_void_p)
                hr = init_fn(
                    self._client,
                    _AUDCLNT_SHAREMODE_SHARED,
                    _AUDCLNT_STREAMFLAGS_LOOPBACK,
                    _BUFFER_DURATION_100NS,
                    0,
                    pwfx,
                    None,
                )
                _check_hr(hr, "IAudioClient::Initialize")
                _OLE32.CoTaskMemFree(pwfx)
                pwfx = c_void_p()

                get_svc = _vtbl_fn(self._client, 14, c_long, POINTER(_GUID), POINTER(c_void_p))
                hr = get_svc(self._client, byref(_IID_IAUDIO_CAPTURE_CLIENT), byref(self._capture))
                _check_hr(hr, "IAudioClient::GetService(IAudioCaptureClient)")

                start_fn = _vtbl_fn(self._client, 10, c_long)
                hr = start_fn(self._client)
                _check_hr(hr, "IAudioClient::Start")
                self._started = True

                self._next_pkt = _vtbl_fn(self._capture, 5, c_long, POINTER(c_uint32))
                self._get_buf = _vtbl_fn(
                    self._capture, 3, c_long,
                    POINTER(c_void_p), POINTER(c_uint32), POINTER(c_uint32), c_void_p, c_void_p,
                )
                self._rel_buf = _vtbl_fn(self._capture, 4, c_long, c_uint32)
            except BaseException:
                if pwfx.value:
                    _OLE32.CoTaskMemFree(pwfx)
                self.close()
                raise

        def default_device_id(self) -> str | None:
            """Query the current Windows default playback endpoint ID (for hot-switch detection)."""
            if not self._enum.value:
                return None
            dev = c_void_p()
            try:
                dev = self._get_default_endpoint()
                return self._read_device_id(dev)
            except WasapiError:
                return None
            finally:
                _release_com(dev)

        def read_packets(self) -> list[tuple[bytes | None, int]]:
            """Drain all currently queued audio packets without blocking.

            Returns `(raw_bytes, num_frames)` pairs where `raw_bytes is None` indicates a silent
            packet (`AUDCLNT_BUFFERFLAGS_SILENT`).
            """
            if not self._capture.value or self._next_pkt is None or self._get_buf is None or self._rel_buf is None:
                return []
            packets: list[tuple[bytes | None, int]] = []
            pkt_frames = c_uint32()
            data_ptr = c_void_p()
            num_frames = c_uint32()
            flags = c_uint32()
            for _ in range(64):
                hr = self._next_pkt(self._capture, byref(pkt_frames))
                _check_hr(hr, "IAudioCaptureClient::GetNextPacketSize", device_error=True)
                if pkt_frames.value == 0:
                    break
                hr = self._get_buf(self._capture, byref(data_ptr), byref(num_frames), byref(flags), None, None)
                if hr == _AUDCLNT_S_BUFFER_EMPTY:
                    break
                _check_hr(hr, "IAudioCaptureClient::GetBuffer", device_error=True)
                n = int(num_frames.value)
                rel_hr = 0
                try:
                    if n > 0:
                        if (flags.value & _AUDCLNT_BUFFERFLAGS_SILENT) or not data_ptr.value:
                            packets.append((None, n))
                        else:
                            packets.append((ctypes.string_at(data_ptr.value, n * self.block_align), n))
                finally:
                    rel_hr = self._rel_buf(self._capture, n)
                _check_hr(rel_hr, "IAudioCaptureClient::ReleaseBuffer", device_error=True)
            return packets

        def close(self) -> None:
            if self._started and self._client.value:
                try:
                    _vtbl_fn(self._client, 11, c_long)(self._client)
                except Exception:  # noqa: BLE001
                    pass
                self._started = False
            self._next_pkt = None
            self._get_buf = None
            self._rel_buf = None
            _release_com(self._capture)
            _release_com(self._client)
            _release_com(self._device)
            _release_com(self._enum)
            if self._co_init:
                self._co_init = False
                try:
                    _OLE32.CoUninitialize()
                except Exception:  # noqa: BLE001
                    pass
else:
    class WasapiLoopback:  # pragma: no cover - non-Windows stub
        def __enter__(self) -> WasapiLoopback:
            raise WasapiError("WASAPI loopback is only available on Windows")

        def __exit__(self, *_exc: object) -> None:
            pass
