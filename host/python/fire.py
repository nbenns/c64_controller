#!/usr/bin/env python3
"""Denthor/Asphyxia VGA Trainer #19 flame effect adapted for C64 + Ultimate II+.

Faithfully implements Grant Smith's (Denthor / Asphyxia, 1994) classic flame algorithm:
  - Full 0..255 precision heat buffer (mapped to C64 Color RAM via heat >> 4)
  - Palette gradient: black -> blue -> red -> orange -> yellow -> white (exact Denthor order!)
  - Bottom fuel rows seeded with hot/cool random coals (creates organic licking tongues!)
  - Classic 4-neighbor average directly below each cell:
        *     current element (x, y)
       123    (x-1, y+1), (x, y+1), (x+1, y+1)
        4     (x, y+2)
        heat[y][x] = (1 + 2 + 3 + 4) >> 2
  - Full-screen 40x25 solid ROM blocks ($A0, $D018=$C4) with Color RAM ($D800) streamed
    as two 250-pair MEM_NIBBLE (0x0A) chunks (512 B/frame total!).

Interactive C64 controls (via INPUT_STATE 0xB6):
  Up / W          : stoke coals hotter
  Down / S        : die down to embers
  Left / Right    : blow wind across the flames (or A / D)
  Fire / SPACE    : cycle palette (denthor / fire / plasma / arcane / venom)

Usage:
    python3 -m host.python.fire --host <C64_IP> --ntsc
    python3 -m host.python.fire --host <C64_IP> --ntsc --palette denthor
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
    chunk_mem_nibble,
    chunk_mem_rle,
    chunk_mem_write,
    chunk_sid_frame,
)

SCR_ADDR = 0x3000
D018_ROM = 0xC4       # screen $3000, built-in C64 ROM charset ($A0 = solid 8x8 block!)
COLOR_RAM_ADDR = 0xD800

GRID_W = 40
FIRE_ROWS = 25        # full-screen 40x25 = 1,000 cells -> 500 nibble pairs (2x250!)
SIM_H = FIRE_ROWS + 2 # +2 bottom seed rows for the classic (y+1, y+2) 4-neighbor kernel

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


class FireSim:
    """Denthor/Asphyxia VGA Trainer #19 flame simulation (0..255 heat buffer)."""

    def __init__(self, seed: int = 1994):
        self.rng = random.Random(seed)
        self.grid = [0] * (GRID_W * SIM_H)
        self.intensity = 15  # 0..15 hot-coal density control
        self.wind = 0        # -1..+1 horizontal drift

    def _seed_fuel(self) -> None:
        rng = self.rng
        w = GRID_W
        r1 = (SIM_H - 2) * w
        r2 = (SIM_H - 1) * w
        # Denthor seeds the bottom rows with random hot/cold coals (0..255)
        hot_prob = 0.58 * (self.intensity / 15.0)
        for x in range(w):
            # Subtle tapering near extreme left/right borders keeps flame centered
            edge = abs(x - (w - 1) * 0.5) / (w * 0.5)
            p = hot_prob * (1.0 - 0.35 * (edge ** 3))
            v1 = rng.randint(200, 255) if rng.random() < p else rng.randint(0, 24)
            v2 = rng.randint(200, 255) if rng.random() < p else rng.randint(0, 24)
            self.grid[r1 + x] = v1
            self.grid[r2 + x] = v2

    def step(self) -> None:
        self._seed_fuel()
        g = self.grid
        w = GRID_W
        wind = self.wind
        # Exact Denthor 4-neighbor average directly underneath (* <- avg(1,2,3,4)):
        #   *       (x, y)
        #  123      (x-1, y+1), (x, y+1), (x+1, y+1)
        #   4       (x, y+2)
        for y in range(SIM_H - 2):
            row = y * w
            r1 = (y + 1) * w
            r2 = (y + 2) * w
            for x in range(w):
                xl = (x - 1 - wind) % w
                xc = (x - wind) % w
                xr = (x + 1 - wind) % w
                avg = (g[r1 + xl] + g[r1 + xc] + g[r1 + xr] + g[r2 + xc]) >> 2
                # Natural cooling decrement so ~150 coal avg fades cleanly from white -> yellow -> red -> blue -> black across 25 rows
                g[row + x] = max(0, avg - 5)

    def color_nibbles(self, palette_name: str) -> tuple[bytes, bytes]:
        """Map the full 40x25 heat grid (0..255 >> 4) into two 500-cell Color RAM slices."""
        lut = PALETTES[palette_name]
        cells = bytes(lut[min(15, h >> 4)] for h in self.grid[: GRID_W * FIRE_ROWS])
        return cells[:500], cells[500:1000]

    def border_glow(self, palette_name: str) -> int:
        lut = PALETTES[palette_name]
        avg = sum(self.grid[(FIRE_ROWS - 1) * GRID_W : FIRE_ROWS * GRID_W]) / GRID_W
        if avg < 40:
            return 0
        if self.rng.random() < 0.25:
            return lut[max(0, min(15, int(avg) >> 5))]
        return 0


def build_crackle_sid(rng: random.Random, ntsc: bool = True, intensity: int = 15) -> bytes:
    """Warm low-pass fireplace rumble + crisp random ember crackle pops."""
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
    print("[fire-test] Verifying Denthor/Asphyxia #19 flame sim, palettes & MEM_NIBBLE sizing...")
    for pname, lut in PALETTES.items():
        assert len(lut) == 16 and all(0 <= c <= 15 for c in lut), f"bad palette {pname}"
    # Verify exact Denthor palette includes blue (6) transition between black (0) and red (2)
    assert PALETTES["denthor"][0] == 0 and 6 in PALETTES["denthor"] and 2 in PALETTES["denthor"] and 1 in PALETTES["denthor"]
    sim = FireSim()
    for _ in range(60):
        sim.step()
    top, bot = sim.color_nibbles("denthor")
    assert len(top) == 500 and len(bot) == 500
    assert 0 in top, "expected black space at top of screen"
    assert 1 in bot or 7 in bot, f"expected white/yellow hot core in lower half, got {set(bot)}"
    mid_row = bot[200:240]
    assert len(set(mid_row)) >= 3, f"expected organic tongues across row, got {set(mid_row)}"
    pkt = build_packet(0, [
        chunk_mem_nibble(COLOR_RAM_ADDR, top),
        chunk_mem_nibble(COLOR_RAM_ADDR + 500, bot),
    ])
    assert len(pkt) <= MAX_UCI_PACKET_BYTES
    assert len(build_crackle_sid(random.Random(1), ntsc=True)) == 25
    print(f"[fire-test] Full 40x25 Denthor MEM_NIBBLE={len(pkt)} B, mid-row colors={len(set(mid_row))}: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 Denthor/Asphyxia #19 Flame Effect")
    parser.add_argument("--host", default="192.168.1.64", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC timing")
    parser.add_argument("--palette", choices=PALETTE_ORDER, default="denthor", help="Initial flame palette")
    parser.add_argument("--duration", type=float, default=0.0, help="Duration in seconds (0 = until Ctrl+C)")
    parser.add_argument("--no-sound", action="store_true", help="Disable fireplace crackle SID audio")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without sending UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    sim = FireSim()
    for _ in range(45):
        sim.step()
    pal_idx = PALETTE_ORDER.index(args.palette)
    crackle_rng = random.Random(99)
    dt = 1.0 / 25.0

    with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True) as c64:
        c64.enable_input(port=args.port, interval=3)
        if not args.dry_run:
            time.sleep(0.04)
        c64.send_chunks([chunk_mem_rle(SCR_ADDR, b"\xA0" * 1000)], wait_ack=not args.dry_run, timeout=0.5)
        c64.send_chunks([chunk_mem_rle(COLOR_RAM_ADDR, b"\x00" * 1000)], wait_ack=not args.dry_run, timeout=0.5)
        c64.send_chunks([
            chunk_mem_write(0xD021, b"\x00"),
            chunk_mem_write(0xD020, b"\x00"),
            chunk_flip(0, D018_ROM, d016=0x08, d011=0x1B),
        ], wait_ack=not args.dry_run, timeout=0.3)

        print(f"[fire] Denthor #19 live on {args.host}:{args.port} (palette={PALETTE_ORDER[pal_idx]}; Up/Down=heat, L/R=wind, Fire=palette)")
        prev_fire = False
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
                top, bot = sim.color_nibbles(PALETTE_ORDER[pal_idx])
                chunks = [
                    chunk_mem_nibble(COLOR_RAM_ADDR, top),
                    chunk_mem_nibble(COLOR_RAM_ADDR + 500, bot),
                ]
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
