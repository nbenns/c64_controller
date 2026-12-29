#!/usr/bin/env python3
"""Cross-language protocol & C64 memory-map consistency checker.

Verifies:
  1. C64_CHUNK_* in host/c/include/c64_streamer.h, CHUNK_* in host/streamer.py,
     and docs/PROTOCOL.md chunk table all agree exactly.
  2. All ZP_* equates in c64/engine.dbg are unique (no overlap), in $02-$FF,
     and do not touch the reserved free range $FB-$FE.
  3. Fixed engine RAM buffers ($C000-$CCFF) do not overlap each other or $D000 I/O,
     and c64/engine.prg ends strictly below Demo Screen Buffer A ($3000).
"""

import os
import re
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, PROJECT_ROOT)

from tools.test_uci_prg import load_symbols

C_HEADER = os.path.join(PROJECT_ROOT, "host", "c", "include", "c64_streamer.h")
PY_PROTOCOL = os.path.join(PROJECT_ROOT, "host", "python", "protocol.py")
PROTOCOL_MD = os.path.join(PROJECT_ROOT, "docs", "PROTOCOL.md")
MEMORY_MAP_MD = os.path.join(PROJECT_ROOT, "docs", "MEMORY_MAP.md")
PRG_PATH = os.path.join(PROJECT_ROOT, "c64", "engine.prg")


def parse_memory_map_md(path: str) -> list[tuple[int, int, str]]:
    """Parse ``| `$START`–`$END` | ... | purpose |`` rows from docs/MEMORY_MAP.md."""
    pat = re.compile(r"^\|\s*`\$([0-9A-Fa-f]+)`[–-]`\$([0-9A-Fa-f]+)`\s*\|[^|]*\|\s*([^|]+)\|")
    out: list[tuple[int, int, str]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            m = pat.match(line)
            if m:
                out.append((int(m.group(1), 16), int(m.group(2), 16), m.group(3).strip()))
    return out


def check_docs_and_host_addresses(sym: dict[str, int]) -> list[str]:
    """Assert zp.inc buffers and host Python address constants match docs/MEMORY_MAP.md."""
    errs: list[str] = []
    doc_rows = parse_memory_map_md(MEMORY_MAP_MD)
    by_start = {start: (end, desc) for start, end, desc in doc_rows}

    expected_doc_buffers = {
        "SID_RING_BUF": (sym["SID_RING_BUF"], sym["SID_RING_BUF"] + 0xFF),
        "RASTER_BACK": (sym["RASTER_BACK"], sym["RASTER_BACK"] + 0xFF),
        "RASTER_FRONT": (sym["RASTER_FRONT"], sym["RASTER_FRONT"] + 0xFF),
        "RESP_BUF": (sym["RESP_BUF"], sym["RESP_BUF"] + 0x1FF),
        "STAT_BUF": (sym["STAT_BUF"], sym["STAT_BUF"] + 0x1F),
        "CMD_BUF": (sym["CMD_BUF"], sym["CMD_BUF"] + 0x1F),
        "SPR_BACK": (sym["SPR_BACK"], sym["SPR_BACK"] + 0xFF),
        "SPR_FRONT": (sym["SPR_FRONT"], sym["SPR_FRONT"] + 0xFF),
        "DIGI_RING": (sym["DIGI_RING_START"] << 8, (sym["DIGI_RING_END"] << 8) - 1),
    }
    for name, (start, end) in expected_doc_buffers.items():
        if start not in by_start:
            errs.append(f"Buffer {name} start ${start:04X} missing from docs/MEMORY_MAP.md")
        elif by_start[start][0] != end:
            errs.append(
                f"Buffer {name} end mismatch: code=${start:04X}–${end:04X}, "
                f"docs=${start:04X}–${by_start[start][0]:04X}"
            )

    # Verify host Python video/demo/sprite constants match the documented memory layout
    from host.python import bitmap, demo, protocol, video_codec

    host_checks = [
        ("bitmap.BITMAP_BANKS[0]", bitmap.BITMAP_BANKS[0], (1, 0x4000, 0x6000)),
        ("bitmap.BITMAP_BANKS[1]", bitmap.BITMAP_BANKS[1], (2, 0x8000, 0xA000)),
        ("bitmap.COLOR_RAM_ADDR", bitmap.COLOR_RAM_ADDR, 0xD800),
        ("bitmap.BG0_REG_ADDR", bitmap.BG0_REG_ADDR, 0xD021),
        ("video_codec.QUARTER_SCR_ADDR", video_codec.QUARTER_SCR_ADDR, 0x3000),
        ("video_codec.QUARTER_CHR_ADDR", video_codec.QUARTER_CHR_ADDR, 0x3800),
        ("video_codec.COLOR_SCR_ADDR", video_codec.COLOR_SCR_ADDR, 0x3000),
        ("video_codec.COLOR_RAM_ADDR", video_codec.COLOR_RAM_ADDR, 0xD800),
        ("video_codec.HIRES_SCR_ADDR", video_codec.HIRES_SCR_ADDR, 0x4000),
        ("video_codec.HIRES_BMP_ADDR", video_codec.HIRES_BMP_ADDR, 0x6000),
        ("demo.BUF_A_SCREEN", demo.BUF_A_SCREEN, 0x3000),
        ("demo.BUF_B_SCREEN", demo.BUF_B_SCREEN, 0x3400),
        ("protocol.SPRITE_SHAPE_ADDR", protocol.SPRITE_SHAPE_ADDR, 0x3800),
    ]
    for label, actual, expected in host_checks:
        if actual != expected:
            errs.append(f"Host constant {label} = {actual!r}, expected {expected!r}")

    # Verify Bank 1 ($4000) and Bank 2 ($8000) are documented in MEMORY_MAP.md
    for bank_start, bank_end in ((0x3000, 0x33E7), (0x3400, 0x37E7), (0x3800, 0x3FFF), (0x4000, 0x7FFF), (0x8000, 0xBFFF)):
        if bank_start not in by_start or by_start[bank_start][0] != bank_end:
            errs.append(f"Expected region ${bank_start:04X}–${bank_end:04X} missing/mismatched in docs/MEMORY_MAP.md")

    return errs


def parse_c_chunks(path: str) -> dict[str, int]:
    pat = re.compile(r"^\s*#define\s+C64_CHUNK_([A-Z0-9_]+)\s+0x([0-9A-Fa-f]+)")
    out: dict[str, int] = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            m = pat.match(line)
            if m:
                out[m.group(1)] = int(m.group(2), 16)
    return out


def parse_py_chunks(path: str) -> dict[str, int]:
    pat = re.compile(r"^CHUNK_([A-Z0-9_]+)\s*=\s*0x([0-9A-Fa-f]+)")
    out: dict[str, int] = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            m = pat.match(line)
            if m:
                out[m.group(1)] = int(m.group(2), 16)
    return out


def parse_md_chunks(path: str) -> dict[str, int]:
    pat = re.compile(r"^\|\s*`0x([0-9A-Fa-f]+)`\s*\|\s*`([A-Z0-9_]+)`\s*\|")
    out: dict[str, int] = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            m = pat.match(line)
            if m:
                out[m.group(2)] = int(m.group(1), 16)
    return out


def check_chunk_ids() -> list[str]:
    errs: list[str] = []
    c_chunks = parse_c_chunks(C_HEADER)
    py_chunks = parse_py_chunks(PY_PROTOCOL)
    md_chunks = parse_md_chunks(PROTOCOL_MD)
    if not c_chunks:
        return ["No C64_CHUNK_* definitions found in c64_streamer.h"]
    if c_chunks != py_chunks:
        errs.append(f"Chunk ID mismatch between C header and protocol.py:\n  C : {c_chunks}\n  Py: {py_chunks}")
    if c_chunks != md_chunks:
        errs.append(f"Chunk ID mismatch between C header and docs/PROTOCOL.md:\n  C : {c_chunks}\n  MD: {md_chunks}")
    # Also ensure IDs are unique
    if len(set(c_chunks.values())) != len(c_chunks):
        errs.append(f"Duplicate chunk ID values in c64_streamer.h: {c_chunks}")
    return errs


def check_zero_page(sym: dict[str, int]) -> list[str]:
    errs: list[str] = []
    seen: dict[int, str] = {}
    reserved_free = {0xFB, 0xFC, 0xFD, 0xFE}
    for name, addr in sorted((k, v) for k, v in sym.items() if k.startswith("ZP_")):
        if not 0x02 <= addr <= 0xFF:
            errs.append(f"ZP symbol {name}=${addr:02X} outside valid zero page ($02–$FF)")
        if addr in reserved_free:
            errs.append(f"ZP symbol {name}=${addr:02X} encroaches on reserved free range $FB–$FE")
        if addr in seen:
            errs.append(f"ZP overlap at ${addr:02X}: {seen[addr]} and {name}")
        seen[addr] = name
    return errs


def check_memory_map(sym: dict[str, int]) -> list[str]:
    errs: list[str] = []
    if os.path.exists(PRG_PATH):
        size = os.path.getsize(PRG_PATH)
        end_addr = 0x0801 + (size - 2)
        if end_addr >= 0x3000:
            errs.append(f"c64/engine.prg ends at ${end_addr:04X}, colliding with $3000 buffer")
    else:
        errs.append(f"Missing {PRG_PATH}")

    digi_start = sym["DIGI_RING_START"] << 8
    digi_end = sym["DIGI_RING_END"] << 8
    regions = [
        ("SID_RING_BUF", sym["SID_RING_BUF"], sym["SID_RING_BUF"] + 0x100),
        ("RASTER_BACK", sym["RASTER_BACK"], sym["RASTER_BACK"] + 0x100),
        ("RASTER_FRONT", sym["RASTER_FRONT"], sym["RASTER_FRONT"] + 0x100),
        ("RESP_BUF", sym["RESP_BUF"], sym["RESP_BUF"] + 0x200),
        ("STAT_BUF", sym["STAT_BUF"], sym["STAT_BUF"] + 0x20),
        ("CMD_BUF", sym["CMD_BUF"], sym["CMD_BUF"] + 0x20),
        ("SPR_BACK", sym["SPR_BACK"], sym["SPR_BACK"] + 0x100),
        ("SPR_FRONT", sym["SPR_FRONT"], sym["SPR_FRONT"] + 0x100),
        ("DIGI_RING", digi_start, digi_end),
    ]
    regions.sort(key=lambda r: r[1])
    for i, (name, start, end) in enumerate(regions):
        if start < 0xC000 or end > 0xD000:
            errs.append(f"Buffer {name} (${start:04X}–${end:04X}) outside $C000–$CFFF RAM")
        if i > 0:
            prev_name, _ps, prev_end = regions[i - 1]
            if start < prev_end:
                errs.append(f"Buffer overlap: {prev_name} ends at ${prev_end:04X}, {name} starts at ${start:04X}")
    return errs


def main() -> int:
    errs: list[str] = []
    errs.extend(check_chunk_ids())
    sym = load_symbols()
    errs.extend(check_zero_page(sym))
    errs.extend(check_memory_map(sym))
    errs.extend(check_docs_and_host_addresses(sym))
    if errs:
        for e in errs:
            print(f"[consistency] FAIL: {e}", file=sys.stderr)
        return 1
    zp_count = sum(1 for k in sym if k.startswith("ZP_"))
    n_chunks = len(parse_c_chunks(C_HEADER))
    print(f"[consistency] Verified {n_chunks} chunk IDs (C/Python/PROTOCOL.md), "
          f"{zp_count} unique ZP symbols, 9 RAM buffers, docs/MEMORY_MAP.md & host constants: PASSED!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
