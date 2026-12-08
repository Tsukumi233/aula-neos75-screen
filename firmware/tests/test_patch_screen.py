"""Offline tests for dual-target firmware support and tools/patch_screen.py."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'tools'))

import make_patch as patch  # noqa: E402
import patch_screen  # noqa: E402
from emulator import Machine  # noqa: E402


def test_resolve_stock_source_detects_stock_and_falls_back_to_backup(tmp_path: Path):
    factory_bytes = patch.BACKUP.read_bytes()
    target, padded, is_stock = patch_screen.resolve_stock_source(factory_bytes, tmp_path)
    assert target.name == 'factory_20260906_2318' and is_stock is True and padded == factory_bytes

    # Simulate an already-patched device (SHA does not match stock), with saved stock backup on disk
    patched_like = bytearray(factory_bytes)
    patched_like[0x100] ^= 0xFF
    with pytest.raises(ValueError, match='无法识别'):
        patch_screen.resolve_stock_source(bytes(patched_like), tmp_path)

    saved = patch_screen.save_permanent_backup(tmp_path, b'\xaa' * 0x8000, factory_bytes, b'\xbb' * 0x1000, target)
    assert saved is True
    # Permanent backup is never overwritten on subsequent runs
    assert patch_screen.save_permanent_backup(tmp_path, b'\x00' * 0x8000, b'\x00' * len(factory_bytes),
                                              b'\x00' * 0x1000, target) is False
    assert (tmp_path / 'bootloader_0000_8000.bin').read_bytes() == b'\xaa' * 0x8000

    # Now resolving an already-patched device falls back cleanly to the permanent stock backup
    target2, padded2, is_stock2 = patch_screen.resolve_stock_source(bytes(patched_like), tmp_path)
    assert target2.name == 'factory_20260906_2318' and is_stock2 is False and padded2 == factory_bytes


def test_cloud_target_registered_and_validates_if_present(tmp_path: Path):
    names = [t.name for t in patch.TARGETS]
    assert names == ['factory_20260906_2318', 'cloud_20260906_2047']
    cloud_bin = REPO / 'firmware' / '.tmp' / 'cloud420.bin'
    if not cloud_bin.is_file():
        pytest.skip('cloud420.bin not present locally')
    raw = cloud_bin.read_bytes()
    target, padded = patch.check_input(raw)
    assert target.name == 'cloud_20260906_2047' and len(padded) == patch.APP_SIZE
    out = tmp_path / 'build_cloud'
    for variant in ('dev', 'release'):
        image, meta = patch.build(raw, variant, out)
        assert meta['target'] == 'cloud_20260906_2047'
        assert hashlib.sha256(image).hexdigest() == meta['sha256']
    m = Machine('dev', build_dir=out)
    m.control(1)
    hello = m.sent.pop()
    assert hello[5:10] == bytes([1, ord('N'), ord('S'), 2, 3]) and hello[25] == 127
    m.uc.mem_write(m.addrs['ADDR_CUR_PAGE'], b'\x05')
    m.control(2)
    assert m.state().active == 1 and m.addrs['FN_LV_SCR_LOAD'] in m.calls
    mr = Machine('release', build_dir=out)
    mr.gui()
    mr.calls.clear()
    mr.set('gui_ticks', 999)
    mr.advance(60000)
    assert mr.state().confirmed == 1 and mr.addrs['FN_TRIAL_CONFIRM'] in mr.calls


def test_patch_screen_dry_run_exits_zero(tmp_path: Path):
    rc = patch_screen.main(['--dry-run', '--backup', str(patch.BACKUP.parent)])
    assert rc == 0
    rc_restore = patch_screen.main(['--dry-run', '--restore', '--backup', str(patch.BACKUP.parent)])
    assert rc_restore == 0
