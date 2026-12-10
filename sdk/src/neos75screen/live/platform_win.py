"""Native Windows widget sources. WinRT and vendor libraries are opened only on demand."""
from __future__ import annotations

import asyncio
import ctypes
import shutil
import subprocess
import sys


class _NvmlGpu:
    """In-process NVIDIA GPU utilization and temperature via NVML (ctypes or pynvml), avoiding a
    `nvidia-smi` child process (~60 ms) every two seconds."""

    class _Utilization(ctypes.Structure):
        _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

    def __init__(self) -> None:
        self._lib = None
        self._handle = None
        self._pynvml = None
        if sys.platform == "darwin":
            return
        candidates = (
            ("nvml.dll", r"C:\Windows\System32\nvml.dll", r"C:\Program Files\NVIDIA Corporation\NVSMI\nvml.dll")
            if sys.platform == "win32"
            else ("libnvidia-ml.so.1", "libnvidia-ml.so")
        )
        for name in candidates:
            try:
                lib = ctypes.WinDLL(name) if sys.platform == "win32" else ctypes.CDLL(name)
                lib.nvmlInit_v2.argtypes = []
                lib.nvmlInit_v2.restype = ctypes.c_int
                lib.nvmlShutdown.argtypes = []
                lib.nvmlShutdown.restype = ctypes.c_int
                lib.nvmlDeviceGetHandleByIndex_v2.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
                lib.nvmlDeviceGetHandleByIndex_v2.restype = ctypes.c_int
                lib.nvmlDeviceGetUtilizationRates.argtypes = [ctypes.c_void_p, ctypes.POINTER(self._Utilization)]
                lib.nvmlDeviceGetUtilizationRates.restype = ctypes.c_int
                lib.nvmlDeviceGetTemperature.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
                lib.nvmlDeviceGetTemperature.restype = ctypes.c_int
                if lib.nvmlInit_v2() != 0:
                    continue
                handle = ctypes.c_void_p()
                if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0:
                    lib.nvmlShutdown()
                    continue
                self._lib, self._handle = lib, handle
                return
            except Exception:  # noqa: BLE001
                continue
        try:
            import pynvml
            pynvml.nvmlInit()
            self._handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            self._pynvml = pynvml
        except Exception:  # noqa: BLE001
            self._pynvml = None

    @property
    def available(self) -> bool:
        return self._lib is not None or self._pynvml is not None

    def read(self) -> tuple[int, int | None] | None:
        if self._lib is not None:
            util = self._Utilization()
            temp = ctypes.c_uint()
            if self._lib.nvmlDeviceGetUtilizationRates(self._handle, ctypes.byref(util)) != 0:
                return None
            has_temp = self._lib.nvmlDeviceGetTemperature(self._handle, 0, ctypes.byref(temp)) == 0
            return int(util.gpu), (int(temp.value) if has_temp else None)
        if self._pynvml is not None:
            try:
                u = int(self._pynvml.nvmlDeviceGetUtilizationRates(self._handle).gpu)
                t = int(self._pynvml.nvmlDeviceGetTemperature(self._handle, 0))
                return u, t
            except Exception:  # noqa: BLE001
                return None
        return None

    def close(self) -> None:
        lib, self._lib = self._lib, None
        if lib is not None:
            try:
                lib.nvmlShutdown()
            except Exception:  # noqa: BLE001
                pass


class WindowsSystemSensors:
    def __init__(self):
        self._last = (0, None)
        self._nvml = _NvmlGpu()
        self._nvidia = None if self._nvml.available or sys.platform == "darwin" else shutil.which("nvidia-smi")
        self._smi_failures = 0

    def close(self):
        self._nvml.close()

    def read(self):
        gpu, temp = self._last = self._gpu()
        return {"gpu": gpu, "temp": temp, "gpu_temp_c": temp, "soc_temp_c": None,
                "temp_source": "gpu" if temp is not None else None, "thermal_state": None}

    def _gpu(self) -> tuple[int, int | None]:
        reading = self._nvml.read()
        if reading is not None:
            return reading
        if not self._nvidia or self._smi_failures >= 3:
            return self._last
        try:
            out = subprocess.run([self._nvidia, "--query-gpu=utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=3, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            util, temp = (round(float(x)) for x in out.stdout.strip().splitlines()[0].split(","))
            self._smi_failures = 0
            return util, temp
        except Exception:  # noqa: BLE001 - a missing or busy driver just leaves the last value
            self._smi_failures += 1
            return self._last


class WindowsMediaSource:
    def run(self, stop, interval, publish):
        asyncio.run(self._run(stop, interval, publish))

    async def _run(self, stop, interval, publish):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
        manager = await Manager.request_async()
        while not stop.is_set():
            try:
                row = await self.sample(manager)
                publish(row, "ok" if row else "not_running")
            except Exception:  # sessions can disappear during an async read
                publish(None, "device_error")
            if stop.wait(interval):
                break

    async def sample(self, manager):
        session = manager.get_current_session()
        if session is None:
            return None
        props = await session.try_get_media_properties_async()
        timeline = session.get_timeline_properties()
        dur = timeline.end_time.total_seconds() if timeline.end_time else 0.0
        return {"title": props.title or "", "artist": props.artist or "", "album": props.album_title or "",
                "playing": session.get_playback_info().playback_status == 4, "dur": dur,
                "pos": timeline.position.total_seconds() if dur else None,
                "app": session.source_app_user_model_id or "", "source": "smtc"}
