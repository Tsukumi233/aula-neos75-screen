"""Build deterministic patches for supported stock firmware builds, without USB access."""
from __future__ import annotations
import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess

ROOT = Path(__file__).resolve().parent
# The stock-firmware backup of this keyboard: the folder in NEOS75_BACKUP, else ~/Tools/aula_neos75_backup.
BACKUP = Path(os.environ.get('NEOS75_BACKUP') or Path.home() / 'Tools' / 'aula_neos75_backup') / 'app_8000_7F000.bin'
BASE, APP_SIZE, CODE = 0x8000, 0x77000, 0x4ab00


@dataclass(frozen=True)
class Target:
    name: str
    build_string: str
    sha256: str                # full 0x77000 app-region dump SHA-256
    raw_sha256: str | None     # optional raw unpadded DFU file SHA-256
    content_end: int
    hooks: tuple[tuple[str, int, str, str, str], ...]
    init_table: tuple[int, str]
    calls: tuple[tuple[str, int, str, str], ...]
    addrs: dict[str, int]


TARGETS: tuple[Target, ...] = (
    Target(
        name='factory_20260906_2318',
        build_string='V1.0.3 Sep  6 2026 23:18:16',
        sha256='66679ff2cb06ab5a5e47673f679e14e68bf2082fb6401b3808ca58d7f2e1a40c',
        raw_sha256=None,
        content_end=0x4aacc,
        hooks=(
            ('ba', 0x31e6c, 'b0b582b0', 'rt_ba', 'stock_ba'),
            ('usb', 0x1cd9c, '2de9f041', 'rt_usb', 'stock_usb'),
            ('gui_timer', 0x3423c, 'f0b581b0', 'rt_gui', 'stock_poll'),
            ('static_image', 0x11914, '2de9f041', 'rt_static', 'stock_static'),
            ('animation', 0x338bc, '2de9f047', 'rt_anim', 'stock_anim'),
            ('resource_jpeg', 0x3230c, '2de9f04f', 'rt_resource', 'stock_resource'),
            ('page_switch', 0x3c128, '2de9f047', 'rt_page', 'stock_page'),
        ),
        init_table=(0x48248, '11e00200'),
        calls=(
            ('heap_reserve_call', 0x26552, '06f09bf9', 'rt_heap'),
            ('static_save_call', 0x11ab2, '05f0b3ff', 'rt_static_save'),
            ('status_save_call', 0x3379c, 'e4f71cf9', 'rt_status_save'),
            ('key_gui_call', 0x1d268, 'fff714ff', 'rt_key'),
        ),
        addrs={
            'ADDR_RX': 0x800d4200,
            'ADDR_RGB_BASE': 0x800fe604,
            'ADDR_TICKS': 0x20003a54,
            'ADDR_UPLOAD_BUSY1': 0x20004758,
            'ADDR_UPLOAD_BUSY2': 0x20004768,
            'ADDR_CUR_PAGE': 0x200044ad,
            'ADDR_PAGE_BUSY': 0x200044ae,
            'ADDR_RES_COOKIE': 0x2000bd94,
            'ADDR_GUI_CTX': 0x2000349c,
            'ADDR_PAGE_GATE': 0x2000bf77,
            'ADDR_STATUS_SAVE_BUF': 0x2000466d,
            'ADDR_KB_TELEMETRY': 0x20004660,
            'ADDR_JPEG_DONE': 0x20003662,
            'FN_HEAP_INIT': 0x2c88c,
            'FN_LV_OBJ_CREATE': 0x26dd4,
            'FN_LV_OBJ_SET_SIZE': 0x2a770,
            'FN_LV_CLEAR_INSETS': 0x2aa60,
            'FN_LV_SET_SCROLLBAR': 0x2a744,
            'FN_LV_SET_BG_OPA': 0x2a9d4,
            'FN_LV_SET_BG_COLOR': 0x2a9b4,
            'FN_LV_SET_BG_GRAD': 0x2a9c4,
            'FN_LV_IMG_CREATE': 0x2412c,
            'FN_LV_OBJ_SET_POS': 0x2a6e8,
            'FN_LV_OBJ_ADD_FLAG': 0x26798,
            'FN_LV_OBJ_CLEAR_FLAG': 0x26cb8,
            'FN_LV_SCR_ACT': 0x2b114,
            'FN_LV_SCR_LOAD': 0x2b120,
            'FN_LV_OBJ_INVAL': 0x29558,
            'FN_LV_OBJ_INVAL_AREA': 0x295a4,
            'FN_LV_CACHE_INVAL': 0x23fa0,
            'FN_CLOSE_COOKIE': 0x235d4,
            'FN_LV_IMG_SET_SRC': 0x24e78,
            'FN_STOP_ANIM1': 0x33f64,
            'FN_STOP_ANIM2': 0x33f80,
            'FN_STOP_ANIM3': 0x33f88,
            'FN_STOCK_KEY': 0x1d094,
            'FN_STATIC_SAVE': 0x17a1c,
            'FN_STATUS_SAVE': 0x179d8,
            'FN_KEY_PUSH': 0x1cd4c,
            'FN_JPEG_DECODE': 0x1cb88,
            'FN_USB_SEND': 0x32034,
            'FN_TRIAL_CONFIRM': 0x2e010,
            'FN_POLL_ACTIVE': 0x33fa4,
        },
    ),
    Target(
        name='cloud_20260906_2047',
        build_string='V1.0.3 Sep  6 2026 20:47:09',
        sha256='74f2fa47a76206526ade19dc66c398fa18dbfecf779c008b4470cf63706a726b',
        raw_sha256='0deb0afce2e5846e2b90336d331361eb70c089a4ea95ca783be70b17c82f8cc0',
        content_end=0x4a7d0,
        hooks=(
            ('ba', 0x31cc0, 'b0b582b0', 'rt_ba', 'stock_ba'),
            ('usb', 0x1cd38, '2de9f041', 'rt_usb', 'stock_usb'),
            ('gui_timer', 0x34080, 'f0b581b0', 'rt_gui', 'stock_poll'),
            ('static_image', 0x1191c, '2de9f041', 'rt_static', 'stock_static'),
            ('animation', 0x33700, '2de9f047', 'rt_anim', 'stock_anim'),
            ('resource_jpeg', 0x32168, '2de9f04f', 'rt_resource', 'stock_resource'),
            ('page_switch', 0x3beb0, '2de9f047', 'rt_page', 'stock_page'),
        ),
        init_table=(0x47f9c, '35df0200'),
        calls=(
            ('heap_reserve_call', 0x2649e, '06f099f9', 'rt_heap'),
            ('static_save_call', 0x11ab2, '05f0c1ff', 'rt_static_save'),
            ('status_save_call', 0x335e0, 'e4f708fa', 'rt_status_save'),
            ('key_gui_call', 0x1d204, 'fff714ff', 'rt_key'),
        ),
        addrs={
            'ADDR_RX': 0x800d4200,
            'ADDR_RGB_BASE': 0x800fe604,
            'ADDR_TICKS': 0x20003a2c,
            'ADDR_UPLOAD_BUSY1': 0x20004730,
            'ADDR_UPLOAD_BUSY2': 0x20004740,
            'ADDR_CUR_PAGE': 0x20004485,
            'ADDR_PAGE_BUSY': 0x20004486,
            'ADDR_RES_COOKIE': 0x2000bd6c,
            'ADDR_GUI_CTX': 0x20003478,
            'ADDR_PAGE_GATE': 0x2000bf4f,
            'ADDR_STATUS_SAVE_BUF': 0x20004645,
            'ADDR_KB_TELEMETRY': 0x20004638,
            'ADDR_JPEG_DONE': 0x2000363e,
            'FN_HEAP_INIT': 0x2c7d4,
            'FN_LV_OBJ_CREATE': 0x26d18,
            'FN_LV_OBJ_SET_SIZE': 0x2a6b4,
            'FN_LV_CLEAR_INSETS': 0x2a9a4,
            'FN_LV_SET_SCROLLBAR': 0x2a688,
            'FN_LV_SET_BG_OPA': 0x2a918,
            'FN_LV_SET_BG_COLOR': 0x2a8f8,
            'FN_LV_SET_BG_GRAD': 0x2a908,
            'FN_LV_IMG_CREATE': 0x24078,
            'FN_LV_OBJ_SET_POS': 0x2a62c,
            'FN_LV_OBJ_ADD_FLAG': 0x266e4,
            'FN_LV_OBJ_CLEAR_FLAG': 0x26bfc,
            'FN_LV_SCR_ACT': 0x2b05c,
            'FN_LV_SCR_LOAD': 0x2b068,
            'FN_LV_OBJ_INVAL': 0x2949c,
            'FN_LV_OBJ_INVAL_AREA': 0x294e8,
            'FN_LV_CACHE_INVAL': 0x23eec,
            'FN_CLOSE_COOKIE': 0x2351c,
            'FN_LV_IMG_SET_SRC': 0x24dc4,
            'FN_STOP_ANIM1': 0x33da8,
            'FN_STOP_ANIM2': 0x33dc4,
            'FN_STOP_ANIM3': 0x33dcc,
            'FN_STOCK_KEY': 0x1d030,
            'FN_STATIC_SAVE': 0x17a38,
            'FN_STATUS_SAVE': 0x179f4,
            'FN_KEY_PUSH': 0x1cce8,
            'FN_JPEG_DECODE': 0x1cb24,
            'FN_USB_SEND': 0x31e88,
            'FN_TRIAL_CONFIRM': 0x2df34,
            'FN_POLL_ACTIVE': 0x33de8,
        },
    ),
)

# Backwards-compatible aliases for the original factory target.
SHA256 = TARGETS[0].sha256
CONTENT_END = TARGETS[0].content_end
HOOKS = TARGETS[0].hooks
SUPPORTED_SHAS = {t.sha256: t for t in TARGETS}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def detect_target(data: bytes) -> tuple[Target, bytes]:
    """Identify which supported stock firmware `data` is (full 0x77000 dump or raw DFU image).
    Returns `(target, padded_0x77000_bytes)`; raises ValueError for any unknown image."""
    h = digest(data)
    for i, t in enumerate(TARGETS):
        expected_sha = SHA256 if i == 0 else t.sha256
        if len(data) == APP_SIZE and h == expected_sha:
            return t, data
        if t.raw_sha256 and len(data) == t.content_end - BASE and h == t.raw_sha256:
            padded = data + b'\xff' * (APP_SIZE - len(data))
            require(digest(padded) == t.sha256, f'Padded SHA-256 mismatch for {t.name}')
            return t, padded
    supported = ', '.join(f'{t.name} ({t.build_string}, {t.sha256[:12]})' for t in TARGETS)
    raise ValueError(f'Installed backup SHA-256 mismatch: {h} (len {len(data)}); supported: {supported}')


def check_input(data) -> tuple[Target, bytes]:
    target, padded = detect_target(data)
    require(all(x == 255 for x in padded[target.content_end-BASE:]), 'Unexpected data after installed image')
    for name, address, expected, *_ in target.hooks:
        check_bytes(padded, address, bytes.fromhex(expected), name)
    check_bytes(padded, target.init_table[0], bytes.fromhex(target.init_table[1]), 'init_table')
    for name, address, expected, _ in target.calls:
        check_bytes(padded, address, bytes.fromhex(expected), name)
    return target, padded


def check_bytes(data, address, expected, name):
    got = data[address-BASE:address-BASE+len(expected)]
    require(got == expected, f'{name} original bytes mismatch at 0x{address:x}: {got.hex()} != {expected.hex()}')


def branch(source, target, link=False):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB, KS_MODE_LITTLE_ENDIAN
    op = 'bl' if link else 'b.w'
    encoded, _ = Ks(KS_ARCH_ARM, KS_MODE_THUMB | KS_MODE_LITTLE_ENDIAN).asm(f'{op} #{target & ~1}', source)
    require(len(encoded) == 4, 'Hook branch must be four bytes')
    return bytes(encoded)


def compiler():
    path = ROOT / 'toolchain/bin/arm-none-eabi-gcc.exe'
    require(path.is_file(), 'Extract official Arm GNU 14.3.Rel1 toolchain under firmware/toolchain')
    return path


def _write_target_header(target: Target, outdir: Path) -> Path:
    lines = [f'/* Auto-generated by make_patch.py for {target.name} ({target.build_string}). */']
    for key, val in target.addrs.items():
        lines.append(f'#define {key} 0x{val:08x}u')
    header = outdir / 'target_addrs.h'
    header.write_text('\n'.join(lines) + '\n', encoding='ascii')
    return header


def build(data, variant, outdir):
    target, padded = check_input(data)
    require(variant in ('dev', 'release'), 'Unknown variant')
    outdir.mkdir(parents=True, exist_ok=True)
    gcc = compiler()
    env = dict(os.environ, TEMP=str(ROOT/'.tmp'), TMP=str(ROOT/'.tmp'), SOURCE_DATE_EPOCH='0')
    (ROOT/'.tmp').mkdir(exist_ok=True)
    _write_target_header(target, outdir)
    # Generate trampoline symbols before linking; all code is after the suffix.
    asm = ['.syntax unified', '.thumb', '.section .text.trampolines,"ax",%progbits', '.balign 4']
    for _, address, expected, _, symbol in target.hooks:
        asm += [f'.global {symbol}', '.thumb_func', f'{symbol}:',
                '.byte ' + ','.join('0x'+expected[i:i+2] for i in range(0, len(expected), 2)),
                'ldr.w pc, 1f', '.balign 4', f'1: .word 0x{address+5:x}']
    tramp = outdir / 'trampolines.S'
    tramp.write_text('\n'.join(asm)+'\n', encoding='ascii')
    elf = outdir / f'rt_{variant}.elf'
    command = [str(gcc), '-mcpu=cortex-m3', '-mthumb', '-Os', '-g0', '-ffreestanding',
               '-fno-builtin', '-fno-common', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
               '-fno-stack-protector', '-fstack-usage', '-Wall', '-Wextra', '-Werror',
               '-I', str(outdir),
               '-nostdlib', '-Wl,--build-id=none', '-Wl,-T,runtime.ld',
               '-Wl,-Map,'+str(outdir/f'rt_{variant}.map'),
               '-o', str(elf), 'runtime.c', str(tramp)]
    if variant == 'release':
        command.insert(1, '-DRELEASE=1')
    subprocess.run(command, cwd=ROOT, env=env, check=True, capture_output=True)
    raw_symbols = subprocess.check_output([str(gcc.parent/'arm-none-eabi-nm.exe'), '-n', str(elf)], text=True)
    symbols = {parts[2]: int(parts[0], 16) for line in raw_symbols.splitlines()
               if len(parts := line.split()) == 3 and parts[1].upper() in ('T', 'B', 'R')}
    binary = outdir / f'rt_{variant}_code.bin'
    subprocess.run([str(gcc.parent/'arm-none-eabi-objcopy.exe'), '-O', 'binary',
                    '-j', '.text', str(elf), str(binary)], check=True, capture_output=True)
    code = binary.read_bytes()
    require(CODE + len(code) <= 0x7f000, 'Patch exceeds app region')
    image = bytearray(padded[:CODE-BASE] + code)
    changes = []

    def patch(name, address, expected, new):
        check_bytes(image, address, expected, name)
        require(len(expected) == len(new), 'Hook cannot move existing addresses')
        image[address-BASE:address-BASE+len(new)] = new
        changes.append(dict(name=name, address=f'0x{address:08x}', original=expected.hex(), new=new.hex()))

    for name, address, expected, fn_name, _ in target.hooks:
        patch(name, address, bytes.fromhex(expected), branch(address, symbols[fn_name]))
    patch('init_table', target.init_table[0], bytes.fromhex(target.init_table[1]),
          struct.pack('<I', symbols['rt_init'] | 1))
    for name, address, expected, fn_name in target.calls:
        patch(name, address, bytes.fromhex(expected), branch(address, symbols[fn_name], True))
    product = outdir / f'neos75_rt_{variant}.bin'
    product.write_bytes(image)
    # Every changed byte has its absolute address, source byte and result byte.
    diff = outdir / f'neos75_rt_{variant}.diff.tsv'
    with diff.open('w', encoding='ascii', newline='\n') as f:
        f.write('address\toffset\toriginal\tpatched\n')
        for offset, new in enumerate(image):
            if padded[offset] != new:
                f.write(f'{BASE+offset:08X}\t{offset:06X}\t{padded[offset]:02X}\t{new:02X}\n')
    metadata = dict(variant=variant, target=target.name, build_string=target.build_string,
                    proto_version=2, patch_version=3,
                    sha256=digest(image), input_sha256=target.sha256, bytes=len(image),
                    appended_start=f'0x{CODE:08x}', appended_bytes=len(code), hooks=changes,
                    addrs={k: f'0x{v:08x}' for k, v in target.addrs.items()},
                    symbols={k: f'0x{v:08x}' for k, v in symbols.items()},
                    qualification='OFFLINE EXPERIMENTAL; NOT HARDWARE VALIDATED')
    (outdir / f'neos75_rt_{variant}.json').write_text(json.dumps(metadata, indent=2)+'\n', encoding='utf-8')
    (outdir / f'neos75_rt_{variant}.sha256').write_text(f'{digest(image)}  {product.name}\n', encoding='ascii')
    return bytes(image), metadata


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', type=Path, default=BACKUP)
    p.add_argument('--output', type=Path, default=ROOT/'build')
    p.add_argument('--variant', choices=['dev', 'release', 'both'], default='both')
    args = p.parse_args()
    data = args.input.read_bytes()
    target, padded = check_input(data)
    print(f'target: {target.name} ({target.build_string})')
    variants = ('dev', 'release') if args.variant == 'both' else (args.variant,)
    for variant in variants:
        try:
            _, meta = build(padded, variant, args.output.resolve())
        except subprocess.CalledProcessError as e:
            raise SystemExit(e.stderr.decode() if isinstance(e.stderr, bytes) else e.stderr) from e
        print(f'{variant}: {meta["sha256"]} ({meta["bytes"]} bytes)')


if __name__ == '__main__':
    main()
