from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from conftest import gradient, noise
from neos75screen import imaging


def _jpeg(img: Image.Image, **options: object) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", **options)
    return buf.getvalue()


def _markers(data: bytes) -> list[int]:
    return [marker for marker, _, _ in imaging._segments(data)]


@pytest.mark.parametrize("fit", ["contain", "cover", "stretch"])
def test_fit_produces_exact_size(fit: imaging.Fit) -> None:
    out = imaging.fit_image(gradient((400, 200)), (320, 320), fit)
    assert out.size == (320, 320) and out.mode == "RGB"


def test_contain_letterboxes_and_cover_fills() -> None:
    white = Image.new("RGB", (400, 200), "white")
    contained = imaging.fit_image(white, (320, 320), "contain")
    assert contained.getpixel((160, 5)) == (0, 0, 0) and contained.getpixel((160, 160)) == (255, 255, 255)
    covered = imaging.fit_image(white, (320, 320), "cover")
    assert covered.getpixel((160, 5)) == (255, 255, 255)
    with pytest.raises(ValueError):
        imaging.fit_image(white, (320, 320), "zoom")  # type: ignore[arg-type]


def test_transparency_is_flattened_on_black() -> None:
    out = imaging.fit_image(Image.new("RGBA", (10, 10), (255, 0, 0, 0)), (10, 10), "stretch")
    assert out.getpixel((5, 5)) == (0, 0, 0)


def test_load_image_sources(tmp_path: Path) -> None:
    array = np.zeros((20, 30, 3), dtype=np.uint8)
    assert imaging.load_image(array).size == (30, 20)
    path = tmp_path / "x.png"
    gradient((16, 8)).save(path)
    assert imaging.load_image(path).size == (16, 8)
    assert imaging.load_image(str(path)).size == (16, 8)
    with pytest.raises(TypeError):
        imaging.load_image(42)


def test_prepare_image_rounds_to_even() -> None:
    assert imaging.prepare_image(gradient((50, 50)), (321, 319)).size == (320, 318)


@pytest.mark.parametrize("subsampling", ["4:4:4", "4:2:2", "4:2:0"])
def test_encode_jpeg_is_baseline_with_requested_subsampling(subsampling: imaging.Subsampling) -> None:
    data = imaging.encode_jpeg(gradient(), 80, subsampling)
    info = imaging.inspect_jpeg(data)
    assert (info.width, info.height, info.subsampling) == (320, 320, subsampling)
    assert 0xE0 in _markers(data)


def test_encode_jpeg_rejects_odd_size() -> None:
    with pytest.raises(ValueError):
        imaging.encode_jpeg(gradient((321, 320)))


def test_quality_search_fits_max_bytes() -> None:
    img = noise()
    full = imaging.encode_jpeg(img, 90)
    limited = imaging.encode_jpeg(img, 90, max_bytes=len(full) // 2)
    assert len(limited) <= len(full) // 2
    assert len(imaging.encode_jpeg(img, 90, max_bytes=len(limited))) == len(limited)
    with pytest.raises(ValueError):
        imaging.encode_jpeg(img, 90, max_bytes=500)


def test_strip_app_segments_keeps_app0_only() -> None:
    exif = Image.Exif()
    exif[0x010F] = "camera"
    data = _jpeg(gradient((32, 32)), exif=exif.tobytes(), icc_profile=b"\x00" * 64)
    assert 0xE1 in _markers(data) and 0xE2 in _markers(data)
    stripped = imaging.strip_app_segments(data)
    assert [m for m in _markers(stripped) if 0xE0 <= m <= 0xEF] == [0xE0]
    assert Image.open(io.BytesIO(stripped)).size == (32, 32)


def test_inspect_rejects_unsupported_jpegs() -> None:
    with pytest.raises(ValueError, match="baseline"):
        imaging.inspect_jpeg(_jpeg(gradient((32, 32)), progressive=True))
    with pytest.raises(ValueError, match="components"):
        imaging.inspect_jpeg(_jpeg(gradient((32, 32)).convert("L")))
    with pytest.raises(ValueError):
        imaging.inspect_jpeg(b"not a jpeg")
    with pytest.raises(ValueError):
        imaging.inspect_jpeg(b"\xff\xd8\xff\xd9")


def test_rgb565_known_values_and_paths_agree() -> None:
    img = Image.frombytes("RGB", (3, 1), bytes([255, 0, 0, 0, 255, 0, 0, 0, 255]))
    assert imaging.to_rgb565(img) == bytes([0x00, 0xF8, 0xE0, 0x07, 0x1F, 0x00])
    big = noise((64, 32))
    assert imaging.to_rgb565(big) == imaging._rgb565_pure(big.tobytes())


def _dc_tables(data: bytes) -> dict[int, tuple[list[int], list[int]]]:
    tables: dict[int, tuple[list[int], list[int]]] = {}
    for marker, start, end in imaging._segments(data):
        if marker != 0xC4:
            continue
        body = data[start + 4:end]
        k = 0
        while k + 17 <= len(body):
            tid = body[k]
            counts = list(body[k + 1:k + 17])
            total = sum(counts)
            syms = list(body[k + 17:k + 17 + total])
            if (tid & 0xF0) == 0:
                tables[tid] = (counts, syms)
            k += 17 + total
    return tables


def test_ensure_min_dc_huffman_patches_single_symbol_dc_tables_losslessly() -> None:
    # A 16x16 solid green block yields a 1-symbol chroma DC table (0x01: total=1, syms=[0x07]) under optimize=True.
    raw = _jpeg(Image.new("RGB", (16, 16), (0, 255, 0)), quality=80, subsampling="4:2:0", optimize=True)
    raw_dc = _dc_tables(raw)
    assert any(sum(counts) == 1 for counts, _ in raw_dc.values())

    fixed = imaging.ensure_min_dc_huffman(raw)
    assert len(fixed) == len(raw) + sum(1 for counts, _ in raw_dc.values() if sum(counts) == 1)
    for counts, syms in _dc_tables(fixed).values():
        assert len(syms) >= 2 and len(set(syms)) == len(syms) and all(s <= 11 for s in syms)
        # Verify strict JPEG / firmware rt_jpeg() prefix-slot constraint (no all-1s codeword).
        slots = 1
        for count in counts:
            slots *= 2
            assert count < slots
            slots -= count
    assert Image.open(io.BytesIO(fixed)).tobytes() == Image.open(io.BytesIO(raw)).tobytes()

    # Standard Annex K tables (optimize=False) are untouched (fast path returns the same object).
    standard = _jpeg(Image.new("RGB", (16, 16), (0, 255, 0)), quality=80, subsampling="4:2:0", optimize=False)
    assert imaging.ensure_min_dc_huffman(standard) is standard
    # Idempotence and exact SOS-to-EOI scan byte preservation.
    assert imaging.ensure_min_dc_huffman(fixed) is fixed
    sos_raw = raw[raw.index(b"\xff\xda"):]
    sos_fixed = fixed[fixed.index(b"\xff\xda"):]
    assert sos_fixed == sos_raw

    # encode_jpeg(..., optimize=True) automatically protects every DC table and honors exact max_bytes.
    solid = Image.new("RGB", (16, 16), (0, 255, 0))
    encoded = imaging.encode_jpeg(solid, quality=80, optimize=True)
    assert all(len(syms) >= 2 for _, syms in _dc_tables(encoded).values())
    exact = imaging.encode_jpeg(solid, quality=80, optimize=True, max_bytes=len(encoded))
    assert len(exact) <= len(encoded) and all(len(syms) >= 2 for _, syms in _dc_tables(exact).values())
    with pytest.raises(ValueError, match="cannot fit"):
        imaging.encode_jpeg(solid, quality=80, optimize=True, max_bytes=len(encoded) - 200)


def test_ensure_min_dc_huffman_combined_dht_len16_and_malformed() -> None:
    import struct

    def _tbl(tid: int, counts: list[int], syms: list[int]) -> bytes:
        assert len(counts) == 16 and sum(counts) == len(syms)
        return bytes([tid, *counts, *syms])

    # Single combined DHT segment with 1-symbol DC0 (L=16, sym=0), 1-symbol DC1 (L=1, sym=7),
    # 1-symbol AC0 (must stay untouched), and 2-symbol AC1 (must stay untouched).
    dc0 = _tbl(0x00, [0] * 15 + [1], [0x00])
    dc1 = _tbl(0x01, [1] + [0] * 15, [0x07])
    ac0 = _tbl(0x10, [1] + [0] * 15, [0x00])
    ac1 = _tbl(0x11, [1, 1] + [0] * 14, [0x00, 0x01])
    body = dc0 + dc1 + ac0 + ac1
    sos_tail = b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\xaa\x55\xff\xd9"
    jpeg = b"\xff\xd8\xff\xc4" + struct.pack(">H", len(body) + 2) + body + sos_tail

    fixed = imaging.ensure_min_dc_huffman(jpeg)
    assert len(fixed) == len(jpeg) + 2
    assert fixed.endswith(sos_tail)
    assert imaging.ensure_min_dc_huffman(fixed) is fixed
    dc = _dc_tables(fixed)
    assert dc[0x00] == ([0] * 15 + [2], [0x00, 0x01])
    assert dc[0x01] == ([1, 1] + [0] * 14, [0x07, 0x00])
    # AC tables remain untouched (AC0 still has 1 symbol, AC1 still has 2).
    dht_body = fixed[6:6 + struct.unpack(">H", fixed[4:6])[0] - 2]
    k = 0
    ac_counts: dict[int, int] = {}
    while k < len(dht_body):
        tid = dht_body[k]
        total = sum(dht_body[k + 1:k + 17])
        if tid & 0xF0:
            ac_counts[tid] = total
        k += 17 + total
    assert ac_counts == {0x10: 1, 0x11: 2}

    # Malformed DHT segments raise ValueError instead of silently passing broken tables.
    with pytest.raises(ValueError, match="empty DHT"):
        imaging.ensure_min_dc_huffman(b"\xff\xd8\xff\xc4\x00\x02\xff\xd9")
    with pytest.raises(ValueError, match="truncated DHT table header"):
        imaging.ensure_min_dc_huffman(b"\xff\xd8\xff\xc4\x00\x0a" + b"\x00" * 8 + b"\xff\xd9")
    with pytest.raises(ValueError, match="truncated DHT symbol list"):
        bad_tbl = bytes([0x00, 2] + [0] * 15 + [0x07])  # claims 2 symbols, only 1 present
        imaging.ensure_min_dc_huffman(b"\xff\xd8\xff\xc4" + struct.pack(">H", len(bad_tbl) + 2) + bad_tbl + b"\xff\xd9")
    with pytest.raises(ValueError, match="empty DC Huffman table"):
        zero_dc = bytes([0x01] + [0] * 16)  # complete 17-byte header, 0 symbols
        imaging.ensure_min_dc_huffman(b"\xff\xd8\xff\xc4" + struct.pack(">H", len(zero_dc) + 2) + zero_dc + b"\xff\xd9")
