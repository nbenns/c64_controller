#!/usr/bin/env python3
"""Live camera video + microphone audio streamer for the C64 Ultimate II+ Remote Demo Engine.

Captures live video (V4L2 /dev/video0 via ffmpeg) and live mic audio (PipeWire/PulseAudio
or ALSA via ffmpeg) and streams them simultaneously over UDP to c64/engine.prg:

  Video modes (--mode):
    shade    - 80x50 4-level-per-quadrant shaded grayscale (256-char charset at $3800, 1 pkt/frame!)
    quarter  - 80x50 2x2-subpixel tinted live video (16-char charset at $3800, ~10-15 fps)
    color    - 40x25 full 16-color live blocks ($A0 + Color RAM deltas, ~10-15 fps)
    hires    - 320x200 1-bit live bitmap (Bank 1 $6000 deltas + MEM_XOR_RLE)

  Audio (DIGI_PCM 0x08):
    Real 4-bit packed PCM played via CIA2 Timer A NMI writing $D418 with 8580/6581 digi-boost
    (~3576 Hz NTSC / ~3445 Hz PAL, 1 KB ring buffer at $C900-$CCFF ≈ 0.57 s buffer).

Examples:
  python3 host/av_stream.py --host 10.0.0.34 --ntsc
  python3 host/av_stream.py --host 10.0.0.34 --ntsc --mode color
  python3 host/av_stream.py --host 10.0.0.34 --ntsc --mode hires --color 13
  python3 host/av_stream.py --host 10.0.0.34 --ntsc --test-pattern --test-tone
  python3 host/av_stream.py --host 10.0.0.34 --ntsc --audio-file song.mp3
  python3 host/av_stream.py --test
"""

# ruff: noqa: E402

import argparse
import math
import os
import queue
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from host.bitmap import C64_PALETTE, _color_dist2, _nearest_c64
from host.streamer import (
    DIGI_RATE_NTSC,
    DIGI_RATE_PAL,
    MAX_UCI_PACKET_BYTES,
    SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
    build_packet,
    chunk_ack_req,
    chunk_digi_pcm,
    chunk_flip,
    chunk_mem_auto,
    chunk_mem_nibble,
    chunk_mem_rle,
    chunk_mem_sparse,
    chunk_mem_write,
    chunk_mem_xor_rle,
    chunk_ping,
    chunk_raster_list,
    chunk_sprite_list,
    pack_u8_to_digi4,
    poll_replies,
    rle_decode,
    rle_encode,
)

# Video memory layouts (matches docs/MEMORY_MAP.md)
QUARTER_SCR_ADDR = 0x3000
QUARTER_CHR_ADDR = 0x3800
QUARTER_D018 = 0xCE         # Bank 0: screen $3000 (12<<4), charset $3800 (7<<1)
COLOR_SCR_ADDR = 0x3000
COLOR_D018 = 0xC4           # Bank 0: screen $3000, ROM charset $1000
COLOR_RAM_ADDR = 0xD800
HIRES_SCR_ADDR = 0x4000
HIRES_BMP_ADDR = 0x6000
HIRES_D018 = 0x08           # Bank 1: screen $4000, bitmap $6000
HIRES_D011 = 0x3B
IDLE_D018, IDLE_D016, IDLE_D011 = 0x14, 0x08, 0x1B

# 4x4 Bayer ordered dither matrix (0..240)
BAYER_4X4 = (
    (0, 128, 32, 160),
    (192, 64, 224, 96),
    (48, 176, 16, 144),
    (240, 112, 208, 80),
)


def build_quarter_charset() -> bytes:
    """Build 16-char (128 B) 2x2 subpixel quadrant charset (chars 0..15).

    Bit mapping: bit 0 = top-left, bit 1 = top-right, bit 2 = bottom-left, bit 3 = bottom-right.
    """
    out = bytearray(16 * 8)
    for ch in range(16):
        top = (0xF0 if (ch & 1) else 0x00) | (0x0F if (ch & 2) else 0x00)
        bot = (0xF0 if (ch & 4) else 0x00) | (0x0F if (ch & 8) else 0x00)
        base = ch * 8
        for r in range(4):
            out[base + r] = top
            out[base + 4 + r] = bot
    return bytes(out)


# 4x4 seamless dither nibbles for 4 shade levels (0=0%, 1=25%, 2=50%, 3=100%)
SHADE_QUAD_PATTERNS = (
    (0x0, 0x0, 0x0, 0x0),
    (0x8, 0x0, 0x2, 0x0),
    (0xA, 0x5, 0xA, 0x5),
    (0xF, 0xF, 0xF, 0xF),
)


def build_shade_charset() -> bytes:
    """Build 256-char (2048 B) 4-level-per-quadrant shaded grayscale charset.

    char_code = (q0 << 6) | (q1 << 4) | (q2 << 2) | q3, where each quadrant (4x4 pixels)
    independently holds one of 4 seamless ordered-dither brightness levels (4^4 = 256!).
    Effective resolution: 80x50 with 4 shades of gray at 1000 B/frame (1 single UDP pkt!).
    """
    out = bytearray(256 * 8)
    for ch in range(256):
        p0 = SHADE_QUAD_PATTERNS[(ch >> 6) & 3]
        p1 = SHADE_QUAD_PATTERNS[(ch >> 4) & 3]
        p2 = SHADE_QUAD_PATTERNS[(ch >> 2) & 3]
        p3 = SHADE_QUAD_PATTERNS[ch & 3]
        base = ch * 8
        for r in range(4):
            out[base + r] = (p0[r] << 4) | p1[r]
            out[base + 4 + r] = (p2[r] << 4) | p3[r]
    return bytes(out)


def encode_shade_frame(
    gray_80x50: bytes,
    prev_codes: bytes | None = None,
    deadband: int = 12,
) -> bytes:
    """Encode 80x50 grayscale -> 1000 shaded char codes (O(1) lookup, with hysteresis)."""
    if len(gray_80x50) != 80 * 50:
        raise ValueError(f"Expected 4000 bytes (80x50), got {len(gray_80x50)}")
    # Contrast stretch gently so dim webcam scenes use all 4 shades cleanly
    lo = min(gray_80x50[::4])
    hi = max(gray_80x50[::4])
    span = max(32, hi - lo)
    use_prev = prev_codes is not None and len(prev_codes) == 1000 and deadband > 0
    out = bytearray(1000)
    # Boundaries between levels 0/1/2/3 in 0..255 normalized range
    b1, b2, b3 = 52, 118, 188

    def quant(val: int, old_q: int | None) -> int:
        v = int((val - lo) * 255 / span)
        if v < 0:
            v = 0
        elif v > 255:
            v = 255
        if old_q is not None:
            # Stay at previous shade unless decisively past boundary
            lo_edge = (-1 if old_q == 0 else (b1 if old_q == 1 else (b2 if old_q == 2 else b3))) - deadband
            hi_edge = (b1 if old_q == 0 else (b2 if old_q == 1 else (b3 if old_q == 2 else 256))) + deadband
            if lo_edge <= v <= hi_edge:
                return old_q
        if v < b1:
            return 0
        if v < b2:
            return 1
        if v < b3:
            return 2
        return 3

    for cy in range(25):
        r0 = (cy * 2) * 80
        r1 = r0 + 80
        row_out = cy * 40
        for cx in range(40):
            x = cx * 2
            prev = prev_codes[row_out + cx] if use_prev else None
            q0 = quant(gray_80x50[r0 + x], ((prev >> 6) & 3) if prev is not None else None)
            q1 = quant(gray_80x50[r0 + x + 1], ((prev >> 4) & 3) if prev is not None else None)
            q2 = quant(gray_80x50[r1 + x], ((prev >> 2) & 3) if prev is not None else None)
            q3 = quant(gray_80x50[r1 + x + 1], (prev & 3) if prev is not None else None)
            out[row_out + cx] = (q0 << 6) | (q1 << 4) | (q2 << 2) | q3
    return bytes(out)


def encode_quarter_frame(
    gray_80x50: bytes,
    threshold: int = -1,
    prev_codes: bytes | None = None,
    thresh_state: list[float] | None = None,
    deadband: int = 12,
) -> bytes:
    """Encode 80x50 grayscale bytes -> 1000 screen codes (0..15) with hysteresis.

    Smoothed threshold + per-subpixel deadband eliminates webcam exposure/sensor shimmer
    so delta packets only carry real motion!
    """
    if len(gray_80x50) != 80 * 50:
        raise ValueError(f"Expected 4000 bytes (80x50), got {len(gray_80x50)}")
    if threshold < 0:
        lo = min(gray_80x50)
        hi = max(gray_80x50)
        raw_t = float((lo + hi) // 2) if hi > lo + 12 else 128.0
        if thresh_state is not None:
            if thresh_state[0] < 0:
                thresh_state[0] = raw_t
            else:
                thresh_state[0] = thresh_state[0] * 0.90 + raw_t * 0.10
            t = int(thresh_state[0])
        else:
            t = int(raw_t)
    else:
        t = threshold

    hi_t = t + deadband
    lo_t = t - deadband
    out = bytearray(1000)
    use_prev = prev_codes is not None and len(prev_codes) == 1000 and deadband > 0
    for cy in range(25):
        r0 = (cy * 2) * 80
        r1 = r0 + 80
        row_out = cy * 40
        for cx in range(40):
            x = cx * 2
            prev = prev_codes[row_out + cx] if use_prev else 0
            p0, p1 = gray_80x50[r0 + x], gray_80x50[r0 + x + 1]
            p2, p3 = gray_80x50[r1 + x], gray_80x50[r1 + x + 1]
            code = 0
            if (p0 >= lo_t) if (use_prev and (prev & 1)) else (p0 >= hi_t):
                code |= 1
            if (p1 >= lo_t) if (use_prev and (prev & 2)) else (p1 >= hi_t):
                code |= 2
            if (p2 >= lo_t) if (use_prev and (prev & 4)) else (p2 >= hi_t):
                code |= 4
            if (p3 >= lo_t) if (use_prev and (prev & 8)) else (p3 >= hi_t):
                code |= 8
            out[row_out + cx] = code
    return bytes(out)


def encode_color_frame(
    rgb_40x25: bytes,
    prev_colors: bytes | None = None,
    deadband: int = 1200,
) -> bytes:
    """Encode 40x25 RGB24 bytes -> 1000 C64 palette color indices (0..15) with deadband."""
    if len(rgb_40x25) != 40 * 25 * 3:
        raise ValueError(f"Expected 3000 bytes (40x25 RGB24), got {len(rgb_40x25)}")
    all_colors = list(range(16))
    use_prev = prev_colors is not None and len(prev_colors) == 1000 and deadband > 0
    out = bytearray(1000)
    for i in range(1000):
        b = i * 3
        rgb = (rgb_40x25[b], rgb_40x25[b + 1], rgb_40x25[b + 2])
        best = _nearest_c64(rgb, all_colors)
        if use_prev and best != prev_colors[i]:
            old_c = prev_colors[i]
            if _color_dist2(rgb, C64_PALETTE[old_c]) - _color_dist2(rgb, C64_PALETTE[best]) < deadband:
                best = old_c
        out[i] = best
    return bytes(out)


def encode_hires_frame(
    gray_320x200: bytes,
    prev_bitmap: bytes | None = None,
    cell_diff_bits: int = 6,
    style: str = "clean",
    threshold: int = -1,
    thresh_state: list[float] | None = None,
    deadband: int = 12,
    interlace_parity: int | None = None,
) -> bytes:
    """Encode 320x200 grayscale bytes -> 8000-byte C64 hires bitmap.

    Styles:
      clean  - adaptive threshold + hysteresis (crisp silhouettes, 5-10x smaller than dither)
      wide   - 160x100 doubled 2x2 pixels (4x fewer transitions, sharp retro CRT look)
      dither - 4x4 Bayer ordered dither (full shading, higher bandwidth)
    If interlace_parity is 0 or 1, only updates rows where (py & 1) == interlace_parity
    (keeping the other scanlines from prev_bitmap -> ~2x fewer delta bytes per frame!).
    """
    if len(gray_320x200) != 320 * 200:
        raise ValueError(f"Expected 64000 bytes (320x200), got {len(gray_320x200)}")
    use_prev = prev_bitmap is not None and len(prev_bitmap) == 8000 and cell_diff_bits > 0

    if style in ("clean", "wide"):
        if threshold < 0:
            lo = min(gray_320x200[::16])
            hi = max(gray_320x200[::16])
            raw_t = float((lo + hi) // 2) if hi > lo + 12 else 128.0
            if thresh_state is not None:
                thresh_state[0] = raw_t if thresh_state[0] < 0 else (thresh_state[0] * 0.90 + raw_t * 0.10)
                t = int(thresh_state[0])
            else:
                t = int(raw_t)
        else:
            t = threshold
        hi_t = t + deadband
        lo_t = t - deadband

    out = bytearray(8000)
    for cy in range(25):
        for cx in range(40):
            base = (cy * 40 + cx) * 8
            x0 = cx * 8
            diff_bits = 0
            if style == "wide":
                for py in range(0, 8, 2):
                    y = cy * 8 + py
                    row_off = y * 320 + x0
                    prev_b = prev_bitmap[base + py] if use_prev else 0
                    byte = 0
                    for px in range(0, 8, 2):
                        v = gray_320x200[row_off + px]
                        bit_mask = 0xC0 >> px
                        on = (v >= lo_t) if (use_prev and (prev_b & bit_mask)) else (v >= hi_t)
                        if on:
                            byte |= bit_mask
                    out[base + py] = byte
                    out[base + py + 1] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_b).bit_count() * 2
            elif style == "clean":
                for py in range(8):
                    if use_prev and interlace_parity is not None and (py & 1) != interlace_parity:
                        out[base + py] = prev_bitmap[base + py]
                        continue
                    y = cy * 8 + py
                    row_off = y * 320 + x0
                    prev_b = prev_bitmap[base + py] if use_prev else 0
                    byte = 0
                    for px in range(8):
                        v = gray_320x200[row_off + px]
                        mask = 0x80 >> px
                        on = (v >= lo_t) if (use_prev and (prev_b & mask)) else (v >= hi_t)
                        if on:
                            byte |= mask
                    out[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_b).bit_count()
            else:  # dither
                for py in range(8):
                    if use_prev and interlace_parity is not None and (py & 1) != interlace_parity:
                        out[base + py] = prev_bitmap[base + py]
                        continue
                    y = cy * 8 + py
                    row_off = y * 320 + x0
                    bayer_row = BAYER_4X4[y & 3]
                    byte = 0
                    for px in range(8):
                        if gray_320x200[row_off + px] > bayer_row[px & 3]:
                            byte |= 0x80 >> px
                    out[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count()
            if use_prev and diff_bits < cell_diff_bits:
                out[base : base + 8] = prev_bitmap[base : base + 8]
    return bytes(out)


def build_xor_rle_chunks(
    base_addr: int,
    new_bmp: bytes,
    prev_bmp: bytes,
    max_bytes: int = 1400,
) -> tuple[list[bytes], bytes, int, int]:
    """Encode (new_bmp ^ prev_bmp) as PackBits MEM_XOR_RLE (0x0B) chunks.

    Unchanged bytes become 0x00 runs which the C64 skips in O(1) without writing RAM.
    Compares total wire size against cell-aligned dirty chunks and picks the smaller!
    """
    n = len(new_bmp)
    delta = bytes(a ^ b for a, b in zip(new_bmp, prev_bmp))
    if not any(delta):
        return [], prev_bmp, 0, 0

    # Find first and last non-zero byte so leading/trailing zeros cost 0 bytes
    first = 0
    while first < n and delta[first] == 0:
        first += 1
    last = n
    while last > first and delta[last - 1] == 0:
        last -= 1

    max_payload = MAX_UCI_PACKET_BYTES - 9
    xor_chunks: list[bytes] = []
    xor_eff = bytearray(prev_bmp)
    xor_total = 0
    pos = first
    while pos < last:
        # Greedily grow raw slice while RLE-encoded delta fits in one 508 B packet
        step = min(last - pos, max_payload)
        enc = rle_encode(delta[pos : pos + step])
        if len(enc) <= max_payload:
            probe = pos + step
            # Keep slices <= 1280 B (4 rows) so any rare UDP drop heals fast
            while probe < last and (probe - pos) < 1280:
                nxt = min(last, probe + 128)
                nxt_enc = rle_encode(delta[pos:nxt])
                if len(nxt_enc) <= max_payload:
                    probe = nxt
                    enc = nxt_enc
                else:
                    break
            end = probe
        else:
            # Rare incompressible slice: shrink until encoded fits
            end = pos + max_payload - 16
            enc = rle_encode(delta[pos:end])
        chunk = chunk_mem_xor_rle(base_addr + pos, enc, pre_encoded=True)
        if xor_chunks and xor_total + len(chunk) > max_bytes:
            break
        xor_chunks.append(chunk)
        xor_total += len(chunk)
        xor_eff[pos:end] = new_bmp[pos:end]
        pos = end

    # Compare against cell-aligned dirty chunks and pick the smaller full/partial encoding
    cell_chunks, cell_eff, _, _ = build_hires_cell_chunks(base_addr, new_bmp, prev_bmp, max_bytes=max_bytes)
    cell_total = sum(len(c) for c in cell_chunks)
    if cell_chunks and cell_total < xor_total and (pos < last or cell_total < xor_total):
        return cell_chunks, cell_eff, 0, len(cell_chunks)
    return xor_chunks, bytes(xor_eff), len(xor_chunks), 0


def build_hires_cell_chunks(
    base_addr: int,
    new_bmp: bytes,
    prev_bmp: bytes | None,
    max_bytes: int = 1400,
) -> tuple[list[bytes], bytes, int, int]:
    """Cell-aligned dirty encoder for 8000 B hires bitmaps.

    Sends each dirty 8x8 cell as 8 contiguous bytes (13 B vs 24 B in MEM_SPARSE),
    merges adjacent dirty cells, and prioritizes dirtiest runs first.
    """
    n = len(new_bmp)
    if prev_bmp is None or len(prev_bmp) != n:
        return build_delta_chunks(base_addr, new_bmp, prev_bmp, max_bytes=max_bytes)

    dirty_runs: list[tuple[int, int, int]] = []  # (score, start_byte, end_byte)
    cell = 0
    while cell < 1000:
        b = cell * 8
        if new_bmp[b : b + 8] != prev_bmp[b : b + 8]:
            start_b = b
            score = sum((new_bmp[b + k] ^ prev_bmp[b + k]).bit_count() for k in range(8))
            cell += 1
            while cell < 1000 and (cell * 8 - start_b) < 480:
                nb = cell * 8
                if new_bmp[nb : nb + 8] != prev_bmp[nb : nb + 8]:
                    score += sum((new_bmp[nb + k] ^ prev_bmp[nb + k]).bit_count() for k in range(8))
                    cell += 1
                else:
                    break
            dirty_runs.append((score, start_b, cell * 8))
        else:
            cell += 1

    if not dirty_runs:
        return [], prev_bmp, 0, 0

    # Dirtiest runs first so moving faces/hands update immediately
    dirty_runs.sort(key=lambda r: r[0], reverse=True)
    eff = bytearray(prev_bmp)
    out: list[bytes] = []
    total = 0
    for _score, start_b, end_b in dirty_runs:
        chunk = chunk_mem_auto(base_addr + start_b, new_bmp[start_b:end_b])
        if out and total + len(chunk) > max_bytes:
            break
        out.append(chunk)
        total += len(chunk)
        eff[start_b:end_b] = new_bmp[start_b:end_b]
    return out, bytes(eff), 0, len(out)


def build_delta_chunks(
    base_addr: int,
    new_data: bytes,
    prev_data: bytes | None,
    max_bytes: int = 1500,
    min_gap: int = 6,
    is_nibble: bool = False,
) -> tuple[list[bytes], bytes, int, int]:
    """Compute smallest delta chunks between prev_data and new_data.

    Automatically picks the smallest encoding:
      - MEM_SPARSE (0x09, 3 B/cell) for scattered updates
      - MEM_NIBBLE (0x0A, 0.5 B/cell!) when is_nibble=True (quarter & color modes)
      - MEM_RLE (0x07) / MEM_WRITE (0x01) for dense spans / keyframes
    """
    n = len(new_data)
    if prev_data is None or len(prev_data) != n:
        # Full keyframe: compare RLE/MEM_WRITE vs MEM_NIBBLE (quarter/color = 500 B!)
        chunks: list[bytes] = []
        eff = bytearray(b"\x00" * n if prev_data is None else prev_data)
        if is_nibble and (n % 2 == 0):
            # Pack entire 4-bit frame into 2-pair-friendly <= 500 B MEM_NIBBLE chunks
            pos = 0
            total = 0
            nib_chunks: list[bytes] = []
            while pos < n:
                clen = min(n - pos, 500)
                if clen & 1:
                    clen -= 1
                c = chunk_mem_nibble(base_addr + pos, new_data[pos : pos + clen])
                nib_chunks.append(c)
                total += len(c)
                pos += clen
            # Compare against RLE
            rle_chunks: list[bytes] = []
            rle_total = 0
            pos = 0
            while pos < n:
                clen = min(n - pos, MAX_UCI_PACKET_BYTES - 9)
                c = chunk_mem_auto(base_addr + pos, new_data[pos : pos + clen])
                rle_chunks.append(c)
                rle_total += len(c)
                pos += clen
            chosen = nib_chunks if total <= rle_total else rle_chunks
            return chosen, new_data, 0, len(chosen)

        max_payload = MAX_UCI_PACKET_BYTES - 9
        pos = 0
        total = 0
        while pos < n and total < max_bytes:
            chunk_len = min(n - pos, max_payload)
            raw = new_data[pos : pos + chunk_len]
            chunk = chunk_mem_auto(base_addr + pos, raw)
            chunks.append(chunk)
            eff[pos : pos + chunk_len] = raw
            total += len(chunk)
            pos += chunk_len
        return chunks, bytes(eff), 0, len(chunks)

    diffs = [(i, new_data[i]) for i in range(n) if new_data[i] != prev_data[i]]
    if not diffs:
        return [], prev_data, 0, 0

    eff = bytearray(prev_data)

    # Candidate A: MEM_SPARSE (2 B header + 3 B per changed byte)
    sparse_cost = len(diffs) * 3 + 2 * ((len(diffs) + 166) // 167)

    # Candidate B: contiguous spans with RLE/MEM_WRITE (or MEM_NIBBLE when smaller!)
    spans: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if new_data[i] != prev_data[i]:
            start = i
            end = i + 1
            gap = 0
            i += 1
            while i < n:
                if new_data[i] != prev_data[i]:
                    end = i + 1
                    gap = 0
                else:
                    gap += 1
                    if gap >= min_gap:
                        break
                i += 1
            spans.append((start, end))
        else:
            i += 1
    max_payload = MAX_UCI_PACKET_BYTES - 9
    span_chunks: list[tuple[int, int, bytes]] = []
    span_cost = 0
    for start, end in spans:
        pos = start
        while pos < end:
            clen = min(end - pos, max_payload)
            c_auto = chunk_mem_auto(base_addr + pos, new_data[pos : pos + clen])
            if is_nibble:
                ns = pos & ~1
                ne = min(n, (pos + clen + 1) & ~1)
                if ne - ns <= 500 and (ne - ns) % 2 == 0:
                    c_nib = chunk_mem_nibble(base_addr + ns, new_data[ns:ne])
                    if len(c_nib) < len(c_auto):
                        span_chunks.append((ns, ne, c_nib))
                        span_cost += len(c_nib)
                        pos = ne
                        continue
            span_chunks.append((pos, pos + clen, c_auto))
            span_cost += len(c_auto)
            pos += clen

    # Pick whichever encoding sends fewer bytes over UCI!
    out_chunks: list[bytes] = []
    total = 0
    if sparse_cost <= span_cost:
        for k in range(0, len(diffs), 167):
            batch = diffs[k : k + 167]
            chunk = chunk_mem_sparse([(base_addr + idx, val) for idx, val in batch])
            if out_chunks and total + len(chunk) > max_bytes:
                break
            out_chunks.append(chunk)
            total += len(chunk)
            for idx, val in batch:
                eff[idx] = val
        return out_chunks, bytes(eff), len(out_chunks), 0

    for start, end, chunk in span_chunks:
        if out_chunks and total + len(chunk) > max_bytes:
            break
        out_chunks.append(chunk)
        total += len(chunk)
        eff[start:end] = new_data[start:end]
    return out_chunks, bytes(eff), 0, len(out_chunks)


def pack_chunks_to_packets(chunks: list[bytes], seq: int, leading_chunk: bytes | None = None) -> tuple[list[bytes], int]:
    """Pack variable-sized chunks into <= 508 B UDP datagrams, optionally leading with DIGI_PCM."""
    pkts: list[bytes] = []
    cur: list[bytes] = []
    cur_size = 4
    if leading_chunk is not None:
        cur.append(leading_chunk)
        cur_size += len(leading_chunk)
    for chunk in chunks:
        if cur and cur_size + len(chunk) > MAX_UCI_PACKET_BYTES:
            pkts.append(build_packet(seq, cur))
            seq = (seq + 1) & 0xFF
            cur = []
            cur_size = 4
        cur.append(chunk)
        cur_size += len(chunk)
    if cur:
        pkts.append(build_packet(seq, cur))
        seq = (seq + 1) & 0xFF
    return pkts, seq


def build_delta_packets(
    base_addr: int,
    new_data: bytes,
    prev_data: bytes | None,
    seq: int,
    max_packets: int = 8,
    min_gap: int = 6,
) -> tuple[list[bytes], int, bytes]:
    """Convenience wrapper returning packed <= 508 B delta packets."""
    chunks, eff, _, _ = build_delta_chunks(base_addr, new_data, prev_data, max_bytes=max_packets * 490, min_gap=min_gap)
    pkts, seq = pack_chunks_to_packets(chunks, seq)
    return pkts[:max_packets], seq, eff


def build_video_init_packets(mode: str, tint_color: int, seq: int) -> tuple[list[bytes], int]:
    """Build setup packets for shade / quarter / color / hires mode."""
    pkts: list[bytes] = []
    tint = tint_color & 0x0F
    if mode == "shade":
        charset = build_shade_charset()  # 2048 B -> 2 packets at 1400 B MTU
        pkts.append(build_packet(seq, [
            chunk_raster_list([]),
            chunk_sprite_list([]),
            chunk_mem_write(QUARTER_CHR_ADDR, charset[:1024]),
        ]))
        seq = (seq + 1) & 0xFF
        pkts.append(build_packet(seq, [
            chunk_mem_write(QUARTER_CHR_ADDR + 1024, charset[1024:]),
        ]))
        seq = (seq + 1) & 0xFF
        pkts.append(build_packet(seq, [
            chunk_mem_rle(COLOR_RAM_ADDR, bytes([tint]) * 1000),
            chunk_mem_rle(QUARTER_SCR_ADDR, b"\x00" * 1000),
            chunk_mem_write(0xD021, b"\x00"),
            chunk_flip(0, QUARTER_D018, d016=0x08, d011=0x1B),
        ]))
        seq = (seq + 1) & 0xFF
    elif mode == "quarter":
        pkts.append(build_packet(seq, [
            chunk_raster_list([]),
            chunk_sprite_list([]),
            chunk_mem_write(QUARTER_CHR_ADDR, build_quarter_charset()),
            chunk_mem_rle(COLOR_RAM_ADDR, bytes([tint]) * 1000),
            chunk_mem_rle(QUARTER_SCR_ADDR, b"\x00" * 1000),
            chunk_mem_write(0xD021, b"\x00"),
            chunk_flip(0, QUARTER_D018, d016=0x08, d011=0x1B),
        ]))
        seq = (seq + 1) & 0xFF
    elif mode == "color":
        pkts.append(build_packet(seq, [
            chunk_raster_list([]),
            chunk_sprite_list([]),
            chunk_mem_rle(COLOR_SCR_ADDR, bytes([0xA0]) * 1000),
            chunk_mem_rle(COLOR_RAM_ADDR, b"\x00" * 1000),
            chunk_mem_write(0xD021, b"\x00"),
            chunk_flip(0, COLOR_D018, d016=0x08, d011=0x1B),
        ]))
        seq = (seq + 1) & 0xFF
    else:  # hires
        attr = bytes([(tint << 4) | 0x00])
        pkts.append(build_packet(seq, [
            chunk_raster_list([]),
            chunk_sprite_list([]),
            chunk_mem_rle(HIRES_SCR_ADDR, attr * 1000),
            chunk_mem_rle(HIRES_BMP_ADDR, b"\x00" * 2000),
        ]))
        seq = (seq + 1) & 0xFF
        for off in (2000, 4000, 6000):
            pkts.append(build_packet(seq, [chunk_mem_rle(HIRES_BMP_ADDR + off, b"\x00" * 2000)]))
            seq = (seq + 1) & 0xFF
        pkts.append(build_packet(seq, [
            chunk_flip(1, HIRES_D018, d016=0x08, d011=HIRES_D011),
        ]))
        seq = (seq + 1) & 0xFF
    return pkts, seq


def build_digi_rate_chunk(sample_rate: int, ntsc: bool) -> bytes:
    """Build MEM_WRITE to CIA2 Timer A latch ($DD04/$DD05) to set digi playback rate at runtime."""
    if not 1500 <= sample_rate <= 6000:
        raise ValueError(f"--audio-rate must be between 1500 and 6000 Hz (got {sample_rate})")
    clock = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL
    latch = max(170, min(0xFFFF, int(round(clock / sample_rate))))
    return chunk_mem_write(0xDD04, struct.pack("<H", latch))


def build_cleanup_packet(seq: int) -> bytes:
    """Stop DIGI_PCM NMI, restore idle status screen ($0400, white Color RAM, green border)."""
    return build_packet(seq, [
        chunk_digi_pcm(b""),
        chunk_raster_list([]),
        chunk_sprite_list([]),
        chunk_mem_rle(COLOR_RAM_ADDR, b"\x01" * 1000),
        chunk_mem_write(0xD021, b"\x00"),
        chunk_flip(0, IDLE_D018, d016=IDLE_D016, d011=IDLE_D011),
        chunk_ping(0x05),
    ])


def generate_test_video(mode: str, frame: int) -> bytes:
    """Synthetic bouncing ball + waving gradient so testing works without a camera."""
    if mode in ("quarter", "shade"):
        w, h = 80, 50
        bx = 40 + 28 * math.sin(frame * 0.17)
        by = 25 + 17 * math.cos(frame * 0.13)
        buf = bytearray(w * h)
        for y in range(h):
            for x in range(w):
                d = math.hypot(x - bx, y - by)
                v = 240 if d < 9 else (180 if ((x + y + frame * 2) // 8) % 2 == 0 and d > 15 else 20)
                buf[y * w + x] = v
        return bytes(buf)
    if mode == "color":
        w, h = 40, 25
        buf = bytearray(w * h * 3)
        t = frame * 0.15
        for y in range(h):
            for x in range(w):
                r = int(127 + 127 * math.sin(x * 0.22 + t))
                g = int(127 + 127 * math.sin(y * 0.28 - t * 0.9))
                b = int(127 + 127 * math.sin((x + y) * 0.15 + t * 0.6))
                off = (y * w + x) * 3
                buf[off : off + 3] = (r, g, b)
        return bytes(buf)
    # hires 320x200
    w, h = 320, 200
    bx = 160 + 100 * math.sin(frame * 0.25)
    by = 100 + 60 * math.cos(frame * 0.19)
    buf = bytearray(w * h)
    for y in range(0, h, 2):
        dy = y - by
        for x in range(0, w, 2):
            dx = x - bx
            d = dx * dx + dy * dy
            v = 255 if d < 1600 else (int(128 + 100 * math.sin((x + y) * 0.05 + frame * 0.2)))
            off = y * w + x
            buf[off] = v
            buf[off + 1] = v
            buf[off + w] = v
            buf[off + w + 1] = v
    return bytes(buf)


def generate_test_tone_u8(num_samples: int, sample_rate: int, phase_state: list[float]) -> bytes:
    """Simple C-E-G-C arpeggio sine wave in unsigned 8-bit PCM for DIGI_PCM testing."""
    notes = (261.63, 329.63, 392.00, 523.25)
    out = bytearray(num_samples)
    phase = phase_state[0]
    total = phase_state[1]
    for i in range(num_samples):
        freq = notes[(int(total // (sample_rate * 0.35))) % len(notes)]
        out[i] = int(128 + 100 * math.sin(phase))
        phase += 2.0 * math.pi * freq / sample_rate
        total += 1
    phase_state[0] = phase % (2.0 * math.pi)
    phase_state[1] = total
    return bytes(out)


def _start_ffmpeg_video(device: str, mode: str, fps: int, mirror: bool) -> subprocess.Popen:
    w, h, pix = (80, 50, "gray") if mode in ("quarter", "shade") else (40, 25, "rgb24") if mode == "color" else (320, 200, "gray")
    vf = f"scale={w}:{h},fps={fps}"
    if mirror:
        vf = f"hflip,{vf}"
    cmd = [
        "ffmpeg", "-loglevel", "error",
        "-f", "v4l2", "-i", device,
        "-vf", vf,
        "-f", "rawvideo", "-pix_fmt", pix,
        "-",
    ]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=w * h * (3 if pix == "rgb24" else 1))


def _start_ffmpeg_audio(sample_rate: int, audio_file: str | None = None) -> subprocess.Popen:
    if audio_file:
        cmd = [
            "ffmpeg", "-loglevel", "error",
            "-re", "-i", audio_file,
            "-ac", "1", "-ar", str(sample_rate),
            "-f", "u8", "-",
        ]
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=512)

    # Prefer PulseAudio/PipeWire on Fedora, fall back to ALSA
    for backend in ("pulse", "alsa"):
        cmd = [
            "ffmpeg", "-loglevel", "error",
            "-f", backend, "-i", "default",
            "-ac", "1", "-ar", str(sample_rate),
            "-f", "u8", "-",
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=512)
        time.sleep(0.15)
        if proc.poll() is None:
            return proc
    raise RuntimeError("Could not open microphone via ffmpeg (tried pulse and alsa).")


def _reader_thread(proc: subprocess.Popen, frame_bytes: int, q: queue.Queue, stop_evt: threading.Event, latest_only: bool) -> None:
    assert proc.stdout is not None
    while not stop_evt.is_set():
        data = b""
        while len(data) < frame_bytes and not stop_evt.is_set():
            chunk = proc.stdout.read(frame_bytes - len(data))
            if not chunk:
                return
            data += chunk
        if latest_only:
            while not q.empty():
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
        try:
            q.put(data, timeout=0.05)
        except queue.Full:
            pass


def run_self_tests() -> None:
    print("[av-test] Verifying quarter/color/hires encoders, deltas & DIGI_PCM...")
    charset = build_quarter_charset()
    assert len(charset) == 128
    assert charset[0:8] == bytes(8)
    assert charset[15 * 8 : 16 * 8] == bytes([0xFF] * 8)
    assert charset[1 * 8 : 2 * 8] == bytes([0xF0, 0xF0, 0xF0, 0xF0, 0, 0, 0, 0])

    # Test all 4 video modes end-to-end with delta reconstruction
    shade_cs = build_shade_charset()
    assert len(shade_cs) == 2048 and shade_cs[0:8] == bytes(8) and shade_cs[255 * 8 : 256 * 8] == bytes([0xFF] * 8)

    for mode, base_addr in (
        ("shade", QUARTER_SCR_ADDR),
        ("quarter", QUARTER_SCR_ADDR),
        ("color", COLOR_RAM_ADDR),
        ("hires", HIRES_BMP_ADDR),
    ):
        init_pkts, seq = build_video_init_packets(mode, tint_color=13, seq=0)
        for p in init_pkts:
            assert len(p) <= MAX_UCI_PACKET_BYTES

        raw0 = generate_test_video(mode, 0)
        raw1 = generate_test_video(mode, 1)
        enc_fn = (
            encode_shade_frame if mode == "shade"
            else encode_quarter_frame if mode == "quarter"
            else encode_color_frame if mode == "color"
            else encode_hires_frame
        )
        f0 = enc_fn(raw0)
        f1 = enc_fn(raw1)

        pkts0, seq, state = build_delta_packets(base_addr, f0, None, seq, max_packets=30)
        assert state == f0
        pkts1, seq, state1 = build_delta_packets(base_addr, f1, state, seq, max_packets=30)
        assert state1 == f1
        for p in pkts0 + pkts1:
            assert len(p) <= MAX_UCI_PACKET_BYTES

        # Reconstruct f1 from pkts0 + pkts1 using real chunk layouts
        import struct
        ram = bytearray(0x10000)
        for p in pkts0 + pkts1:
            pos = 4
            for _ in range(p[3]):
                cid = p[pos]
                pos += 1
                if cid == 0x01:
                    addr, length = struct.unpack("<HH", p[pos : pos + 4])
                    pos += 4
                    ram[addr : addr + length] = p[pos : pos + length]
                    pos += length
                elif cid == 0x07:
                    addr, enc_len = struct.unpack("<HH", p[pos : pos + 4])
                    pos += 4
                    dec = rle_decode(p[pos : pos + enc_len])
                    ram[addr : addr + len(dec)] = dec
                    pos += enc_len
                elif cid == 0x09:
                    count = p[pos]
                    pos += 1
                    for _k in range(count):
                        addr = p[pos] | (p[pos + 1] << 8)
                        ram[addr] = p[pos + 2]
                        pos += 3
                elif cid == 0x0A:
                    addr, pair_count = struct.unpack("<HB", p[pos : pos + 3])
                    pos += 3
                    for _k in range(pair_count):
                        b = p[pos]
                        ram[addr + _k * 2] = (b >> 4) & 0x0F
                        ram[addr + _k * 2 + 1] = b & 0x0F
                        pos += 1
        assert bytes(ram[base_addr : base_addr + len(f1)]) == f1
        print(f"[av-test]   mode={mode:7s}: init={len(init_pkts)}pkts f0={sum(len(p) for p in pkts0):4d}B "
              f"delta_f1={sum(len(p) for p in pkts1):4d}B ({len(pkts1)}pkts)")

    # Verify MEM_NIBBLE cuts full 1000-byte quarter/color keyframes strictly in half (~508 B)
    rand_4bit = bytes([(i * 7 + 3) & 0x0F for i in range(1000)])
    nb_chunks, nb_eff, _, _ = build_delta_chunks(QUARTER_SCR_ADDR, rand_4bit, None, is_nibble=True)
    assert nb_eff == rand_4bit
    assert sum(len(c) for c in nb_chunks) <= 508, f"MEM_NIBBLE keyframe too big: {sum(len(c) for c in nb_chunks)}"

    # Verify hires clean vs wide vs dither: MEM_XOR_RLE round-trip & size comparison
    h_raw0 = generate_test_video("hires", 0)
    h_raw1 = generate_test_video("hires", 1)
    for st in ("clean", "wide", "dither"):
        h0 = encode_hires_frame(h_raw0, style=st)
        h1 = encode_hires_frame(h_raw1, h0, style=st)
        xc, xeff, xcnt, ccnt = build_xor_rle_chunks(HIRES_BMP_ADDR, h1, h0, max_bytes=8000)
        assert xeff == h1
        # Verify C64 wire reconstruction matches h1 identically
        import struct
        vram = bytearray(0x10000)
        vram[HIRES_BMP_ADDR : HIRES_BMP_ADDR + 8000] = h0
        for ch in xc:
            cid = ch[0]
            if cid == 0x0B:
                addr, elen = struct.unpack("<HH", ch[1:5])
                dec = rle_decode(ch[5 : 5 + elen])
                for k, b in enumerate(dec):
                    vram[addr + k] ^= b
            elif cid == 0x07:
                addr, elen = struct.unpack("<HH", ch[1:5])
                dec = rle_decode(ch[5 : 5 + elen])
                vram[addr : addr + len(dec)] = dec
            elif cid == 0x01:
                addr, length = struct.unpack("<HH", ch[1:5])
                vram[addr : addr + length] = ch[5 : 5 + length]
        assert bytes(vram[HIRES_BMP_ADDR : HIRES_BMP_ADDR + 8000]) == h1
        print(f"[av-test]   hires[{st:6s}]: delta_f1={sum(len(c) for c in xc):4d}B "
              f"(xor={xcnt} cell={ccnt})")
    # Verify interlaced hires leaves odd rows unchanged on even parity frame
    hi0 = encode_hires_frame(h_raw0, style="clean")
    hi1 = encode_hires_frame(h_raw1, hi0, style="clean", interlace_parity=0)
    for cell in range(1000):
        for py in (1, 3, 5, 7):
            assert hi1[cell * 8 + py] == hi0[cell * 8 + py], "interlace modified odd scanline on even parity"
    print("[av-test]   hires[interlace]: even/odd row preservation PASSED")

    # Verify sparse delta wins over span encoding when only a few scattered bytes change
    base_buf = bytes(1000)
    mut = bytearray(base_buf)
    for idx in (5, 111, 300, 742, 999):
        mut[idx] = 0x0A
    sp_chunks, sp_eff, sp_cnt, span_cnt = build_delta_chunks(QUARTER_SCR_ADDR, bytes(mut), base_buf)
    assert sp_cnt == 1 and span_cnt == 0 and sp_chunks[0][0] == 0x09 and len(sp_chunks[0]) == 17
    assert sp_eff == bytes(mut)

    # Test audio packing + packetization + cleanup
    tone = generate_test_tone_u8(200, DIGI_RATE_NTSC, [0.0, 0])
    packed = pack_u8_to_digi4(tone, gain=1.0)
    assert len(packed) == 100
    pkt_a = build_packet(0, [chunk_digi_pcm(packed)])
    assert len(pkt_a) == 106 and pkt_a[4] == 0x08 and pkt_a[5] == 100
    cleanup = build_cleanup_packet(1)
    assert len(cleanup) <= MAX_UCI_PACKET_BYTES and cleanup[4] == 0x08 and cleanup[5] == 0
    # Verify CIA2 Timer A latch calculation for runtime --audio-rate tuning
    r_ntsc = build_digi_rate_chunk(3000, ntsc=True)
    r_pal = build_digi_rate_chunk(3000, ntsc=False)
    assert r_ntsc[:5] == bytes([0x01, 0x04, 0xDD, 0x02, 0x00])
    assert struct.unpack("<H", r_ntsc[5:7])[0] == round(SID_CLOCK_NTSC / 3000)
    assert struct.unpack("<H", r_pal[5:7])[0] == round(SID_CLOCK_PAL / 3000)

    print("[av-test] All live A/V self-tests PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Live Camera Video + Mic Audio Streamer for C64")
    parser.add_argument("--host", default="192.168.1.64", help="C64 Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port on C64")
    parser.add_argument("--source-port", type=int, default=6400, help="Local UDP source port (6400)")
    parser.add_argument("--ntsc", action="store_true", help="NTSC timing (3576 Hz digi); default PAL (3445 Hz)")
    parser.add_argument("--mode", choices=["shade", "quarter", "color", "hires"], default="shade",
                        help="Video mode (default: shade 80x50 4-level grayscale)")
    parser.add_argument("--hires-style", choices=["clean", "wide", "dither"], default="clean",
                        help="Hires encoding style: clean (fast crisp), wide (160x100 2x2), dither (Bayer)")
    parser.add_argument("--no-xor", action="store_true",
                        help="Use stateless cell-aligned updates in hires mode (immune to XOR ghosting)")
    parser.add_argument("--interlace", action="store_true",
                        help="Alternate even/odd scanlines in hires mode (~2x smaller deltas)")
    parser.add_argument("--pkt-delay-us", type=int, default=85,
                        help="Per-byte pacing delay in microseconds (default: 85; raise if artifacts appear)")
    parser.add_argument("--no-ack", action="store_true",
                        help="Disable ACK_REQ flow-control auto-pacing")
    parser.add_argument("--color", type=int, default=1, help="Tint color for quarter/hires (default: 1 white, 13 green)")
    parser.add_argument("--device", default="/dev/video0", help="V4L2 camera device (default: /dev/video0)")
    parser.add_argument("--fps", type=int, default=0, help="Target video fps (default: 10 quarter/color, 4 hires)")
    parser.add_argument("--threshold", type=int, default=-1, help="Fixed luma threshold for quarter mode (-1 = auto)")
    parser.add_argument("--no-mirror", action="store_true", help="Disable horizontal mirror on webcam")
    parser.add_argument("--no-audio", action="store_true", help="Disable audio streaming")
    parser.add_argument("--audio-rate", type=int, default=3000,
                        help="4-bit digi sample rate in Hz (1500..6000, default: 3000 balanced CPU/voice)")
    parser.add_argument("--audio-file", help="Stream audio from a file (mp3/wav/etc.) instead of mic")
    parser.add_argument("--gain", type=float, default=2.5, help="Audio gain multiplier for 4-bit digi (default: 2.5)")
    parser.add_argument("--test-pattern", action="store_true", help="Use synthetic video instead of camera")
    parser.add_argument("--test-tone", action="store_true", help="Use synthetic arpeggio instead of mic")
    parser.add_argument("--duration", type=float, default=0.0, help="Duration in seconds (0 = until Ctrl+C)")
    parser.add_argument("--test", action="store_true", help="Run automated A/V self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    if not args.test_pattern and not shutil.which("ffmpeg"):
        print("[av] ERROR: ffmpeg is required for camera/mic capture.", file=sys.stderr)
        sys.exit(1)

    sample_rate = args.audio_rate if args.audio_rate > 0 else (DIGI_RATE_NTSC if args.ntsc else DIGI_RATE_PAL)
    rate_chunk = build_digi_rate_chunk(sample_rate, args.ntsc)
    target_fps = args.fps if args.fps > 0 else (15 if args.mode in ("shade", "quarter", "color") else 6)
    video_dt = 1.0 / target_fps
    base_addr = QUARTER_SCR_ADDR if args.mode in ("shade", "quarter") else COLOR_RAM_ADDR if args.mode == "color" else HIRES_BMP_ADDR
    max_vid_bytes = 1200 if args.mode in ("shade", "quarter", "color") else 1400
    thresh_state = [-1.0]

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", args.source_port))
    except OSError as exc:
        print(f"[av] WARNING: could not bind source port {args.source_port}: {exc}", file=sys.stderr)
    sock.setblocking(False)
    expected_host = args.host if all(c.isdigit() or c == "." for c in args.host) else None
    target = (args.host, args.port)

    stop_evt = threading.Event()
    vid_proc: subprocess.Popen | None = None
    aud_proc: subprocess.Popen | None = None
    vid_q: queue.Queue = queue.Queue(maxsize=2)
    aud_q: queue.Queue = queue.Queue(maxsize=32)

    # Start capture pipelines
    if not args.test_pattern:
        v_bytes = 80 * 50 if args.mode in ("shade", "quarter") else 40 * 25 * 3 if args.mode == "color" else 320 * 200
        vid_proc = _start_ffmpeg_video(args.device, args.mode, target_fps, mirror=not args.no_mirror)
        threading.Thread(target=_reader_thread, args=(vid_proc, v_bytes, vid_q, stop_evt, True), daemon=True).start()

    # Audio chunk size: ~100 ms of 4-bit packed samples (~178 B at 3576 Hz -> low overhead)
    aud_samples_per_pkt = (sample_rate // 10) & ~1
    if not args.no_audio and not args.test_tone:
        aud_proc = _start_ffmpeg_audio(sample_rate, args.audio_file)
        threading.Thread(target=_reader_thread, args=(aud_proc, aud_samples_per_pkt, aud_q, stop_evt, False), daemon=True).start()

    seq = 0
    region = "NTSC" if args.ntsc else "PAL"
    print(f"[av] Streaming mode={args.mode} ({target_fps} fps, sparse+RLE deltas) + "
          f"{'no audio' if args.no_audio else f'{sample_rate} Hz 4-bit digi'} -> {target[0]}:{target[1]} ({region})")
    print("[av] Press Ctrl+C to stop.")

    try:
        # Send mode init packets with safe pacing
        init_pkts, seq = build_video_init_packets(args.mode, args.color, seq)
        for p in init_pkts:
            sock.sendto(p, target)
            time.sleep(max(0.015, len(p) * 0.00008))

        tone_state = [0.0, 0]
        prev_encoded: bytes | None = None
        start_time = time.monotonic()
        next_audio_t = start_time
        next_video_t = start_time
        stat_t = start_time
        stat_frames = 0
        stat_vid_bytes = 0
        stat_aud_bytes = 0
        stat_sparse = 0
        stat_span = 0
        heal_row = 0
        frame = 0
        audio_dt = aud_samples_per_pkt / sample_rate

        # Probe ACK_REQ (0x0C) flow control once after init packets
        ack_active = False
        ack_tok = 0
        ack_waiting: int | None = None
        ack_deadline = 0.0
        if not args.no_ack:
            probe_tok = 1
            sock.sendto(build_packet(seq, [chunk_ack_req(probe_tok)]), target)
            seq = (seq + 1) & 0xFF
            p_end = time.monotonic() + 0.18
            while time.monotonic() < p_end:
                peer, tok = poll_replies(sock, expected_host)
                if peer is not None and peer[1] != target[1]:
                    target = (target[0], peer[1])
                if tok == probe_tok:
                    ack_active = True
                    ack_tok = 2
                    break
                time.sleep(0.004)
            if ack_active:
                print("[av] ACK flow control ACTIVE (zero-drop auto-pacing!)")
            else:
                print("[av] No ACK reply — using paced mode (--pkt-delay-us)")

        # Pre-buffer 2 audio packets (~200 ms) so playback starts smooth, and set CIA2 Timer A rate
        if not args.no_audio:
            for pre_i in range(2):
                if args.test_tone:
                    raw_a = generate_test_tone_u8(aud_samples_per_pkt, sample_rate, tone_state)
                else:
                    try:
                        raw_a = aud_q.get(timeout=0.5)
                    except queue.Empty:
                        break
                pre_chunks = [chunk_digi_pcm(pack_u8_to_digi4(raw_a, args.gain))]
                if pre_i == 0:
                    pre_chunks.append(rate_chunk)  # override $DD04/$DD05 after digi starts
                pkt_a = build_packet(seq, pre_chunks)
                sock.sendto(pkt_a, target)
                seq = (seq + 1) & 0xFF
                time.sleep(0.018)

        while args.duration <= 0 or (time.monotonic() - start_time) < args.duration:
            peer, got_ack = poll_replies(sock, expected_host)
            if peer is not None and peer[1] != target[1]:
                target = (target[0], peer[1])
            if ack_waiting is not None and got_ack == ack_waiting:
                ack_waiting = None

            now = time.monotonic()
            if ack_waiting is not None and now >= ack_deadline:
                ack_waiting = None  # rare dropped ACK -> recover immediately
            sent_something = False

            # Gather pending DIGI_PCM audio chunk (coalesced with video delta when possible!)
            aud_chunk: bytes | None = None
            if not args.no_audio and now >= next_audio_t:
                raw_a = None
                if args.test_tone:
                    raw_a = generate_test_tone_u8(aud_samples_per_pkt, sample_rate, tone_state)
                else:
                    try:
                        raw_a = aud_q.get_nowait()
                    except queue.Empty:
                        pass
                if raw_a is not None:
                    packed_a = pack_u8_to_digi4(raw_a, args.gain)
                    aud_chunk = chunk_digi_pcm(packed_a)
                    stat_aud_bytes += len(packed_a)
                next_audio_t += audio_dt
                if next_audio_t < now - 0.15:
                    next_audio_t = now

            # Gather video delta chunks (gated on ACK when active so C64 never drops frames)
            vid_chunks: list[bytes] = []
            if now >= next_video_t and ack_waiting is None:
                raw_v = None
                if args.test_pattern:
                    raw_v = generate_test_video(args.mode, frame)
                else:
                    try:
                        raw_v = vid_q.get_nowait()
                    except queue.Empty:
                        pass
                if raw_v is not None:
                    if args.mode == "shade":
                        encoded = encode_shade_frame(raw_v, prev_encoded)
                        vid_chunks, prev_encoded, sp_cnt, sn_cnt = build_delta_chunks(
                            base_addr, encoded, prev_encoded, max_bytes=max_vid_bytes
                        )
                    elif args.mode == "quarter":
                        encoded = encode_quarter_frame(raw_v, args.threshold, prev_encoded, thresh_state)
                        vid_chunks, prev_encoded, sp_cnt, sn_cnt = build_delta_chunks(
                            base_addr, encoded, prev_encoded, max_bytes=max_vid_bytes, is_nibble=True
                        )
                    elif args.mode == "color":
                        encoded = encode_color_frame(raw_v, prev_encoded)
                        vid_chunks, prev_encoded, sp_cnt, sn_cnt = build_delta_chunks(
                            base_addr, encoded, prev_encoded, max_bytes=max_vid_bytes, is_nibble=True
                        )
                    else:
                        parity = (frame & 1) if (args.interlace and prev_encoded is not None) else None
                        encoded = encode_hires_frame(
                            raw_v, prev_encoded, style=args.hires_style,
                            threshold=args.threshold, thresh_state=thresh_state,
                            interlace_parity=parity,
                        )
                        if prev_encoded is None or args.no_xor:
                            vid_chunks, prev_encoded, sp_cnt, sn_cnt = build_hires_cell_chunks(
                                base_addr, encoded, prev_encoded, max_bytes=max_vid_bytes
                            )
                        else:
                            vid_chunks, prev_encoded, sp_cnt, sn_cnt = build_xor_rle_chunks(
                                base_addr, encoded, prev_encoded, max_bytes=max_vid_bytes
                            )
                            # Self-healing rolling keyframe strip (1 row = 320 B every 2nd frame)
                            if (frame % 2) == 0 and sum(len(c) for c in vid_chunks) < max_vid_bytes - 180:
                                r_off = heal_row * 320
                                vid_chunks.append(chunk_mem_auto(base_addr + r_off, encoded[r_off : r_off + 320]))
                                heal_row = (heal_row + 1) % 25
                    stat_sparse += sp_cnt
                    stat_span += sn_cnt
                    stat_frames += 1
                    frame += 1
                next_video_t = now + video_dt

            # Coalesce audio + video deltas into minimum UDP packets
            if aud_chunk is not None or vid_chunks:
                if ack_active and vid_chunks:
                    vid_chunks.append(chunk_ack_req(ack_tok))
                    ack_waiting = ack_tok
                    ack_deadline = now + 0.20
                    ack_tok = (ack_tok + 1) & 0xFF
                pkts, seq = pack_chunks_to_packets(vid_chunks, seq, leading_chunk=aud_chunk)
                us_per_byte = args.pkt_delay_us * (1e-6)
                for idx_p, p in enumerate(pkts):
                    sock.sendto(p, target)
                    if vid_chunks:
                        stat_vid_bytes += len(p)
                    if not ack_active:
                        min_d = 0.015 if args.mode == "hires" else 0.010
                        time.sleep(max(min_d, len(p) * us_per_byte))
                    elif idx_p + 1 < len(pkts):
                        # Tiny spacing only between packets inside a multi-packet burst
                        time.sleep(0.010)
                sent_something = True

            if now - stat_t >= 1.5:
                dt = now - stat_t
                avg_v = (stat_vid_bytes // stat_frames) if stat_frames else 0
                print(f"[av] fps={stat_frames / dt:4.1f} avg_vid={avg_v:3d}B "
                      f"sparse={stat_sparse} span={stat_span} audio={int(stat_aud_bytes / dt)}B/s")
                stat_t = now
                stat_frames = stat_vid_bytes = stat_aud_bytes = stat_sparse = stat_span = 0

            if not sent_something:
                time.sleep(0.004)
    except KeyboardInterrupt:
        print("\n[av] Stopped by user.")
    finally:
        stop_evt.set()
        for proc in (vid_proc, aud_proc):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        time.sleep(0.10)
        for i in range(3):
            cleanup = build_cleanup_packet((seq + i) & 0xFF)
            sock.sendto(cleanup, target)
            if i < 2:
                time.sleep(0.08)
        sock.close()
        print("[av] Stopped digi audio and restored status screen.")


if __name__ == "__main__":
    main()
