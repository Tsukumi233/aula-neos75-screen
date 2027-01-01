"""Official AULA Hub firmware status, verification and DFU updater (Windows/macOS).

Only version strings and SHA-256 hashes are stored in this repository; firmware images are
fetched on demand from the vendor CDN and verified before any USB write. Screen firmware is
still applied by the existing patch_screen.py flow, which produces byte-identical images to
the vendor's 500/501 builds; this module handles the keyboard MCU DFU bootloader so the
desktop app can verify and update it without the Windows-only vendor toolbox.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import time
import urllib.request
from pathlib import Path

import dfu_ops

HUB_BASE = "https://hubapi.aulacn.com/user/BIN/getFile/"

# Keyboard MCU: AT32 UB32 DFU (0x2e3c:0xdf11), DfuSe @0x08000000.
# Read-back of the full 120576 bytes has been verified on real hardware.
KEYBOARD_MCU = {
    "key": "keyboard_mcu",
    "id": 498,
    "label": "键盘主控",
    "version": "V3.0.7",
    "size": 120576,
    "sha256": "0cdd1b6c7c5c0be2f8156e79181d2009df0e1ab62f5859d39e6baf2834bdff2a",
    "vid": 0x2E3C,
    "pid": 0xDF11,
    "address": 0x08000000,
    "sector": 0x1000,
}

# Reference-only vendor builds. Screen 500/501 are installed via patch_screen.py's
# beta_20261111_0021 prebuilt patch (identical SHA-256); the 2.4G dongle bootloader
# (5542:0102) uses a different protocol and is not written by this module.
REFERENCE = {
    "dongle": {"id": 499, "label": "2.4G 接收器", "version": "V2.2.1 / RF V1.2.0",
               "size": 44144, "sha256": "c6c5d59fc761bdf30c1fb033fdbc6efd43b7323adefd56ea0d867929b0010d3b"},
    "screen_ui": {"id": 500, "label": "屏幕 UI", "version": "20261111",
                  "size": 2415352, "sha256": "efb754728c085a5bf78a812e9b18e8065a35e01e0bfc9025b482856ecf1c2e3c"},
    "screen_mcu": {"id": 501, "label": "屏幕主控", "version": "V1.0.3 Nov 11 2026",
                   "size": 395228, "sha256": "8c35d5d73bb041713bd7f1df8e3b19b0c58c9e7a52213ed709bbf606e41ef87c"},
}

DNLOAD, UPLOAD, GETSTATUS, CLRSTATUS, GETSTATE, ABORT = 1, 2, 3, 4, 5, 6
IDLE, DNLOAD_IDLE, ERROR = 2, 5, 10


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def catalog() -> dict:
    """Public catalog (version strings and hashes only, no binaries)."""
    return {"keyboard_mcu": {k: v for k, v in KEYBOARD_MCU.items() if k != "address"},
            "reference": REFERENCE}


def usb_backend():
    import usb.backend.libusb1
    lib = dfu_ops.find_libusb_library()
    if not lib:
        raise RuntimeError("未找到 libusb 库，无法访问 DFU 设备")
    return usb.backend.libusb1.get_backend(find_library=lambda _: lib)


def find_device(target: dict, backend=None):
    import usb.core
    be = backend or usb_backend()
    return usb.core.find(idVendor=target["vid"], idProduct=target["pid"], backend=be)


def connected(backend=None) -> dict:
    """Read-only USB enumeration of the supported DFU bootloader."""
    import usb.core
    be = backend or usb_backend()
    devs = list(usb.core.find(find_all=True, backend=be))
    return {"keyboard_mcu": any(d.idVendor == KEYBOARD_MCU["vid"] and d.idProduct == KEYBOARD_MCU["pid"] for d in devs)}


class DfuSe:
    """Strict control-transfer whitelist for the DfuSe bootloader (no vendor HID traffic)."""

    def __init__(self, dev, allow_exit: bool = False) -> None:
        self.dev = dev
        self.allow_exit = allow_exit
        self.intf = 0
        try:
            cfg = dev.get_active_configuration()
            self.intf = cfg[(0, 0)].bInterfaceNumber
            usb_util = __import__("usb.util")
            usb_util.claim_interface(dev, self.intf)
            self.claimed = True
        except Exception:
            self.claimed = False

    def close(self) -> None:
        if self.claimed:
            __import__("usb.util").release_interface(self.dev, self.intf)
            self.claimed = False

    def ctrl(self, direction_in: bool, req: int, value: int, data_or_len):
        if direction_in:
            assert req in (UPLOAD, GETSTATUS, GETSTATE), f"read-only IN request {req} not allowed"
            return bytes(self.dev.ctrl_transfer(0xA1, req, value, self.intf, data_or_len, 5000))
        assert req in (DNLOAD, CLRSTATUS, ABORT), f"OUT request {req} not allowed"
        if req == DNLOAD:
            data = bytes(data_or_len)
            set_addr = value == 0 and len(data) == 5 and data[0] == 0x21
            erase = value == 0 and len(data) == 5 and data[0] == 0x41
            block = value >= 2 and 0 < len(data) <= 4096
            leave = value == 0 and len(data) == 0 and self.allow_exit
            assert set_addr or erase or block or leave, "DNLOAD payload not allowed"
            return self.dev.ctrl_transfer(0x21, req, value, self.intf, data, 5000)
        return self.dev.ctrl_transfer(0x21, req, value, self.intf, None, 5000)

    def status(self) -> tuple[int, int, int]:
        r = self.ctrl(True, GETSTATUS, 0, 6)
        return r[0], int.from_bytes(r[1:4], "little"), r[4]

    def to_idle(self) -> int:
        state = self.status()[2]
        if state == ERROR:
            self.ctrl(False, CLRSTATUS, 0, None)
        elif state != IDLE:
            self.ctrl(False, ABORT, 0, None)
        for _ in range(20):
            state = self.status()[2]
            if state == IDLE:
                return state
            time.sleep(0.02)
        raise RuntimeError(f"DFU 未能回到空闲态（state={state}）")

    def set_address(self, addr: int) -> None:
        self.to_idle()
        self.ctrl(False, DNLOAD, 0, b"\x21" + struct.pack("<I", addr))
        for _ in range(40):
            state = self.status()[2]
            if state == DNLOAD_IDLE:
                self.ctrl(False, ABORT, 0, None)
                self.to_idle()
                return
            if state == ERROR:
                break
            time.sleep(0.02)
        raise RuntimeError("DFU SET_ADDRESS 未获确认")

    def read(self, addr: int, size: int, block_size: int = 2048) -> bytes:
        self.set_address(addr)
        out = bytearray()
        block = 2
        while len(out) < size:
            chunk = self.ctrl(True, UPLOAD, block, min(block_size, size - len(out)))
            if not chunk:
                break
            out.extend(chunk)
            block += 1
        return bytes(out[:size])

    def erase(self, addr: int, size: int, sector: int = 0x1000) -> None:
        for off in range(0, size, sector):
            self.set_address(addr + off)
            self.ctrl(False, DNLOAD, 0, b"\x41" + struct.pack("<I", addr + off))
            for _ in range(60):
                status, _poll, state = self.status()
                if state == IDLE and status == 0:
                    break
                if state == ERROR:
                    raise RuntimeError(f"DFU 擦除失败 @0x{addr + off:08X} status={status}")
                time.sleep(0.02)
            else:
                raise RuntimeError(f"DFU 擦除超时 @0x{addr + off:08X}")

    def write(self, addr: int, data: bytes, sector: int = 0x1000, block_size: int = 2048) -> None:
        self.erase(addr, len(data), sector)
        self.set_address(addr)
        for idx in range(0, len(data), block_size):
            chunk = data[idx:idx + block_size]
            self.ctrl(False, DNLOAD, 2 + idx // block_size, chunk)
            for _ in range(60):
                status, _poll, state = self.status()
                if state == DNLOAD_IDLE and status == 0:
                    break
                if state == ERROR:
                    raise RuntimeError(f"DFU 写入失败 @0x{addr + idx:08X} status={status}")
                time.sleep(0.02)
            else:
                raise RuntimeError(f"DFU 写入超时 @0x{addr + idx:08X}")
        self.ctrl(False, ABORT, 0, None)


def verify(target: dict | None = None, dev=None) -> dict:
    """Read the full keyboard MCU image via DfuSe and compare SHA-256 (read-only)."""
    target = target or KEYBOARD_MCU
    dev = dev if dev is not None else find_device(target)
    if dev is None:
        return {"target": target["key"], "present": False, "match": None}
    session = DfuSe(dev, allow_exit=False)
    try:
        data = session.read(target["address"], target["size"])
    finally:
        session.close()
    sha = digest(data)
    return {"target": target["key"], "present": True, "size": len(data),
            "sha256": sha, "expected_sha256": target["sha256"],
            "match": sha == target["sha256"]}


def download(target: dict, cache_dir: Path) -> Path:
    """Fetch the vendor image and verify its SHA-256 before returning the path."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    dest = cache_dir / f"hub_{target['id']}.bin"
    if dest.is_file() and digest(dest.read_bytes()) == target["sha256"]:
        return dest
    url = f"{HUB_BASE}{target['id']}"
    with urllib.request.urlopen(url, timeout=60) as resp:
        data = resp.read()
    if len(data) != target["size"] or digest(data) != target["sha256"]:
        raise ValueError(f"官网固件 {target['id']} 校验失败，已拒绝使用")
    dest.write_bytes(data)
    return dest


def flash(data: bytes, *, backup_dir: Path, target: dict | None = None) -> dict:
    """Back up the current MCU image, write the verified new image, then read back and verify."""
    target = target or KEYBOARD_MCU
    if len(data) != target["size"] or digest(data) != target["sha256"]:
        raise ValueError("固件大小或 SHA-256 与目标不符，已拒绝写入")
    dev = find_device(target)
    if dev is None:
        return {"ok": False, "error": "键盘未进入 DFU 升级模式（2e3c:df11）"}
    backup_dir.mkdir(parents=True, exist_ok=True)
    session = DfuSe(dev, allow_exit=False)
    try:
        current = session.read(target["address"], target["size"])
        if len(current) != target["size"]:
            return {"ok": False, "error": "读取原机固件不完整，已取消升级"}
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = backup_dir / f"keyboard_mcu_{digest(current)[:12]}_{stamp}.bin"
        backup.write_bytes(current)
        if current == data:
            return {"ok": True, "already_current": True, "backup": str(backup),
                    "sha256": digest(current)}
        session.write(target["address"], data, sector=target["sector"])
        session.close()
        session = DfuSe(find_device(target), allow_exit=False)
        written = session.read(target["address"], target["size"])
    finally:
        session.close()
    ok = written == data
    return {"ok": ok, "already_current": False, "backup": str(backup),
            "sha256": digest(written), "expected_sha256": target["sha256"],
            "error": None if ok else "写后回读校验失败，请使用备份恢复"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AULA Neos75 官方键盘主控固件校验与升级")
    parser.add_argument("--action", choices=("catalog", "status", "verify", "download", "flash"), default="status")
    parser.add_argument("--cache-dir", type=Path, default=dfu_ops.data_dir() / "hub_firmware")
    args = parser.parse_args(argv)
    if args.action == "catalog":
        print(json.dumps(catalog(), ensure_ascii=False, indent=2))
        return 0
    if args.action == "status":
        print(json.dumps(connected(), ensure_ascii=False))
        return 0
    if args.action == "verify":
        print(json.dumps(verify(), ensure_ascii=False))
        return 0
    try:
        if args.action == "download":
            path = download(KEYBOARD_MCU, args.cache_dir)
            print(json.dumps({"ok": True, "path": str(path), "sha256": digest(path.read_bytes())}, ensure_ascii=False))
            return 0
        data = download(KEYBOARD_MCU, args.cache_dir).read_bytes()
        result = flash(data, backup_dir=args.cache_dir / "backups")
    except Exception as exc:  # noqa: BLE001 - CLI surfaces a single-line JSON error
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
