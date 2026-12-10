"""HID transports. Every write passes the allow-list in guard.py first.

`open_transport()` uses the `hidapi` package (import name `hid`) and falls back to a Windows ctypes
implementation when it is unavailable. `MockTransport` replaces the device in tests.
"""
from __future__ import annotations

import os
import queue
import sys
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from types import ModuleType, TracebackType

from . import constants as c
from .errors import DeviceLost, DeviceNotFound
from .guard import PacketGuard
from .protocol import pad


class Transport(ABC):
    """64-byte report pipe: guarded writes, and a queue of input reports."""

    def __init__(self) -> None:
        self._guard = PacketGuard()
        self._reports: queue.Queue[bytes | None] = queue.Queue()
        self._closed = False
        self._close_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._filter: Callable[[bytes], bool] | None = None
        self._reader: ReaderThread | None = None   # device transports: the thread that reads input reports

    @property
    def lost(self) -> OSError | None:
        """Why the device went away (its input reads failed: unplugged, keyboard reconnected), or None."""
        return self._reader.error if self._reader is not None else None

    def set_report_filter(self, report_filter: Callable[[bytes], bool] | None) -> None:
        """Install a function that sees every input report first, on the receiving thread; reports for which
        it returns True are consumed and never reach `read()` (used to route unsolicited events)."""
        self._filter = report_filter

    def _deliver(self, report: bytes) -> None:
        report = pad(report[:c.REPORT_SIZE])
        if self._filter is not None and self._filter(report):
            return
        self._reports.put(report)

    def write(self, payload: bytes) -> None:
        """Pad to 64 bytes, check against the allow-list, then send. Raises ForbiddenPacket, and DeviceLost
        once the device has gone away."""
        report = pad(payload)
        with self._write_lock:
            self._guard.check(report)
            if self._closed:
                raise OSError("HID transport closed")
            if (lost := self.lost) is not None:
                raise DeviceLost(lost)
            self._write_report(report)

    def read(self, timeout: float) -> bytes | None:
        """Next input report (64 bytes), or None after `timeout` seconds."""
        if self._closed or self.lost is not None:
            return None
        try:
            report = self._reports.get(timeout=max(timeout, 0.0))
        except queue.Empty:
            return None
        if report is None:
            self._wake_readers()  # pass the terminal sentinel to the next blocked reader
        return None if self._closed or self.lost is not None else report

    def read_nowait(self) -> bytes | None:
        return self.read(0)

    def _wake_readers(self) -> None:
        self._reports.put(None)

    @contextmanager
    def stream_session(self, persistent: bool = False) -> Iterator[None]:
        """Allow the BA packets of exactly one stream. B0 needs persistent=True."""
        self._guard.open_stream(persistent)
        try:
            yield
        finally:
            self._guard.close_stream()

    @abstractmethod
    def _write_report(self, report: bytes) -> None:
        """Send one checked 64-byte report."""

    def close(self) -> None:
        """Release the device after the native read and any in-flight write have returned."""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self._wake_readers()
            if self._reader is not None:
                self._reader.stop()
            with self._write_lock:
                self._close_device()

    def _close_device(self) -> None:
        """Release native handles, if any."""

    def __enter__(self) -> Transport:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 tb: TracebackType | None) -> None:
        self.close()


class ReaderThread(threading.Thread):
    """Drains input reports into a queue so a stale report can never pass for a fresh reply."""

    def __init__(self, read_report: Callable[[int], bytes | None], deliver: Callable[[bytes], None],
                 wake_readers: Callable[[], None]) -> None:
        super().__init__(name="neos75-reader", daemon=True)
        self._read_report = read_report
        self._deliver = deliver
        self._wake_readers = wake_readers
        self._stop_event = threading.Event()
        self.error: OSError | None = None   # set when a read fails: the device is gone

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                data = self._read_report(c.READ_POLL_MS)
            except OSError as exc:
                self.error = exc
                self._wake_readers()
                return
            if data:
                self._deliver(data)

    def stop(self) -> None:
        self._stop_event.set()
        self.join()


def _hidapi() -> ModuleType | None:
    """The cython `hidapi` module, or None (not installed, or another package named `hid`)."""
    try:
        import hid
    except ImportError:
        return None
    return hid if hasattr(hid, "enumerate") and hasattr(hid, "device") else None


@dataclass(frozen=True)
class ScreenInterface:
    path: bytes | str
    serial: str | None
    usage_page: int
    usage: int
    interface_number: int | None


class HidapiTransport(Transport):
    """Transport over the `hidapi` package."""

    def __init__(self, hid: ModuleType, path: bytes | str) -> None:
        super().__init__()
        self._dev = hid.device()
        try:
            self._dev.open_path(os.fsencode(path))
        except OSError as exc:
            raise DeviceNotFound(f"cannot open the screen interface: {exc}") from exc
        self._reader = ReaderThread(self._read_raw, self._deliver, self._wake_readers)
        self._reader.start()

    @staticmethod
    def find_path(hid: ModuleType) -> bytes:
        return os.fsencode(_select_screen(_enumerate_screens(hid)).path)

    def _read_raw(self, timeout_ms: int) -> bytes | None:
        return bytes(self._dev.read(c.REPORT_SIZE, timeout_ms)) or None

    def _write_report(self, report: bytes) -> None:
        packet = bytes([c.REPORT_ID]) + report
        written = self._dev.write(packet)
        if written != len(packet):
            raise OSError(f"HID short/failed write: {written}/{len(packet)}")

    def _close_device(self) -> None:
        self._dev.close()


def enumerate_screens() -> list[ScreenInterface]:
    """All matching screen interfaces, with opaque paths in the backend's native representation."""
    return _enumerate_screens(_hidapi())


def _enumerate_screens(hid: ModuleType | None) -> list[ScreenInterface]:
    if hid is not None:
        screens: dict[bytes | str, ScreenInterface] = {}
        for entry in hid.enumerate(c.VID, c.PID):
            if (entry.get("usage_page"), entry.get("usage")) != (c.USAGE_PAGE, c.USAGE):
                continue
            path = entry["path"]
            if path not in screens:
                screens[path] = ScreenInterface(path, entry.get("serial_number"), c.USAGE_PAGE, c.USAGE,
                                                entry.get("interface_number"))
        return list(screens.values())
    if sys.platform == "win32":
        from ._win32 import enumerate_screens as win_screens
        return win_screens()
    return []


def _select_screen(screens: Iterable[ScreenInterface], path: bytes | str | None = None) -> ScreenInterface:
    for screen in screens:
        if path is None or os.fsencode(screen.path) == os.fsencode(path):
            return screen
    raise DeviceNotFound("no AULA Neos75 screen interface found")


def open_transport(path: bytes | str | None = None) -> Transport:
    """Open a verified interface in shared mode, defaulting to the first enumerated screen."""
    from .service.paths import remaining_reboot_silence
    if remaining_reboot_silence() > 0:
        raise DeviceNotFound("屏幕处于重启静默期，请稍后重试")
    hid = _hidapi()
    if sys.platform != "win32" and hid is None:
        raise DeviceNotFound("the hidapi package is not installed")
    screen = _select_screen(_enumerate_screens(hid), path)
    if hid is not None:
        return HidapiTransport(hid, screen.path)
    from ._win32 import WindowsTransport
    return WindowsTransport(os.fsdecode(screen.path))


def screen_present() -> bool:
    """Whether the screen interface is enumerated. Sends nothing."""
    return bool(enumerate_screens())


class MockTransport(Transport):
    """In-memory transport for tests.

    `written` records every report that passed the allow-list. `responder` receives each written report
    and returns the reports to queue as replies; `inject` queues a report at any time (for async events).
    """

    def __init__(self, responder: Callable[[bytes], Iterable[bytes]] | None = None) -> None:
        super().__init__()
        self.written: list[bytes] = []
        self._responder = responder
        self._lost: OSError | None = None

    @property
    def lost(self) -> OSError | None:
        return self._lost

    def disconnect(self) -> None:
        """Act as if the device went away: every later write raises DeviceLost."""
        self._lost = OSError("device disconnected")
        self._wake_readers()

    def _write_report(self, report: bytes) -> None:
        self.written.append(report)
        if self._responder is not None:
            for reply in self._responder(report):
                self.inject(reply)

    def inject(self, report: bytes) -> None:
        self._deliver(report)
