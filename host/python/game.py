#!/usr/bin/env python3
"""GRAVITY SIEGE — Host-powered 60 fps C64 arcade shooter using INPUT_STATE (0xB6).

Showcases what happens when a modern host drives a real Commodore 64 over Ethernet UDP:
  - Pre-rendered 320x200 hires deep-space backdrop (ringed planet, dithered nebula, stars)
  - 11 custom hardware sprite shapes in Bank 1 free RAM ($4400-$46BF, ptr $10-$1A)
  - Host-computed N-body gravity well curving bullets, enemies & debris around a pulsing core
  - Boids-style flocking swarmers, orbiting plasma mines, power-up gems & multi-sprite boss waves
  - Real-time score/wave/shield/lives HUD rendered directly into hires bitmap cells (tiny deltas)
  - Dynamic 60 fps RASTER_LIST neon horizon + damage/explosion strobe + 3-voice SID music & SFX
  - Bidirectional controls via Joystick 2 (or 1) or C64 keyboard (WASD / SPACE / RETURN)
  - Built-in AI attract-mode autopilot until you press Fire/SPACE (or pass --autopilot)

Usage:
    python3 -m host.python.game --host 10.0.0.34 --ntsc
    python3 -m host.python.game --host 10.0.0.34 --ntsc --autopilot   # watch the AI play
    python3 -m host.python.game --test
"""

import argparse
import math
import os
import random
import sys
import time
from dataclasses import dataclass

# Allow direct script execution (`python3 host/python/game.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PIL import Image, ImageDraw

from host.python.bitmap import build_bitmap_packets
from host.python.client import C64Session
from host.python.palette import C64BitmapFrame
from host.python.protocol import (
    JOY_DOWN,
    JOY_FIRE,
    JOY_LEFT,
    JOY_RIGHT,
    JOY_UP,
    MAX_UCI_PACKET_BYTES,
    SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
    SPR_FLAG_DBL_X,
    SPR_FLAG_DBL_Y,
    SPR_FLAG_X_MSB,
    chunk_mem_write,
    chunk_raster_list,
    chunk_sid_frame,
    chunk_sprite_list,
)

# VIC Bank 1 free RAM ($4400-$5FFF): safely between sprite ptrs ($43F8) and bitmap ($6000).
SPR_BASE_ADDR = 0x4400
SPR_PTR_SHIP = 0x10
SPR_PTR_SHIP_THRUST = 0x11
SPR_PTR_LASER = 0x12
SPR_PTR_SWARMER = 0x13
SPR_PTR_MINE = 0x14
SPR_PTR_EBULLET = 0x15
SPR_PTR_EXP1 = 0x16
SPR_PTR_EXP2 = 0x17
SPR_PTR_WELL = 0x18
SPR_PTR_BOSS = 0x19
SPR_PTR_GEM = 0x1A

# Playfield bounds in visible bitmap pixel coordinates (320x200)
ARENA_TOP = 16
ARENA_BOT = 188
ARENA_LEFT = 12
ARENA_RIGHT = 308
WELL_X = 160.0
WELL_Y = 104.0

# Crisp 5x7 bitmap font for real-time hires HUD updates (row 0 = $6000..$613F)
HUD_GLYPHS: dict[str, tuple[int, ...]] = {
    " ": (0, 0, 0, 0, 0, 0, 0, 0),
    "0": (0x3C, 0x66, 0x6E, 0x76, 0x66, 0x66, 0x3C, 0),
    "1": (0x18, 0x38, 0x18, 0x18, 0x18, 0x18, 0x7E, 0),
    "2": (0x3C, 0x66, 0x06, 0x1C, 0x30, 0x60, 0x7E, 0),
    "3": (0x3C, 0x66, 0x06, 0x1C, 0x06, 0x66, 0x3C, 0),
    "4": (0x0C, 0x1C, 0x3C, 0x6C, 0x7E, 0x0C, 0x0C, 0),
    "5": (0x7E, 0x60, 0x7C, 0x06, 0x06, 0x66, 0x3C, 0),
    "6": (0x3C, 0x60, 0x7C, 0x66, 0x66, 0x66, 0x3C, 0),
    "7": (0x7E, 0x06, 0x0C, 0x18, 0x30, 0x30, 0x30, 0),
    "8": (0x3C, 0x66, 0x66, 0x3C, 0x66, 0x66, 0x3C, 0),
    "9": (0x3C, 0x66, 0x66, 0x3E, 0x06, 0x0C, 0x38, 0),
    "A": (0x18, 0x3C, 0x66, 0x7E, 0x66, 0x66, 0x66, 0),
    "B": (0x7C, 0x66, 0x66, 0x7C, 0x66, 0x66, 0x7C, 0),
    "C": (0x3C, 0x66, 0x60, 0x60, 0x60, 0x66, 0x3C, 0),
    "D": (0x78, 0x6C, 0x66, 0x66, 0x66, 0x6C, 0x78, 0),
    "E": (0x7E, 0x60, 0x60, 0x78, 0x60, 0x60, 0x7E, 0),
    "F": (0x7E, 0x60, 0x60, 0x78, 0x60, 0x60, 0x60, 0),
    "G": (0x3C, 0x66, 0x60, 0x6E, 0x66, 0x66, 0x3E, 0),
    "H": (0x66, 0x66, 0x66, 0x7E, 0x66, 0x66, 0x66, 0),
    "I": (0x3C, 0x18, 0x18, 0x18, 0x18, 0x18, 0x3C, 0),
    "K": (0x66, 0x6C, 0x78, 0x70, 0x78, 0x6C, 0x66, 0),
    "L": (0x60, 0x60, 0x60, 0x60, 0x60, 0x60, 0x7E, 0),
    "M": (0x63, 0x77, 0x7F, 0x6B, 0x63, 0x63, 0x63, 0),
    "N": (0x66, 0x76, 0x7E, 0x7E, 0x6E, 0x66, 0x66, 0),
    "O": (0x3C, 0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0),
    "P": (0x7C, 0x66, 0x66, 0x7C, 0x60, 0x60, 0x60, 0),
    "R": (0x7C, 0x66, 0x66, 0x7C, 0x6C, 0x66, 0x66, 0),
    "S": (0x3C, 0x66, 0x60, 0x3C, 0x06, 0x66, 0x3C, 0),
    "T": (0x7E, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0),
    "U": (0x66, 0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0),
    "V": (0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0x18, 0),
    "W": (0x63, 0x63, 0x63, 0x6B, 0x7F, 0x77, 0x63, 0),
    "Y": (0x66, 0x66, 0x66, 0x3C, 0x18, 0x18, 0x18, 0),
    ":": (0x00, 0x18, 0x18, 0x00, 0x18, 0x18, 0x00, 0),
    "-": (0x00, 0x00, 0x00, 0x7E, 0x00, 0x00, 0x00, 0),
    "#": (0x7E, 0x7E, 0x7E, 0x7E, 0x7E, 0x7E, 0x00, 0),
    ".": (0x00, 0x00, 0x00, 0x00, 0x00, 0x18, 0x18, 0),
    "!": (0x18, 0x18, 0x18, 0x18, 0x18, 0x00, 0x18, 0),
    "[": (0x3C, 0x30, 0x30, 0x30, 0x30, 0x30, 0x3C, 0),
    "]": (0x3C, 0x0C, 0x0C, 0x0C, 0x0C, 0x0C, 0x3C, 0),
}


def _pack_sprite(rows: tuple[str, ...]) -> bytes:
    """Convert up to 21 lines of 24-char ASCII art ('#' = set) into a 64-byte VIC sprite."""
    out = bytearray(64)
    for r, row in enumerate(rows[:21]):
        for c, ch in enumerate(row[:24]):
            if ch == "#":
                out[r * 3 + (c // 8)] |= 0x80 >> (c % 8)
    return bytes(out)


def build_sprite_bank() -> list[tuple[int, bytes]]:
    """Return 11 custom 64-byte hardware sprite shapes laid out at $4400-$46BF."""
    ship = (
        "......#.................",
        ".....###................",
        "....#####...............",
        "...###.###..............",
        "..##..#..##.............",
        ".#####.#####............",
        "#############...........",
        "####..#..####...........",
        "###..###..###...........",
        ".#...###...#............",
        ".....###................",
    )
    ship_thrust = ship + (
        "......#.................",
        ".....###................",
        "......#.................",
        "......#.................",
    )
    laser = (
        "..##..",
        ".####.",
        ".####.",
        ".####.",
        "..##..",
    )
    swarmer = (
        ".....##.....",
        "....####....",
        "...######...",
        "..##.##.##..",
        ".##########.",
        "###..##..###",
        ".##.####.##.",
        "...##..##...",
        "....#..#....",
    )
    mine = (
        ".....##.....",
        ".#...##...#.",
        "..########..",
        "...##..##...",
        ".###.##.###.",
        "####.##.####",
        ".###.##.###.",
        "...##..##...",
        "..########..",
        ".#...##...#.",
        ".....##.....",
    )
    ebullet = (
        "..##..",
        ".####.",
        "##..##",
        "##..##",
        ".####.",
        "..##..",
    )
    exp1 = (
        "...#..#...",
        ".#..##..#.",
        "..######..",
        "###.##.###",
        "..######..",
        ".#..##..#.",
        "...#..#...",
    )
    exp2 = (
        "....######....",
        "..##......##..",
        ".#..#....#..#.",
        "#............#",
        "#...#....#...#",
        "#............#",
        "#...#....#...#",
        ".#..#....#..#.",
        "..##......##..",
        "....######....",
    )
    well = (
        ".....######.....",
        "...##......##...",
        "..#...####...#..",
        ".#...#....#...#.",
        "#...#..##..#...#",
        "#..#..####..#..#",
        "#...#..##..#...#",
        ".#...#....#...#.",
        "..#...####...#..",
        "...##......##...",
        ".....######.....",
    )
    boss = (
        "......########......",
        "....############....",
        "..####..####..####..",
        ".###..########..###.",
        "###..##..##..##..###",
        "####.##########.####",
        "####.##..##..##.####",
        "###..##########..###",
        ".###..##.##.##..###.",
        "..####..####..####..",
        "....####....####....",
        "......##....##......",
    )
    gem = (
        "...##...",
        "..####..",
        ".##..##.",
        "##.##.##",
        "##.##.##",
        ".##..##.",
        "..####..",
        "...##...",
    )
    shapes = (ship, ship_thrust, laser, swarmer, mine, ebullet, exp1, exp2, well, boss, gem)
    return [(SPR_PTR_SHIP + i, _pack_sprite(art)) for i, art in enumerate(shapes)]


def build_backdrop() -> C64BitmapFrame:
    """Render a crisp 320x200 hires deep-space nebula, ringed gas giant & HUD bar."""
    rng = random.Random(4096)
    w, h = 320, 200
    img = Image.new("1", (w, h), 0)
    draw = ImageDraw.Draw(img)
    attrs = [[0xE0 for _ in range(40)] for _ in range(25)]

    # Subtle diagonal nebula dust clouds (ordered sparse stipple)
    for y in range(16, 192):
        for x in range(w):
            v = math.sin(x * 0.028 + y * 0.042) * math.cos(x * 0.019 - y * 0.031)
            if v > 0.62 and (x + y) % 3 == 0 and ((x * 7 + y * 13) % 5 == 0):
                draw.point((x, y), fill=1)
    for r in range(2, 24):
        for c in range(40):
            attrs[r][c] = 0x40 if ((r + c) % 7 < 2) else 0x60

    # Crisp scattered starfield
    for _ in range(85):
        sx = rng.randint(4, w - 5)
        sy = rng.randint(18, h - 10)
        draw.point((sx, sy), fill=1)
        if rng.random() < 0.18:
            draw.point((sx + 1, sy), fill=1)
        attrs[sy // 8][sx // 8] = 0x10 if rng.random() < 0.55 else 0xE0

    # Distant ringed gas giant (upper-right, subtle dithered crescent)
    px, py, pr = 252, 62, 24
    draw.ellipse((px - pr, py - pr, px + pr, py + pr), fill=0)
    for y in range(py - pr, py + pr + 1):
        for x in range(px - pr, px + pr + 1):
            dx, dy = x - px, y - py
            if dx * dx + dy * dy <= pr * pr:
                lit = (dx * 0.7 - dy * 0.5) / pr
                if lit > 0.15 and ((x + y) & 1 == 0 or lit > 0.55):
                    draw.point((x, y), fill=1)
    draw.ellipse((px - pr, py - pr, px + pr, py + pr), outline=1)
    draw.arc((px - 42, py - 9, px + 42, py + 9), 15, 195, fill=1)
    draw.arc((px - 38, py - 7, px + 38, py + 7), 20, 190, fill=1)
    for r in range(4, 12):
        for c in range(26, 37):
            attrs[r][c] = 0x30 if r < 8 else 0xE0

    # Faint gravity-well tactical rings centered in arena
    draw.ellipse((int(WELL_X) - 34, int(WELL_Y) - 26, int(WELL_X) + 34, int(WELL_Y) + 26), outline=0)
    for ang in range(0, 360, 15):
        rad = math.radians(ang)
        draw.point((int(WELL_X + 34 * math.cos(rad)), int(WELL_Y + 26 * math.sin(rad))), fill=1)
        draw.point((int(WELL_X + 64 * math.cos(rad)), int(WELL_Y + 48 * math.sin(rad))), fill=1)
    for r in range(11, 16):
        for c in range(17, 23):
            attrs[r][c] = 0x40

    # Clean HUD separator line + arena corner brackets
    draw.line((0, 9, w - 1, 9), fill=1)
    draw.line((0, 195, w - 1, 195), fill=1)
    for c in range(40):
        attrs[0][c] = 0x70 if c < 14 else (0x30 if c < 23 else (0x50 if c < 33 else 0xA0))
        attrs[1][c] = 0x60
        attrs[24][c] = 0x40

    pix = img.load()
    bitmap = bytearray(8000)
    screen = bytearray(1000)
    for r in range(25):
        for c in range(40):
            cell = r * 40 + c
            screen[cell] = attrs[r][c]
            for py_i in range(8):
                b = 0
                for px_i in range(8):
                    if pix[c * 8 + px_i, r * 8 + py_i]:
                        b |= 0x80 >> px_i
                bitmap[cell * 8 + py_i] = b
    return C64BitmapFrame(mode="hires", bitmap=bytes(bitmap), screen=bytes(screen), color_ram=None, bg_color=0)


def hud_diff_chunks(new_text: str, old_text: str, row: int = 0) -> list[bytes]:
    """Emit minimal 8-byte hires glyph MEM_WRITE chunks for changed HUD characters only."""
    padded = new_text.ljust(40)[:40]
    prev = old_text.ljust(40)[:40]
    base = 0x6000 + row * 320
    chunks: list[bytes] = []
    for col in range(40):
        if padded[col] != prev[col]:
            glyph = bytes(HUD_GLYPHS.get(padded[col].upper(), HUD_GLYPHS[" "]))
            chunks.append(chunk_mem_write(base + col * 8, glyph))
    return chunks


@dataclass
class Entity:
    x: float
    y: float
    vx: float
    vy: float
    kind: str  # "laser", "swarmer", "mine", "ebullet", "gem", "boss", "exp"
    hp: int = 1
    age: int = 0
    color: int = 1


class GravitySiege:
    """Host-side physics, N-body gravity well, wave AI, scoring & audio state machine."""

    def __init__(self, ntsc: bool = True, autopilot: bool = False):
        self.ntsc = ntsc
        self.hz = 60 if ntsc else 50
        self.autopilot = autopilot
        self.rng = random.Random(2026)
        self.reset_state(attract=True)

    def reset_state(self, attract: bool = False) -> None:
        self.attract = attract
        self.game_over = False
        self.score = 0
        self.hi_score = getattr(self, "hi_score", 0)
        self.wave = 1
        self.lives = 3
        self.shield = 5
        self.px = 58.0
        self.py = WELL_Y
        self.thrusting = False
        self.fire_cd = 0
        self.invuln = 60
        self.rapid = 0
        self.flash = 0
        self.shake = 0
        self.frame = 0
        self.sfx_kind = ""
        self.sfx_tmr = 0
        self.entities: list[Entity] = []
        self.wave_timer = 0
        self.spawn_wave(1)

    def spawn_wave(self, wave: int) -> None:
        self.wave = wave
        # Swarmers with flanking angles
        n_swarm = min(6, 3 + wave)
        for i in range(n_swarm):
            ang = i * (math.tau / n_swarm) + 0.4
            ex = WELL_X + math.cos(ang) * 118.0
            ey = WELL_Y + math.sin(ang) * 72.0
            self.entities.append(Entity(ex, ey, 0.0, 0.0, "swarmer", hp=1, color=10))
        # Orbiting plasma mines caught around the gravity well
        n_mines = min(3, 1 + wave // 2)
        for i in range(n_mines):
            ang = i * (math.tau / n_mines)
            self.entities.append(Entity(
                WELL_X + math.cos(ang) * 66.0,
                WELL_Y + math.sin(ang) * 48.0,
                -math.sin(ang) * 1.1,
                math.cos(ang) * 0.9,
                "mine", hp=2, color=7,
            ))
        # Armored Boss dreadnought every 3rd wave
        if wave % 3 == 0:
            self.entities.append(Entity(272.0, WELL_Y, 0.0, 0.8, "boss", hp=10 + wave, color=2))
        self.sfx("wave")

    def sfx(self, kind: str) -> None:
        self.sfx_kind = kind
        self.sfx_tmr = 14 if kind in ("boom", "hit", "wave") else (8 if kind == "gem" else 5)

    def _apply_gravity(self, e: Entity, strength: float) -> None:
        dx = WELL_X - e.x
        dy = WELL_Y - e.y
        d2 = max(140.0, dx * dx + dy * dy)
        inv = strength / (d2 * math.sqrt(d2))
        e.vx += dx * inv
        e.vy += dy * inv

    def _steer_input(self, joy2: int, joy1: int, keys: bytes) -> tuple[float, float, bool, bool]:
        """Combine Joystick 2, Joystick 1, keyboard WASD/SPACE/RETURN (or AI autopilot)."""
        key_up = bool(keys[1] & 0x02)     # W
        key_left = bool(keys[1] & 0x04)   # A
        key_down = bool(keys[1] & 0x20)   # S
        key_right = bool(keys[2] & 0x04)  # D
        key_fire = bool(keys[7] & 0x10)   # SPACE
        key_start = bool(keys[0] & 0x02)  # RETURN

        joy = joy2 | joy1
        if (joy & JOY_FIRE) or key_fire or key_start:
            if self.attract or self.game_over:
                self.reset_state(attract=False)
                return 0.0, 0.0, False, True

        if self.attract or self.autopilot:
            # Smooth AI pilot orbiting safely outside the gravity well and shooting nearest threat
            ang = self.frame * 0.032
            tx = WELL_X + math.cos(ang) * 102.0
            ty = WELL_Y + math.sin(ang * 1.3) * 62.0
            dx = max(-1.0, min(1.0, (tx - self.px) * 0.10))
            dy = max(-1.0, min(1.0, (ty - self.py) * 0.10))
            shoot = (self.frame % 11) == 0
            return dx, dy, shoot, False

        dx = (1.0 if ((joy & JOY_RIGHT) or key_right) else 0.0) - (1.0 if ((joy & JOY_LEFT) or key_left) else 0.0)
        dy = (1.0 if ((joy & JOY_DOWN) or key_down) else 0.0) - (1.0 if ((joy & JOY_UP) or key_up) else 0.0)
        fire = bool((joy & JOY_FIRE) or key_fire)
        return dx, dy, fire, False

    def step(self, joy2: int = 0, joy1: int = 0, keys: bytes = b"\x00" * 8) -> None:
        self.frame += 1
        if self.flash > 0:
            self.flash -= 1
        if self.shake > 0:
            self.shake -= 1
        if self.invuln > 0:
            self.invuln -= 1
        if self.rapid > 0:
            self.rapid -= 1
        if self.fire_cd > 0:
            self.fire_cd -= 1
        if self.sfx_tmr > 0:
            self.sfx_tmr -= 1

        dx, dy, fire, started = self._steer_input(joy2, joy1, keys)
        if started or self.game_over:
            return

        # Move player starfighter
        spd = 2.9
        self.px = max(ARENA_LEFT, min(ARENA_RIGHT, self.px + dx * spd))
        self.py = max(ARENA_TOP, min(ARENA_BOT, self.py + dy * spd))
        self.thrusting = abs(dx) > 0.1 or abs(dy) > 0.1

        # Fire curving plasma bolts aimed at the nearest enemy!
        if fire and self.fire_cd == 0:
            enemies = [e for e in self.entities if e.kind in ("swarmer", "mine", "boss")]
            if enemies:
                tgt = min(enemies, key=lambda e: (e.x - self.px) ** 2 + (e.y - self.py) ** 2)
                vx, vy = tgt.x - self.px, tgt.y - self.py
                mag = max(1.0, math.hypot(vx, vy))
                vx, vy = vx / mag * 4.8, vy / mag * 4.8
            else:
                vx, vy = 4.8, 0.0
            self.entities.append(Entity(self.px, self.py, vx, vy, "laser", hp=1, color=3))
            if self.rapid > 0:
                self.entities.append(Entity(self.px, self.py - 4, vx, vy - 0.5, "laser", hp=1, color=13))
            self.fire_cd = 6 if self.rapid > 0 else 10
            self.sfx("laser")

        # Update entities with host-powered N-body gravity well + boids attraction!
        alive: list[Entity] = []
        enemies_left = 0
        for e in self.entities:
            e.age += 1
            if e.kind == "exp":
                if e.age < 12:
                    alive.append(e)
                continue
            if e.kind == "laser":
                self._apply_gravity(e, 180.0)
                e.x += e.vx
                e.y += e.vy
                if 2 <= e.x <= 318 and 10 <= e.y <= 194 and e.age < 85:
                    alive.append(e)
                continue
            if e.kind == "ebullet":
                self._apply_gravity(e, 120.0)
                e.x += e.vx
                e.y += e.vy
                if 2 <= e.x <= 318 and 10 <= e.y <= 194 and e.age < 130:
                    alive.append(e)
                continue
            if e.kind == "gem":
                e.y += math.sin(e.age * 0.12) * 0.35
                e.x += e.vx
                if e.age < 300:
                    alive.append(e)
                continue
            if e.kind == "swarmer":
                enemies_left += 1
                tx, ty = self.px - e.x, self.py - e.y
                mag = max(1.0, math.hypot(tx, ty))
                e.vx = e.vx * 0.94 + (tx / mag) * 0.15
                e.vy = e.vy * 0.94 + (ty / mag) * 0.15
                self._apply_gravity(e, 110.0)
                spd_e = math.hypot(e.vx, e.vy)
                if spd_e > 1.75:
                    e.vx, e.vy = e.vx / spd_e * 1.75, e.vy / spd_e * 1.75
                e.x = max(ARENA_LEFT, min(ARENA_RIGHT, e.x + e.vx))
                e.y = max(ARENA_TOP, min(ARENA_BOT, e.y + e.vy))
                alive.append(e)
                continue
            if e.kind == "mine":
                enemies_left += 1
                self._apply_gravity(e, 260.0)
                e.x = max(ARENA_LEFT, min(ARENA_RIGHT, e.x + e.vx))
                e.y = max(ARENA_TOP, min(ARENA_BOT, e.y + e.vy))
                if e.age % 90 == 45:
                    vx, vy = self.px - e.x, self.py - e.y
                    mag = max(1.0, math.hypot(vx, vy))
                    alive.append(Entity(e.x, e.y, vx / mag * 2.0, vy / mag * 2.0, "ebullet", color=2))
                alive.append(e)
                continue
            if e.kind == "boss":
                enemies_left += 1
                e.y += e.vy
                if e.y < 38 or e.y > 168:
                    e.vy = -e.vy
                e.x = 262.0 + math.sin(e.age * 0.03) * 18.0
                if e.age % 32 == 0:
                    for k in range(3):
                        ang = math.pi + (k - 1) * 0.38 + math.sin(e.age * 0.09) * 0.3
                        alive.append(Entity(e.x - 10, e.y, math.cos(ang) * 2.2, math.sin(ang) * 2.2, "ebullet", color=10))
                alive.append(e)
                continue

        # Laser vs enemy collisions
        lasers = [e for e in alive if e.kind == "laser"]
        targets = [e for e in alive if e.kind in ("swarmer", "mine", "boss")]
        dead: set[int] = set()
        new_spawns: list[Entity] = []
        for la in lasers:
            for en in targets:
                if id(en) in dead or id(la) in dead:
                    continue
                hit_r = 16.0 if en.kind == "boss" else 11.0
                if (la.x - en.x) ** 2 + (la.y - en.y) ** 2 <= hit_r * hit_r:
                    dead.add(id(la))
                    en.hp -= 1
                    if en.hp <= 0:
                        dead.add(id(en))
                        pts = 100 if en.kind == "swarmer" else (250 if en.kind == "mine" else 1000)
                        self.score += pts
                        if self.score > self.hi_score:
                            self.hi_score = self.score
                        new_spawns.append(Entity(en.x, en.y, 0.0, 0.0, "exp", color=7))
                        if self.rng.random() < 0.25 or en.kind == "boss":
                            new_spawns.append(Entity(en.x, en.y, -0.3, 0.0, "gem", color=5))
                        self.flash = 4 if en.kind == "boss" else 2
                        self.shake = 5 if en.kind == "boss" else 2
                        self.sfx("boom")
                    else:
                        self.flash = 1
                        self.sfx("hit")

        # Player collisions
        for e in alive:
            if id(e) in dead:
                continue
            if e.kind == "gem" and (e.x - self.px) ** 2 + (e.y - self.py) ** 2 <= 180.0:
                dead.add(id(e))
                self.shield = min(5, self.shield + 1)
                self.rapid = 240
                self.score += 150
                if self.score > self.hi_score:
                    self.hi_score = self.score
                self.sfx("gem")
            elif self.invuln == 0 and e.kind in ("swarmer", "mine", "ebullet", "boss"):
                rad = 18.0 if e.kind == "boss" else 11.0
                if (e.x - self.px) ** 2 + (e.y - self.py) ** 2 <= rad * rad:
                    if e.kind != "boss":
                        dead.add(id(e))
                    self.shield -= 1
                    self.invuln = 75
                    self.flash = 6
                    self.shake = 6
                    new_spawns.append(Entity(self.px, self.py, 0.0, 0.0, "exp", color=2))
                    self.sfx("hit")
                    if self.shield <= 0:
                        self.lives -= 1
                        self.shield = 5
                        if self.lives <= 0:
                            if self.attract or self.autopilot:
                                self.reset_state(attract=self.attract)
                                return
                            self.game_over = True

        self.entities = [e for e in alive if id(e) not in dead] + new_spawns
        if not [e for e in self.entities if e.kind in ("swarmer", "mine", "boss")]:
            self.wave_timer += 1
            if self.wave_timer >= 45:
                self.wave_timer = 0
                self.spawn_wave(self.wave + 1)

    def build_sprites(self) -> list[tuple[int, int, int, int, int]]:
        """Build Y-sorted multiplexed hardware sprite entries (capped safely for NTSC vblank)."""
        out: list[tuple[int, int, int, int, int]] = []
        sx_off = 24 + (self.rng.randint(-2, 2) if self.shake else 0)
        sy_off = 50 + (self.rng.randint(-2, 2) if self.shake else 0)

        def add_spr(x: float, y: float, ptr: int, col: int, flags: int = 0) -> None:
            sx = int(round(x)) + sx_off - 8
            sy = max(48, min(232, int(round(y)) + sy_off - 6))
            if sx >= 256:
                flags |= SPR_FLAG_X_MSB
            out.append((sx & 0xFF, sy, ptr, col & 0x0F, flags))

        # Pulsing center gravity-well singularity
        w_col = (4, 14, 3, 1)[(self.frame // 5) % 4]
        add_spr(WELL_X, WELL_Y, SPR_PTR_WELL, w_col, 0)

        # Player ship (blinks when invulnerable)
        if not self.game_over and (self.invuln == 0 or (self.frame & 2)):
            ptr = SPR_PTR_SHIP_THRUST if (self.thrusting and (self.frame & 1)) else SPR_PTR_SHIP
            add_spr(self.px, self.py, ptr, 1 if self.rapid == 0 else 13, 0)

        for e in self.entities:
            if len(out) >= 20:
                break
            if e.kind == "laser":
                add_spr(e.x, e.y, SPR_PTR_LASER, e.color, 0)
            elif e.kind == "swarmer":
                add_spr(e.x, e.y, SPR_PTR_SWARMER, 10 if (self.frame & 4) else 2, 0)
            elif e.kind == "mine":
                add_spr(e.x, e.y, SPR_PTR_MINE, 7 if (self.frame & 8) else 8, 0)
            elif e.kind == "ebullet":
                add_spr(e.x, e.y, SPR_PTR_EBULLET, 2 if (self.frame & 2) else 1, 0)
            elif e.kind == "gem":
                add_spr(e.x, e.y, SPR_PTR_GEM, 5 if (self.frame & 4) else 1, 0)
            elif e.kind == "boss":
                add_spr(e.x, e.y, SPR_PTR_BOSS, 2 if (self.frame & 4) else 10, SPR_FLAG_DBL_X | SPR_FLAG_DBL_Y)
            elif e.kind == "exp":
                ptr = SPR_PTR_EXP1 if e.age < 5 else SPR_PTR_EXP2
                col = 1 if e.age < 3 else (7 if e.age < 7 else 2)
                add_spr(e.x, e.y, ptr, col, 0)

        out.sort(key=lambda s: s[1])
        return out

    def build_raster(self) -> list[tuple[int, int, int]]:
        """Neon space horizon border copper wave + damage/explosion flash."""
        if self.flash > 0:
            col = 2 if self.shield <= 1 or self.flash % 2 == 0 else 1
            return [(52, 0x20, col), (242, 0x20, 0)]
        by = int(146 + 44 * math.sin(self.frame * 0.035))
        return [
            (by, 0x20, 6), (by + 6, 0x20, 4), (by + 12, 0x20, 3),
            (by + 18, 0x20, 4), (by + 24, 0x20, 6), (by + 30, 0x20, 0),
        ]

    def build_sid(self) -> bytes:
        """3-voice SID engine: pulsing bassline + space arpeggio + dynamic SFX."""
        r = bytearray(25)
        clk = SID_CLOCK_NTSC if self.ntsc else SID_CLOCK_PAL

        def f2s(hz: float) -> int:
            return int(hz * 16_777_216.0 / clk) & 0xFFFF

        step = self.frame // 7
        sub = self.frame % 7
        # Voice 1: Driving space-arcade octave bassline
        bass = (82.41, 82.41, 65.41, 73.42, 82.41, 98.00, 73.42, 65.41)
        bf = bass[(step // 2) % len(bass)] * (2.0 if step % 2 else 1.0)
        bs = f2s(bf)
        r[0], r[1] = bs & 0xFF, bs >> 8
        r[4], r[5], r[6] = (0x21 if sub < 5 else 0x20), 0x05, 0x94

        # Voice 2: Shimmering minor space arpeggio
        arp = (329.63, 392.00, 493.88, 659.25, 493.88, 392.00)
        as_ = f2s(arp[step % len(arp)])
        pw = int(2048 + 900 * math.sin(self.frame * 0.08)) & 0xFFF
        r[7], r[8], r[9], r[10] = as_ & 0xFF, as_ >> 8, pw & 0xFF, pw >> 8
        r[11], r[12], r[13] = (0x41 if sub < 4 else 0x40), 0x06, 0x74

        # Voice 3: Reactive SFX channel
        if self.sfx_tmr > 0:
            if self.sfx_kind == "laser":
                ls = f2s(1400.0 - (5 - self.sfx_tmr) * 180.0)
                r[14], r[15], r[18], r[19], r[20] = ls & 0xFF, ls >> 8, 0x41, 0x00, 0x42
            elif self.sfx_kind == "boom":
                bs3 = f2s(240.0 + self.sfx_tmr * 25.0)
                r[14], r[15], r[18], r[19], r[20] = bs3 & 0xFF, bs3 >> 8, 0x81, 0x02, 0x74
            elif self.sfx_kind == "hit":
                hs = f2s(160.0)
                r[14], r[15], r[18], r[19], r[20] = hs & 0xFF, hs >> 8, 0x81, 0x01, 0x52
            elif self.sfx_kind == "gem":
                gs = f2s(659.0 + (8 - self.sfx_tmr) * 120.0)
                r[14], r[15], r[18], r[19], r[20] = gs & 0xFF, gs >> 8, 0x11, 0x02, 0x83
            elif self.sfx_kind == "wave":
                ws = f2s(220.0 + (14 - self.sfx_tmr) * 45.0)
                r[14], r[15], r[18], r[19], r[20] = ws & 0xFF, ws >> 8, 0x21, 0x03, 0x94

        co = int(600 + 600 * (0.5 + 0.5 * math.sin(self.frame * 0.04))) & 0x7FF
        r[21], r[22], r[23], r[24] = co & 7, co >> 3, 0x41, 0x1F
        return bytes(r)

    def hud_text(self) -> str:
        if self.game_over:
            return f"GAME OVER  SC:{self.score:06d}  FIRE TO RESTART"
        if self.attract:
            return f"GRAVITY SIEGE  HI:{self.hi_score:06d}  PRESS FIRE!"
        bar = "#" * self.shield + "-" * (5 - self.shield)
        return f"SC:{self.score:06d}  W{self.wave:02d}  SHD[{bar}]  L{self.lives}"


def run_self_tests() -> None:
    print("[game-test] Verifying GRAVITY SIEGE backdrop, 11 sprites, HUD & physics...")
    bmp = build_backdrop()
    assert bmp.mode == "hires" and len(bmp.bitmap) == 8000 and len(bmp.screen) == 1000
    bank = build_sprite_bank()
    assert len(bank) == 11 and all(len(s) == 64 for _, s in bank)
    # Ensure sprite bank ($4400 + 11*64 = $46C0) stays strictly below bitmap ($6000)
    assert SPR_BASE_ADDR + len(bank) * 64 <= 0x6000
    pkts, _ = build_bitmap_packets(bmp, bank_idx=0, start_seq=0, clear_overlays=True)
    assert pkts and all(len(p) <= MAX_UCI_PACKET_BYTES for p in pkts)

    g = GravitySiege(ntsc=True, autopilot=True)
    for _ in range(120):
        g.step()
    assert len(g.build_sprites()) <= 20
    assert len(g.build_sid()) == 25
    assert hud_diff_chunks(g.hud_text(), "")
    # Verify real player fire input leaves attract mode
    g.attract = True
    g.step(joy2=JOY_FIRE)
    assert not g.attract
    print(f"[game-test] Backdrop={len(pkts)} pkts, Sprites={len(bank)}, HUD={g.hud_text()!r}: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="GRAVITY SIEGE — Host-powered 60 fps C64 Arcade Game")
    parser.add_argument("--host", default="10.0.0.34", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC 60 Hz timing (default: PAL 50 Hz)")
    parser.add_argument("--autopilot", action="store_true", help="Let the AI play continuously")
    parser.add_argument("--no-sound", action="store_true", help="Disable SID music & SFX")
    parser.add_argument("--dry-run", action="store_true", help="Simulate frames without UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    bmp = build_backdrop()
    pkts, seq = build_bitmap_packets(bmp, bank_idx=0, start_seq=0, clear_overlays=True)
    spr_bank = build_sprite_bank()
    game = GravitySiege(ntsc=args.ntsc, autopilot=args.autopilot)
    dt = 1.0 / game.hz

    with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True) as c64:
        # Enable bidirectional joystick + keyboard input FIRST
        local_ip = c64.enable_input(port=args.port, interval=1)
        if not args.dry_run:
            time.sleep(0.03)
        c64.send_chunks([chunk_mem_write(0xD020, b"\x00")])
        for idx, pkt in enumerate(pkts):
            is_last = idx == len(pkts) - 1
            repeats = 3 if (is_last and not args.dry_run) else 1
            for r in range(repeats):
                c64._emit(pkt)
                if r + 1 < repeats:
                    time.sleep(0.035)
            if not is_last and not args.dry_run:
                time.sleep(max(0.015, len(pkt) * 0.00010))
        c64.seq = seq

        # Upload all 11 custom hardware sprite shapes into Bank 1 free RAM ($4400-$46BF)
        for ptr, shape in spr_bank:
            c64.send_chunks([chunk_mem_write(0x4000 + ptr * 64, shape)])
            if not args.dry_run:
                time.sleep(0.010)

        prev_hud = ""
        hud_chunks = hud_diff_chunks(game.hud_text(), prev_hud)
        prev_hud = game.hud_text()
        if hud_chunks:
            c64.send_chunks(hud_chunks[:20])
            if len(hud_chunks) > 20:
                c64.send_chunks(hud_chunks[20:])

        print(f"[game] GRAVITY SIEGE live ({game.hz} Hz, C64 TX -> {local_ip}:{args.port})!")
        print("[game] Controls: Joystick 2 (or 1) or WASD + SPACE (Ctrl+C to quit)")

        joy2 = joy1 = 0
        keys = b"\x00" * 8
        t0 = time.monotonic()
        try:
            while True:
                st = c64.poll_input()
                if st is not None:
                    joy2, joy1, keys = st.joy2, st.joy1, st.keys
                game.step(joy2=joy2, joy1=joy1, keys=keys)

                chunks = [
                    chunk_sprite_list(game.build_sprites()),
                    chunk_raster_list(game.build_raster()),
                ]
                if not args.no_sound:
                    chunks.insert(0, chunk_sid_frame(game.build_sid()))
                # Stream minimal 8-byte glyph updates when HUD text changes
                cur_hud = game.hud_text()
                if cur_hud != prev_hud:
                    diff = hud_diff_chunks(cur_hud, prev_hud)
                    chunks.extend(diff[:6])
                    if len(diff) <= 6:
                        prev_hud = cur_hud
                    else:
                        # Update only the characters we actually sent so remaining diff flushes next frame
                        updated = list(prev_hud.ljust(40)[:40])
                        cnt = 0
                        for col in range(40):
                            if cur_hud.ljust(40)[col] != updated[col]:
                                updated[col] = cur_hud.ljust(40)[col]
                                cnt += 1
                                if cnt >= 6:
                                    break
                        prev_hud = "".join(updated)

                c64.send_chunks(chunks)
                if args.dry_run:
                    if game.frame >= 10:
                        break
                else:
                    rem = (t0 + game.frame * dt) - time.monotonic()
                    if rem > 0:
                        time.sleep(rem)
        except KeyboardInterrupt:
            print(f"\n[game] Final Score: {game.score} (HI: {game.hi_score})")
        finally:
            c64.disable_input()


if __name__ == "__main__":
    main()
