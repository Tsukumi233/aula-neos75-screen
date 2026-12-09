"""One-click auto-detecting screen firmware patcher & restorer for AULA Neos75.

Automates the full safe workflow while keeping every hardware safety guard intact:
  1. Pre-check CLI args & Arm GNU toolchain (before touching USB/HID) and pause `neos75d`
     (confirming the device is released before proceeding)
  2. Probe the unique verified FF60:61 screen HID (5542:0001) or DFU (5542:1000)
  3. Enter DFU safely on that exact verified HID interface (allow-listed `13 02` packet) with
     guided WinUSB/Zadig retry on driver errors only
  4. Read-only dump bootloader/app/config, validate/isolate permanent stock backup atomically
     (binding bootloader, app SHA-256, config, and manifest; never overwriting an existing backup)
  5. Auto-detect stock firmware build (factory Sep 6 2026 23:18:16 OR Aula Hub cloud Sep 6 2026
     20:47:09) + known bootloader stable fingerprint; upgrade-from-patch requires compatible
     bootloader (tolerating the normal 0x7F00..0x7F0F trial row) AND exact match against known
     patch digests
  6. Compile matching release patch via `firmware/make_patch.py`, verify exact approved release
     SHA-256, re-verify backup on disk, require explicit confirmation, flash app-only with exact
     erase/manifest boundary tracking (`tools/flash.py`), auto-restore on the same device ONLY if
     an erase was actually attempted and readback was not yet verified, enforce 20 s silent boot on
     ALL exit paths (normal, restore, rollback, error), and verify HELLO flags == 127.

Usage:
    firmware/.venv/Scripts/python -B tools/patch_screen.py              # auto-detect & flash
    firmware/.venv/Scripts/python -B tools/patch_screen.py --restore    # restore stock firmware
    firmware/.venv/Scripts/python -B tools/patch_screen.py --dry-run    # offline build + flash plan
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile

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

ARM_GCC_URL = (
    'https://developer.arm.com/-/media/Files/downloads/gnu/14.3.rel1/binrel/'
    'arm-gnu-toolchain-14.3.rel1-mingw-w64-x86_64-arm-none-eabi.zip'
)
ARM_GCC_SHA256 = '864c0c8815857d68a1bbba2e5e2782255bb922845c71c97636004a3d74f60986'

BACKUP_FILES = (
    ('bootloader_0000_8000.bin', dfu_flash.BASE),
    ('app_8000_7F000.bin', dfu_flash.LIMIT - dfu_flash.BASE),
    ('config_7F000_80000.bin', dfu_flash.SECTOR),
)


class _LogCaptureStream(io.TextIOBase):
    """Redirect plain `print()` calls into structured JSONL `log` events in `--gui-json` mode."""
    def __init__(self, emit_fn):  # noqa: ANN001
        self._emit = emit_fn
        self._buf = ''

    def write(self, s: str) -> int:
        if not s:
            return 0
        self._buf += s
        while '\n' in self._buf:
            line, self._buf = self._buf.split('\n', 1)
            text = line.rstrip('\r')
            if text.strip():
                self._emit({'type': 'log', 'level': 'info', 'text': text})
        return len(s)

    def flush(self) -> None:
        if self._buf.strip():
            self._emit({'type': 'log', 'level': 'info', 'text': self._buf.rstrip('\r')})
            self._buf = ''


class CancelledByUser(RuntimeError):
    """Raised when the user cooperatively cancels a flasher job before any erase has started."""


class GuiBridge:
    """Structured newline-delimited JSON bridge between `patch_screen.py` and the Electron desktop UI.

    Resilient to broken stdout pipes: if the parent GUI exits unexpectedly mid-flash, logging/progress
    writes degrade silently to no-ops so verified flashing, rollback, and 20 s silence complete safely.
    """
    def __init__(self, raw_out, raw_in):  # noqa: ANN001
        self._out = raw_out
        self._in = raw_in
        self._seq = 0
        self._broken = False
        self._emit_lock = threading.Lock()
        self._cancel = threading.Event()
        self._replies: queue.Queue[dict | None] = queue.Queue()
        self._reader = threading.Thread(target=self._read_loop, name='gui-stdin', daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        try:
            while True:
                line = self._in.readline()
                if not line:
                    self._replies.put(None)
                    return
                try:
                    msg = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(msg, dict):
                    if msg.get('type') == 'cancel':
                        self._cancel.set()
                        self._replies.put({'id': None, 'action': 'cancel'})
                    else:
                        self._replies.put(msg)
        except Exception:  # noqa: BLE001
            self._cancel.set()
            self._replies.put(None)

    def check_cancelled(self) -> None:
        if self._cancel.is_set():
            raise CancelledByUser('用户已取消操作（未擦写设备）。')

    def emit(self, event: dict) -> None:
        if self._broken:
            return
        with self._emit_lock:
            if self._broken:
                return
            try:
                self._out.write(json.dumps(event, ensure_ascii=False) + '\n')
                self._out.flush()
            except (BrokenPipeError, OSError, ValueError):
                self._broken = True

    def step(self, n: int, total: int, title: str) -> None:
        self.emit({'type': 'step', 'step': n, 'total': total, 'title': title})

    def progress(self, phase: str, percent: float, detail: str = '') -> None:
        pct = max(0.0, min(100.0, float(percent)))
        self.emit({'type': 'progress', 'phase': phase, 'percent': round(pct, 1), 'detail': detail})

    def prompt(self, kind: str, title: str, message: str, details: dict | None = None) -> str:
        if self._cancel.is_set() or self._broken:
            return 'cancel'
        self._seq += 1
        pid = f'p{self._seq}'
        self.emit({
            'type': 'prompt',
            'id': pid,
            'kind': kind,
            'title': title,
            'message': message,
            'details': details or {},
        })
        while True:
            msg = self._replies.get()
            if msg is None:
                self._cancel.set()
                return 'cancel'
            if msg.get('id') is None and msg.get('action') == 'cancel':
                return 'cancel'
            if msg.get('id') == pid:
                return str(msg.get('action') or 'cancel').strip().lower()

    def done(self, mode: str, summary: str, backup_dir: Path | str | None = None,
             info: dict | None = None, **details) -> None:
        self.emit({
            **details,
            'type': 'done',
            'mode': mode,
            'summary': summary,
            'backup_dir': str(backup_dir) if backup_dir else None,
            'info': info or {},
        })

    def error(self, message: str, backup_dir: Path | None = None) -> None:
        self.emit({
            'type': 'error',
            'message': message,
            'backup_dir': str(backup_dir) if backup_dir else None,
        })


_GUI: GuiBridge | None = None


@dataclass
class FlashOutcome:
    reboot_triggered: bool = False
    manifest_warning: str | None = None


def step(n: int, total: int, title: str) -> None:
    if _GUI is not None:
        _GUI.step(n, total, title)
    else:
        print(f'\n[{n}/{total}] {title}', flush=True)


def _emit_progress(phase: str, percent: float, detail: str = '') -> None:
    if _GUI is not None:
        _GUI.progress(phase, percent, detail)


def _toolchain_ready(tc_dir: Path) -> bool:
    return all((tc_dir / 'bin' / tool).is_file() for tool in (
        'arm-none-eabi-gcc.exe', 'arm-none-eabi-nm.exe', 'arm-none-eabi-objcopy.exe'
    ))


def bundled_zadig_path() -> Path | None:
    """Return the bundled offline Zadig executable path when present, else None."""
    override = os.environ.get('NEOS75_ZADIG')
    if override:
        p = Path(override).expanduser().resolve()
        return p if p.is_file() else None
    candidate = REPO / 'tools' / 'zadig-2.9.exe'
    return candidate if candidate.is_file() else None


def _acquire_win_mutex(name: str, timeout_ms: int = 15 * 60 * 1000):  # noqa: ANN202
    if sys.platform != 'win32':
        return None
    import ctypes
    k32 = ctypes.windll.kernel32
    handle = k32.CreateMutexW(None, False, name)
    if not handle:
        return None
    res = k32.WaitForSingleObject(handle, timeout_ms)
    if res not in (0, 0x80):  # WAIT_OBJECT_0 or WAIT_ABANDONED
        k32.CloseHandle(handle)
        raise RuntimeError('等待另一个编译工具链初始化任务超时，请稍后重试。')
    return handle


def _release_win_mutex(handle) -> None:  # noqa: ANN001
    if handle is None or sys.platform != 'win32':
        return
    import ctypes
    k32 = ctypes.windll.kernel32
    try:
        k32.ReleaseMutex(handle)
    finally:
        k32.CloseHandle(handle)


def _check_cancelled() -> None:
    if _GUI is not None:
        _GUI.check_cancelled()


def _flash_lock_path() -> Path | None:
    try:
        from neos75screen.service.paths import data_dir
        return data_dir() / 'flashing.lock'
    except Exception:  # noqa: BLE001
        appdata = os.environ.get('NEOS75_HOME') or (
            str(Path(os.environ['APPDATA']) / 'neos75screen') if os.environ.get('APPDATA') else None
        )
        return Path(appdata) / 'flashing.lock' if appdata else None


def _acquire_flash_lock() -> Path | None:
    p = _flash_lock_path()
    if p is None:
        return None
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({'pid': os.getpid(), 'started_at': datetime.now().astimezone().isoformat(timespec='seconds')})
    p.write_text(payload, encoding='utf-8')
    return p


def _release_flash_lock(p: Path | None) -> None:
    if p is None:
        return
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass


def _identify_device_app_target(device_app: bytes) -> make_patch.Target | None:
    """Identify which known target `device_app` belongs to (stock or registered patch), or None if unknown."""
    try:
        t, _ = make_patch.check_input(device_app)
        return t
    except ValueError:
        pass
    if len(device_app) != make_patch.APP_SIZE:
        return None
    for t in make_patch.TARGETS:
        for known_len, known_sha in t.known_patch_images:
            if (known_len <= len(device_app)
                    and digest(device_app[:known_len]) == known_sha
                    and device_app[known_len:] == b'\xff' * (len(device_app) - known_len)):
                return t
    return None


def _safe_extract_zip(zf: zipfile.ZipFile, dest_dir: Path) -> None:
    dest_root = dest_dir.resolve()
    members = zf.infolist()
    total = max(1, len(members))
    last_emit = 0.0
    for idx, info in enumerate(members, 1):
        _check_cancelled()
        out_path = (dest_root / info.filename).resolve()
        if not out_path.is_relative_to(dest_root):
            raise ValueError(f'压缩包路径越界：{info.filename}')
        zf.extract(info, dest_root)
        now = time.monotonic()
        if idx == total or now - last_emit >= 0.2:
            last_emit = now
            _emit_progress('extract', idx * 100.0 / total, f'正在解压编译工具链（{idx}/{total}）…')


def _toolchain_file_op(operation: str, source: Path, destination: Path | None = None, *,
                       cancellable: bool = True) -> None:
    """Delete a cache file or rename a staged path, allowing transient Windows sharing conflicts."""
    delays = (0.1, 0.25, 0.5)
    for attempt in range(len(delays) + 1):
        try:
            if destination is None:
                source.unlink(missing_ok=True)
            else:
                source.replace(destination)
            return
        except OSError as exc:
            busy = (isinstance(exc, PermissionError) or getattr(exc, 'winerror', None) in (5, 32)
                    or exc.errno in (errno.EACCES, errno.EBUSY))
            if not busy or attempt == len(delays):
                paths = str(source) if destination is None else f'{source} → {destination}'
                hint = '。文件或目录可能被安全软件或其他进程占用，请检查占用和访问权限。' if busy else ''
                raise RuntimeError(f'{operation}失败（{paths}）：{exc}{hint}') from exc
            time.sleep(delays[attempt])
            if cancellable:
                _check_cancelled()


def _download_toolchain(zip_path: Path) -> None:
    req = urllib.request.Request(ARM_GCC_URL, headers={'User-Agent': 'Neos75Screen-Flasher/1.3'})
    h = hashlib.sha256()
    downloaded = 0
    last_emit = 0.0
    part_path = None
    try:
        try:
            with (urllib.request.urlopen(req, timeout=60) as resp,
                  tempfile.NamedTemporaryFile(dir=zip_path.parent, prefix='arm_gcc_', suffix='.part',
                                              delete=False) as out_f):
                part_path = Path(out_f.name)
                total_bytes = int(resp.headers.get('Content-Length') or 0)
                while chunk := resp.read(256 * 1024):
                    _check_cancelled()
                    out_f.write(chunk)
                    h.update(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()
                    if now - last_emit >= 0.2 or (total_bytes and downloaded >= total_bytes):
                        last_emit = now
                        mb_done = downloaded / (1024 * 1024)
                        if total_bytes > 0:
                            mb_tot = total_bytes / (1024 * 1024)
                            pct = downloaded * 100.0 / total_bytes
                            _emit_progress('download', pct, f'正在下载官方 Arm 编译工具链：{mb_done:.1f} / {mb_tot:.1f} MB')
                        else:
                            _emit_progress('download', 50.0, f'正在下载官方 Arm 编译工具链：{mb_done:.1f} MB')
        except CancelledByUser:
            raise
        except Exception as exc:
            raise RuntimeError(f'下载 Arm 编译工具链失败：{exc}') from exc
        actual = h.hexdigest()
        if actual != ARM_GCC_SHA256:
            raise ValueError(f'Arm 工具链 SHA-256 校验失败：{actual} != {ARM_GCC_SHA256}')
        _toolchain_file_op('发布工具链 ZIP 缓存', part_path, zip_path)
    except BaseException:
        if part_path is not None:
            try:
                part_path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                print(f'  清理下载临时文件失败（{part_path}）：{cleanup_error}', flush=True)
        raise


def ensure_toolchain_ready() -> Path:
    """Ensure Arm GNU 14.3.Rel1 toolchain exists at `make_patch.toolchain_dir()`, downloading & SHA-256
    verifying it automatically on first use (Windows only)."""
    tc_dir = make_patch.toolchain_dir()
    if _toolchain_ready(tc_dir):
        return make_patch.compiler()
    if sys.platform != 'win32':
        raise RuntimeError('自动下载官方 Arm GNU 工具链目前仅支持 Windows。')

    mutex = _acquire_win_mutex('Local\\Neos75PatchSetupLock')
    try:
        if _toolchain_ready(tc_dir):
            return make_patch.compiler()
        tmp_parent = tc_dir.parent / '.toolchain_tmp'
        tmp_parent.mkdir(parents=True, exist_ok=True)
        zip_path = tmp_parent / 'arm-gnu-toolchain-14.3.rel1.zip'

        need_download = True
        if zip_path.is_file():
            print('  检测到本地缓存的 Arm 工具链压缩包，正在校验 SHA-256…', flush=True)
            h = hashlib.sha256()
            with zip_path.open('rb') as f:
                while chunk := f.read(1024 * 1024):
                    h.update(chunk)
            if h.hexdigest().lower() == ARM_GCC_SHA256:
                need_download = False
            else:
                _toolchain_file_op('删除无效工具链缓存', zip_path)

        if need_download:
            print('  首次刷写需要下载官方 Arm GNU Toolchain 14.3.Rel1（约 250 MB，下载后永久缓存）…', flush=True)
            _download_toolchain(zip_path)

        print('  SHA-256 校验通过，正在解压 Arm GNU 工具链…', flush=True)
        extract_dir = Path(tempfile.mkdtemp(dir=tmp_parent, prefix='gcc_extract_'))
        old_backup = tmp_parent / f'toolchain_old_{extract_dir.name}'
        try:
            with zipfile.ZipFile(zip_path, 'r') as zf:
                _safe_extract_zip(zf, extract_dir)
            if _toolchain_ready(extract_dir):
                stage_root = extract_dir
            else:
                nested = [p for p in extract_dir.iterdir() if p.is_dir() and _toolchain_ready(p)]
                if not nested:
                    raise RuntimeError('解压 Arm 工具链后未找到完整的 bin/arm-none-eabi-{gcc,nm,objcopy}.exe')
                stage_root = nested[0]
            had_old = tc_dir.exists()
            if had_old:
                _toolchain_file_op('备份原工具链目录', tc_dir, old_backup)
            try:
                _toolchain_file_op('安装新工具链目录', stage_root, tc_dir)
                gcc = make_patch.compiler()
            except BaseException as install_error:
                if had_old:
                    try:
                        if tc_dir.exists():
                            raise RuntimeError(f'回滚目标已存在：{tc_dir}')
                        # Finish restoring the original directory even if cancellation is pending.
                        _toolchain_file_op('恢复原工具链目录', old_backup, tc_dir, cancellable=False)
                    except Exception as rollback_error:
                        raise RuntimeError(
                            f'{install_error}\n{rollback_error}\n原工具链备份保留在：{old_backup}'
                        ) from rollback_error
                raise
            if had_old:
                shutil.rmtree(old_backup, ignore_errors=True)
            return gcc
        finally:
            shutil.rmtree(extract_dir, ignore_errors=True)
    finally:
        _release_win_mutex(mutex)


def discover_backups(default_dir: Path) -> list[dict]:
    """Scan `default_dir` and any isolated sibling `default_dir_*` folders for stock firmware backups."""
    candidates: list[Path] = []
    if default_dir.is_dir():
        candidates.append(default_dir)
    if default_dir.parent.is_dir():
        prefix = f'{default_dir.name}_'
        for child in sorted(default_dir.parent.iterdir(), reverse=True):
            if child.is_dir() and child.name.startswith(prefix) and not child.name.endswith('_runs'):
                candidates.append(child)
    results: list[dict] = []
    for d in candidates:
        if not any((d / f).exists() for f, _ in BACKUP_FILES):
            continue
        meta_path = d / 'backup_meta.json'
        saved_at = None
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding='utf-8'))
                if isinstance(meta, dict) and isinstance(meta.get('saved_at'), str):
                    saved_at = meta['saved_at']
            except Exception:  # noqa: BLE001
                pass
        try:
            target, _boot, padded, _cfg = verify_backup_dir(d)
            results.append({
                'path': str(d),
                'name': d.name,
                'target': target.name,
                'build_string': target.build_string,
                'app_sha256': digest(padded),
                'saved_at': saved_at,
                'valid': True,
                'error': None,
            })
        except Exception as exc:  # noqa: BLE001
            results.append({
                'path': str(d),
                'name': d.name,
                'target': None,
                'build_string': None,
                'app_sha256': None,
                'saved_at': saved_at,
                'valid': False,
                'error': str(exc),
            })
    return results


def run_probe_json(backup_dir: Path) -> int:
    """Fast, non-destructive read-only status probe for the desktop UI."""
    tc_dir = make_patch.toolchain_dir()
    prebuilt_ready = make_patch.prebuilt_ready()
    zadig_path = bundled_zadig_path()
    dfu_present = False
    dfu_error = None
    if sys.platform == 'win32':
        try:
            _, dev = find_dfu_device()
            dfu_present = dev is not None
        except Exception as exc:  # noqa: BLE001
            dfu_error = str(exc)
    payload = {
        'platform': sys.platform,
        'supported': sys.platform == 'win32',
        'supports_backup_free_restore': True,
        'prebuilt_ready': prebuilt_ready,
        'patch_engine': 'prebuilt' if prebuilt_ready else 'toolchain',
        'zadig_bundled': zadig_path is not None,
        'toolchain_dir': str(tc_dir),
        'toolchain_ready': _toolchain_ready(tc_dir),
        'default_backup_dir': str(backup_dir),
        'backups': discover_backups(backup_dir),
        'dfu_present': dfu_present,
        'dfu_error': dfu_error,
        'aula_hub_running': _aula_hub_running(),
        'supported_targets': [
            {
                'name': t.name,
                'build_string': t.build_string,
                'sha256': t.sha256,
                'approved_release_sha256': t.approved_release_sha256,
                'hw_verified': t.name == 'factory_20260906_2318',
            }
            for t in make_patch.TARGETS
        ],
    }
    print(json.dumps(payload, ensure_ascii=False), flush=True)
    return 0


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def bootloader_stable_sha256(boot: bytes) -> str:
    """SHA-256 of the 32 KiB bootloader excluding the 16-byte trial flag row (0x7F00..0x7F0F)."""
    dfu_flash.require(len(boot) == dfu_flash.BASE, f'无效的 Bootloader 长度：{len(boot)}')
    return digest(boot[:dfu_flash.TRIAL_ROW_OFF] + boot[dfu_flash.TRIAL_ROW_OFF + dfu_flash.TRIAL_ROW_LEN:])


def verify_bootloader_sanity(boot: bytes, target: make_patch.Target, *, allow_unknown: bool = False) -> str:
    """Check bootloader vectors, trial row, and known stable fingerprint for `target`."""
    dfu_flash.require(len(boot) == dfu_flash.BASE, f'无效的 Bootloader 长度：{len(boot)}')
    sp, reset = struct.unpack_from('<II', boot)
    dfu_flash.require(sp >> 24 == 0x20 and (reset & 1) and 0 <= (reset & ~1) < dfu_flash.TRIAL_ROW_OFF,
                      'Bootloader 向量表异常，已安全中止。')
    row = boot[dfu_flash.TRIAL_ROW_OFF:dfu_flash.TRIAL_ROW_OFF + dfu_flash.TRIAL_ROW_LEN]
    dfu_flash.require(row in (dfu_flash.TRIAL_ROW_CLEARED, dfu_flash.TRIAL_ROW_ACTIVE),
                      f'Bootloader 试运行标志行处于未知状态：{row.hex()}')
    stable_sha = bootloader_stable_sha256(boot)
    if not allow_unknown and stable_sha not in target.known_bootloader_stable_shas:
        raise ValueError(
            f'设备 Bootloader 稳定指纹（{stable_sha[:16]}…）不在 {target.name} 的已验证列表中。\n'
            '为防止未知硬件批次不兼容，已安全中止（本次只读快照已保存）。\n'
            '如确为开发者已核验的新批次，可显式附加 `--allow-unknown-bootloader`。'
        )
    return stable_sha


def verify_bootloader_matches_backup(device_bootloader: bytes, backup_dir: Path) -> bytes:
    """Verify `device_bootloader` matches `backup_dir/bootloader_0000_8000.bin` outside 0x7F00..0x7F0F."""
    saved_bl = backup_dir / 'bootloader_0000_8000.bin'
    if not saved_bl.is_file():
        raise ValueError(f'备份目录 {backup_dir} 缺少 bootloader_0000_8000.bin，无法核验是否属于同一台设备，已拒绝继续。')
    ref_boot = saved_bl.read_bytes()
    try:
        dfu_flash.verify_bootloader_compatible(device_bootloader, ref_boot)
    except ValueError as exc:
        raise ValueError(
            f'设备当前 Bootloader（稳定指纹 {bootloader_stable_sha256(device_bootloader)[:16]}）与备份目录 {backup_dir} 不一致（{exc}），'
            '说明这份备份可能来自另一批/另一台设备，已拒绝使用该备份。'
        ) from exc
    return ref_boot


def verify_backup_dir(backup_dir: Path, *,
                      expected_bootloader: bytes | None = None,
                      expected_app_sha: str | None = None,
                      expected_config_sha: str | None = None,
                      expected_serial: str | None = None,
                      require_manifest: bool = False) -> tuple[make_patch.Target, bytes, bytes, bytes]:
    """Re-read and strictly validate a complete backup directory from disk.

    Checks all three binary files exist with exact lengths, validates `sha256.json` / `backup_meta.json`
    (requiring a complete manifest with all 3 file hashes when `require_manifest=True`), verifies a
    supported stock App image and bootloader compatibility, and checks config/serial when provided.
    """
    loaded: dict[str, bytes] = {}
    for fname, expected_len in BACKUP_FILES:
        p = backup_dir / fname
        if not p.is_file():
            raise ValueError(f'备份目录 {backup_dir} 缺少必要文件：{fname}')
        data = p.read_bytes()
        if len(data) != expected_len:
            raise ValueError(f'备份文件 {p} 长度异常：{len(data)} != {expected_len}')
        loaded[fname] = data

    verified_manifest_files: set[str] = set()
    for manifest_name in ('sha256.json', 'backup_meta.json'):
        mp = backup_dir / manifest_name
        check_serial = manifest_name == 'backup_meta.json' and expected_serial is not None
        if not mp.is_file():
            if check_serial and require_manifest:
                raise ValueError(f'备份目录 {backup_dir} 缺少 backup_meta.json，无法核对设备序列号')
            continue
        try:
            doc = json.loads(mp.read_text(encoding='utf-8'))
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f'备份校验清单 {mp} 损坏：{exc}') from exc
        if not isinstance(doc, dict):
            raise ValueError(f'备份校验清单 {mp} 格式无效（期望 JSON 对象）')
        hashes = doc.get('sha256') if manifest_name == 'backup_meta.json' else doc
        if not isinstance(hashes, dict):
            raise ValueError(f'备份校验清单 {mp} 缺少有效的 sha256 映射')
        for fname, _ in BACKUP_FILES:
            expected = hashes.get(fname)
            if not isinstance(expected, str) or len(expected) != 64:
                raise ValueError(f'备份校验清单 {mp} 缺少 {fname} 的完整 SHA-256')
            if digest(loaded[fname]) != expected.lower():
                raise ValueError(f'备份文件 {backup_dir / fname} 校验和不匹配清单 {manifest_name}')
            verified_manifest_files.add(fname)
        if check_serial:
            meta_serial = doc.get('device_serial')
            if not isinstance(meta_serial, str) or not meta_serial:
                raise ValueError(f'备份元数据 {mp} 缺少有效的设备序列号 device_serial')
            if meta_serial != expected_serial:
                raise ValueError(f'备份元数据设备序列号（{meta_serial}）与当前设备（{expected_serial}）不一致')

    if require_manifest and verified_manifest_files != {f for f, _ in BACKUP_FILES}:
        raise ValueError(f'备份目录 {backup_dir} 缺少完整的 sha256.json / backup_meta.json 校验清单')

    boot = loaded['bootloader_0000_8000.bin']
    app = loaded['app_8000_7F000.bin']
    cfg = loaded['config_7F000_80000.bin']
    target, padded = make_patch.check_input(app)
    if expected_app_sha is not None and digest(padded) != expected_app_sha:
        raise ValueError(f'备份目录 {backup_dir} 中的原厂 App 摘要与当前设备不一致')
    if expected_config_sha is not None and digest(cfg) != expected_config_sha:
        raise ValueError(f'备份目录 {backup_dir} 中的 Config 区摘要与当前设备不一致')
    if expected_bootloader is not None:
        dfu_flash.verify_bootloader_compatible(expected_bootloader, boot)
    else:
        dfu_flash.verify_bootloader_compatible(boot, boot)
    return target, boot, padded, cfg


def _atomic_write_backup_dir(dest_dir: Path, bootloader: bytes, app: bytes, config: bytes,
                             target: make_patch.Target, device_serial: str | None = None) -> None:
    """Atomically stage, verify from disk, and publish a full stock backup as a single directory rename."""
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    if dest_dir.exists():
        raise FileExistsError(f'目标备份目录 {dest_dir} 已存在，拒绝非原子覆写。')
    stage = Path(tempfile.mkdtemp(dir=dest_dir.parent, prefix=f'.{dest_dir.name}.staging_'))
    try:
        files = {
            'bootloader_0000_8000.bin': bootloader,
            'app_8000_7F000.bin': app,
            'config_7F000_80000.bin': config,
        }
        hashes = {}
        for fname, blob in files.items():
            (stage / fname).write_bytes(blob)
            hashes[fname] = digest(blob)
        (stage / 'sha256.json').write_text(json.dumps(hashes, indent=2) + '\n', encoding='utf-8')
        meta = {
            'target': target.name,
            'build_string': target.build_string,
            'bootloader_stable_sha256': bootloader_stable_sha256(bootloader),
            'device_serial': device_serial or '',
            'saved_at': datetime.now().astimezone().isoformat(timespec='seconds'),
            'sha256': hashes,
        }
        (stage / 'backup_meta.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        # Re-read and verify the staged backup from disk BEFORE atomic directory publish.
        verify_backup_dir(
            stage,
            expected_bootloader=bootloader,
            expected_app_sha=digest(app),
            expected_config_sha=digest(config),
            expected_serial=device_serial,
            require_manifest=True,
        )
        os.replace(stage, dest_dir)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def ensure_verified_backup(backup_dir: Path, bootloader: bytes, app: bytes, config: bytes,
                           target: make_patch.Target, device_serial: str | None = None) -> tuple[Path, bool]:
    """Ensure a complete, verified permanent stock backup exists on disk for THIS device & build.

    - If `backup_dir` does not exist yet, publishes atomically there as a single directory rename.
    - If `backup_dir` already exists AND passes strict manifest + bootloader + app + config + serial
      verification, keeps it untouched and returns `(backup_dir, False)`.
    - Otherwise (missing manifest, corrupted/incomplete files, different config/device/build, or
      pre-existing non-empty directory), NEVER overwrites `backup_dir`: creates an isolated sibling
      directory atomically and returns `(isolated_dir, True)`.
    """
    if not backup_dir.exists():
        _atomic_write_backup_dir(backup_dir, bootloader, app, config, target, device_serial=device_serial)
        verify_backup_dir(
            backup_dir,
            expected_bootloader=bootloader,
            expected_app_sha=digest(app),
            expected_config_sha=digest(config),
            expected_serial=device_serial,
            require_manifest=True,
        )
        return backup_dir, True

    try:
        verify_backup_dir(
            backup_dir,
            expected_bootloader=bootloader,
            expected_app_sha=digest(app),
            expected_config_sha=digest(config),
            expected_serial=device_serial,
            require_manifest=True,
        )
        return backup_dir, False
    except ValueError:
        boot_tag = bootloader_stable_sha256(bootloader)[:8]
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        isolated = backup_dir.parent / f'{backup_dir.name}_{target.name}_{boot_tag}_{ts}'
        suffix = 1
        while isolated.exists():
            suffix += 1
            isolated = backup_dir.parent / f'{backup_dir.name}_{target.name}_{boot_tag}_{ts}_{suffix}'
        _atomic_write_backup_dir(isolated, bootloader, app, config, target, device_serial=device_serial)
        verify_backup_dir(
            isolated,
            expected_bootloader=bootloader,
            expected_app_sha=digest(app),
            expected_config_sha=digest(config),
            expected_serial=device_serial,
            require_manifest=True,
        )
        return isolated, True


@dataclass(frozen=True)
class RestorePlanInfo:
    target: make_patch.Target
    ref_boot: bytes
    stock_app: bytes
    source_kind: str
    source_label: str
    backup_dir: Path
    device_state: str
    backup_saved_new: bool


def resolve_restore_source(device_app: bytes, bootloader: bytes, backup_dir: Path, *,
                           source_mode: str, default_backup_dir: Path, dev_serial: str | None,
                           allow_unknown_bootloader: bool, config: bytes) -> RestorePlanInfo:
    """Select a device-compatible backup or archive a hash-verified reconstruction before erase."""
    dfu_flash.require(source_mode in ('auto', 'backup', 'unpatch'), '无效的恢复来源')
    dfu_flash.require(len(device_app) == make_patch.APP_SIZE, '设备 App 快照长度异常')
    try:
        cur_target, reconstructed, state = make_patch.unpatch_to_stock(device_app)
    except ValueError:
        cur_target = _identify_device_app_target(device_app)
        reconstructed = None
        state = 'patched' if cur_target else 'unknown'

    def local_backup(directory: Path) -> RestorePlanInfo:
        target, ref_boot, stock, _ = verify_backup_dir(
            directory, expected_bootloader=bootloader, expected_serial=dev_serial)
        if cur_target is not None and cur_target != target:
            raise ValueError(f'设备为 {cur_target.name}，备份 {directory} 为 {target.name}。'
                             '已拒绝跨构建恢复，请选择与设备匹配的原厂备份。')
        verify_bootloader_sanity(bootloader, target, allow_unknown=allow_unknown_bootloader)
        return RestorePlanInfo(target, ref_boot, stock, 'local_backup', '已校验的本机原厂备份',
                               directory, state, False)

    if source_mode != 'unpatch':
        try:
            return local_backup(backup_dir)
        except (OSError, ValueError) as exc:
            if source_mode == 'backup' or backup_dir != default_backup_dir:
                raise ValueError(f'无法使用所选原厂备份 {backup_dir}：{exc}') from exc
        for entry in discover_backups(default_backup_dir):
            directory = Path(entry['path'])
            if entry['valid'] and directory != backup_dir:
                try:
                    return local_backup(directory)
                except (OSError, ValueError):
                    continue

    if reconstructed is None or cur_target is None:
        raise ValueError('无法从设备快照还原已知原厂 SHA-256。请用 --restore-source backup --backup '
                         '指定这台设备的有效原厂备份，再尝试恢复。')
    verify_bootloader_sanity(bootloader, cur_target, allow_unknown=allow_unknown_bootloader)
    dfu_flash.require(digest(reconstructed) == cur_target.sha256, '重建的原厂 App 摘要不匹配')
    directory, created = ensure_verified_backup(backup_dir, bootloader, reconstructed, config,
                                                cur_target, device_serial=dev_serial)
    return RestorePlanInfo(cur_target, bootloader, reconstructed, 'flash_unpatch', '从设备闪存重建并校验的原厂备份',
                           directory, state, created)


def _build_restore_image(stock_app: bytes, device_app: bytes, target: make_patch.Target) -> bytes:
    """Omit only whole sectors proven erased in both the snapshot and the verified stock image."""
    size = make_patch.APP_SIZE
    sector = dfu_flash.SECTOR
    dfu_flash.require(len(stock_app) == len(device_app) == size, '恢复需要两个完整的 App 区镜像')
    dfu_flash.require(digest(stock_app) == target.sha256, '原厂 App 摘要与目标构建不匹配')
    content = target.content_end - make_patch.BASE
    used = max(content, len(device_app.rstrip(b'\xff')))
    end = used + (-used % sector)
    dfu_flash.require(0 < content <= end <= size and end % sector == 0, '恢复范围越界或未对齐')
    dfu_flash.require(stock_app[end:] == device_app[end:] == b'\xff' * (size - end), '恢复范围外存在数据')
    return stock_app[:end]


def _is_verified_patch_of(device_app: bytes, stock_app: bytes, target: make_patch.Target,
                          *, allow_unregistered: bool = False) -> bool:
    """Return True only if `device_app` is genuinely a prior patch built on top of `stock_app` for `target`.

    By default, requires:
      1. Every byte before `make_patch.CODE` outside the exact 12 known hook/call/init_table slots
         matches `stock_app` byte-for-byte.
      2. The active prefix + trailing 0xFF padding matches an exact `(length, sha256)` entry in
         `target.known_patch_images`.
    With `allow_unregistered=True` (developer opt-in), allows custom self-built patches if all 12
    slots differ from stock and runtime code at `CODE` is non-empty.
    """
    if len(device_app) != make_patch.APP_SIZE or len(stock_app) != make_patch.APP_SIZE:
        return False
    code_off = make_patch.CODE - make_patch.BASE
    allowed_offsets: set[int] = set()
    slot_addrs = [addr for _, addr, *_ in target.hooks] + [target.init_table[0]] + [addr for _, addr, *_ in target.calls]
    for addr in slot_addrs:
        off = addr - make_patch.BASE
        allowed_offsets.update(range(off, off + 4))
    for i in range(code_off):
        if i not in allowed_offsets and device_app[i] != stock_app[i]:
            return False
    for known_len, known_sha in target.known_patch_images:
        if (code_off < known_len <= len(device_app)
                and digest(device_app[:known_len]) == known_sha
                and device_app[known_len:] == b'\xff' * (len(device_app) - known_len)):
            return True
    if not allow_unregistered:
        return False
    tail = device_app[code_off:]
    trimmed = device_app.rstrip(b'\xff')
    if len(trimmed) <= code_off or all(b == 0xFF for b in tail[:64]):
        return False
    return all(device_app[a - make_patch.BASE:a - make_patch.BASE + 4] != stock_app[a - make_patch.BASE:a - make_patch.BASE + 4]
               for a in slot_addrs)


def resolve_stock_source(device_app: bytes, device_bootloader: bytes, backup_dir: Path, *,
                         allow_unregistered_patch: bool = False,
                         allow_unknown_bootloader: bool = False) -> tuple[make_patch.Target, bytes, bool]:
    """Decide which stock firmware image to patch.

    Returns `(target, padded_stock_app, device_is_stock)`:
    - If `device_app` matches supported stock (possibly with inert runtime bytes), verifies bootloader sanity & stable
      fingerprint and returns `(target, padded, True)`.
    - Otherwise, allows upgrading ONLY if `backup_dir` passes complete disk integrity verification,
      matches `device_bootloader` (tolerating 0x7F00..0x7F0F trial row), AND `device_app` matches a
      verified patch of that exact stock backup (`device_is_stock=False`).
    - Raises `ValueError` for any unknown, mismatched, or corrupted image.
    """
    try:
        target, padded, state = make_patch.unpatch_to_stock(device_app)
    except ValueError:
        pass
    else:
        if state in ('stock', 'stock_with_tail'):
            verify_bootloader_sanity(device_bootloader, target, allow_unknown=allow_unknown_bootloader)
            return target, padded, True

    saved_app = backup_dir / 'app_8000_7F000.bin'
    if saved_app.is_file():
        target, _bak_boot, padded, _bak_cfg = verify_backup_dir(backup_dir, expected_bootloader=device_bootloader)
        verify_bootloader_sanity(device_bootloader, target, allow_unknown=allow_unknown_bootloader)
        if _is_verified_patch_of(device_app, padded, target, allow_unregistered=allow_unregistered_patch):
            return target, padded, False
        raise ValueError(
            f'设备当前 App 区（SHA-256: {digest(device_app)}）既不是受支持的原厂构建，'
            f'也不是已登记的 {target.name} 官方补丁镜像。\n'
            '为防止损坏镜像或未登记自编译版本被误覆盖，已安全中止写入（本次只读快照已保存）。\n'
            '如确为自编译开发者补丁，请先 `--restore` 恢复原厂或附加 `--allow-unregistered-patch`。'
        )

    dev_sha = digest(device_app)
    supported = '\n'.join(f'  - {t.name}: {t.build_string} (SHA-256 {t.sha256[:16]}...)' for t in make_patch.TARGETS)
    raise ValueError(
        f'无法识别键盘当前的屏幕固件（SHA-256: {dev_sha}），且备份目录 {backup_dir} 中没有匹配的受支持原厂备份。\n'
        f'为防止变砖，已安全中止写入（当前闪存已只读备份）。\n'
        f'当前支持的原厂构建：\n{supported}\n'
        f'欢迎带上此 SHA-256 与构建串提交「新固件适配」Issue。'
    )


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


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == 'win32':
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        try:
            code = ctypes.c_ulong(0)
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok and code.value == 259)  # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def pause_service() -> tuple[object | None, bool]:
    """If `neos75d` is running with an active runner, stop it and CONFIRM the screen device is released."""
    try:
        from neos75screen.service.client import Client, ServiceUnavailable
        from neos75screen.service.paths import discovery_file
    except Exception:  # noqa: BLE001
        return None, False
    try:
        client = Client.discover(timeout=20.0)
    except ServiceUnavailable as exc:
        # Distinguish "service not running" from "service process is alive but timed out / unresponsive".
        sf = discovery_file()
        if sf.is_file():
            try:
                info = json.loads(sf.read_text(encoding='utf-8'))
                pid = int(info.get('pid') or 0)
            except Exception:  # noqa: BLE001
                pid = 0
            if pid and _pid_alive(pid):
                raise RuntimeError(
                    f'检测到本地屏幕服务 neos75d（PID {pid}）仍在运行，但健康检查超时或无响应：{exc}\n'
                    '为避免双进程争抢屏幕 USB 设备，已安全中止。请先完全退出 Neos75 屏幕桌面软件后重试。'
                ) from exc
        return None, False
    status = client.get('/api/status')
    runner_state = (status.get('runner') or {}).get('state')
    dev_state = (status.get('device') or {}).get('state')
    if runner_state in ('starting', 'running', 'waiting') or dev_state not in (None, 'idle', 'disconnected'):
        print('  检测到本地屏幕服务 neos75d 正在占用屏幕，先暂停显示并等待 USB 设备释放…', flush=True)
        client.post('/api/runner/stop')
        deadline = time.monotonic() + 16.0
        while time.monotonic() < deadline:
            cur = client.get('/api/status')
            r_state = (cur.get('runner') or {}).get('state')
            d_state = (cur.get('device') or {}).get('state')
            if r_state == 'stopped' and d_state in (None, 'idle', 'disconnected'):
                return client, True
            time.sleep(0.3)
        raise RuntimeError(
            '本地屏幕服务 neos75d 未在超时内释放屏幕设备（runner 未停止）。'
            '请先关闭 Neos75 屏幕桌面软件后重试，避免双进程争抢 USB。'
        )
    return client, False


def resume_service(client: object | None, was_running: bool) -> None:
    if client is None or not was_running:
        return
    try:
        client.post('/api/runner/start')  # type: ignore[attr-defined]
        print('  已自动恢复本地屏幕服务 neos75d 显示。', flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f'  提示：请手动在 Neos75 屏幕桌面端点击「开始显示」（{exc}）。', flush=True)


def _aula_hub_running() -> bool:
    if sys.platform != 'win32':
        return False
    try:
        out = subprocess.check_output(['tasklist', '/NH', '/FO', 'CSV'],
                                      text=True, errors='ignore', stderr=subprocess.DEVNULL)
        return any(line.lower().startswith('"aula hub.exe"') for line in out.splitlines())
    except OSError:
        return False


def ensure_aula_hub_closed() -> None:
    while _aula_hub_running():
        if _GUI is not None:
            action = _GUI.prompt(
                'aula_hub',
                '请先完全退出 Aula Hub',
                '检测到官方驱动 Aula Hub 正在运行。刷写前请先在系统托盘右键彻底退出 Aula Hub，避免两个程序争抢 USB 屏幕设备。',
            )
            if action != 'continue':
                raise RuntimeError('用户取消（Aula Hub 仍在运行）')
            continue
        print('  警告：检测到 Aula Hub 正在运行！刷写前请先完全退出 Aula Hub（托盘右键退出），避免争抢 USB 设备。',
              flush=True)
        ans = input('  退出 Aula Hub 后按回车继续（输入 q 退出）：').strip().lower()
        if ans == 'q':
            raise RuntimeError('用户取消（Aula Hub 仍在运行）')


def _find_unique_screen_hid_path() -> str | None:
    """Return the unique Windows FF60:61 screen HID path, or None if not attached."""
    if sys.platform != 'win32':
        return None
    import enter_dfu
    matches = enter_dfu.screen_paths()
    if not matches:
        return None
    instances = {'#'.join(p.upper().split('#')[:3]) for p in matches}
    if len(instances) > 1 or len(matches) > 1:
        raise RuntimeError(f'检测到 {len(matches)} 个屏幕 HID（FF60:61）接口，请只连接一把 Neos75 键盘。')
    return matches[0]


def probe_hid_screen() -> dict | None:
    """Query screen version and realtime HELLO over the unique verified FF60:61 HID interface.

    Returns None only if no HID screen device is present; raises on read/timeout errors so callers
    never confuse a transient timeout with stock firmware.
    """
    from neos75screen.errors import DeviceNotFound
    from neos75screen.screen import Screen

    hid_path: str | None = None
    if sys.platform == 'win32':
        hid_path = _find_unique_screen_hid_path()
        if hid_path is None:
            return None
        from neos75screen._win32 import WindowsTransport
        transport = WindowsTransport(hid_path)
        screen = Screen(transport)
        try:
            ver = screen.version()
            hello = screen.hello()
            return {
                'path': hid_path,
                'model': ver.model,
                'build': ver.build,
                'realtime': bool(hello.realtime),
                'flags': int(hello.flags),
                'proto_version': int(hello.proto_version),
                'patch_version': int(hello.patch_version),
            }
        finally:
            screen.close()
    try:
        with Screen.open() as screen:
            ver = screen.version()
            hello = screen.hello()
            return {
                'path': None,
                'model': ver.model,
                'build': ver.build,
                'realtime': bool(hello.realtime),
                'flags': int(hello.flags),
                'proto_version': int(hello.proto_version),
                'patch_version': int(hello.patch_version),
            }
    except DeviceNotFound:
        return None


def enter_dfu_via_hid(expected_path: str | None = None) -> None:
    """Send the single allow-listed `13 02` packet to the exact verified FF60:61 screen HID interface."""
    if sys.platform != 'win32':
        raise RuntimeError('当前仅支持在 Windows 上自动发送 HID 进入 DFU 指令；请先让屏幕进入 DFU 后重跑本脚本。')
    import enter_dfu
    current = _find_unique_screen_hid_path()
    if current is None:
        raise RuntimeError('未找到可打开的屏幕 HID 设备（5542:0001 / FF60:61），无法切换 DFU。请确认键盘已通过 USB 有线连接电脑。')
    if expected_path is not None and current.upper() != expected_path.upper():
        raise RuntimeError('探测与进入 DFU 之间屏幕 HID 设备路径发生变化，已安全中止。')
    h = enter_dfu.k32.CreateFileW(current, enter_dfu.GENERIC_RW, enter_dfu.FILE_SHARE_RW, None,
                                  enter_dfu.OPEN_EXISTING, enter_dfu.FILE_FLAG_OVERLAPPED, None)
    if h in (None, enter_dfu.INVALID):
        raise RuntimeError(f'无法打开已校验的屏幕 HID 接口（5542:0001 / FF60:61）：{current}')
    try:
        enter_dfu.send(h, enter_dfu.build(0x13, 0x02), expect_reply=False)
    finally:
        enter_dfu.k32.CloseHandle(h)


def _dfu_identity(dev) -> dict[str, object]:  # noqa: ANN001
    """Capture physical USB identity for a DFU device (serial number and bus/port topology)."""
    serial = None
    try:
        if getattr(dev, 'iSerialNumber', 0):
            serial = getattr(dev, 'serial_number', None)
    except Exception:  # noqa: BLE001
        serial = None
    ports = getattr(dev, 'port_numbers', None)
    return {
        'serial': str(serial) if serial else None,
        'bus': getattr(dev, 'bus', None),
        'ports': tuple(ports) if ports else None,
        'address': getattr(dev, 'address', None),
    }


def _check_dfu_identity(expected: dict[str, object], actual: dict[str, object]) -> None:
    """Verify reopened DFU device matches physical USB topology AND serial (bootloader reports a generic
    shared serial like 'UB32', so serial alone NEVER identifies a unit; physical bus+ports are required)."""
    if expected.get('serial') and actual.get('serial') != expected.get('serial'):
        raise RuntimeError(f'DFU 设备序列号不匹配（原 {expected["serial"]}，现 {actual.get("serial")}），已拒绝自动回滚。')
    if expected.get('bus') is None or not expected.get('ports'):
        raise RuntimeError('无法获取 DFU 设备的物理 USB 端口链（bus + port_numbers），已停止自动回滚以防止误刷其他设备。')
    if actual.get('bus') != expected.get('bus') or actual.get('ports') != expected.get('ports'):
        raise RuntimeError(
            f'DFU 设备物理端口位置已变化（原 bus={expected["bus"]} ports={expected["ports"]}，'
            f'现 bus={actual.get("bus")} ports={actual.get("ports")}），已拒绝自动回滚。'
        )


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


def _is_driver_open_error(exc: Exception) -> bool:
    """Return True only when a USB open failure indicates a missing/unbound WinUSB driver."""
    if isinstance(exc, NotImplementedError):
        return True
    err_no = getattr(exc, 'errno', None)
    if err_no in (errno.EBUSY, errno.ENODEV, errno.ETIMEDOUT, errno.EIO):
        return False
    if err_no in (getattr(errno, 'ENOTSUP', -1), errno.EACCES, errno.ENOENT):
        return True
    msg = str(exc).lower()
    if any(k in msg for k in ('resource busy', 'no such device', 'timed out', 'timeout', 'disconnected', 'input/output')):
        return False
    return any(k in msg for k in ('not supported', 'unimplemented', 'winusb', 'entity not found', 'access denied'))


def open_dfu_with_driver_help(wait_s: float = DFU_WAIT_S):  # noqa: ANN201
    """Wait for DFU device (5542:1000) and open a validated read-only `flash.Session`.

    Only missing-driver errors trigger the Zadig WinUSB prompt; busy/disconnected/descriptor errors
    abort immediately and always close the claimed session handle cleanly.
    """
    import usb.core
    post_zadig_retries = 0
    while True:
        deadline = time.monotonic() + wait_s
        backend, dev = None, None
        while time.monotonic() < deadline:
            _check_cancelled()
            backend, dev = find_dfu_device()
            if dev is not None:
                break
            time.sleep(0.4)
        if dev is None:
            raise RuntimeError('未检测到 DFU 模式下的屏幕（VID 5542 / PID 1000）。请确认键盘通过有线 USB 直连电脑。')
        try:
            session = dfu_flash.Session(backend, dev, plan=None)
        except (usb.core.USBError, NotImplementedError, OSError) as exc:
            if not _is_driver_open_error(exc):
                raise RuntimeError(
                    f'DFU 设备存在但无法打开（设备正忙或已断开，非驱动问题）：{exc}\n'
                    '请确认 Aula Hub 与其他刷机工具已完全关闭，或重新插拔键盘 USB 线后重试。'
                ) from exc
            if post_zadig_retries > 0:
                post_zadig_retries -= 1
                time.sleep(0.8)
                _check_cancelled()
                continue
            has_bundled_zadig = bundled_zadig_path() is not None
            if _GUI is not None:
                prompt_msg = (
                    '键盘屏幕已进入 DFU 刷机模式，但 Windows 尚未给该接口绑定 WinUSB 驱动'
                    '（仅首次需要，不影响键盘正常打字，刷完退出 DFU 后会自动恢复；已内置离线 Zadig，无需联网下载）。'
                    if has_bundled_zadig else
                    '键盘屏幕已进入 DFU 刷机模式，但 Windows 尚未给该接口绑定 WinUSB 驱动'
                    '（仅首次需要，不影响键盘正常打字，刷完退出 DFU 后会自动恢复）。'
                )
                steps = (
                    [
                        '点击下方「打开内置驱动工具（Zadig）」（已预选 WinUSB 与显示全部设备，无需联网下载）',
                        '在顶部下拉框选择 "UBEST DFU Screen Firmware Update"（USB ID: 5542 1000）',
                        '点击下方 Replace Driver / Install Driver；安装成功后 Zadig 会自动关闭并自动继续刷写',
                    ]
                    if has_bundled_zadig else
                    [
                        '点击下方「打开 Zadig 官网」下载并运行 Zadig（免费开源小工具）',
                        '在顶部菜单勾选 Options → List All Devices',
                        '下拉列表选择 "UBEST DFU Screen Firmware Update"（USB ID: 5542 1000）',
                        '右侧目标驱动选 WinUSB，点击 Replace Driver / Install Driver，完成后点下方「已安装，继续重试」',
                    ]
                )
                action = _GUI.prompt(
                    'zadig',
                    '首次刷机：请为 DFU 设备安装 WinUSB 驱动',
                    prompt_msg,
                    details={
                        'error': str(exc),
                        'usb_id': '5542 1000',
                        'device_name': 'UBEST DFU Screen Firmware Update',
                        'bundled': has_bundled_zadig,
                        'steps': steps,
                    },
                )
                if action != 'continue':
                    raise RuntimeError('用户取消（未绑定 WinUSB 驱动）') from exc
                post_zadig_retries = 3
                continue
            print(f'\n  检测到 DFU 设备，但暂时无法打开 USB 接口（通常是首次刷机未绑定 WinUSB 驱动）：{exc}', flush=True)
            print('  请按以下步骤一次性安装 WinUSB 驱动（不影响键盘正常打字，屏幕退出 DFU 后会自动恢复 HID）：', flush=True)
            if has_bundled_zadig:
                print(f'    1. 运行内置 Zadig：{bundled_zadig_path()}（已预选显示全部设备与 WinUSB）', flush=True)
                print('    2. 下拉列表选择 "UBEST DFU Screen Firmware Update"（USB ID: 5542 1000）', flush=True)
                print('    3. 点击 Replace Driver / Install Driver', flush=True)
            else:
                print('    1. 下载并打开 Zadig（https://zadig.akeo.ie/）', flush=True)
                print('    2. 顶部菜单勾选 Options -> List All Devices', flush=True)
                print('    3. 下拉列表选择 "UBEST DFU Screen Firmware Update"（USB ID: 5542 1000）', flush=True)
                print('    4. 右侧目标驱动选 WinUSB，点击 Replace Driver / Install Driver', flush=True)
            ans = input('  安装完成后按回车重试（输入 q 退出）：').strip().lower()
            if ans == 'q':
                raise RuntimeError('用户取消（未绑定 WinUSB 驱动）') from exc
            post_zadig_retries = 3
            continue
        try:
            session.validate()
            session.idle()
            return backend, dev, session
        except BaseException:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
            raise


def write_image_with_recovery(backend, dev, image: bytes, stock_backup: bytes,
                              ref_bootloader: bytes, backup_dir: Path) -> FlashOutcome:  # noqa: ANN001
    """Flash `image` using `flash.Session`; auto-restore `stock_backup` ONLY if an erase was actually
    attempted AND readback was not yet verified.

    Rollback first tries the SAME already-open USB session; if it must reopen, it requires matching
    physical USB identity AND compatible bootloader readback before issuing any erase.
    """
    dev_ident = _dfu_identity(dev)
    plan = dfu_flash.Plan(image)
    session = dfu_flash.Session(backend, dev, plan=plan)
    outcome = FlashOutcome()
    session_closed = False
    def _on_flash_progress(stage: str, idx: int, total: int, addr: int | None) -> None:
        if stage == 'write':
            pct = idx * 85.0 / max(1, total)
            _emit_progress('flash', pct, f'正在安全写入 App 扇区 {idx} / {total}（0x{addr:05X}）…')
        elif stage == 'readback':
            _emit_progress('flash', 90.0, '正在逐字节全量回读校验…')
        elif stage == 'manifest':
            _emit_progress('flash', 98.0, '回读完全一致，正在退出 DFU 重启屏幕…')

    try:
        session.validate()
        session.idle()
        if _GUI is not None:
            session.write(on_progress=_on_flash_progress)
        else:
            session.write()
        _emit_progress('flash', 100.0, '写入与回读校验全部完成')
        outcome.reboot_triggered = True
        return outcome
    except BaseException as exc:
        erase_attempted = bool(session.gate.erase_attempted)
        verified = bool(session.gate.verified)
        manifest_attempted = bool(session.gate.manifest_attempted)

        if not erase_attempted:
            # No sector erase ever reached the USB backend: leave the device untouched, do NOT roll back.
            try:
                session.close()
                session_closed = True
            except Exception:  # noqa: BLE001
                pass
            raise

        if verified:
            # Full image already written and byte-for-byte readback verified; failure happened only during
            # post-verify idle() or DFU exit/manifestation. NEVER erase/rollback a verified flash image!
            outcome.reboot_triggered = manifest_attempted
            outcome.manifest_warning = str(exc)
            try:
                session.close()
                session_closed = True
            except Exception:  # noqa: BLE001
                pass
            if manifest_attempted:
                print(f'  提示：新固件已完成全量回读校验，退出 DFU 时 USB 返回：{exc}（通常为设备已开始重启，不执行回滚）。',
                      flush=True)
                return outcome
            raise RuntimeError(
                f'新固件已完整写入并通过逐字节回读校验，但在发送 DFU 退出指令前的状态查询失败（{exc}）。\n'
                '为保护已校验通过的镜像，未执行擦除或回滚；重新插拔键盘 USB 线即可启动新固件。'
            ) from exc

        print(f'\n  !!! 写入或回读校验失败（已触发擦除）：{exc}', flush=True)
        print('  正在尝试向同一台 DFU 设备自动回刷原厂备份以保护设备…', flush=True)
        restore_plan = dfu_flash.Plan(stock_backup)
        restored = False

        # Step A: Prefer reusing the SAME already-open session handle without re-enumerating.
        try:
            session.gate = dfu_flash.Gate(restore_plan)
            session.gate.descriptors_ok = True
            session.idle()
            cur_boot = session.read(0, dfu_flash.BASE)
            dfu_flash.verify_bootloader_compatible(cur_boot, ref_bootloader)
            session.write()
            outcome.reboot_triggered = True
            restored = True
            print('  已通过原会话自动恢复原厂固件并退出 DFU。', flush=True)
        except Exception as same_exc:  # noqa: BLE001
            if session.gate.verified:
                # Same-session rollback ALREADY wrote and byte-for-byte readback-verified stock_backup!
                # Do NOT reopen and erase/write stock a second time.
                outcome.reboot_triggered = bool(session.gate.manifest_attempted)
                restored = True
                print(f'  原会话回滚已完成原厂镜像全量回读校验（退出 DFU 时返回：{same_exc}，不再二次擦写）。',
                      flush=True)
            else:
                print(f'  原会话回滚未成功（{same_exc}），尝试重连并复核设备身份后恢复…', flush=True)
                try:
                    session.close()
                    session_closed = True
                except Exception:  # noqa: BLE001
                    pass

                # Step B: Reopen ONLY after verifying physical USB port topology AND compatible bootloader readback.
                time.sleep(0.5)
                try:
                    b2, d2 = find_dfu_device()
                    if d2 is None:
                        raise RuntimeError('未检测到 DFU 设备')
                    _check_dfu_identity(dev_ident, _dfu_identity(d2))
                    rs = dfu_flash.Session(b2, d2, plan=restore_plan)
                    try:
                        rs.validate()
                        rs.idle()
                        reopened_boot = rs.read(0, dfu_flash.BASE)
                        dfu_flash.verify_bootloader_compatible(reopened_boot, ref_bootloader)
                        try:
                            rs.write()
                            outcome.reboot_triggered = True
                            restored = True
                            print('  已核验设备身份并自动恢复原厂固件、退出 DFU。', flush=True)
                        except Exception as rw_exc:  # noqa: BLE001
                            if rs.gate.verified:
                                outcome.reboot_triggered = bool(rs.gate.manifest_attempted)
                                restored = True
                                print(f'  重连回滚已完成原厂镜像全量回读校验（退出 DFU 时返回：{rw_exc}）。',
                                      flush=True)
                            else:
                                raise
                    finally:
                        rs.close()
                except Exception as rec_exc:  # noqa: BLE001
                    print(
                        f'  自动恢复已安全停止：{rec_exc}\n'
                        f'  您的原厂备份完整保存在：{backup_dir}\n'
                        f'  请保持键盘连接并手动执行：\n'
                        f'    powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1 --restore --backup "{backup_dir}"',
                        flush=True,
                    )

        if restored:
            raise RuntimeError(f'写入新固件失败（{exc}），但已自动恢复原厂固件。') from exc
        raise
    finally:
        if not session_closed:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass


def wait_for_reboot_silence(deadline: float) -> None:
    """Enforce the remaining 20 s HID silence window after any DFU manifestation/reboot."""
    rem = deadline - time.monotonic()
    if rem <= 0:
        return
    print(f'  等待屏幕重启静默期（还剩 {int(rem + 0.999)} 秒，请勿插拔键盘或发送 HID 指令）…', flush=True)
    step_s = 1.0 if _GUI is not None else 5.0
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            _emit_progress('boot', 100.0, '重启静默期结束，正在验收通信…')
            break
        left = int(rem + 0.999)
        pct = max(0.0, min(100.0, (BOOT_WAIT_S - rem) * 100.0 / BOOT_WAIT_S))
        _emit_progress('boot', pct, f'屏幕重启静默保护中，剩余 {left} 秒（请勿插拔键盘）…')
        time.sleep(min(step_s, rem))
        if _GUI is None:
            left_after = int(max(0.0, deadline - time.monotonic()) + 0.999)
            if left_after > 0:
                print(f'    剩余 {left_after} 秒…', flush=True)


def wait_and_verify_boot(silence_deadline: float, expect_realtime: bool, backup_dir: Path) -> dict:
    """Wait out the 20 s HID silence deadline after DFU exit, then verify screen version & HELLO."""
    wait_for_reboot_silence(silence_deadline)
    info = None
    last_err: Exception | None = None
    for _ in range(10):
        try:
            info = probe_hid_screen()
            if info is not None:
                break
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(1.0)
    if info is None:
        detail = f'（最后错误：{last_err}）' if last_err else ''
        raise RuntimeError(
            f'重启后未检测到屏幕 HID（5542:0001）{detail}。请检查 USB 连接；'
            f'若异常可运行 `tools/patch_screen.ps1 --restore --backup "{backup_dir}"` 恢复原厂。'
        )
    if expect_realtime:
        if not info['realtime'] or info['flags'] != LATEST_FLAGS:
            raise RuntimeError(
                f'重启后实时协议验收未通过：{info}。\n'
                f'如果屏幕处于异常状态，请运行 `powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1 --restore --backup "{backup_dir}"` 恢复原厂。'
            )
    else:
        if info['realtime']:
            raise RuntimeError(f'恢复原厂后仍检测到实时协议：{info}')
    return info


def run_dry(input_path: Path | None, backup_dir: Path, restore: bool,
            *, restore_source: str = 'auto', allow_unapproved: bool = False) -> int:
    src = input_path or (backup_dir / 'app_8000_7F000.bin')
    if not src.is_file():
        raise FileNotFoundError(f'未找到固件备份文件：{src}')
    data = src.read_bytes()
    if restore:
        if restore_source == 'backup':
            target, device = make_patch.check_input(data)
            stock, state = device, 'stock'
        else:
            device = data
            if len(device) != make_patch.APP_SIZE:
                # Offline files may be a registered, trimmed build artifact or a known raw stock DFU.
                fingerprint = (len(data), digest(data))
                if any(fingerprint in t.known_patch_images for t in make_patch.TARGETS):
                    device = data.ljust(make_patch.APP_SIZE, b'\xff')
                else:
                    _, device = make_patch.check_input(data)
            target, stock, state = make_patch.unpatch_to_stock(device)
        plan = dfu_flash.Plan(_build_restore_image(stock, device, target))
        print(json.dumps({'mode': 'restore', 'target': target.name, 'device_state': state,
                          'sha256': target.sha256, 'stock_sha256': target.sha256, 'write_sha256': plan.sha256,
                          'sectors': len(plan.sectors)}, ensure_ascii=False, indent=2))
        return 0
    target, padded = make_patch.check_input(data)
    print(f'识别到受支持的原厂固件：{target.name}（{target.build_string}）')
    outdir = (REPO / 'firmware' / 'build' / 'auto_dryrun' / target.name).resolve()
    if not allow_unapproved and make_patch.prebuilt_ready():
        image, meta = make_patch.apply_prebuilt(padded, outdir)
    else:
        make_patch.compiler()
        image, meta = make_patch.build(padded, 'release', outdir)
    actual_sha = digest(image)
    if not allow_unapproved and actual_sha != target.approved_release_sha256:
        raise ValueError(
            f'构建产物 SHA-256（{actual_sha}）与已验收发布摘要（{target.approved_release_sha256}）不一致。'
        )
    plan = dfu_flash.Plan(image)
    print(json.dumps({
        'mode': 'patch',
        'target': target.name,
        'build_string': target.build_string,
        'patched_sha256': actual_sha,
        'approved_sha256': target.approved_release_sha256,
        'patched_bytes': len(image),
        'erase_write_sectors': len(plan.sectors),
        'range': f'0x{plan.sectors[0]:05X}..0x{plan.end - 1:05X}',
    }, ensure_ascii=False, indent=2))
    return 0


def confirm_before_write(prompt: str, assume_yes: bool, details: dict | None = None) -> bool:
    if assume_yes:
        return True
    if _GUI is not None:
        action = _GUI.prompt(
            'confirm_write',
            '写入前最终安全确认',
            prompt,
            details=details or {},
        )
        # Strictly accept only explicit `confirm` for destructive erase/write operations.
        return action == 'confirm'
    ans = input(f'  {prompt}输入 y 并回车继续（其他键取消，不擦写设备）：').strip().lower()
    return ans == 'y'


def main(argv: list[str] | None = None) -> int:
    global _GUI
    ap = argparse.ArgumentParser(description='AULA Neos75 屏幕固件全自动识别与安全刷写工具')
    ap.add_argument('--restore', action='store_true', help='从已校验的备份或设备闪存无损恢复原厂屏幕固件')
    ap.add_argument('--restore-source', choices=('auto', 'backup', 'unpatch'), default='auto',
                    help='恢复来源：自动选择、本机原厂备份或从设备闪存重建')
    ap.add_argument('--dry-run', action='store_true', help='离线干跑：自动识别固件并试编译，不访问 USB 设备')
    ap.add_argument('--probe-json', action='store_true', help='快速只读探测本机备份、编译工具链与 DFU 状态（JSON）')
    ap.add_argument('--gui-json', action='store_true', help='桌面端结构化 JSON 事件流交互模式')
    ap.add_argument('--input', type=Path, help='配合 --dry-run 指定测试用的固件文件')
    ap.add_argument('--backup', type=Path, default=DEFAULT_BACKUP_DIR,
                    help=f'原厂备份目录（默认 {DEFAULT_BACKUP_DIR}）')
    ap.add_argument('--force', action='store_true', help='即使屏幕已报告 flags=127（或已是原厂）也重新刷写')
    ap.add_argument('--yes', '-y', action='store_true', help='跳过交互确认提示')
    ap.add_argument('--allow-unapproved-build', action='store_true',
                    help='（仅开发者）允许写入 SHA-256 不同于内置已验收发布摘要的自编译补丁')
    ap.add_argument('--allow-unregistered-patch', action='store_true',
                    help='（仅开发者）允许从不在已知摘要列表中的自编译补丁原地升级')
    ap.add_argument('--allow-unknown-bootloader', action='store_true',
                    help='（仅开发者）允许未知稳定指纹的新批次 Bootloader')
    args = ap.parse_args(argv)
    if not args.restore and args.restore_source != 'auto':
        ap.error('--restore-source backup / unpatch 仅可配合 --restore 使用。')
    if args.input is not None and not args.dry_run:
        ap.error('--input 仅可配合 --dry-run 使用；真机刷写始终从键盘闪存直接读取并识别。')
    args.backup = args.backup.expanduser().resolve()

    if sys.stdout is not None and hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    if args.probe_json:
        return run_probe_json(args.backup)

    orig_stdout = sys.stdout
    gui_bridge: GuiBridge | None = None
    if args.gui_json:
        gui_bridge = GuiBridge(orig_stdout, sys.stdin)
        _GUI = gui_bridge
        sys.stdout = _LogCaptureStream(gui_bridge.emit)

    active_backup_dir = args.backup
    try:
        print('=== AULA Neos75 屏幕固件一键刷写工具（支持出厂版 & Aula Hub 云端版）===', flush=True)
        if args.dry_run:
            return run_dry(args.input, args.backup, args.restore, restore_source=args.restore_source,
                           allow_unapproved=args.allow_unapproved_build)

        total_steps = 5 if args.restore else 6
        use_prebuilt = (not args.restore) and (not args.allow_unapproved_build) and make_patch.prebuilt_ready()
        step1_title = (
            '检查桌面服务与冲突程序' if args.restore
            else ('检查桌面服务、冲突程序与内置补丁' if use_prebuilt else '检查桌面服务、冲突程序与编译工具链')
        )
        step(1, total_steps, step1_title)
        # Prepare/check patch engine (prebuilt runtime or Arm GCC) BEFORE touching USB/HID so we never enter DFU and fail later.
        if not args.restore:
            if use_prebuilt:
                print('  已检测到内置预编译固件补丁（支持出厂版 & Aula Hub 云端版，免下载编译工具链）。', flush=True)
            elif _GUI is not None:
                ensure_toolchain_ready()
            else:
                make_patch.compiler()

        ensure_aula_hub_closed()
        _check_cancelled()
        flash_lock = None
        reboot_silence_until = 0.0
        svc_client, svc_was_running = pause_service()
        try:
            flash_lock = _acquire_flash_lock()
            _check_cancelled()
            step(2, total_steps, '探测键盘屏幕状态（HID / DFU）')
            _, dfu_dev = find_dfu_device()
            if dfu_dev is None:
                try:
                    hid_info = probe_hid_screen()
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(f'读取屏幕 HID 状态失败（通信超时或异常，无法判断当前固件状态）：{exc}') from exc
                if hid_info is None:
                    raise RuntimeError('未检测到 Neos75 键盘屏幕（HID 5542:0001 或 DFU 5542:1000）。请确认键盘通过 USB 有线连接电脑。')
                print(f"  屏幕型号：{hid_info['model']}  当前构建：{hid_info['build']}", flush=True)
                if not args.restore and hid_info['realtime'] and hid_info['flags'] == LATEST_FLAGS and not args.force:
                    msg = '检测到屏幕已运行最新实时补丁（flags=127），无需重复刷写。如需强制重刷，可勾选「强制重刷」。'
                    print(f'  {msg}')
                    if _GUI is not None:
                        _GUI.done('already_latest', msg, backup_dir=active_backup_dir, info=hid_info)
                    return 0
                # Note: for --restore, never trust `realtime=False` alone (HELLO could time out); always inspect DFU flash!
                print('  正在发送 DFU 进入指令（尚不擦写闪存，读取备份并识别版本后会再次确认）…', flush=True)
                enter_dfu_via_hid(expected_path=hid_info.get('path'))
                time.sleep(1.5)
            else:
                print('  检测到屏幕已处于 DFU 模式（5542:1000）。', flush=True)

            step(3, total_steps, 'DFU 连接与全量只读备份')
            backend, dev, ro_session = open_dfu_with_driver_help()
            dev_serial = _dfu_identity(dev).get('serial')
            run_ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            # Keep transient per-run snapshots outside `args.backup` so fresh permanent backups publish via one atomic dir rename.
            run_dir = args.backup.parent / f'{args.backup.name}_runs' / run_ts
            try:
                bootloader, device_app, config = dump_flash_regions(ro_session, run_dir / 'pre')
            finally:
                ro_session.close()
            print(f'  本次刷前只读快照已保存到：{run_dir / "pre"}', flush=True)

            if args.restore:
                restore = resolve_restore_source(
                    device_app, bootloader, args.backup, source_mode=args.restore_source,
                    default_backup_dir=DEFAULT_BACKUP_DIR.expanduser().resolve(),
                    dev_serial=dev_serial, allow_unknown_bootloader=args.allow_unknown_bootloader, config=config,
                )
                target = restore.target
                active_backup_dir = restore.backup_dir
                confirmed_stock_sha = target.sha256
                details = dict(target=target.name, build_string=target.build_string, backup_dir=str(active_backup_dir),
                               restore_source=restore.source_kind, restore_source_label=restore.source_label,
                               device_state=restore.device_state, stock_sha256=confirmed_stock_sha,
                               sha256=confirmed_stock_sha, write_sha256=None, sectors=0, range=None)
                print(f'  恢复来源：{restore.source_label}（{active_backup_dir}）', flush=True)
                if digest(device_app) == confirmed_stock_sha and not args.force:
                    msg = f'设备当前 App 区与原厂备份（{target.name}）完全一致，无需擦写。重新插拔键盘 USB 线即可回到正常显示。'
                    print(f'  校验结果：{msg}')
                    if _GUI is not None:
                        _GUI.done('already_stock', msg, **details)
                    return 0
                plan = dfu_flash.Plan(_build_restore_image(restore.stock_app, device_app, target))
                details.update(write_sha256=plan.sha256, sectors=len(plan.sectors),
                               range=f'0x{plan.sectors[0]:05X}..0x{plan.end - 1:05X}')
                reconstructed = restore.source_kind == 'flash_unpatch'
                require_manifest = reconstructed or (active_backup_dir / 'backup_meta.json').is_file()
                tail_note = ('设备正在运行原厂代码，但闪存尾部仍有残留数据；本次恢复将清空这些扇区。'
                             if restore.device_state == 'stock_with_tail' else '')
                print(f'  将恢复原厂固件：{target.name}（{target.build_string}，共 {len(plan.sectors)} 扇区，SHA-256={confirmed_stock_sha[:16]}…）', flush=True)
                if not confirm_before_write(
                    tail_note + '确认将已校验的原厂备份写回屏幕 App 区（不动 Bootloader 与 Config）？',
                    args.yes,
                    details={'mode': 'restore', **details},
                ):
                    msg = '已取消恢复，未擦写设备（屏幕当前停留在 DFU，重新插拔键盘 USB 线即可退出）。'
                    print(f'  {msg}')
                    if _GUI is not None:
                        _GUI.done('cancelled', msg, **details)
                    return 0
                step(4, total_steps, '写入原厂固件并全量回读校验')
                # Re-verify backup on disk AFTER confirmation, locking the exact confirmed stock App SHA-256.
                _, ref_boot, stock_app, _ = verify_backup_dir(
                    active_backup_dir,
                    expected_bootloader=bootloader,
                    expected_app_sha=confirmed_stock_sha,
                    expected_serial=dev_serial, require_manifest=require_manifest,
                    expected_config_sha=digest(config) if reconstructed else None,
                )
                image = _build_restore_image(stock_app, device_app, target)
                try:
                    outcome = write_image_with_recovery(backend, dev, image, image, ref_boot, active_backup_dir)
                    if outcome.reboot_triggered:
                        reboot_silence_until = max(reboot_silence_until, time.monotonic() + BOOT_WAIT_S)
                except BaseException:
                    # If rollback succeeded and rebooted, still enforce 20 s silence before exiting/resuming.
                    reboot_silence_until = max(reboot_silence_until, time.monotonic() + BOOT_WAIT_S)
                    raise
                step(5, total_steps, '等待重启并验收')
                info = wait_and_verify_boot(reboot_silence_until, expect_realtime=False, backup_dir=active_backup_dir)
                msg = f"验收通过！已无损恢复原厂固件：{info['model']} / {info['build']}"
                print(f'  {msg}')
                if _GUI is not None:
                    _GUI.done('restore', msg, info=info, **details)
                return 0

            step(4, total_steps, '自动识别固件版本并生成校验补丁' if use_prebuilt else '自动识别固件版本并编译对应补丁')
            target, stock_app, device_is_stock = resolve_stock_source(
                device_app, bootloader, args.backup,
                allow_unregistered_patch=args.allow_unregistered_patch,
                allow_unknown_bootloader=args.allow_unknown_bootloader,
            )
            print(f'  识别成功：{target.name}（{target.build_string}）', flush=True)
            if device_is_stock:
                active_backup_dir, saved_new = ensure_verified_backup(
                    args.backup, bootloader, stock_app, config, target,
                    device_serial=str(dev_serial) if dev_serial else None,
                )
                if saved_new:
                    print(f'  已原子保存并校验原厂备份到：{active_backup_dir}', flush=True)
                    if active_backup_dir != args.backup:
                        print(f'  注意：原默认目录 {args.backup} 已有其他设备/构建备份，已保留不动；'
                              f'今后恢复此设备请使用 `--backup "{active_backup_dir}"`。', flush=True)
                else:
                    print(f'  已核验现有原厂备份完整匹配当前设备（保留不动）：{active_backup_dir}', flush=True)
            else:
                print(
                    f'  当前设备为基于 {active_backup_dir} 原厂备份的已登记补丁，'
                    + ('将使用内置 Release 补丁原地升级。' if use_prebuilt else '将原地编译最新 Release 补丁升级。'),
                    flush=True,
                )

            confirmed_stock_sha = digest(stock_app)
            build_dir = run_dir / 'build'
            if use_prebuilt:
                image, meta = make_patch.apply_prebuilt(stock_app, build_dir)
            else:
                image, meta = make_patch.build(stock_app, 'release', build_dir)
            actual_sha = digest(image)
            if not args.allow_unapproved_build and actual_sha != target.approved_release_sha256:
                raise ValueError(
                    f'生成补丁产物 SHA-256（{actual_sha}）与 {target.name} 的已验收发布摘要'
                    f'（{target.approved_release_sha256}）不一致，已拒绝刷写。\n'
                    '请检查安装文件完整性（或仓库源码与 Arm GNU 14.3.Rel1 工具链是否被修改）；'
                    '若确为开发者自编译测试，请显式附加 `--allow-unapproved-build`。'
                )
            plan = dfu_flash.Plan(image)
            build_label = '内置补丁核验通过' if use_prebuilt else '编译并核验通过'
            print(f"  {build_label}：{meta['target']} release  SHA-256={actual_sha[:16]}… "
                  f"({len(image)} 字节，擦写 0x{plan.sectors[0]:05X}..0x{plan.end - 1:05X})", flush=True)
            confirm_text = (
                '已完整备份原厂固件并完成内置 Release 补丁生成与 SHA-256 核验。确认将补丁写入屏幕 App 区（不动 Bootloader 与 Config）？'
                if use_prebuilt else
                '已完整备份原厂固件并完成 Release 补丁编译校验。确认将补丁写入屏幕 App 区（不动 Bootloader 与 Config）？'
            )
            if not confirm_before_write(
                confirm_text,
                args.yes,
                details={
                    'mode': 'patch',
                    'target': target.name,
                    'build_string': target.build_string,
                    'backup_dir': str(active_backup_dir),
                    'sha256': actual_sha,
                    'bytes': len(image),
                    'sectors': len(plan.sectors),
                    'range': f'0x{plan.sectors[0]:05X}..0x{plan.end - 1:05X}',
                },
            ):
                msg = '已取消写入，未擦写设备（原厂备份已保存，重新插拔键盘 USB 线即可退出 DFU）。'
                print(f'  {msg}')
                if _GUI is not None:
                    _GUI.done('cancelled', msg, backup_dir=active_backup_dir)
                return 0

            # Re-read and verify complete backup from disk AFTER user confirmation, immediately BEFORE first erase!
            _, ref_boot, verified_stock_app, _ = verify_backup_dir(
                active_backup_dir, expected_bootloader=bootloader, expected_app_sha=confirmed_stock_sha
            )

            step(5, total_steps, '安全擦写 App 区并全量回读校验')
            try:
                outcome = write_image_with_recovery(backend, dev, image, verified_stock_app, ref_boot, active_backup_dir)
                if outcome.reboot_triggered:
                    reboot_silence_until = max(reboot_silence_until, time.monotonic() + BOOT_WAIT_S)
            except BaseException:
                # Conservative: if rollback succeeded and rebooted, enforce 20 s silence before exiting/resuming.
                reboot_silence_until = max(reboot_silence_until, time.monotonic() + BOOT_WAIT_S)
                raise

            step(6, total_steps, '等待屏幕重启并验收实时协议')
            info = wait_and_verify_boot(reboot_silence_until, expect_realtime=True, backup_dir=active_backup_dir)
            msg = (
                f"成功！实时补丁固件已生效：{info['model']} / {info['build']}（proto={info['proto_version']}, "
                f"patch={info['patch_version']}, flags={info['flags']}）。保持键盘通电约 60 秒后会自动锁定永久生效。"
            )
            print(f'\n{msg}')
            print(f'您的原厂备份保存在：{active_backup_dir}')
            if _GUI is not None:
                _GUI.done('patch', msg, backup_dir=active_backup_dir, info=info)
            return 0
        finally:
            # Enforce the 20 s HID silence window on EVERY exit path BEFORE releasing the flash lock or resuming service.
            if reboot_silence_until > time.monotonic():
                try:
                    wait_for_reboot_silence(reboot_silence_until)
                except KeyboardInterrupt:
                    print('  已中断静默等待，跳过自动恢复 neos75d（请等待满 20 秒后再操作屏幕）。', flush=True)
                    svc_was_running = False
            _release_flash_lock(flash_lock)
            resume_service(svc_client, svc_was_running)
    except CancelledByUser as exc:
        if _GUI is not None:
            _GUI.done('cancelled', str(exc), backup_dir=active_backup_dir)
            return 0
        print(f'\n{exc}')
        return 0
    except Exception as exc:  # noqa: BLE001
        if _GUI is not None:
            _GUI.error(str(exc), backup_dir=active_backup_dir)
            return 1
        raise
    finally:
        if gui_bridge is not None:
            sys.stdout.flush()
            sys.stdout = orig_stdout
            _GUI = None


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('\n已中断。', file=sys.stderr)
        raise SystemExit(130)
    except Exception as exc:  # noqa: BLE001
        print(f'\n错误：{exc}', file=sys.stderr)
        raise SystemExit(1)
