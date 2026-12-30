#!/usr/bin/env python3
"""Denthor/Asphyxia VGA Trainer #19 flame effect adapted for C64 + Ultimate II+.

Supports two resolutions via --res:
  - low  (40x25): Full-color per-cell Color RAM ($D800) over solid $A0 ROM blocks
                  via two 250-pair MEM_NIBBLE chunks (512 B/frame, zero bands!).
  - high (80x50): 4x sharper sub-pixel flames (4,000 live cells!) using a 256-char
                  2x2 4-level shade charset at $3800 ($D018=$CE/$DE), double-buffered
                  across $3000 <-> $3400 via MEM_RLE!

Faithfully implements Grant Smith's (Denthor / Asphyxia, 1994) classic flame algorithm:
  - Full 0..255 precision heat buffer
  - Classic Denthor palette: black -> blue -> red -> orange -> yellow -> white
  - Random hot/cold coals seeded on the bottom two rows
  - 4-neighbor average directly underneath: heat[y][x] = (1 + 2 + 3 + 4) >> 2 - cooling

Interactive C64 controls (via INPUT_STATE 0xB6):
  Up / W          : stoke coals hotter
  Down / S        : die down to embers
  Left / Right    : blow wind across the flames (or A / D)
  Fire / SPACE    : cycle palette (denthor / fire / plasma / arcane / venom)

Usage:
    python3 -m host.python.fire --host <C64_IP> --ntsc --res low
    python3 -m host.python.fire --host <C64_IP> --ntsc --res high
    python3 -m host.python.fire --test
"""

import argparse
import os
import random
import sys
import time

# Allow direct script execution (`python3 host/python/fire.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from host.python.client import C64Session
from host.python.protocol import (
    JOY_DOWN,
    JOY_FIRE,
    JOY_LEFT,
    JOY_RIGHT,
    JOY_UP,
    MAX_UCI_PACKET_BYTES,
    SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
    build_packet,
    chunk_flip,
    chunk_mem_auto,
    chunk_mem_nibble,
    chunk_mem_rle,
    chunk_mem_write,
    chunk_sid_frame,
)

SCR_A = 0x3000
SCR_B = 0x3400
D018_ROM = 0xC4       # screen $3000, built-in C64 ROM charset ($A0 = solid 8x8 block)
D018_SHADE_A = 0xCE   # screen $3000, custom 256-char shade charset $3800
D018_SHADE_B = 0xDE   # screen $3400, custom 256-char shade charset $3800
CHARSET_ADDR = 0x3800
COLOR_RAM_ADDR = 0xD800

# 16-step heat (0=coldest -> 15=hottest) mapped directly to C64 Color RAM values.
# Default "denthor" matches VGA Trainer #19: black -> blue -> red -> orange -> yellow -> white!
PALETTES: dict[str, tuple[int, ...]] = {
    "denthor": (0, 0, 6, 6, 2, 2, 2, 8, 8, 8, 7, 7, 7, 1, 1, 1),
    "fire":    (0, 0, 0, 9, 9, 2, 2, 2, 8, 8, 8, 7, 7, 7, 1, 1),
    "plasma":  (0, 0, 6, 6, 6, 14, 14, 14, 3, 3, 3, 13, 13, 1, 1, 1),
    "arcane":  (0, 0, 6, 4, 4, 4, 10, 10, 10, 7, 7, 7, 1, 1, 1, 1),
    "venom":   (0, 0, 11, 5, 5, 5, 13, 13, 13, 7, 7, 7, 1, 1, 1, 1),
}
PALETTE_ORDER = ("denthor", "fire", "plasma", "arcane", "venom")

# 2x2 4-level ordered-dither sub-pixel blocks (used to build the 256-char 80x50 charset)
SHADE_QUAD_PATTERNS = (
    (0x0, 0x0, 0x0, 0x0),  # 0: empty
    (0x8, 0x0, 0x2, 0x0),  # 1: 25% stipple
    (0xA, 0x5, 0xA, 0x5),  # 2: 50% checker
    (0xF, 0xF, 0xF, 0xF),  # 3: solid 100%
)


def build_shade_charset() -> bytes:
    """Build 256-char 4x4x4x4 sub-pixel shade charset (2,048 B at $3800) for 80x50 mode."""
    out = bytearray(2048)
    for ch in range(256):
        p0 = SHADE_QUAD_PATTERNS[(ch >> 6) & 3]
        p1 = SHADE_QUAD_PATTERNS[(ch >> 4) & 3]
        p2 = SHADE_QUAD_PATTERNS[(ch >> 2) & 3]
        p3 = SHADE_QUAD_PATTERNS[ch & 3]
        for r in range(4):
            out[ch * 8 + r] = (p0[r] << 4) | p1[r]
            out[ch * 8 + 4 + r] = (p2[r] << 4) | p3[r]
    return bytes(out)


def build_highres_color_ram(palette_name: str) -> bytes:
    """Vertical glow tint for 80x50 shade mode (uses exact Denthor color progression)."""
    lut = PALETTES[palette_name]
    out = bytearray(1000)
    for r in range(25):
        # Row 0 = cool tip (blue/dark), row 24 = incandescent white core
        idx = max(2, min(15, 2 + int(r * 13 / 24)))
        out[r * 40 : (r + 1) * 40] = bytes([lut[idx]]) * 40
    return bytes(out)


class FireSim:
    """Denthor/Asphyxia VGA Trainer #19 flame simulation (0..255 heat buffer)."""

    def __init__(self, width: int = 40, height: int = 25, cooling: int = 5, seed: int = 1994):
        self.width = width
        self.height = height
        self.sim_h = height + 2
        self.cooling = cooling
        self.rng = random.Random(seed)
        self.grid = [0] * (width * self.sim_h)
        self.intensity = 15
        self.wind = 0

    def _seed_fuel(self) -> None:
        rng = self.rng
        w = self.width
        r1 = (self.sim_h - 2) * w
        r2 = (self.sim_h - 1) * w
        hot_prob = 0.58 * (self.intensity / 15.0)
        for x in range(w):
            edge = abs(x - (w - 1) * 0.5) / (w * 0.5)
            p = hot_prob * (1.0 - 0.35 * (edge ** 3))
            self.grid[r1 + x] = rng.randint(200, 255) if rng.random() < p else rng.randint(0, 24)
            self.grid[r2 + x] = rng.randint(200, 255) if rng.random() < p else rng.randint(0, 24)

    def step(self) -> None:
        self._seed_fuel()
        g = self.grid
        w = self.width
        wind = self.wind
        cool = self.cooling
        for y in range(self.sim_h - 2):
            row = y * w
            r1 = (y + 1) * w
            r2 = (y + 2) * w
            for x in range(w):
                xl = (x - 1 - wind) % w
                xc = (x - wind) % w
                xr = (x + 1 - wind) % w
                avg = (g[r1 + xl] + g[r1 + xc] + g[r1 + xr] + g[r2 + xc]) >> 2
                g[row + x] = max(0, avg - cool)

    def color_nibbles(self, palette_name: str) -> tuple[bytes, bytes]:
        """40x25 mode: map every visible cell's heat (0..255 >> 4) to C64 Color RAM."""
        lut = PALETTES[palette_name]
        cells = bytes(lut[min(15, h >> 4)] for h in self.grid[: self.width * self.height])
        return cells[:500], cells[500:1000]

    def shade_screen(self, palette_name: str = "denthor") -> tuple[bytes, bytes]:
        """80x50 mode: 2x2 sub-pixel density byte + TRUE per-cell Color RAM from avg heat (no bands!)."""
        g = self.grid
        w = self.width
        lut = PALETTES[palette_name]
        scr = bytearray(1000)
        col = bytearray(1000)

        def q(v: int) -> int:
            if v < 36:
                return 0
            if v < 84:
                return 1
            if v < 140:
                return 2
            return 3

        for cy in range(25):
            r0 = cy * 2 * w
            r1 = r0 + w
            for cx in range(40):
                x = cx * 2
                a, b, c, d = g[r0 + x], g[r0 + x + 1], g[r1 + x], g[r1 + x + 1]
                idx = cy * 40 + cx
                scr[idx] = (q(a) << 6) | (q(b) << 4) | (q(c) << 2) | q(d)
                avg_h = (a + b + c + d) >> 2
                col[idx] = lut[min(15, avg_h >> 4)]
        return bytes(scr), bytes(col)

    def border_glow(self, palette_name: str) -> int:
        lut = PALETTES[palette_name]
        base = (self.height - 1) * self.width
        avg = sum(self.grid[base : base + self.width]) / self.width
        if avg < 40:
            return 0
        if self.rng.random() < 0.25:
            return lut[max(0, min(15, int(avg) >> 5))]
        return 0


def build_crackle_sid(rng: random.Random, ntsc: bool = True, intensity: int = 15) -> bytes:
    r = bytearray(25)
    clk = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL

    def f2s(hz: float) -> int:
        return int(hz * 16_777_216.0 / clk) & 0xFFFF

    rum = f2s(95.0 + rng.random() * 45.0)
    r[0], r[1], r[4], r[5], r[6] = rum & 0xFF, rum >> 8, 0x81, 0x0A, 0x8A
    if rng.random() < 0.14 * (intensity / 15.0):
        pop = f2s(1800.0 + rng.random() * 2600.0)
        r[14], r[15], r[18], r[19], r[20] = pop & 0xFF, pop >> 8, 0x81, 0x00, 0x21
    co = int(160 + 110 * (intensity / 15.0) + rng.random() * 60.0) & 0x7FF
    r[21], r[22] = co & 7, co >> 3
    r[23] = 0x21
    r[24] = 0x10 | min(15, 4 + intensity // 2)
    return bytes(r)


def run_self_tests() -> None:
    print("[fire-test] Verifying low (40x25) & high (80x50) Denthor/Asphyxia #19 modes...")
    # Low-res 40x25 Color RAM
    low = FireSim(width=40, height=25, cooling=5)
    for _ in range(60):
        low.step()
    top, bot = low.color_nibbles("denthor")
    assert len(top) == 500 and len(bot) == 500 and 0 in top and (1 in bot or 7 in bot)
    lpkt = build_packet(0, [chunk_mem_nibble(COLOR_RAM_ADDR, top), chunk_mem_nibble(COLOR_RAM_ADDR + 500, bot)])
    assert len(lpkt) <= MAX_UCI_PACKET_BYTES

    # High-res 80x50 shade charset
    cs = build_shade_charset()
    assert len(cs) == 2048
    hi = FireSim(width=80, height=50, cooling=3)
    for _ in range(80):
        hi.step()
    scr, col = hi.shade_screen("denthor")
    assert len(scr) == 1000 and len(col) == 1000 and 0 in scr[:200] and max(scr[800:]) > 0
    # Ensure high-res Color RAM is dynamic per-cell (not flat horizontal bands!)
    assert len(set(col[680:720])) >= 3, f"expected dynamic per-cell colors in high-res mid-row, got {set(col[680:720])}"
    hpkt = build_packet(0, [
        chunk_mem_auto(SCR_A, scr),
        chunk_mem_nibble(COLOR_RAM_ADDR, col[:500]),
        chunk_mem_nibble(COLOR_RAM_ADDR + 500, col[500:]),
        chunk_flip(0, D018_SHADE_A, d016=0x08, d011=0x1B),
    ])
    assert len(hpkt) <= MAX_UCI_PACKET_BYTES
    print(f"[fire-test] low={len(lpkt)} B (40x25 MEM_NIBBLE), high={len(hpkt)} B (80x50 shade+per-cell color): PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 Denthor/Asphyxia #19 Flame Effect (--res low|high)")
    parser.add_argument("--host", default="192.168.1.64", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC timing")
    parser.add_argument("--res", choices=("low", "high"), default="low", help="low=40x25 per-cell Color RAM, high=80x50 shade sub-pixels")
    parser.add_argument("--palette", choices=PALETTE_ORDER, default="denthor", help="Initial flame palette")
    parser.add_argument("--duration", type=float, default=0.0, help="Duration in seconds (0 = until Ctrl+C)")
    parser.add_argument("--no-sound", action="store_true", help="Disable fireplace crackle SID audio")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without sending UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    high = args.res == "high"
    sim = FireSim(width=80 if high else 40, height=50 if high else 25, cooling=3 if high else 5)
    for _ in range(70 if high else 45):
        sim.step()
    pal_idx = PALETTE_ORDER.index(args.palette)
    crackle_rng = random.Random(99)
    dt = 1.0 / (16.0 if high else 25.0)

    with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True) as c64:
        c64.enable_input(port=args.port, interval=3)
        if not args.dry_run:
            time.sleep(0.04)
        if high:
            cs = build_shade_charset()
            c64.send_chunks([chunk_mem_auto(CHARSET_ADDR, cs[:1024])], wait_ack=not args.dry_run, timeout=0.5)
            c64.send_chunks([chunk_mem_auto(CHARSET_ADDR + 1024, cs[1024:])], wait_ack=not args.dry_run, timeout=0.5)
            c64.send_chunks([chunk_mem_rle(SCR_A, b"\x00" * 1000)], wait_ack=not args.dry_run, timeout=0.5)
            c64.send_chunks([chunk_mem_rle(SCR_B, b"\x00" * 1000)], wait_ack=not args.dry_run, timeout=0.5)
            c64.send_chunks([chunk_mem_rle(COLOR_RAM_ADDR, build_highres_color_ram(PALETTE_ORDER[pal_idx]))], wait_ack=not args.dry_run, timeout=0.5)
            c64.send_chunks([chunk_mem_write(0xD021, b"\x00"), chunk_mem_write(0xD020, b"\x00"), chunk_flip(0, D018_SHADE_A, d016=0x08, d011=0x1B)], wait_ack=not args.dry_run, timeout=0.3)
        else:
            c64.send_chunks([chunk_mem_rle(SCR_A, b"\xA0" * 1000)], wait_ack=not args.dry_run, timeout=0.5)
            c64.send_chunks([chunk_mem_rle(COLOR_RAM_ADDR, b"\x00" * 1000)], wait_ack=not args.dry_run, timeout=0.5)
            c64.send_chunks([chunk_mem_write(0xD021, b"\x00"), chunk_mem_write(0xD020, b"\x00"), chunk_flip(0, D018_ROM, d016=0x08, d011=0x1B)], wait_ack=not args.dry_run, timeout=0.3)

        print(f"[fire] Denthor #19 ({'80x50 HIGH' if high else '40x25 LOW'}) live on {args.host}:{args.port} (palette={PALETTE_ORDER[pal_idx]})")
        prev_fire = False
        buf_idx = 0
        t0 = time.monotonic()
        frames = 0
        try:
            while args.duration <= 0 or (time.monotonic() - t0) < args.duration:
                st = c64.poll_input()
                if st is not None:
                    joy = st.joy2 | st.joy1
                    if (joy & JOY_UP) or (st.keys[1] & 0x02):
                        sim.intensity = min(15, sim.intensity + 1)
                    if (joy & JOY_DOWN) or (st.keys[1] & 0x20):
                        sim.intensity = max(0, sim.intensity - 1)
                    if (joy & JOY_LEFT) or (st.keys[1] & 0x04):
                        sim.wind = -1
                    elif (joy & JOY_RIGHT) or (st.keys[2] & 0x04):
                        sim.wind = 1
                    else:
                        sim.wind = 0
                    fire_btn = bool((joy & JOY_FIRE) or (st.keys[7] & 0x10))
                    if fire_btn and not prev_fire:
                        pal_idx = (pal_idx + 1) % len(PALETTE_ORDER)
                    prev_fire = fire_btn

                sim.step()
                if high:
                    buf_idx ^= 1
                    back_scr = SCR_B if buf_idx else SCR_A
                    d018 = D018_SHADE_B if buf_idx else D018_SHADE_A
                    scr, col = sim.shade_screen(PALETTE_ORDER[pal_idx])
                    chunks = [
                        chunk_mem_auto(back_scr, scr),
                        chunk_mem_nibble(COLOR_RAM_ADDR, col[:500]),
                        chunk_mem_nibble(COLOR_RAM_ADDR + 500, col[500:]),
                        chunk_flip(0, d018, d016=0x08, d011=0x1B),
                    ]
                else:
                    top, bot = sim.color_nibbles(PALETTE_ORDER[pal_idx])
                    chunks = [chunk_mem_nibble(COLOR_RAM_ADDR, top), chunk_mem_nibble(COLOR_RAM_ADDR + 500, bot)]
                if not args.no_sound:
                    chunks.append(chunk_sid_frame(build_crackle_sid(crackle_rng, ntsc=args.ntsc, intensity=sim.intensity)))
                if frames % 3 == 0:
                    chunks.append(chunk_mem_write(0xD020, bytes([sim.border_glow(PALETTE_ORDER[pal_idx])])))
                c64.send_chunks(chunks)
                frames += 1
                if args.dry_run and frames >= 8:
                    break
                if not args.dry_run:
                    rem = (t0 + frames * dt) - time.monotonic()
                    if rem > 0:
                        time.sleep(rem)
        except KeyboardInterrupt:
            print("\n[fire] Extinguished.")
        finally:
            c64.mute_sid()
            c64.disable_input()


if __name__ == "__main__":
    main()
