"""Offline tests for dual-target firmware support, flash safety boundaries, and tools/patch_screen.py."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'tools'))

import flash as dfu_flash  # noqa: E402
import make_patch as patch  # noqa: E402
import patch_screen  # noqa: E402
from emulator import Machine  # noqa: E402


def _factory_boot_and_app() -> tuple[bytes, bytes, bytes]:
    bak = patch.BACKUP.parent
    return (
        (bak / 'bootloader_0000_8000.bin').read_bytes(),
        (bak / 'app_8000_7F000.bin').read_bytes(),
        (bak / 'config_7F000_80000.bin').read_bytes(),
    )


def test_trial_flag_row_is_tolerated_while_other_bootloader_changes_fail(tmp_path: Path):
    bl, factory_bytes, cfg = _factory_boot_and_app()
    target = patch.TARGETS[0]
    bak_dir, created = patch_screen.ensure_verified_backup(tmp_path / 'bak', bl, factory_bytes, cfg, target)
    assert created is True and bak_dir == tmp_path / 'bak'

    # Normal DFU app erase sets 0x7F00..0x7F0F to 55aaaa55 + 12 zero bytes (observed hardware hash e259773e...).
    bl_trial = bytearray(bl)
    bl_trial[0x7F00:0x7F10] = dfu_flash.TRIAL_ROW_ACTIVE
    assert hashlib.sha256(bl_trial).hexdigest() == 'e259773e71e7d2cf294a6870e8f8db2050bf541b53ab2afb713af62fea24f02b'
    patch_screen.verify_bootloader_matches_backup(bytes(bl_trial), bak_dir)

    # Corrupting any byte outside 0x7F00..0x7F0F MUST fail.
    bl_bad_code = bytearray(bl)
    bl_bad_code[0x100] ^= 0x01
    with pytest.raises(ValueError, match='Bootloader'):
        patch_screen.verify_bootloader_matches_backup(bytes(bl_bad_code), bak_dir)

    # An unknown trial row value MUST fail — even if BOTH device and backup have the same unknown row!
    bl_bad_row = bytearray(bl)
    bl_bad_row[0x7F00:0x7F10] = b'\x00' * 16
    with pytest.raises(ValueError, match='Bootloader'):
        patch_screen.verify_bootloader_matches_backup(bytes(bl_bad_row), bak_dir)
    with pytest.raises(ValueError, match='trial row'):
        dfu_flash.verify_bootloader_compatible(bytes(bl_bad_row), bytes(bl_bad_row))


def test_backup_conflict_is_isolated_and_never_overwritten(tmp_path: Path):
    bl, factory_bytes, cfg = _factory_boot_and_app()
    target = patch.TARGETS[0]
    primary = tmp_path / 'backup'

    # 1. Fresh backup succeeds and re-validates on disk.
    d1, created1 = patch_screen.ensure_verified_backup(primary, bl, factory_bytes, cfg, target)
    assert d1 == primary and created1 is True
    assert (primary / 'sha256.json').is_file() and (primary / 'backup_meta.json').is_file()

    # 2. Same device/build reuses existing verified backup untouched.
    d2, created2 = patch_screen.ensure_verified_backup(primary, bl, factory_bytes, cfg, target)
    assert d2 == primary and created2 is False

    # 3. Different config, different serial, missing manifest, or JSON-array manifest MUST isolate (never crash or reuse).
    d_cfg, c_cfg = patch_screen.ensure_verified_backup(primary, bl, factory_bytes, b'\x11' * 0x1000, target)
    assert c_cfg is True and d_cfg != primary

    (primary / 'backup_meta.json').write_text('[]', encoding='utf-8')
    d_arr, c_arr = patch_screen.ensure_verified_backup(primary, bl, factory_bytes, cfg, target)
    assert c_arr is True and d_arr != primary
    t_ver, b_ver, a_ver, c_ver = patch_screen.verify_backup_dir(
        d_arr, expected_bootloader=bl, expected_config_sha=patch_screen.digest(cfg), require_manifest=True
    )
    assert t_ver.name == target.name and b_ver == bl and a_ver == factory_bytes and c_ver == cfg

    # Empty `{}` sha256.json or missing manifests MUST fail require_manifest=True.
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    (legacy / 'bootloader_0000_8000.bin').write_bytes(bl)
    (legacy / 'app_8000_7F000.bin').write_bytes(factory_bytes)
    (legacy / 'config_7F000_80000.bin').write_bytes(cfg)
    d_leg, c_leg = patch_screen.ensure_verified_backup(legacy, bl, factory_bytes, cfg, target)
    assert c_leg is True and d_leg != legacy
    (legacy / 'sha256.json').write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='缺少'):
        patch_screen.verify_backup_dir(legacy, require_manifest=True)


@pytest.fixture
def serial_backup(tmp_path: Path) -> Path:
    boot, app, config = _factory_boot_and_app()
    backup, _ = patch_screen.ensure_verified_backup(
        tmp_path / 'backup', boot, app, config, patch.TARGETS[0], device_serial='SN-42'
    )
    return backup


def test_serial_bound_backup_requires_metadata_in_strict_mode(serial_backup: Path):
    def verify(require_manifest: bool):
        return patch_screen.verify_backup_dir(
            serial_backup, expected_serial='SN-42', require_manifest=require_manifest
        )

    expected = verify(True)
    (serial_backup / 'backup_meta.json').unlink()  # sha256.json is still complete.
    with pytest.raises(ValueError, match='backup_meta.json'):
        verify(True)
    assert verify(False) == expected


@pytest.mark.parametrize('require_manifest', [False, True])
@pytest.mark.parametrize('fields', [
    {}, {'device_serial': ''}, {'device_serial': None}, {'device_serial': 42}, {'device_serial': 'sn-42'},
], ids=['missing', 'empty', 'null', 'number', 'mismatch'])
def test_serial_bound_backup_rejects_invalid_serial(serial_backup: Path, fields: dict, require_manifest: bool):
    path = serial_backup / 'backup_meta.json'
    meta = json.loads(path.read_text(encoding='utf-8'))
    del meta['device_serial']
    meta.update(fields)
    path.write_text(json.dumps(meta), encoding='utf-8')
    with pytest.raises(ValueError, match='序列号'):
        patch_screen.verify_backup_dir(serial_backup, expected_serial='SN-42', require_manifest=require_manifest)


def test_pause_service_aborts_when_live_service_is_unresponsive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from neos75screen.service.client import Client, ServiceUnavailable
    from neos75screen.service.paths import discovery_file

    monkeypatch.setenv('NEOS75_HOME', str(tmp_path))
    pid = os.getpid()
    discovery_file().write_text(json.dumps({'pid': pid}), encoding='utf-8')
    discover = Mock(side_effect=ServiceUnavailable('offline test'))
    monkeypatch.setattr(Client, 'discover', discover)

    with pytest.raises(RuntimeError, match=f'PID {pid}'):
        patch_screen.pause_service()
    discover.assert_called_once_with(timeout=20.0)


def test_resolve_stock_source_strict_patch_integrity_and_bootloader_binding(tmp_path: Path):
    bl, factory_bytes, cfg = _factory_boot_and_app()
    bak_dir = tmp_path / 'bak'

    # 1. Genuine stock app + known factory bootloader is detected directly.
    target, padded, is_stock = patch_screen.resolve_stock_source(factory_bytes, bl, bak_dir)
    assert target.name == 'factory_20260906_2318' and is_stock is True and padded == factory_bytes
    patch_screen.ensure_verified_backup(bak_dir, bl, factory_bytes, cfg, target)

    # 2. Genuine built release patch IS accepted (including when bootloader has trial flag set).
    patched_img, _ = patch.build(factory_bytes, 'release', tmp_path / 'built')
    patched_full = patched_img + b'\xff' * (patch.APP_SIZE - len(patched_img))
    bl_trial = bytearray(bl)
    bl_trial[0x7F00:0x7F10] = dfu_flash.TRIAL_ROW_ACTIVE
    t2, p2, is_stock2 = patch_screen.resolve_stock_source(patched_full, bytes(bl_trial), bak_dir)
    assert t2.name == 'factory_20260906_2318' and is_stock2 is False and p2 == factory_bytes

    # 3. Corrupted runtime code inside an otherwise-patched image MUST be rejected!
    corrupted_runtime = bytearray(patched_full)
    corrupted_runtime[patch.CODE - patch.BASE + 16] ^= 0xFF
    with pytest.raises(ValueError, match='官方补丁镜像'):
        patch_screen.resolve_stock_source(bytes(corrupted_runtime), bl, bak_dir)

    # 4. Mismatched bootloader OR unknown bootloader (even if matching backup) MUST be rejected.
    bad_bl = bytearray(bl)
    bad_bl[0x200] ^= 0xFF
    with pytest.raises(ValueError, match='Bootloader'):
        patch_screen.resolve_stock_source(patched_full, bytes(bad_bl), bak_dir)

    unk_dir = tmp_path / 'unk_bak'
    patch_screen.ensure_verified_backup(unk_dir, bytes(bad_bl), factory_bytes, cfg, target)
    with pytest.raises(ValueError, match='已验证列表'):
        patch_screen.resolve_stock_source(patched_full, bytes(bad_bl), unk_dir)


def test_pre_erase_error_triggers_zero_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """If Session.write() fails during pre-erase idle(), erase_attempted is False and NO rollback occurs."""
    bl, factory_bytes, _ = _factory_boot_and_app()
    patched_img, _ = patch.build(factory_bytes, 'release', tmp_path / 'built')
    created_sessions: list[object] = []

    class FakeSession:
        def __init__(self, backend, dev, plan=None):
            self.gate = dfu_flash.Gate(plan)
            self.closed = False
            created_sessions.append(self)

        def validate(self):
            self.gate.descriptors_ok = True

        def idle(self):
            pass

        def write(self):
            # Simulate failure in pre-erase idle() before any 0x41 erase hits USB backend.
            raise RuntimeError('simulated pre-erase status failure')

        def close(self):
            self.closed = True

    monkeypatch.setattr(dfu_flash, 'Session', FakeSession)
    dev = SimpleNamespace(idVendor=0x5542, idProduct=0x1000, bus=1, port_numbers=(2,), address=5, iSerialNumber=0)
    with pytest.raises(RuntimeError, match='simulated pre-erase status failure'):
        patch_screen.write_image_with_recovery(object(), dev, patched_img, factory_bytes, bl, tmp_path)
    # Only the initial session was created; ZERO rollback sessions or writes!
    assert len(created_sessions) == 1 and created_sessions[0].closed is True


def test_post_verify_manifest_error_does_not_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """If full readback already passed and error occurred only during DFU exit/manifest, do NOT roll back."""
    bl, factory_bytes, _ = _factory_boot_and_app()
    patched_img, _ = patch.build(factory_bytes, 'release', tmp_path / 'built')
    created_sessions: list[object] = []

    class FakeSession:
        def __init__(self, backend, dev, plan=None):
            self.gate = dfu_flash.Gate(plan)
            self.closed = False
            created_sessions.append(self)

        def validate(self):
            self.gate.descriptors_ok = True

        def idle(self):
            pass

        def write(self):
            self.gate.erase_attempted = True
            self.gate.verified = True
            self.gate.manifest_attempted = True
            raise RuntimeError('USB disconnect during reboot manifestation')

        def close(self):
            self.closed = True

    monkeypatch.setattr(dfu_flash, 'Session', FakeSession)
    dev = SimpleNamespace(idVendor=0x5542, idProduct=0x1000, bus=1, port_numbers=(2,), address=5, iSerialNumber=0)
    outcome = patch_screen.write_image_with_recovery(object(), dev, patched_img, factory_bytes, bl, tmp_path)
    assert outcome.reboot_triggered is True and outcome.manifest_warning
    assert len(created_sessions) == 1 and created_sessions[0].closed is True


def test_post_verify_idle_and_same_session_rollback_manifest_never_re_erase(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Once readback verified=True, neither post-verify idle() failure nor rollback manifestation failure re-erases."""
    bl, factory_bytes, _ = _factory_boot_and_app()
    patched_img, _ = patch.build(factory_bytes, 'release', tmp_path / 'built')
    created_sessions: list[object] = []

    # Case 1: Initial write verified=True, fails in post-verify idle() before manifest_attempted -> ZERO rollback.
    class PostVerifyIdleFailSession:
        def __init__(self, backend, dev, plan=None):
            self.gate = dfu_flash.Gate(plan)
            self.closed = False
            created_sessions.append(self)

        def validate(self):
            self.gate.descriptors_ok = True

        def idle(self):
            pass

        def write(self):
            self.gate.erase_attempted = True
            self.gate.verified = True
            self.gate.manifest_attempted = False
            raise RuntimeError('post-verify idle status timeout')

        def close(self):
            self.closed = True

    monkeypatch.setattr(dfu_flash, 'Session', PostVerifyIdleFailSession)
    dev = SimpleNamespace(idVendor=0x5542, idProduct=0x1000, bus=1, port_numbers=(2,), address=5, iSerialNumber=0)
    with pytest.raises(RuntimeError, match='未执行擦除或回滚'):
        patch_screen.write_image_with_recovery(object(), dev, patched_img, factory_bytes, bl, tmp_path)
    assert len(created_sessions) == 1 and created_sessions[0].closed is True

    # Case 2: Initial write fails mid-erase -> same-session rollback passes readback (verified=True) then fails on manifest
    # -> MUST NOT reopen and write stock a second time!
    created_sessions.clear()
    reopen_called = False

    class SameSessionRollbackVerified:
        def __init__(self, backend, dev, plan=None):
            self.gate = dfu_flash.Gate(plan)
            self.writes = 0
            self.closed = False
            created_sessions.append(self)

        def validate(self):
            self.gate.descriptors_ok = True

        def idle(self):
            pass

        def read(self, addr, length):
            assert addr == 0 and length == dfu_flash.BASE
            return bl

        def write(self):
            self.writes += 1
            if self.writes == 1:
                self.gate.erase_attempted = True
                raise RuntimeError('mid-flash transfer error')
            self.gate.erase_attempted = True
            self.gate.verified = True
            self.gate.manifest_attempted = True
            raise RuntimeError('manifest disconnect during reboot')

        def close(self):
            self.closed = True

    def fail_if_reopened():
        nonlocal reopen_called
        reopen_called = True
        raise AssertionError('must not reopen when same-session rollback already verified readback')

    monkeypatch.setattr(dfu_flash, 'Session', SameSessionRollbackVerified)
    monkeypatch.setattr(patch_screen, 'find_dfu_device', fail_if_reopened)
    with pytest.raises(RuntimeError, match='已自动恢复原厂固件'):
        patch_screen.write_image_with_recovery(object(), dev, patched_img, factory_bytes, bl, tmp_path)
    assert reopen_called is False and len(created_sessions) == 1 and created_sessions[0].writes == 2


def test_rollback_identity_and_driver_error_classification():
    # Generic shared serial 'UB32' on DIFFERENT physical ports MUST be rejected!
    orig = {'serial': 'UB32', 'bus': 1, 'ports': (2, 3), 'address': 7}
    patch_screen._check_dfu_identity(orig, {'serial': 'UB32', 'bus': 1, 'ports': (2, 3), 'address': 9})
    with pytest.raises(RuntimeError, match='物理端口位置已变化'):
        patch_screen._check_dfu_identity(orig, {'serial': 'UB32', 'bus': 1, 'ports': (2, 4), 'address': 7})
    # Missing physical port_numbers MUST be rejected even if bus+address match.
    with pytest.raises(RuntimeError, match='物理 USB 端口链'):
        patch_screen._check_dfu_identity(
            {'serial': 'UB32', 'bus': 1, 'ports': None, 'address': 7},
            {'serial': 'UB32', 'bus': 1, 'ports': None, 'address': 7},
        )
    # Tight driver open error classification: generic I/O / EIO containing 'open' must NOT trigger Zadig.
    import errno
    eio = OSError(errno.EIO, 'failed to open stream: input/output error')
    assert patch_screen._is_driver_open_error(eio) is False
    assert patch_screen._is_driver_open_error(OSError('generic pipe error')) is False
    assert patch_screen._is_driver_open_error(NotImplementedError('Operation not supported')) is True
    assert patch_screen._is_driver_open_error(OSError(errno.EACCES, 'Access denied')) is True


def test_build_publishes_su_and_works_with_relative_outdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    factory_bytes = patch.BACKUP.read_bytes()
    monkeypatch.chdir(tmp_path)
    rel_out = Path('rel_build_dir')
    image, meta = patch.build(factory_bytes, 'release', rel_out)
    out_full = tmp_path / rel_out
    assert (out_full / 'neos75_rt_release.bin').read_bytes() == image
    assert (out_full / 'rt_release.elf-runtime.su').is_file()
    assert meta['sha256'] == patch.TARGETS[0].approved_release_sha256
    assert not list(out_full.glob('.work_*'))
    assert not list(out_full.glob('*.tmp'))


def _call_addr(m: Machine, addr: int, *args: int, limit: int = 3_000_000) -> int:
    from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP
    for reg, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
        m.uc.reg_write(reg, value)
    m.uc.reg_write(UC_ARM_REG_SP, 0x2000f000)
    m.uc.reg_write(UC_ARM_REG_LR, 0x7e001)
    m.uc.emu_start(addr | 1, 0, count=limit)
    assert m.uc.reg_read(UC_ARM_REG_PC) == 0x7e000, f'0x{addr:x} exceeded instruction limit'
    assert m.uc.reg_read(UC_ARM_REG_SP) == 0x2000f000, f'0x{addr:x} unbalanced stack'
    return m.uc.reg_read(UC_ARM_REG_R0)


def test_factory_hook_entry_execution_in_unicorn(tmp_path: Path):
    """Execute directly from patched hook site addresses (not only symbol table) to verify trampoline wiring."""
    factory_bytes = patch.BACKUP.read_bytes()
    out = tmp_path / 'build_factory'
    image, _ = patch.build(factory_bytes, 'release', out)
    m = Machine('release', build_dir=out)
    # 1. Verify actual hook branch at usb hook 0x1cd9c jumps into rt_usb -> real stock_usb trampoline -> returns to 0x1cda0.
    usb_hook, gui_hook = 0x1cd9c, 0x3423c
    m.stubs.pop(m.symbols['stock_usb'], None)
    m.stubs.pop(m.symbols['stock_poll'], None)
    m.allowed_exec.update({usb_hook, usb_hook + 4, gui_hook, gui_hook + 4, gui_hook + 6})
    # Intercept trampoline return at usb_hook+4 (original push.w {r4-r8, lr} -> pop {r4-r8, pc})
    # and gui_hook+4 (original push {r4-r7, lr}; sub sp, #4 -> add sp, #4; pop {r4-r7, pc}).
    m.uc.mem_write(usb_hook + 4, bytes.fromhex('bde8f081'))
    m.uc.mem_write(gui_hook + 4, bytes.fromhex('01b0f0bd'))
    # Non-realtime report in packet buffer must fall through rt_usb -> stock_usb trampoline -> usb_hook+4.
    m.uc.mem_write(0x2000e000, b'\x11\x01' + b'\x00' * 62)
    reached: list[int] = []
    from unicorn import UC_HOOK_CODE
    h = m.uc.hook_add(UC_HOOK_CODE, lambda uc, addr, sz, u: reached.append(addr), begin=usb_hook + 4, end=usb_hook + 4)
    try:
        _call_addr(m, usb_hook, 0, 0x2000e000, 64)
    finally:
        m.uc.hook_del(h)
    assert reached == [usb_hook + 4]
    # 2. Send a real A5 3B 01 HELLO directly through usb_hook (0x1cd9c) + gui_hook (0x3423c)!
    p = bytearray([0xa5, 0x3b, 0, 2, 0, 1])
    p.append(sum(p[1:]) % 256 ^ 255)
    m.uc.mem_write(0x2000e000, bytes(p).ljust(64, b'\x00'))
    m.sent.clear()
    _call_addr(m, usb_hook, 0, 0x2000e000, 64)
    _call_addr(m, gui_hook, 0)
    assert len(m.sent) == 1 and m.sent[0][5:10] == bytes([1, ord('N'), ord('S'), 2, 3]) and m.sent[0][25] == 127
    # 3. Verify init_table slot points directly to rt_init | 1.
    assert struct.unpack_from('<I', image, 0x48248 - patch.BASE)[0] == (m.symbols['rt_init'] | 1)


def test_cloud_target_independent_metadata_and_call_decoding():
    """Independently verify cloud_20260906_2047 call/init_table instruction decoding without external .bin."""
    targets = {t.name: t for t in patch.TARGETS}
    assert set(targets) == {'factory_20260906_2318', 'cloud_20260906_2047'}
    cloud = targets['cloud_20260906_2047']
    assert cloud.approved_release_sha256 == 'f3a6b3825c9b4254918a604ba888a429eaf88a40dda3ee994e2c194c0d28c86f'
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB)

    assert struct.unpack('<I', bytes.fromhex(cloud.init_table[1]))[0] == (0x2df34 | 1)
    expected_bl_targets = {
        'heap_reserve_call': (0x2649e, 0x2c7d4),
        'static_save_call': (0x11ab2, 0x17a38),
        'status_save_call': (0x335e0, 0x179f4),
        'key_gui_call': (0x1d204, 0x1d030),
    }
    for name, addr, raw_hex, _ in cloud.calls:
        exp_addr, exp_target = expected_bl_targets[name]
        assert addr == exp_addr
        ins = list(cs.disasm(bytes.fromhex(raw_hex), addr))
        assert len(ins) == 1 and ins[0].mnemonic == 'bl'
        assert int(ins[0].op_str.lstrip('#'), 16) == exp_target


def test_cloud_target_build_and_hook_entry_execution_if_present(tmp_path: Path):
    cloud_bin = REPO / 'firmware' / '.tmp' / 'cloud420.bin'
    if not cloud_bin.is_file():
        pytest.skip('cloud420.bin not present locally')
    raw = cloud_bin.read_bytes()
    target, padded = patch.check_input(raw)
    assert target.name == 'cloud_20260906_2047' and len(padded) == patch.APP_SIZE
    out = tmp_path / 'build_cloud'
    image, meta = patch.build(raw, 'release', out)
    assert hashlib.sha256(image).hexdigest() == target.approved_release_sha256 == meta['sha256']

    m = Machine('release', build_dir=out)
    assert struct.unpack_from('<I', image, 0x47f9c - patch.BASE)[0] == (m.symbols['rt_init'] | 1)
    # Execute directly from cloud usb hook site 0x1cd38 and gui_timer hook site 0x34080 (real trampolines).
    usb_hook, gui_hook = 0x1cd38, 0x34080
    m.stubs.pop(m.symbols['stock_usb'], None)
    m.stubs.pop(m.symbols['stock_poll'], None)
    m.allowed_exec.update({usb_hook, usb_hook + 4, gui_hook, gui_hook + 4, gui_hook + 6})
    m.uc.mem_write(usb_hook + 4, bytes.fromhex('bde8f081'))
    m.uc.mem_write(gui_hook + 4, bytes.fromhex('01b0f0bd'))
    m.uc.mem_write(0x20004485, b'\x05')
    p = bytearray([0xa5, 0x3b, 0, 2, 0, 1])
    p.append(sum(p[1:]) % 256 ^ 255)
    m.uc.mem_write(0x2000e000, bytes(p).ljust(64, b'\x00'))
    _call_addr(m, usb_hook, 0, 0x2000e000, 64)
    _call_addr(m, gui_hook, 0)
    hello = m.sent.pop()
    assert hello[5:10] == bytes([1, ord('N'), ord('S'), 2, 3]) and hello[25] == 127
    m.control(2)
    assert m.state().active == 1 and 0x2b068 in m.calls
    m.calls.clear()
    m.set('gui_ticks', 999)
    m.advance(60000)
    assert m.state().confirmed == 1 and 0x2df34 in m.calls


def test_patch_screen_cli_guards_and_dry_run():
    with pytest.raises(SystemExit) as exc_info:
        patch_screen.main(['--input', str(patch.BACKUP)])
    assert exc_info.value.code == 2

    rc = patch_screen.main(['--dry-run', '--backup', str(patch.BACKUP.parent)])
    assert rc == 0
    rc_restore = patch_screen.main(['--dry-run', '--restore', '--backup', str(patch.BACKUP.parent)])
    assert rc_restore == 0


def test_probe_json_discovers_primary_and_isolated_backups(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    bl, factory_bytes, cfg = _factory_boot_and_app()
    target = patch.TARGETS[0]
    primary = tmp_path / 'aula_neos75_backup'
    patch_screen.ensure_verified_backup(primary, bl, factory_bytes, cfg, target)
    # Create an isolated sibling backup and a corrupted sibling backup
    sib_ok = tmp_path / 'aula_neos75_backup_factory_20260906_2318_ae48c257_20261208_120000'
    patch_screen.ensure_verified_backup(sib_ok, bl, factory_bytes, cfg, target)
    sib_bad = tmp_path / 'aula_neos75_backup_broken'
    sib_bad.mkdir()
    (sib_bad / 'app_8000_7F000.bin').write_bytes(b'\x00' * 16)

    rc = patch_screen.main(['--probe-json', '--backup', str(primary)])
    assert rc == 0
    data = __import__('json').loads(capsys.readouterr().out)
    assert data['default_backup_dir'] == str(primary.resolve())
    by_name = {b['name']: b for b in data['backups']}
    assert by_name['aula_neos75_backup']['valid'] is True
    assert by_name[sib_ok.name]['valid'] is True
    assert by_name[sib_bad.name]['valid'] is False


def test_gui_bridge_jsonl_framing_and_prompt_roundtrip():
    import io
    import json

    raw_out = io.StringIO()
    raw_in = io.StringIO(
        json.dumps({'id': 'p1', 'action': 'confirm'}) + '\n'
        + json.dumps({'id': 'p2', 'action': 'continue'}) + '\n'
    )
    bridge = patch_screen.GuiBridge(raw_out, raw_in)
    stream = patch_screen._LogCaptureStream(bridge.emit)
    stream.write('line one\nline two\r\n')
    bridge.step(1, 6, '检查环境')
    bridge.progress('download', 42.5, '100 / 250 MB')
    ans = bridge.prompt('confirm_write', '确认', '是否继续', {'sectors': 69})
    assert ans == 'confirm'
    # confirm_before_write strictly rejects `continue` (only accepts `confirm`)!
    prev_gui = patch_screen._GUI
    patch_screen._GUI = bridge
    try:
        assert patch_screen.confirm_before_write('确认写入？', assume_yes=False) is False
    finally:
        patch_screen._GUI = prev_gui
    # EOF returns cancel safely
    assert bridge.prompt('zadig', '驱动', '安装') == 'cancel'

    events = [json.loads(line) for line in raw_out.getvalue().splitlines() if line.strip()]
    assert [e['type'] for e in events] == ['log', 'log', 'step', 'progress', 'prompt', 'prompt', 'prompt']
    assert events[0]['text'] == 'line one' and events[1]['text'] == 'line two'
    assert events[3]['percent'] == 42.5

    # Broken stdout pipe must degrade silently to no-ops and NEVER raise during flashing/rollback!
    class BrokenPipeOut:
        def write(self, s):
            raise BrokenPipeError('parent GUI closed pipe')
        def flush(self):
            raise BrokenPipeError('parent GUI closed pipe')

    broken_bridge = patch_screen.GuiBridge(BrokenPipeOut(), io.StringIO(''))
    broken_bridge.emit({'type': 'log', 'text': 'sector written'})
    broken_bridge.progress('flash', 50.0, 'halfway')
    assert broken_bridge._broken is True


def test_safe_extract_zip_rejects_path_traversal(tmp_path: Path):
    import zipfile

    zpath = tmp_path / 'evil.zip'
    with zipfile.ZipFile(zpath, 'w') as zf:
        zf.writestr('../escape.txt', 'boom')
    with zipfile.ZipFile(zpath, 'r') as zf:
        with pytest.raises(ValueError, match='越界'):
            patch_screen._safe_extract_zip(zf, tmp_path / 'out')


def test_toolchain_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_tc = tmp_path / 'custom_tc'
    (fake_tc / 'bin').mkdir(parents=True)
    for exe in ('arm-none-eabi-gcc.exe', 'arm-none-eabi-nm.exe', 'arm-none-eabi-objcopy.exe'):
        (fake_tc / 'bin' / exe).write_bytes(b'stub')
    monkeypatch.setenv('NEOS75_TOOLCHAIN', str(fake_tc))
    assert patch.toolchain_dir() == fake_tc.resolve()
    assert patch.compiler() == (fake_tc / 'bin' / 'arm-none-eabi-gcc.exe').resolve()

