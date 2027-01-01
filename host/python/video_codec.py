"""Live video frame encoders, delta codecs (SPARSE/NIBBLE/RLE/XOR_RLE), and test generators."""

import math
import struct

from host.python.palette import C64_PALETTE, color_dist2, encode_hires_frame, nearest_c64
from host.python.protocol import (
    MAX_UCI_PACKET_BYTES,
    SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
    build_packet,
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


def encode_shade_color_frame(
    rgb_80x50: bytes,
    prev_codes: bytes | None = None,
    prev_colors: bytes | None = None,
    deadband: int = 12,
    color_deadband: int = 1200,
) -> tuple[bytes, bytes]:
    """Encode 80x50 RGB24 -> (shade_codes_1000b, color_ram_1000b) = 64 perceived colors!

    Pairs the fast 4-level ordered-dither shade charset ($3000/$3800) with per-cell
    Color RAM ($D800, MEM_NIBBLE) — huge color jump at ~10-15 fps with zero C64 changes.
    """
    if len(rgb_80x50) != 80 * 50 * 3:
        raise ValueError(f"Expected 12000 bytes (80x50 RGB24), got {len(rgb_80x50)}")
    gray = bytes(
        (rgb_80x50[i] * 77 + rgb_80x50[i + 1] * 150 + rgb_80x50[i + 2] * 29) >> 8
        for i in range(0, 80 * 50 * 3, 3)
    )
    codes = encode_shade_frame(gray, prev_codes=prev_codes, deadband=deadband)

    # Pick one vibrant C64 hue per 2x2 cell (excluding black so shade pattern carries luma)
    non_black = list(range(1, 16))
    use_prev = prev_colors is not None and len(prev_colors) == 1000 and color_deadband > 0
    colors = bytearray(1000)
    for cy in range(25):
        r0 = (cy * 2) * 80 * 3
        r1 = r0 + 80 * 3
        row_out = cy * 40
        for cx in range(40):
            x = cx * 6
            sr = (rgb_80x50[r0 + x] + rgb_80x50[r0 + x + 3] + rgb_80x50[r1 + x] + rgb_80x50[r1 + x + 3]) >> 2
            sg = (rgb_80x50[r0 + x + 1] + rgb_80x50[r0 + x + 4] + rgb_80x50[r1 + x + 1] + rgb_80x50[r1 + x + 4]) >> 2
            sb = (rgb_80x50[r0 + x + 2] + rgb_80x50[r0 + x + 5] + rgb_80x50[r1 + x + 2] + rgb_80x50[r1 + x + 5]) >> 2
            # Normalize cell hue brightness gently so dark red still picks red (not dk-gray)
            mx = max(sr, sg, sb, 1)
            if mx > 16 and mx < 192:
                sc = min(2.4, 192.0 / mx)
                rgb = (min(255, int(sr * sc)), min(255, int(sg * sc)), min(255, int(sb * sc)))
            else:
                rgb = (sr, sg, sb)
            best = nearest_c64(rgb, non_black)
            idx = row_out + cx
            if use_prev and best != prev_colors[idx]:
                old_c = prev_colors[idx]
                if old_c in non_black and color_dist2(rgb, C64_PALETTE[old_c]) - color_dist2(rgb, C64_PALETTE[best]) < color_deadband:
                    best = old_c
            colors[idx] = best
    return codes, bytes(colors)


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
        best = nearest_c64(rgb, all_colors)
        if use_prev and best != prev_colors[i]:
            old_c = prev_colors[i]
            if color_dist2(rgb, C64_PALETTE[old_c]) - color_dist2(rgb, C64_PALETTE[best]) < deadband:
                best = old_c
        out[i] = best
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
        # Greedily grow raw slice while RLE-encoded delta fits in one datagram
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
    """Pack variable-sized chunks into <= MAX_UCI_PACKET_BYTES UDP datagrams, optionally leading with DIGI_PCM."""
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
    """Convenience wrapper returning packed <= MAX_UCI_PACKET_BYTES delta packets."""
    chunks, eff, _, _ = build_delta_chunks(base_addr, new_data, prev_data, max_bytes=max_packets * 490, min_gap=min_gap)
    pkts, seq = pack_chunks_to_packets(chunks, seq)
    return pkts[:max_packets], seq, eff


def build_video_init_packets(mode: str, tint_color: int, seq: int) -> tuple[list[bytes], int]:
    """Build setup packets for shade / quarter / color / hires mode."""
    pkts: list[bytes] = []
    tint = tint_color & 0x0F
    if mode in ("shade", "shade-color"):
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
    elif mode == "koala":
        pkts.append(build_packet(seq, [
            chunk_raster_list([]),
            chunk_sprite_list([]),
            chunk_mem_rle(COLOR_RAM_ADDR, b"\x00" * 1000),
            chunk_mem_rle(HIRES_SCR_ADDR, b"\x00" * 1000),
            chunk_mem_rle(HIRES_BMP_ADDR, b"\x00" * 2000),
        ]))
        seq = (seq + 1) & 0xFF
        for off in (2000, 4000, 6000):
            pkts.append(build_packet(seq, [chunk_mem_rle(HIRES_BMP_ADDR + off, b"\x00" * 2000)]))
            seq = (seq + 1) & 0xFF
        pkts.append(build_packet(seq, [
            chunk_mem_write(0xD021, b"\x00"),
            chunk_flip(1, HIRES_D018, d016=0x18, d011=HIRES_D011),
        ]))
        seq = (seq + 1) & 0xFF
    else:  # hires / hires-gray / hires-color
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


def pack_soft_digi4(pcm_u8: bytes, gain: float = 2.5) -> bytes:
    """DC-center and soft-limit (tanh) before 4-bit packing for clean 8580 SID playback."""
    from host.python.protocol import pack_u8_to_digi4

    if gain <= 1.05:
        return pack_u8_to_digi4(pcm_u8, gain=gain)
    mean = sum(pcm_u8) / max(1, len(pcm_u8))
    scale = gain / 120.0
    shaped = bytes(
        max(0, min(255, int(round(128.0 + 120.0 * math.tanh((b - mean) * scale)))))
        for b in pcm_u8
    )
    return pack_u8_to_digi4(shaped, gain=1.0)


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
    if mode == "shade-color":
        w, h = 80, 50
        buf = bytearray(w * h * 3)
        t = frame * 0.15
        for y in range(h):
            for x in range(w):
                r = int(127 + 127 * math.sin(x * 0.12 + t))
                g = int(127 + 127 * math.sin(y * 0.15 - t * 0.8))
                b = int(127 + 127 * math.cos((x + y) * 0.08 + t * 0.6))
                off = (y * w + x) * 3
                buf[off : off + 3] = (r, g, b)
        return bytes(buf)
    if mode == "koala":
        w, h = 160, 200
        bx = 80 + 48 * math.sin(frame * 0.25)
        by = 100 + 55 * math.cos(frame * 0.19)
        buf = bytearray(w * h * 3)
        for y in range(0, h, 2):
            dy = y - by
            for x in range(w):
                dx = (x - bx) * 2
                if dx * dx + dy * dy < 1600:
                    rgb = (240, 220, 80)
                else:
                    r = int(127 + 110 * math.sin(x * 0.06 + frame * 0.2))
                    g = int(127 + 110 * math.sin(y * 0.05 - frame * 0.15))
                    b = int(127 + 110 * math.cos((x * 2 + y) * 0.025 + frame * 0.1))
                    rgb = (r, g, b)
                off = (y * w + x) * 3
                buf[off : off + 3] = rgb
                buf[off + w * 3 : off + w * 3 + 3] = rgb
        return bytes(buf)
    if mode == "hires-color":
        w, h = 320, 200
        bx = 160 + 95 * math.sin(frame * 0.25)
        by = 100 + 55 * math.cos(frame * 0.19)
        buf = bytearray(w * h * 3)
        for y in range(0, h, 2):
            dy = y - by
            for x in range(0, w, 2):
                dx = x - bx
                if dx * dx + dy * dy < 1600:
                    rgb = (240, 220, 80)  # bright yellow orb
                else:
                    r = int(127 + 110 * math.sin(x * 0.03 + frame * 0.2))
                    g = int(127 + 110 * math.sin(y * 0.05 - frame * 0.15))
                    b = int(127 + 110 * math.cos((x + y) * 0.025 + frame * 0.1))
                    rgb = (r, g, b)
                off = (y * w + x) * 3
                buf[off : off + 6] = rgb * 2
                buf[off + w * 3 : off + w * 3 + 6] = rgb * 2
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


