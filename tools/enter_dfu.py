"""Read the stock screen version or send the single allow-listed DFU entry command."""
import argparse
import binascii
import os
from pathlib import Path
import sys

if __package__:
    from . import dfu_ops
else:
    import dfu_ops


# Standalone source checkouts can use the SDK transport; only HID operations need it.
sdk_src = Path(__file__).resolve().parents[1] / 'sdk' / 'src'
if sdk_src.is_dir() and str(sdk_src) not in sys.path:
    sys.path.insert(0, str(sdk_src))


def build(cls, sub):
    pkt = bytearray(64)
    pkt[:2] = bytes([cls, sub])
    pkt[6:8] = binascii.crc_hqx(pkt, 0xffff).to_bytes(2, 'little')
    return bytes(pkt)


ENTER = build(0x13, 2)
ALLOWED = frozenset((build(0x11, 1), build(0x11, 2), ENTER))
if ENTER[:8] != bytes.fromhex('13020000000078b7'):
    raise RuntimeError('DFU entry CRC mismatch')


def unique_screen_path():
    dfu_ops.require_hid_ready()
    from neos75screen import transport
    screens = transport.enumerate_screens()
    if len(screens) > 1:
        raise RuntimeError(f'检测到 {len(screens)} 个屏幕 HID 接口，请只连接一把 Neos75 键盘。')
    return screens[0].path if screens else None


def send(pkt, expected_path=None):
    if not isinstance(pkt, bytes) or pkt not in ALLOWED:
        raise ValueError('HID packet not on the DFU allow-list')
    path = unique_screen_path()
    if path is None or (expected_path is not None and path != expected_path):
        raise RuntimeError('未找到原先探测的唯一屏幕 HID 接口。')
    from neos75screen import transport
    hid = transport._hidapi()
    if hid is None:
        if sys.platform != 'win32':
            raise RuntimeError('缺少 hidapi')
        from neos75screen._win32 import WindowsTransport
        with WindowsTransport(os.fsdecode(path)) as pipe:
            pipe._write_report(pkt)  # dedicated DFU allow-list above; SDK writes keep their own guard
            return pipe.read(1) if pkt != ENTER else None
    dev = hid.device()
    try:
        dev.open_path(os.fsencode(path))
        if dev.write(bytes([0]) + pkt) != 65:
            raise OSError('HID short write')
        return bytes(dev.read(64, 1000)) if pkt != ENTER else None
    finally:
        dev.close()


def enter_dfu_via_hid(expected_path=None):
    send(ENTER, expected_path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--version', action='store_true')
    group.add_argument('--enter', action='store_true')
    args = parser.parse_args(argv)
    with dfu_ops.FlashMutex():
        for directory in dfu_ops.device_directories():
            status = dfu_ops.running_service_status(directory)
            if status is None:
                continue
            device = status.get('device') or {}
            if args.version and device.get('model') and device.get('build'):
                print(device['model'], device['build'], sep='\n')
                return
            if args.version:
                raise RuntimeError('neos75d 未缓存屏幕版本，请先退出服务（neos75ctl shutdown）再查询。')
            if (status['runner'].get('state') != 'stopped'
                    or device.get('state') not in ('idle', 'absent')):
                raise RuntimeError('neos75d 正在运行，请先停止 neos75d（neos75ctl stop）再试。')
        path = unique_screen_path()
        if path is None:
            print('未检测到屏幕 HID 接口')
            return
        if args.enter:
            enter_dfu_via_hid(path)
        else:
            for sub in (1, 2):
                reply = send(build(0x11, sub), path)
                if not reply:
                    raise RuntimeError('屏幕版本查询超时')
                print(reply[8:].partition(bytes([0]))[0].decode('latin1'))


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError) as exc:
        sys.exit(str(exc))
