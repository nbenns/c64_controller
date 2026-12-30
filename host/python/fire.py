#!/usr/bin/env python3
"""Classic DOOM-style cellular-automaton fire effect for C64 + Ultimate II+.

Uses a 16-level ordered-dither flame charset at $3800, double-buffered Bank 0 screens
($3000 <-> $3400, $D018=$CE/$DE), fixed vertical Color RAM palette ramps (zero Color RAM
streaks!), and ultra-compact MEM_NIBBLE (0x0A) updates (20x40 flame grid = 408 B/frame!).
Includes crackling fireplace SID audio (filtered rumble + random ember pops).

Interactive C64 controls (via INPUT_STATE 0xB6):
  Up / W          : stoke flames higher
  Down / S        : die down to glowing embers
  Left / Right    : blow wind across the fire (or A / D)
  Fire / SPACE    : cycle flame palette (FIRE / PLASMA / ARCANE / CRIMSON)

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
    chunk_mem_auto,
    chunk_mem_nibble,
    chunk_mem_rle,
    chunk_mem_write,
    chunk_sid_frame,
)

SCR_A = 0x3000
SCR_B = 0x3400
D018_A = 0xCE  # screen $3000, charset $3800
D018_B = 0xDE  # screen $3400, charset $3800
CHARSET_ADDR = 0x3800
COLOR_RAM_ADDR = 0xD800

GRID_W = 40
FIRE_TOP_ROW = 5
FIRE_ROWS = 20  # rows 5..24 (800 cells -> 400 nibble pairs = 2x MEM_NIBBLE chunks!)
SIM_H = FIRE_ROWS + 1  # +1 hidden fuel row at bottom

# 4x4 Bayer threshold matrix for smooth 16-level ordered-dither flame tiles
BAYER_4X4 = (
    (0, 8, 2, 10),
    (12, 4, 14, 6),
    (3, 11, 1, 9),
    (15, 7, 13, 5),
)

PALETTES: dict[str, tuple[tuple[int, int, int, int, int], int]] = {
    # (5 vertical color bands from top smoke -> white-hot base, border color)
    "fire": ((11, 2, 8, 7, 1), 0),
    "plasma": ((11, 6, 14, 3, 1), 0),
    "arcane": ((11, 4, 10, 7, 1), 0),
    "venom": ((11, 5, 13, 7, 1), 0),
    "crimson": ((0, 11, 2, 10, 7), 0),
}
PALETTE_ORDER = ("fire", "plasma", "arcane", "venom", "crimson")


def build_dither_charset() -> bytes:
    """Build 16 progressive Bayer-dithered 8x8 tiles (chars 0..15, 128 B at $3800)."""
    cs = bytearray(16 * 8)
    for level in range(16):
        if level == 0:
            continue
        if level == 15:
            cs[level * 8 : (level + 1) * 8] = b"\xFF" * 8
            continue
        for y in range(8):
            row = 0
            for x in range(8):
                if BAYER_4X4[y & 3][x & 3] < level:
                    row |= 0x80 >> x
            cs[level * 8 + y] = row
    return bytes(cs)


def build_palette_color_ram(name: str) -> bytes:
    """Build 1,000-byte vertical Color RAM ramp for `name`."""
    bands, _ = PALETTES[name]
    out = bytearray(1000)
    for r in range(25):
        if r < 6:
            col = bands[0]
        elif r < 11:
            col = bands[1]
        elif r < 16:
            col = bands[2]
        elif r < 21:
            col = bands[3]
        else:
            col = bands[4]
        out[r * 40 : (r + 1) * 40] = bytes([col]) * 40
    return bytes(out)


class FireSim:
    """DOOM-style cellular-automaton flame simulation on a 40x21 heat grid (0..15)."""

    def __init__(self, seed: int = 1982):
        self.rng = random.Random(seed)
        self.grid = [0] * (GRID_W * SIM_H)
        self.intensity = 15  # 0..15 fuel row heat
        self.wind = 0        # -2..+2 horizontal drift
        self._set_fuel(self.intensity)

    def _set_fuel(self, level: int) -> None:
        base = (SIM_H - 1) * GRID_W
        lv = max(0, min(15, level))
        for x in range(GRID_W):
            self.grid[base + x] = lv

    def step(self) -> None:
        rng = self.rng
        g = self.grid
        # Keep fuel row slightly lively (hotter core in center, tapering at edges)
        base = (SIM_H - 1) * GRID_W
        for x in range(GRID_W):
            edge = abs(x - (GRID_W - 1) * 0.5) / (GRID_W * 0.5)
            cap = max(0, min(15, int(self.intensity - (edge ** 2.4) * 5)))
            g[base + x] = max(0, cap - rng.randint(0, 1)) if cap > 0 else 0

        for y in range(SIM_H - 1):
            row = y * GRID_W
            below = (y + 1) * GRID_W
            for x in range(GRID_W):
                heat = g[below + x]
                if heat == 0:
                    g[row + x] = 0
                    continue
                decay = 1 if rng.random() < 0.42 else 0
                if rng.random() < 0.08:
                    decay += 1
                dx = rng.randint(-1, 1) + self.wind
                dst_x = x + dx
                if 0 <= dst_x < GRID_W:
                    g[row + dst_x] = max(0, heat - decay)

    def frame_nibbles(self) -> tuple[bytes, bytes]:
        """Return two 400-cell nibble slices (rows 5..14 and rows 15..24)."""
        cells = self.grid[: GRID_W * FIRE_ROWS]
        return bytes(cells[:400]), bytes(cells[400:800])

    def border_glow(self, palette_name: str) -> int:
        bands, _ = PALETTES[palette_name]
        avg = sum(self.grid[(SIM_H - 3) * GRID_W : (SIM_H - 2) * GRID_W]) / GRID_W
        if avg < 2.5:
            return 0
        if avg < 6.0:
            return bands[1]
        if self.rng.random() < 0.2:
            return bands[2]
        return 0


def build_crackle_sid(rng: random.Random, ntsc: bool = True, intensity: int = 15) -> bytes:
    """Synthesize a warm low-pass fireplace rumble + random soft ember crackle pops."""
    r = bytearray(25)
    clk = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL

    def f2s(hz: float) -> int:
        return int(hz * 16_777_216.0 / clk) & 0xFFFF

    # Voice 1: warm low filtered noise rumble
    rum = f2s(95.0 + rng.random() * 45.0)
    r[0], r[1], r[4], r[5], r[6] = rum & 0xFF, rum >> 8, 0x81, 0x0A, 0x8A
    # Voice 3: occasional bright ember pop!
    if rng.random() < 0.14 * (intensity / 15.0):
        pop = f2s(1800.0 + rng.random() * 2600.0)
        r[14], r[15], r[18], r[19], r[20] = pop & 0xFF, pop >> 8, 0x81, 0x00, 0x21
    co = int(160 + 110 * (intensity / 15.0) + rng.random() * 60.0) & 0x7FF
    r[21], r[22] = co & 7, co >> 3
    r[23] = 0x21  # low-pass filter on rumble only (pops stay crisp!)
    r[24] = 0x10 | min(15, 4 + intensity // 2)
    return bytes(r)


def run_self_tests() -> None:
    print("[fire-test] Verifying dither charset, palettes, DOOM fire sim & MEM_NIBBLE sizing...")
    cs = build_dither_charset()
    assert len(cs) == 128 and cs[:8] == b"\x00" * 8 and cs[15 * 8 : 16 * 8] == b"\xFF" * 8
    for pname in PALETTE_ORDER:
        assert len(build_palette_color_ram(pname)) == 1000
    sim = FireSim()
    for _ in range(40):
        sim.step()
    top, bot = sim.frame_nibbles()
    assert len(top) == 400 and len(bot) == 400
    assert all(0 <= v <= 15 for v in top) and all(0 <= v <= 15 for v in bot)
    pkt = build_packet(0, [
        chunk_mem_nibble(SCR_A + FIRE_TOP_ROW * 40, top),
        chunk_mem_nibble(SCR_A + (FIRE_TOP_ROW + 10) * 40, bot),
        chunk_flip(0, D018_A, d016=0x08, d011=0x1B),
    ])
    assert len(pkt) <= MAX_UCI_PACKET_BYTES
    assert len(build_crackle_sid(random.Random(1), ntsc=True)) == 25
    print(f"[fire-test] Fire frame packet={len(pkt)} B (20x40 MEM_NIBBLE + FLIP): PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 DOOM-style Fire Effect (MEM_NIBBLE double-buffered)")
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
    for _ in range(28):
        sim.step()
    pal_idx = PALETTE_ORDER.index(args.palette)
    crackle_rng = random.Random(99)
    # 25 Hz (40 ms/tick) keeps 408 B double-buffered MEM_NIBBLE comfortably inside RTT budget!
    dt = 1.0 / 25.0

    with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True) as c64:
        c64.enable_input(port=args.port, interval=3)
        if not args.dry_run:
            time.sleep(0.04)
        c64.send_chunks([chunk_mem_auto(CHARSET_ADDR, build_dither_charset())], wait_ack=not args.dry_run, timeout=0.5)
        c64.send_chunks([chunk_mem_rle(SCR_A, b"\x00" * 1000)], wait_ack=not args.dry_run, timeout=0.5)
        c64.send_chunks([chunk_mem_rle(SCR_B, b"\x00" * 1000)], wait_ack=not args.dry_run, timeout=0.5)
        c64.send_chunks([chunk_mem_rle(COLOR_RAM_ADDR, build_palette_color_ram(PALETTE_ORDER[pal_idx]))], wait_ack=not args.dry_run, timeout=0.5)
        c64.send_chunks([chunk_mem_write(0xD021, b"\x00"), chunk_mem_write(0xD020, b"\x00"), chunk_flip(0, D018_A, d016=0x08, d011=0x1B)], wait_ack=not args.dry_run, timeout=0.3)

        print(f"[fire] Live on {args.host}:{args.port} (palette={PALETTE_ORDER[pal_idx]}; Up/Down=heat, L/R=wind, Fire=palette)")
        buf_idx = 0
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
                        c64.send_chunks([chunk_mem_rle(COLOR_RAM_ADDR, build_palette_color_ram(PALETTE_ORDER[pal_idx]))])
                    prev_fire = fire_btn

                sim.step()
                top, bot = sim.frame_nibbles()
                buf_idx ^= 1
                back_scr = SCR_B if buf_idx else SCR_A
                d018 = D018_B if buf_idx else D018_A
                chunks = [
                    chunk_mem_nibble(back_scr + FIRE_TOP_ROW * 40, top),
                    chunk_mem_nibble(back_scr + (FIRE_TOP_ROW + 10) * 40, bot),
                    chunk_flip(0, d018, d016=0x08, d011=0x1B),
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
