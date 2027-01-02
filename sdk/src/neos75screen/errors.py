"""Exceptions raised by the SDK."""
from __future__ import annotations

from . import constants as c


class Neos75Error(Exception):
    """Base class of every SDK error."""


class DeviceNotFound(Neos75Error):
    """No screen interface (VID 5542, PID 0001, usage page FF60, usage 61) is present."""


class DeviceLost(DeviceNotFound):
    """The open screen went away (unplugged, the keyboard reconnected or left wired mode). A lost device stays
    lost: close it and open the screen again."""

    def __init__(self, cause: OSError) -> None:
        self.cause = cause
        super().__init__(f"the screen went away ({cause})")


class StockFirmware(Neos75Error):
    """The screen runs stock firmware, so realtime commands are unavailable."""


class ForbiddenPacket(Neos75Error):
    """The transport allow-list refused a packet; nothing was sent."""


class ProtocolError(Neos75Error):
    """The device answered with something the protocol does not allow (NACK, bad layout, error code)."""


class Timeout(Neos75Error, TimeoutError):
    """The device did not answer in time."""


class FlashWriteWarning(UserWarning):
    """Issued before an operation that erases or rewrites the screen's flash."""


class FrameRejected(Neos75Error):
    """The frame-done event reported a status other than "shown"."""

    def __init__(self, status: int, *, seq: int | None = None, decode_ms: int | None = None) -> None:
        self.status = status
        self.seq = seq
        self.decode_ms = decode_ms
        name = c.FRAME_STATUS_NAMES.get(status, "unknown")
        detail = f", decode {decode_ms} ms" if decode_ms is not None else ""
        super().__init__(f"frame rejected: status 0x{status:02X} ({name}{detail})")


class KeyboardAsleep(Neos75Error):
    """The keyboard is in firmware sleep, so VIA access is deliberately suspended.

    macOS IOKit can SIGTRAP inside `hid_enumerate` while a device is suspended
    (native crash, not catchable in Python), so nothing may scan the HID bus
    until the keyboard wakes up again."""
