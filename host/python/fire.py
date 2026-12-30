#!/usr/bin/env python3
"""Classic neighbor-averaged demoscene fire effect for C64 + Ultimate II+.

Seeds the bottom fuel row with the hottest heat (15 = incandescent white), then averages
each cell upward from its 4 adjacent neighbors below:
    heat[y][x] = (g[y+1][x-1] + g[y+1][x] + g[y+1][x+1] + g[y+2][x]) // 4 - cooling

Maps every cell's true temperature directly through a 16-step C64 color LUT straight
into Color RAM ($D800) over solid 8x8 block characters ($A0, C64 ROM charset, $D018=$C4)
using ultra-compact MEM_NIBBLE (0x0A) chunks (20x40 = 408 B/frame — zero horizontal bands!).

Interactive C64 controls (via INPUT_STATE 0xB6):
  Up / W          : stoke flames higher
  Down / S        : die down to glowing embers
  Left / Right    : blow wind across the fire (or A / D)
  Fire / SPACE    : cycle flame palette (fire / plasma / arcane / venom / crimson)

Usage:
    python3 -m host.python.fire --host <C64_IP> --ntsc
    python3 -m host.python.fire --host <C64_IP> --ntsc --palette plasma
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
D018_ROM = 0xC4  # screen $3000, built-in C64 ROM charset ($A0 = solid 8x8 block!)
COLOR_RAM_ADDR = 0xD800

GRID_W = 40
FIRE_TOP_ROW = 5
FIRE_ROWS = 20        # visible rows 5..24 (800 cells -> 400 nibble pairs!)
SIM_H = FIRE_ROWS + 2 # +2 rows at bottom for classic 4-neighbor average (below + 2-below)

# 16-step heat (0=coldest -> 15=hottest) mapped directly to C64 Color RAM values!
PALETTES: dict[str, tuple[int, ...]] = {
    "fire":    (0, 0, 0, 9, 9, 2, 2, 2, 8, 8, 8, 7, 7, 7, 1, 1),
    "plasma":  (0, 0, 0, 6, 6, 6, 14, 14, 14, 3, 3, 3, 13, 1, 1, 1),
    "arcane":  (0, 0, 0, 6, 4, 4, 4, 10, 10, 10, 7, 7, 7, 1, 1, 1),
    "venom":   (0, 0, 0, 11, 5, 5, 5, 13, 13, 13, 7, 7, 7, 1, 1, 1),
    "crimson": (0, 0, 0, 11, 2, 2, 2, 2, 10, 10, 10, 8, 7, 7, 1, 1),
}
PALETTE_ORDER = ("fire", "plasma", "arcane", "venom", "crimson")


class FireSim:
    """True 4-neighbor averaged heat simulation (0..15) mapped per-cell to Color RAM."""

    def __init__(self, seed: int = 1982):
        self.rng = random.Random(seed)
        self.grid = [0] * (GRID_W * SIM_H)
        self.intensity = 15  # 0..15 bottom fuel heat
        self.wind = 0        # -1..+1 horizontal drift
        self._seed_fuel()

    def _seed_fuel(self) -> None:
        rng = self.rng
        base = (SIM_H - 1) * GRID_W
        below = (SIM_H - 2) * GRID_W
        for x in range(GRID_W):
            edge = abs(x - (GRID_W - 1) * 0.5) / (GRID_W * 0.5)
            # Hottest in center, organic flicker sparks across the base row
            cap = max(0, min(15, int(round(self.intensity - (edge ** 2.6) * 4.5))))
            val = max(0, cap - (rng.randint(0, 3) if rng.random() < 0.28 else 0))
            self.grid[base + x] = val
            self.grid[below + x] = val

    def step(self) -> None:
        rng = self.rng
        self._seed_fuel()
        g = self.grid
        w = GRID_W
        # Compute upward from bottom rows -> average of 4 adjacent points below!
        for y in range(SIM_H - 2):
            row = y * w
            r1 = (y + 1) * w
            r2 = (y + 2) * w
            for x in range(w):
                xl = (x - 1 - self.wind) % w
                xc = (x - self.wind) % w
                xr = (x + 1 - self.wind) % w
                avg = (g[r1 + xl] + g[r1 + xc] + g[r1 + xr] + g[r2 + xc]) // 4
                # Gentle stochastic cooling so flames curl and taper naturally
                cool = 1 if rng.random() < 0.30 else 0
                if y < 6 and rng.random() < 0.35:
                    cool += 1
                g[row + x] = max(0, avg - cool)

    def color_nibbles(self, palette_name: str) -> tuple[bytes, bytes]:
        """Map every visible cell's live heat (0..15) through `palette_name` LUT."""
        lut = PALETTES[palette_name]
        # Bottom visible row (y = FIRE_ROWS - 1) pulls right next to the hottest fuel row!
        cells = bytes(lut[h] for h in self.grid[: GRID_W * FIRE_ROWS])
        return cells[:400], cells[400:800]

    def border_glow(self, palette_name: str) -> int:
        lut = PALETTES[palette_name]
        avg = sum(self.grid[(SIM_H - 3) * GRID_W : (SIM_H - 2) * GRID_W]) / GRID_W
        if avg < 3.0:
            return 0
        if self.rng.random() < 0.25:
            return lut[max(0, min(15, int(avg * 0.45)))]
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
    print("[fire-test] Verifying neighbor-averaged fire sim, 16-step palettes & MEM_NIBBLE sizing...")
    for pname, lut in PALETTES.items():
        assert len(lut) == 16 and all(0 <= c <= 15 for c in lut)
    sim = FireSim()
    for _ in range(45):
        sim.step()
    top, bot = sim.color_nibbles("fire")
    assert len(top) == 400 and len(bot) == 400
    assert 1 in bot and 7 in bot and 8 in bot, f"expected white/yellow/orange flame core in bottom, got {set(bot)}"
    assert 0 in top, "expected cool black space at top"
    # Verify organic horizontal variation (not uniform flat bands!)
    mid_row = bot[80:120]
    assert len(set(mid_row)) >= 3, f"expected organic per-cell color variation, got {set(mid_row)}"
    pkt = build_packet(0, [
        chunk_mem_nibble(COLOR_RAM_ADDR + FIRE_TOP_ROW * 40, top),
        chunk_mem_nibble(COLOR_RAM_ADDR + (FIRE_TOP_ROW + 10) * 40, bot),
    ])
    assert len(pkt) <= MAX_UCI_PACKET_BYTES
    assert len(build_crackle_sid(random.Random(1), ntsc=True)) == 25
    print(f"[fire-test] Per-cell Color RAM MEM_NIBBLE={len(pkt)} B, mid-row colors={len(set(mid_row))}: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 Neighbor-Averaged Fire (per-cell Color RAM)")
    parser.add_argument("--host", default="192.168.1.64", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC timing")
    parser.add_argument("--palette", choices=PALETTE_ORDER, default="fire", help="Initial flame palette")
    parser.add_argument("--duration", type=float, default=0.0, help="Duration in seconds (0 = until Ctrl+C)")
    parser.add_argument("--no-sound", action="store_true", help="Disable fireplace crackle SID audio")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without sending UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    sim = FireSim()
    for _ in range(36):
        sim.step()
    pal_idx = PALETTE_ORDER.index(args.palette)
    crackle_rng = random.Random(99)
    dt = 1.0 / 25.0

    with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True) as c64:
        c64.enable_input(port=args.port, interval=3)
        if not args.dry_run:
            time.sleep(0.04)
        # Fill screen once with solid inverted blocks ($A0) + black Color RAM + black bg/border
        c64.send_chunks([chunk_mem_rle(SCR_ADDR, b"\xA0" * 1000)], wait_ack=not args.dry_run, timeout=0.5)
        c64.send_chunks([chunk_mem_rle(COLOR_RAM_ADDR, b"\x00" * 1000)], wait_ack=not args.dry_run, timeout=0.5)
        c64.send_chunks([
            chunk_mem_write(0xD021, b"\x00"),
            chunk_mem_write(0xD020, b"\x00"),
            chunk_flip(0, D018_ROM, d016=0x08, d011=0x1B),
        ], wait_ack=not args.dry_run, timeout=0.3)

        print(f"[fire] Live on {args.host}:{args.port} (palette={PALETTE_ORDER[pal_idx]}; Up/Down=heat, L/R=wind, Fire=palette)")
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
                    chunk_mem_nibble(COLOR_RAM_ADDR + FIRE_TOP_ROW * 40, top),
                    chunk_mem_nibble(COLOR_RAM_ADDR + (FIRE_TOP_ROW + 10) * 40, bot),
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
