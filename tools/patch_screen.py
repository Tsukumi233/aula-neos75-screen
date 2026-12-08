"""One-click auto-detecting screen firmware patcher & restorer for AULA Neos75.

Automates the full safe workflow while keeping every hardware safety guard intact:
  1. Pause local `neos75d` runner (releases screen HID; restarted automatically at the end)
  2. Probe screen HID (5542:0001) or DFU (5542:1000); skip if already on latest patch (flags 127)
  3. Enter DFU safely (allow-listed `13 02` packet) with guided WinUSB/Zadig retry if needed
  4. Read-only dump bootloader/app/config, preserve permanent stock backup (never overwritten)
  5. Auto-detect stock firmware build (factory Sep 6 2026 23:18:16 OR Aula Hub cloud Sep 6 2026 20:47:09)
  6. Compile matching release patch via `firmware/make_patch.py`, flash app-only with full readback
     verification (`tools/flash.py`), auto-restore stock if write fails, wait 20 s silent boot,
     and verify HELLO flags == 127.

Usage:
    firmware/.venv/Scripts/python -B tools/patch_screen.py              # auto-detect & flash
    firmware/.venv/Scripts/python -B tools/patch_screen.py --restore    # restore stock firmware
    firmware/.venv/Scripts/python -B tools/patch_screen.py --dry-run    # offline build + flash plan
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[1]
for extra in (REPO / 'firmware', REPO / 'tools', REPO / 'sdk' / 'src'):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import flash as dfu_flash  # noqa: E402
import make_patch  # noqa: E402

LATEST_FLAGS = 127
BOOT_WAIT_S = 20
DFU_WAIT_S = 15
DEFAULT_BACKUP_DIR = Path(os.environ.get('NEOS75_BACKUP') or Path.home() / 'Tools' / 'aula_neos75_backup')


def step(n: int, total: int, title: str) -> None:
    print(f'\n[{n}/{total}] {title}', flush=True)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve_stock_source(device_app: bytes, backup_dir: Path) -> tuple[make_patch.Target, bytes, bool]:
    """Decide which stock firmware image to patch.

    Returns `(target, padded_stock_app, device_is_stock)`:
    - If `device_app` itself matches a supported stock firmware, returns it (`device_is_stock=True`).
    - Otherwise, checks `backup_dir / app_8000_7F000.bin` (for upgrading an already-patched screen)
      and returns it (`device_is_stock=False`).
    - Raises `ValueError` if neither matches any supported stock build.
    """
    try:
        target, padded = make_patch.check_input(device_app)
        return target, padded, True
    except ValueError:
        pass

    saved = backup_dir / 'app_8000_7F000.bin'
    if saved.is_file():
        try:
            target, padded = make_patch.check_input(saved.read_bytes())
            return target, padded, False
        except ValueError:
            pass

    dev_sha = digest(device_app)
    supported = '\n'.join(f'  - {t.name}: {t.build_string} (SHA-256 {t.sha256[:16]}...)' for t in make_patch.TARGETS)
    raise ValueError(
        f'无法识别键盘当前的屏幕固件（SHA-256: {dev_sha}），且备份目录 {backup_dir} 中没有受支持的原厂备份。\n'
        f'为防止变砖，已安全中止写入（当前闪存已只读备份）。\n'
        f'当前支持的原厂构建：\n{supported}\n'
        f'欢迎带上此 SHA-256 与构建串提交「新固件适配」Issue。'
    )


def save_permanent_backup(backup_dir: Path, bootloader: bytes, app: bytes, config: bytes, target: make_patch.Target) -> bool:
    """Save verified stock backup to `backup_dir` if none exists yet. Never overwrites an existing backup."""
    app_path = backup_dir / 'app_8000_7F000.bin'
    if app_path.is_file():
        return False
    backup_dir.mkdir(parents=True, exist_ok=True)
    (backup_dir / 'bootloader_0000_8000.bin').write_bytes(bootloader)
    app_path.write_bytes(app)
    (backup_dir / 'config_7F000_80000.bin').write_bytes(config)
    meta = {
        'target': target.name,
        'build_string': target.build_string,
        'saved_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'sha256': {
            'bootloader_0000_8000.bin': digest(bootloader),
            'app_8000_7F000.bin': digest(app),
            'config_7F000_80000.bin': digest(config),
        },
    }
    (backup_dir / 'backup_meta.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return True


def dump_flash_regions(session: dfu_flash.Session, out_dir: Path) -> tuple[bytes, bytes, bytes]:
    """Read-only dump of bootloader, app, and config via validated `flash.Session`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    bootloader = session.read(0, dfu_flash.BASE)
    app = session.read(dfu_flash.BASE, dfu_flash.LIMIT - dfu_flash.BASE)
    config = session.read(dfu_flash.LIMIT, dfu_flash.SECTOR)
    (out_dir / 'bootloader_0000_8000.bin').write_bytes(bootloader)
    (out_dir / 'app_8000_7F000.bin').write_bytes(app)
    (out_dir / 'config_7F000_80000.bin').write_bytes(config)
    hashes = {
        'bootloader_0000_8000.bin': digest(bootloader),
        'app_8000_7F000.bin': digest(app),
        'config_7F000_80000.bin': digest(config),
    }
    (out_dir / 'sha256.json').write_text(json.dumps(hashes, indent=2) + '\n', encoding='utf-8')
    return bootloader, app, config


def pause_service() -> tuple[object | None, bool]:
    """If `neos75d` is running with an active runner, stop the runner to release screen HID."""
    try:
        from neos75screen.service.client import Client, ServiceUnavailable
    except Exception:  # noqa: BLE001
        return None, False
    try:
        client = Client.discover(timeout=2.0)
    except ServiceUnavailable:
        return None, False
    try:
        status = client.get('/api/status')
        state = (status.get('runner') or {}).get('state')
        if state in ('starting', 'running', 'waiting'):
            print('  检测到本地屏幕服务 neos75d 正在占用屏幕，先暂停显示以释放 USB 设备…', flush=True)
            client.post('/api/runner/stop')
            time.sleep(0.6)
            return client, True
    except Exception as exc:  # noqa: BLE001
        print(f'  警告：尝试暂停 neos75d 时出错（继续）：{exc}', flush=True)
    return client, False


def resume_service(client: object | None, was_running: bool) -> None:
    if client is None or not was_running:
        return
    try:
        client.post('/api/runner/start')  # type: ignore[attr-defined]
        print('  已自动恢复本地屏幕服务 neos75d 显示。', flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f'  提示：请手动在 Neos75 屏幕桌面端点击「开始显示」（{exc}）。', flush=True)


def warn_if_aula_hub_running() -> None:
    if sys.platform != 'win32':
        return
    try:
        out = subprocess.check_output(['tasklist', '/FI', 'IMAGENAME eq Aula Hub.exe'],
                                      text=True, errors='ignore', stderr=subprocess.DEVNULL)
        if 'Aula Hub.exe' in out:
            print('  警告：检测到 Aula Hub 正在运行！刷写前请先完全退出 Aula Hub（托盘右键退出），避免争抢 USB 设备。',
                  flush=True)
            input('  退出 Aula Hub 后按回车继续…')
    except OSError:
        pass


def probe_hid_screen() -> dict | None:
    """Query screen version and realtime HELLO over HID (read-only). Returns None if not present."""
    from neos75screen.errors import DeviceNotFound
    from neos75screen.screen import Screen
    try:
        with Screen.open() as screen:
            ver = screen.version()
            hello = screen.hello()
            return {
                'model': ver.model,
                'build': ver.build,
                'realtime': bool(hello.realtime),
                'flags': int(hello.flags),
                'proto_version': int(hello.proto_version),
                'patch_version': int(hello.patch_version),
            }
    except DeviceNotFound:
        return None


def enter_dfu_via_hid() -> None:
    """Send the single allow-listed `13 02` packet to switch the screen into DFU mode."""
    if sys.platform != 'win32':
        raise RuntimeError('当前仅支持在 Windows 上自动发送 HID 进入 DFU 指令；请先让屏幕进入 DFU 后重跑本脚本。')
    import enter_dfu
    for p in enter_dfu.paths():
        h = enter_dfu.k32.CreateFileW(p, enter_dfu.GENERIC_RW, enter_dfu.FILE_SHARE_RW, None,
                                      enter_dfu.OPEN_EXISTING, enter_dfu.FILE_FLAG_OVERLAPPED, None)
        if h in (None, enter_dfu.INVALID):
            continue
        try:
            enter_dfu.send(h, enter_dfu.build(0x13, 0x02), expect_reply=False)
            return
        finally:
            enter_dfu.k32.CloseHandle(h)
    raise RuntimeError('未找到屏幕 HID 设备（5542:0001），无法切换 DFU。请确认键盘已通过 USB 有线连接电脑。')


def find_dfu_device():  # noqa: ANN201
    """Return `(backend, device)` if exactly one DFU screen (5542:1000) is attached, else `(backend, None)`."""
    import libusb_package
    import usb.backend.libusb1
    import usb.core
    backend = usb.backend.libusb1.get_backend(find_library=libusb_package.find_library)
    dfu_flash.require(backend is not None, 'libusb 后端不可用，请确认已安装 tools/requirements-flash.txt')
    devices = list(usb.core.find(find_all=True, idVendor=0x5542, idProduct=0x1000, backend=backend))
    if not devices:
        return backend, None
    dfu_flash.require(len(devices) == 1, f'检测到 {len(devices)} 个 DFU 屏幕设备，请只连接一把 Neos75 键盘')
    return backend, devices[0]


def open_dfu_with_driver_help(wait_s: float = DFU_WAIT_S):  # noqa: ANN201
    """Wait for DFU device (5542:1000) and open a validated read-only `flash.Session`; guide Zadig WinUSB if needed."""
    while True:
        deadline = time.monotonic() + wait_s
        backend, dev = None, None
        while time.monotonic() < deadline:
            backend, dev = find_dfu_device()
            if dev is not None:
                break
            time.sleep(0.4)
        if dev is None:
            raise RuntimeError('未检测到 DFU 模式下的屏幕（VID 5542 / PID 1000）。请确认键盘通过有线 USB 直连电脑。')
        try:
            session = dfu_flash.Session(backend, dev, plan=None)
            session.validate()
            session.idle()
            return backend, dev, session
        except Exception as exc:  # noqa: BLE001
            print(f'\n  检测到 DFU 设备，但暂时无法打开（通常是首次刷机未绑定 WinUSB 驱动）：{exc}', flush=True)
            print('  请按以下步骤一次性安装 WinUSB 驱动（不影响键盘正常打字，屏幕退出 DFU 后会自动恢复 HID）：', flush=True)
            print('    1. 下载并打开 Zadig（https://zadig.akeo.ie/）', flush=True)
            print('    2. 顶部菜单勾选 Options -> List All Devices', flush=True)
            print('    3. 下拉列表选择 "UBEST DFU Screen Firmware Update"（USB ID: 5542 1000）', flush=True)
            print('    4. 右侧目标驱动选 WinUSB，点击 Replace Driver / Install Driver', flush=True)
            ans = input('  安装完成后按回车重试（输入 q 退出）：').strip().lower()
            if ans == 'q':
                raise RuntimeError('用户取消（未绑定 WinUSB 驱动）') from exc


def write_image_with_recovery(backend, dev, image: bytes, stock_backup: bytes) -> None:  # noqa: ANN001
    """Flash `image` using `flash.Session`; if write/readback fails while still in DFU, auto-restore `stock_backup`."""
    plan = dfu_flash.Plan(image)
    session = dfu_flash.Session(backend, dev, plan=plan)
    try:
        session.validate()
        session.idle()
        session.write()
    except BaseException as exc:
        print(f'\n  !!! 写入或回读校验失败：{exc}', flush=True)
        print('  正在尝试自动回刷原厂备份以保护设备…', flush=True)
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
        try:
            b2, d2 = find_dfu_device()
            if d2 is not None:
                restore_plan = dfu_flash.Plan(stock_backup)
                rs = dfu_flash.Session(b2, d2, plan=restore_plan)
                try:
                    rs.validate()
                    rs.idle()
                    rs.write()
                    print('  已自动恢复原厂固件并退出 DFU。', flush=True)
                finally:
                    rs.close()
        except Exception as rec_exc:  # noqa: BLE001
            print(f'  自动恢复失败：{rec_exc}；设备仍在 DFU，请保持连接并运行 `tools/patch_screen.py --restore`。',
                  flush=True)
        raise
    else:
        session.close()


def wait_and_verify_boot(expect_realtime: bool) -> dict:
    """Wait 20 s of strict HID silence after DFU exit, then verify screen version & HELLO."""
    print(f'  刷写完成！正在等待屏幕重启（严格保持 {BOOT_WAIT_S} 秒静默，请勿插拔键盘）…', flush=True)
    for remaining in range(BOOT_WAIT_S, 0, -5):
        print(f'    剩余 {remaining} 秒…', flush=True)
        time.sleep(min(5, remaining))
    info = None
    for _ in range(10):
        info = probe_hid_screen()
        if info is not None:
            break
        time.sleep(1.0)
    if info is None:
        raise RuntimeError('重启后未检测到屏幕 HID（5542:0001），请检查 USB 连接。')
    if expect_realtime:
        if not info['realtime'] or info['flags'] != LATEST_FLAGS:
            raise RuntimeError(f'重启后实时协议验收未通过：{info}')
    else:
        if info['realtime']:
            raise RuntimeError(f'恢复原厂后仍检测到实时协议：{info}')
    return info


def run_dry(input_path: Path | None, backup_dir: Path, restore: bool) -> int:
    src = input_path or (backup_dir / 'app_8000_7F000.bin')
    if not src.is_file():
        raise FileNotFoundError(f'未找到固件备份文件：{src}')
    data = src.read_bytes()
    target, padded = make_patch.check_input(data)
    print(f'识别到受支持的原厂固件：{target.name}（{target.build_string}）')
    if restore:
        plan = dfu_flash.Plan(padded)
        print(json.dumps({'mode': 'restore', 'target': target.name, 'sha256': plan.sha256,
                          'sectors': len(plan.sectors)}, ensure_ascii=False, indent=2))
        return 0
    outdir = REPO / 'firmware' / 'build' / 'auto_dryrun'
    image, meta = make_patch.build(padded, 'release', outdir)
    plan = dfu_flash.Plan(image)
    print(json.dumps({
        'mode': 'patch',
        'target': target.name,
        'build_string': target.build_string,
        'patched_sha256': meta['sha256'],
        'patched_bytes': len(image),
        'erase_write_sectors': len(plan.sectors),
        'range': f'0x{plan.sectors[0]:05X}..0x{plan.end - 1:05X}',
    }, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description='AULA Neos75 屏幕固件全自动识别与安全刷写工具')
    ap.add_argument('--restore', action='store_true', help='从本机原厂备份无损恢复原厂屏幕固件')
    ap.add_argument('--dry-run', action='store_true', help='离线干跑：自动识别固件并试编译，不访问 USB 设备')
    ap.add_argument('--input', type=Path, help='配合 --dry-run 指定测试用的固件文件')
    ap.add_argument('--backup', type=Path, default=DEFAULT_BACKUP_DIR,
                    help=f'原厂备份目录（默认 {DEFAULT_BACKUP_DIR}）')
    ap.add_argument('--force', action='store_true', help='即使屏幕已是最新实时补丁也重新刷写')
    ap.add_argument('--yes', '-y', action='store_true', help='跳过交互确认提示')
    args = ap.parse_args(argv)

    if sys.stdout is not None and hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    print('=== AULA Neos75 屏幕固件一键刷写工具（支持出厂版 & Aula Hub 云端版）===', flush=True)
    if args.dry_run:
        return run_dry(args.input, args.backup, args.restore)

    total_steps = 5 if args.restore else 6
    step(1, total_steps, '检查桌面服务与冲突程序')
    warn_if_aula_hub_running()
    svc_client, svc_was_running = pause_service()
    try:
        step(2, total_steps, '探测键盘屏幕状态（HID / DFU）')
        _, dfu_dev = find_dfu_device()
        if dfu_dev is None:
            hid_info = probe_hid_screen()
            if hid_info is None:
                raise RuntimeError('未检测到 Neos75 键盘屏幕（HID 5542:0001 或 DFU 5542:1000）。请确认键盘通过 USB 有线连接电脑。')
            print(f"  屏幕型号：{hid_info['model']}  当前构建：{hid_info['build']}", flush=True)
            if not args.restore and hid_info['realtime'] and hid_info['flags'] == LATEST_FLAGS and not args.force:
                print('  你的键盘屏幕已经是最新实时补丁固件（flags=127，支持 Page 7–14 / 区域帧 / 页缓存 / 旋钮接管），无需重复刷写！')
                return 0
            if args.restore and not hid_info['realtime'] and not args.force:
                print('  你的键盘屏幕当前已是原厂固件，无需恢复。')
                return 0
            if not args.yes:
                action = '恢复原厂屏幕固件' if args.restore else '备份原厂固件并刷入实时显示补丁'
                ans = input(f'  即将{action}（仅改写 App 区，自动备份并校验回读）。输入 y 并回车继续：').strip().lower()
                if ans != 'y':
                    print('  已取消，未对设备做任何改动。')
                    return 0
            print('  正在发送 DFU 进入指令…', flush=True)
            enter_dfu_via_hid()
            time.sleep(1.5)
        else:
            print('  检测到屏幕已处于 DFU 模式（5542:1000）。', flush=True)

        step(3, total_steps, 'DFU 连接与全量只读备份')
        backend, dev, ro_session = open_dfu_with_driver_help()
        run_ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        run_dir = args.backup / 'runs' / run_ts
        try:
            bootloader, device_app, config = dump_flash_regions(ro_session, run_dir / 'pre')
        finally:
            ro_session.close()
        print(f'  本次刷前只读快照已保存到：{run_dir / "pre"}', flush=True)

        if args.restore:
            saved = args.backup / 'app_8000_7F000.bin'
            if not saved.is_file():
                raise FileNotFoundError(f'找不到原厂备份 {saved}，无法恢复。')
            target, stock_app = make_patch.check_input(saved.read_bytes())
            print(f'  将恢复原厂固件：{target.name}（{target.build_string}）', flush=True)
            step(4, total_steps, '写入原厂固件并全量回读校验')
            write_image_with_recovery(backend, dev, stock_app, stock_app)
            step(5, total_steps, '等待重启并验收')
            info = wait_and_verify_boot(expect_realtime=False)
            print(f"  验收通过！已恢复原厂固件：{info['model']} / {info['build']}")
            return 0

        step(4, total_steps, '自动识别固件版本并编译对应补丁')
        target, stock_app, device_is_stock = resolve_stock_source(device_app, args.backup)
        print(f'  识别成功：{target.name}（{target.build_string}）', flush=True)
        if device_is_stock:
            if save_permanent_backup(args.backup, bootloader, stock_app, config, target):
                print(f'  已永久保存原厂备份到：{args.backup}', flush=True)
            else:
                print(f'  检测到已有原厂备份（保留不动）：{args.backup}', flush=True)
        else:
            print(f'  当前设备已是旧版补丁，将基于已保存的原厂备份（{args.backup}）编译最新补丁升级。', flush=True)

        build_dir = run_dir / 'build'
        image, meta = make_patch.build(stock_app, 'release', build_dir)
        print(f"  编译完成：{meta['target']} release  SHA-256={meta['sha256'][:16]}… ({meta['bytes']} 字节)", flush=True)

        step(5, total_steps, '安全擦写 App 区并全量回读校验')
        write_image_with_recovery(backend, dev, image, stock_app)

        step(6, total_steps, '等待屏幕重启并验收实时协议')
        info = wait_and_verify_boot(expect_realtime=True)
        print(f"\n成功！实时补丁固件已生效：{info['model']} / {info['build']}（proto={info['proto_version']}, "
              f"patch={info['patch_version']}, flags={info['flags']}）")
        print('提示：保持键盘通电约 60 秒后，试运行确认标记会自动锁定为永久生效。')
        return 0
    finally:
        resume_service(svc_client, svc_was_running)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('\n已中断。', file=sys.stderr)
        raise SystemExit(130)
    except Exception as exc:  # noqa: BLE001
        print(f'\n错误：{exc}', file=sys.stderr)
        raise SystemExit(1)
