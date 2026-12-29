#!/usr/bin/env python3
"""Host-side drawing canvas (points, lines, rects, circles, ellipses) for C64 bitmaps.

Supports both VIC-II bitmap modes (matching docs/MEMORY_MAP.md):
  - hires (320x200): 1 bit/pixel, fg/bg color pair per 8x8 cell, Bank 1 <-> Bank 2 double-buffered
  - koala (160x200): 2 bits/pixel (double-wide), global bg + 3 colors per 8x8 cell

Tracks dirty bytes and flushes minimal MEM_SPARSE / MEM_RLE / MEM_WRITE deltas directly
to the C64 over UDP using C64Session (no C64 binary changes required!).

Example:
    from host.python.canvas import C64Canvas
    from host.python.client import C64Session

    with C64Session("10.0.0.34", ntsc=True) as c64:
        cv = C64Canvas(mode="hires", fg=1, bg=6)
        cv.present(c64)
        cv.rect(10, 10, 300, 180, color=1)
        cv.line(10, 10, 309, 189, color=1)
        cv.circle(160, 100, 50, color=1)
        cv.ellipse(160, 100, 100, 40, color=1)
        cv.flush(c64)

CLI demo:
    python3 host/canvas.py --host 10.0.0.34 --ntsc --mode hires
    python3 host/canvas.py --host 10.0.0.34 --ntsc --mode koala
    python3 host/canvas.py --test
"""

import argparse
import math
import time

from host.python.bitmap import BITMAP_BANKS, BITMAP_D011, BITMAP_D018, BG0_REG_ADDR, COLOR_RAM_ADDR, HIRES_D016, KOALA_D016, build_bitmap_packets
from host.python.palette import C64BitmapFrame
from host.python.protocol import (
    MAX_UCI_PACKET_BYTES,
    build_packet,
    chunk_flip,
    chunk_mem_auto,
    chunk_mem_sparse,
    chunk_mem_write,
    chunk_raster_list,
    chunk_sprite_list,
)


def _pack_sparse_or_spans(base_addr: int, data: bytes, prev: bytes) -> list[bytes]:
    """Encode only changed bytes between `prev` and `data` into minimal chunks."""
    diffs = [(i, data[i]) for i in range(len(data)) if data[i] != prev[i]]
    if not diffs:
        return []

    # Candidate A: MEM_SPARSE (2 B header + 3 B per changed byte, max 250/chunk)
    sparse_cost = len(diffs) * 3 + 2 * ((len(diffs) + 249) // 250)

    # Candidate B: contiguous spans merged across small gaps (<= 6 bytes)
    spans: list[tuple[int, int]] = []
    i = 0
    n = len(data)
    while i < n:
        if data[i] != prev[i]:
            start = i
            end = i + 1
            gap = 0
            i += 1
            while i < n:
                if data[i] != prev[i]:
                    end = i + 1
                    gap = 0
                else:
                    gap += 1
                    if gap >= 6:
                        break
                i += 1
            spans.append((start, end))
        else:
            i += 1

    max_payload = MAX_UCI_PACKET_BYTES - 9
    span_chunks: list[bytes] = []
    for start, end in spans:
        pos = start
        while pos < end:
            clen = min(end - pos, max_payload)
            span_chunks.append(chunk_mem_auto(base_addr + pos, data[pos : pos + clen]))
            pos += clen
    span_cost = sum(len(c) for c in span_chunks)

    if sparse_cost <= span_cost:
        out: list[bytes] = []
        for k in range(0, len(diffs), 250):
            batch = diffs[k : k + 250]
            out.append(chunk_mem_sparse([(base_addr + idx, val) for idx, val in batch]))
        return out
    return span_chunks


def _pack_chunks(chunks: list[bytes], seq: int) -> tuple[list[bytes], int]:
    pkts: list[bytes] = []
    cur: list[bytes] = []
    cur_size = 4
    for ch in chunks:
        if cur and cur_size + len(ch) > MAX_UCI_PACKET_BYTES:
            pkts.append(build_packet(seq, cur))
            seq = (seq + 1) & 0xFF
            cur = []
            cur_size = 4
        cur.append(ch)
        cur_size += len(ch)
    if cur:
        pkts.append(build_packet(seq, cur))
        seq = (seq + 1) & 0xFF
    return pkts, seq


class C64Canvas:
    """In-memory C64 bitmap canvas with integer raster primitives and delta flushing."""

    def __init__(self, mode: str = "hires", fg: int = 1, bg: int = 0):
        if mode not in ("hires", "koala"):
            raise ValueError(f"Unsupported canvas mode: {mode!r} (expected 'hires' or 'koala')")
        self.mode = mode
        self.width = 320 if mode == "hires" else 160
        self.height = 200
        self.default_fg = fg & 0x0F
        self.bg_color = bg & 0x0F

        self.bitmap = bytearray(8000)
        self.screen = bytearray(1000)
        self.color_ram = bytearray(1000) if mode == "koala" else None

        # Koala per-cell color slot cache: [c1, c2, c3] assigned lazily as colors are drawn
        self._koala_slots: list[list[int]] = [[] for _ in range(1000)]

        # Track what the C64 currently holds per bank for minimal delta flushing
        self._last_bmp: dict[int, bytes] = {}
        self._last_scr: dict[int, bytes] = {}
        self._last_col: bytes | None = None
        self._last_bg: int | None = None
        self._bank_idx = 0

        self.clear(bg=self.bg_color, fg=self.default_fg)

    def clear(self, bg: int | None = None, fg: int | None = None) -> None:
        """Clear the entire canvas."""
        if bg is not None:
            self.bg_color = bg & 0x0F
        if fg is not None:
            self.default_fg = fg & 0x0F
        self.bitmap[:] = b"\x00" * 8000
        if self.mode == "hires":
            attr = ((self.default_fg & 0x0F) << 4) | (self.bg_color & 0x0F)
            self.screen[:] = bytes([attr]) * 1000
        else:
            self.screen[:] = b"\x00" * 1000
            assert self.color_ram is not None
            self.color_ram[:] = b"\x00" * 1000
            self._koala_slots = [[] for _ in range(1000)]

    def _koala_slot_for(self, cell_idx: int, color: int) -> int:
        color &= 0x0F
        if color == self.bg_color:
            return 0
        slots = self._koala_slots[cell_idx]
        if color in slots:
            return slots.index(color) + 1
        if len(slots) < 3:
            slots.append(color)
            slot = len(slots)
            if slot == 1:
                self.screen[cell_idx] = (color << 4) | (self.screen[cell_idx] & 0x0F)
            elif slot == 2:
                self.screen[cell_idx] = (self.screen[cell_idx] & 0xF0) | color
            else:
                assert self.color_ram is not None
                self.color_ram[cell_idx] = color
            return slot
        # Cell already has 3 non-bg colors: reuse last slot (slot 3) to avoid silent drop
        return 3

    def point(self, x: int, y: int, color: int = 1) -> None:
        """Draw a single pixel at (x, y); out-of-bounds coordinates are clipped silently."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            return
        cy, py = y >> 3, y & 7
        if self.mode == "hires":
            cx, px = x >> 3, x & 7
            cell_idx = cy * 40 + cx
            byte_off = cell_idx * 8 + py
            mask = 0x80 >> px
            if color:
                self.bitmap[byte_off] |= mask
            else:
                self.bitmap[byte_off] &= ~mask & 0xFF
        else:
            cx, px = x >> 2, x & 3
            cell_idx = cy * 40 + cx
            byte_off = cell_idx * 8 + py
            slot = self._koala_slot_for(cell_idx, color)
            shift = 6 - px * 2
            self.bitmap[byte_off] = (self.bitmap[byte_off] & ~(0x03 << shift)) | (slot << shift)

    def line(self, x0: int, y0: int, x1: int, y1: int, color: int = 1) -> None:
        """Draw a line from (x0, y0) to (x1, y1) using integer Bresenham."""
        dx = abs(x1 - x0)
        dy = -abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        while True:
            self.point(x0, y0, color)
            if x0 == x1 and y0 == y1:
                break
            e2 = err * 2
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def _hline(self, x0: int, x1: int, y: int, color: int) -> None:
        if y < 0 or y >= self.height:
            return
        if x0 > x1:
            x0, x1 = x1, x0
        x0 = max(0, x0)
        x1 = min(self.width - 1, x1)
        for x in range(x0, x1 + 1):
            self.point(x, y, color)

    def rect(self, x: int, y: int, w: int, h: int, color: int = 1, fill: bool = False) -> None:
        """Draw an axis-aligned rectangle (outline or filled)."""
        if w <= 0 or h <= 0:
            return
        x1 = x + w - 1
        y1 = y + h - 1
        if fill:
            for py in range(max(0, y), min(self.height - 1, y1) + 1):
                self._hline(x, x1, py, color)
        else:
            self._hline(x, x1, y, color)
            if y1 != y:
                self._hline(x, x1, y1, color)
            for py in range(y + 1, y1):
                self.point(x, py, color)
                if x1 != x:
                    self.point(x1, py, color)

    def circle(self, cx: int, cy: int, r: int, color: int = 1, fill: bool = False) -> None:
        """Draw a circle centered at (cx, cy) with radius r (integer midpoint algorithm)."""
        if r < 0:
            return
        if r == 0:
            self.point(cx, cy, color)
            return
        x = r
        y = 0
        err = 1 - r
        while x >= y:
            if fill:
                self._hline(cx - x, cx + x, cy + y, color)
                self._hline(cx - x, cx + x, cy - y, color)
                self._hline(cx - y, cx + y, cy + x, color)
                self._hline(cx - y, cx + y, cy - x, color)
            else:
                self.point(cx + x, cy + y, color)
                self.point(cx - x, cy + y, color)
                self.point(cx + x, cy - y, color)
                self.point(cx - x, cy - y, color)
                self.point(cx + y, cy + x, color)
                self.point(cx - y, cy + x, color)
                self.point(cx + y, cy - x, color)
                self.point(cx - y, cy - x, color)
            y += 1
            if err < 0:
                err += 2 * y + 1
            else:
                x -= 1
                err += 2 * (y - x + 1)

    def ellipse(self, cx: int, cy: int, rx: int, ry: int, color: int = 1, fill: bool = False) -> None:
        """Draw an ellipse centered at (cx, cy) with radii (rx, ry) (midpoint algorithm)."""
        if rx < 0 or ry < 0:
            return
        if rx == 0 and ry == 0:
            self.point(cx, cy, color)
            return
        if rx == 0:
            self.line(cx, cy - ry, cx, cy + ry, color)
            return
        if ry == 0:
            self._hline(cx - rx, cx + rx, cy, color)
            return

        rx2 = rx * rx
        ry2 = ry * ry
        two_rx2 = 2 * rx2
        two_ry2 = 2 * ry2

        def plot4(px: int, py: int) -> None:
            if fill:
                self._hline(cx - px, cx + px, cy + py, color)
                if py != 0:
                    self._hline(cx - px, cx + px, cy - py, color)
            else:
                self.point(cx + px, cy + py, color)
                self.point(cx - px, cy + py, color)
                self.point(cx + px, cy - py, color)
                self.point(cx - px, cy - py, color)

        # Region 1
        x = 0
        y = ry
        px = 0
        py = two_rx2 * y
        p = round(ry2 - (rx2 * ry) + (0.25 * rx2))
        while px < py:
            plot4(x, y)
            x += 1
            px += two_ry2
            if p < 0:
                p += ry2 + px
            else:
                y -= 1
                py -= two_rx2
                p += ry2 + px - py

        # Region 2
        p = round(ry2 * (x + 0.5) * (x + 0.5) + rx2 * (y - 1) * (y - 1) - rx2 * ry2)
        while y >= 0:
            plot4(x, y)
            y -= 1
            py -= two_rx2
            if p > 0:
                p += rx2 - py
            else:
                x += 1
                px += two_ry2
                p += rx2 - py + px

    def to_bitmap_frame(self) -> C64BitmapFrame:
        return C64BitmapFrame(
            mode=self.mode,
            bitmap=bytes(self.bitmap),
            screen=bytes(self.screen),
            color_ram=bytes(self.color_ram) if self.color_ram is not None else None,
            bg_color=self.bg_color,
        )

    def build_present_packets(self, bank_idx: int = 0, start_seq: int = 0, clear_overlays: bool = True) -> tuple[list[bytes], int]:
        """Build full bitmap + mode-switch packets for the initial frame."""
        pkts, seq = build_bitmap_packets(self.to_bitmap_frame(), bank_idx=bank_idx, start_seq=start_seq, clear_overlays=clear_overlays)
        self._bank_idx = bank_idx & 1
        self._last_bmp[self._bank_idx] = bytes(self.bitmap)
        self._last_scr[self._bank_idx] = bytes(self.screen)
        if self.mode == "koala" and self.color_ram is not None:
            self._last_col = bytes(self.color_ram)
            self._last_bg = self.bg_color
        return pkts, seq

    def build_delta_packets(self, bank_idx: int | None = None, start_seq: int = 0, emit_flip: bool = False) -> tuple[list[bytes], int]:
        """Build minimal MEM_SPARSE / MEM_RLE / MEM_WRITE delta packets since last flush."""
        bi = self._bank_idx if bank_idx is None else (bank_idx & 1)
        vic_bank, scr_addr, bmp_addr = BITMAP_BANKS[bi]
        cur_bmp = bytes(self.bitmap)
        cur_scr = bytes(self.screen)
        chunks: list[bytes] = []

        if bi in self._last_bmp:
            chunks.extend(_pack_sparse_or_spans(bmp_addr, cur_bmp, self._last_bmp[bi]))
        else:
            chunks.extend(_pack_sparse_or_spans(bmp_addr, cur_bmp, b"\x00" * 8000))

        if bi in self._last_scr:
            chunks.extend(_pack_sparse_or_spans(scr_addr, cur_scr, self._last_scr[bi]))
        else:
            chunks.extend(_pack_sparse_or_spans(scr_addr, cur_scr, b"\x00" * 1000))

        if self.mode == "koala" and self.color_ram is not None:
            cur_col = bytes(self.color_ram)
            if self._last_col is not None:
                chunks.extend(_pack_sparse_or_spans(COLOR_RAM_ADDR, cur_col, self._last_col))
            else:
                chunks.extend(_pack_sparse_or_spans(COLOR_RAM_ADDR, cur_col, b"\x00" * 1000))
            if self._last_bg != self.bg_color:
                chunks.append(chunk_mem_write(BG0_REG_ADDR, bytes([self.bg_color])))
            self._last_col = cur_col
            self._last_bg = self.bg_color

        if emit_flip:
            d016 = KOALA_D016 if self.mode == "koala" else HIRES_D016
            chunks.append(chunk_raster_list([]))
            chunks.append(chunk_sprite_list([]))
            chunks.append(chunk_flip(vic_bank, BITMAP_D018, d016=d016, d011=BITMAP_D011))

        self._last_bmp[bi] = cur_bmp
        self._last_scr[bi] = cur_scr
        self._bank_idx = bi

        if not chunks:
            return [], start_seq
        return _pack_chunks(chunks, start_seq)

    def present(self, session, bank_idx: int = 0) -> None:
        """Send full initial bitmap and switch VIC-II to canvas mode (retries final FLIP)."""
        pkts, session.seq = self.build_present_packets(bank_idx=bank_idx, start_seq=session.seq)
        for idx, pkt in enumerate(pkts):
            is_last = idx == len(pkts) - 1
            times = 3 if (is_last and session._client is not None) else 1
            for r in range(times):
                session._emit(pkt)
                if r + 1 < times:
                    time.sleep(0.035)
            if session._client is not None and not is_last:
                time.sleep(max(0.015, len(pkt) * 0.00010))

    def flush(self, session, bank_idx: int | None = None, emit_flip: bool = False) -> int:
        """Send minimal delta updates to the C64. Returns number of packets sent."""
        pkts, session.seq = self.build_delta_packets(bank_idx=bank_idx, start_seq=session.seq, emit_flip=emit_flip)
        for idx, pkt in enumerate(pkts):
            session._emit(pkt)
            if session._client is not None and idx + 1 < len(pkts):
                time.sleep(max(0.010, len(pkt) * 0.00008))
        return len(pkts)

    def flip(self, session) -> int:
        """Flush changes into the hidden VIC bank and flip atomically on vblank."""
        next_bank = self._bank_idx ^ 1
        return self.flush(session, bank_idx=next_bank, emit_flip=True)


def _get_pixel(cv: C64Canvas, x: int, y: int) -> int:
    cy, py = y >> 3, y & 7
    if cv.mode == "hires":
        cx, px = x >> 3, x & 7
        return 1 if (cv.bitmap[(cy * 40 + cx) * 8 + py] & (0x80 >> px)) else 0
    cx, px = x >> 2, x & 3
    shift = 6 - px * 2
    return (cv.bitmap[(cy * 40 + cx) * 8 + py] >> shift) & 0x03


def render_anim_frame(cv: C64Canvas, frame: int) -> None:
    """Clear and redraw all drawing primitives (points, lines, rects, circles, ellipses) for `frame`."""
    cv.clear()
    t = frame * 0.14
    if cv.mode == "hires":
        # Outer frame + twinkling star points
        cv.rect(2, 2, 316, 196, color=1)
        for s in range(12):
            sx = int((s * 73 + frame * (5 + (s % 4))) % 308) + 6
            sy = int((s * 41 + int(20 * math.sin(t + s))) % 184) + 8
            cv.point(sx, sy, 1)
        # Rotating starburst lines
        cx, cy = 160, 100
        for k in range(6):
            ang = t * 0.6 + k * (math.pi / 3.0)
            cv.line(cx, cy, int(cx + 88 * math.cos(ang)), int(cy + 58 * math.sin(ang)), color=1)
        # Pulsing rectangle
        rw = int(60 + 24 * math.sin(t * 1.1))
        rh = int(34 + 14 * math.cos(t * 0.9))
        cv.rect(cx - rw // 2, cy - rh // 2, rw, rh, color=1)
        # Bouncing filled circle
        bx = int(160 + 115 * math.sin(t * 0.85))
        by = int(100 + 62 * math.cos(t * 1.25))
        cv.circle(bx, by, 14, color=1, fill=True)
        # Orbiting ellipse
        ex = int(160 - 95 * math.cos(t * 0.7))
        ey = int(100 + 50 * math.sin(t * 0.7))
        cv.ellipse(ex, ey, 28, 12, color=1, fill=False)
    else:
        # Koala 160x200 multicolor animated primitives
        cv.rect(2, 2, 156, 196, color=14)
        for s in range(10):
            sx = int((s * 43 + frame * 3) % 150) + 5
            sy = int((s * 37 + int(12 * math.sin(t + s))) % 186) + 7
            cv.point(sx, sy, 1)
        # Sweeping diagonal lines
        lx = int(80 + 68 * math.sin(t))
        cv.line(4, 4, lx, 195, color=13)
        cv.line(155, 4, 159 - lx, 195, color=10)
        # Pulsing filled rectangle
        rw = int(26 + 12 * math.sin(t * 1.2))
        rh = int(20 + 8 * math.cos(t))
        cv.rect(80 - rw // 2, 100 - rh // 2, rw, rh, color=2, fill=True)
        # Bouncing yellow ball
        bx = int(80 + 54 * math.sin(t * 0.9))
        by = int(100 + 62 * math.cos(t * 1.3))
        cv.circle(bx, by, 11, color=7, fill=True)
        # Orbiting cyan ellipse
        ex = int(80 - 44 * math.cos(t * 0.75))
        ey = int(100 + 42 * math.sin(t * 0.75))
        cv.ellipse(ex, ey, 22, 11, color=3, fill=False)


def run_self_tests() -> None:
    from host.python.decoder import apply_packets_to_ram

    print("[canvas-test] Verifying hires & koala drawing primitives + delta flush...")
    cv = C64Canvas(mode="hires", fg=1, bg=6)
    cv.point(5, 5, 1)
    cv.point(-10, 500, 1)  # clipped cleanly
    assert _get_pixel(cv, 5, 5) == 1
    cv.point(5, 5, 0)
    assert _get_pixel(cv, 5, 5) == 0

    cv.line(0, 0, 100, 50, 1)
    assert _get_pixel(cv, 0, 0) == 1 and _get_pixel(cv, 100, 50) == 1 and _get_pixel(cv, 50, 25) == 1

    cv.rect(20, 20, 40, 30, 1, fill=False)
    assert _get_pixel(cv, 20, 20) == 1 and _get_pixel(cv, 59, 49) == 1 and _get_pixel(cv, 35, 35) == 0
    cv.rect(200, 100, 20, 15, 1, fill=True)
    assert _get_pixel(cv, 209, 107) == 1

    cv.circle(160, 100, 30, 1, fill=False)
    assert _get_pixel(cv, 190, 100) == 1 and _get_pixel(cv, 160, 130) == 1 and _get_pixel(cv, 160, 100) == 0
    cv.circle(80, 150, 12, 1, fill=True)
    assert _get_pixel(cv, 80, 150) == 1

    cv.ellipse(240, 60, 40, 20, 1, fill=False)
    assert _get_pixel(cv, 280, 60) == 1 and _get_pixel(cv, 240, 80) == 1 and _get_pixel(cv, 240, 60) == 0
    cv.ellipse(240, 150, 30, 15, 1, fill=True)
    assert _get_pixel(cv, 240, 150) == 1

    # Verify delta flush reconstructs exact C64 RAM bit-for-bit
    pkts, seq = cv.build_present_packets(bank_idx=0)
    ram = apply_packets_to_ram(pkts)
    assert bytes(ram[0x6000 : 0x6000 + 8000]) == bytes(cv.bitmap)
    assert bytes(ram[0x4000 : 0x4000 + 1000]) == bytes(cv.screen)

    # Incremental update should be tiny (1 single packet!)
    cv.circle(120, 80, 8, 1, fill=True)
    dpkts, _ = cv.build_delta_packets(start_seq=seq)
    assert len(dpkts) == 1 and len(dpkts[0]) < 150, f"expected tiny delta, got {len(dpkts)} pkts"
    apply_packets_to_ram(dpkts, ram)
    assert bytes(ram[0x6000 : 0x6000 + 8000]) == bytes(cv.bitmap)

    # Koala multicolor canvas test
    kv = C64Canvas(mode="koala", bg=0)
    kv.rect(4, 4, 40, 30, color=3, fill=True)
    kv.circle(80, 100, 35, color=7, fill=False)
    kv.ellipse(120, 100, 25, 50, color=2, fill=False)
    kv.line(0, 0, 159, 199, color=1)
    assert _get_pixel(kv, 10, 10) != 0 and _get_pixel(kv, 0, 0) != 0
    kpkts, _ = kv.build_present_packets(bank_idx=0)
    kram = apply_packets_to_ram(kpkts)
    assert bytes(kram[0x6000 : 0x6000 + 8000]) == bytes(kv.bitmap)
    assert bytes(kram[0x4000 : 0x4000 + 1000]) == bytes(kv.screen)
    assert bytes(kram[0xD800 : 0xD800 + 1000]) == bytes(kv.color_ram)

    # Verify animated redraw delta cycle (frame 0 -> clear -> frame 1 -> delta flush matches bit-for-bit)
    for anim_mode in ("hires", "koala"):
        av = C64Canvas(mode=anim_mode, fg=1, bg=6 if anim_mode == "hires" else 0)
        render_anim_frame(av, 0)
        p0, seq = av.build_present_packets(bank_idx=0)
        aram = apply_packets_to_ram(p0)
        render_anim_frame(av, 1)
        p1, _ = av.build_delta_packets(start_seq=seq)
        apply_packets_to_ram(p1, aram)
        assert bytes(aram[0x6000 : 0x6000 + 8000]) == bytes(av.bitmap), f"anim bitmap mismatch ({anim_mode})"
        assert bytes(aram[0x4000 : 0x4000 + 1000]) == bytes(av.screen), f"anim screen mismatch ({anim_mode})"
        if anim_mode == "koala":
            assert bytes(aram[0xD800 : 0xD800 + 1000]) == bytes(av.color_ram), "anim color RAM mismatch"
    print(f"[canvas-test] Delta size for filled circle: {len(dpkts[0])} B (1 pkt). ALL PASSED!")


def run_demo(host: str, port: int, ntsc: bool, mode: str, duration: float) -> None:
    from host.python.client import C64Session

    with C64Session(host, port=port, ntsc=ntsc) as c64:
        if mode == "hires":
            cv = C64Canvas(mode="hires", fg=1, bg=6)
            cv.present(c64)
            # Progressive showcase: border, starburst, rects, circles, ellipses
            cv.rect(4, 4, 312, 192, color=1)
            cv.flush(c64)
            time.sleep(0.4)
            for i in range(0, 360, 30):
                rad = math.radians(i)
                cv.line(160, 100, int(160 + 140 * math.cos(rad)), int(100 + 85 * math.sin(rad)), color=1)
                cv.flush(c64)
                time.sleep(0.08)
            cv.circle(160, 100, 48, color=1)
            cv.ellipse(160, 100, 110, 42, color=1)
            cv.ellipse(160, 100, 42, 80, color=1)
            cv.flush(c64)
            time.sleep(0.6)
            cv.rect(16, 16, 48, 32, color=1, fill=True)
            cv.circle(280, 160, 22, color=1, fill=True)
            cv.ellipse(276, 40, 28, 14, color=1, fill=True)
            cv.flush(c64)
        else:
            cv = C64Canvas(mode="koala", bg=0)
            cv.present(c64)
            cv.rect(2, 2, 156, 196, color=14)
            cv.flush(c64)
            time.sleep(0.3)
            cv.rect(14, 14, 40, 32, color=2, fill=True)
            cv.rect(106, 14, 40, 32, color=5, fill=True)
            cv.flush(c64)
            time.sleep(0.4)
            cv.circle(80, 100, 52, color=3, fill=False)
            cv.circle(80, 100, 30, color=7, fill=True)
            cv.flush(c64)
            time.sleep(0.4)
            cv.ellipse(80, 100, 68, 28, color=1, fill=False)
            cv.ellipse(80, 100, 28, 72, color=10, fill=False)
            cv.line(4, 195, 155, 4, color=13)
            cv.flush(c64)
        time.sleep(max(0.0, duration))


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 Bitmap Drawing Primitives Canvas")
    parser.add_argument("--host", default="10.0.0.34", help="C64 Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC timing")
    parser.add_argument("--mode", choices=["hires", "koala"], default="hires", help="Canvas bitmap mode")
    parser.add_argument("--duration", type=float, default=6.0, help="Hold final drawing for N seconds")
    parser.add_argument("--test", action="store_true", help="Run automated canvas primitive self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return
    run_demo(args.host, args.port, args.ntsc, args.mode, args.duration)


if __name__ == "__main__":
    main()
