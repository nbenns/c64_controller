#!/usr/bin/env python3
"""SKYLINE RUNNER — Host-powered 60 fps C64 side-scrolling platformer + live Game Director.

Combines authentic C64 double-buffered hardware fine-scrolling ($3000 <-> $3400, $D016
38-column masked scroll, custom 128-tile charset at $3800, 16 custom 64-byte sprites at
$3C00-$3FFF ptr $F0-$FF) with a dynamic procedurally generated world AND a live Host
Game Director control system (keyboard keys OR UDP port 6401) to throw obstacles in
real time!

Player Controls (C64 hardware via INPUT_STATE 0xB6):
  Joystick Port 2 (or 1) or C64 Keyboard: A/D move, W/Up/Fire/SPACE jump

Live Host "Game Director" Controls (type in terminal OR send UDP command to :6401):
  b = drop brick wall     p = spawn warp pipe      g = drop slime enemy
  f = launch fireball     m = drop meteor          c = coin jackpot shower
  t = open lava pit       n = cycle biome          + / - = speed up/down
  q = quit

Usage:
    python3 -m host.python.sidescroller --host 10.0.0.34 --ntsc
    python3 -m host.python.sidescroller --host 10.0.0.34 --ntsc --autopilot
    # While running, troll the player from another terminal:
    echo -n "m" | nc -u -w0 127.0.0.1 6401
    python3 -m host.python.sidescroller --test
"""

import argparse
import http.server
import json
import math
import os
import random
import select
import socket
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass

# Allow direct script execution (`python3 host/python/sidescroller.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from host.python.client import C64Session
from host.python.protocol import (
    JOY_FIRE,
    JOY_LEFT,
    JOY_RIGHT,
    JOY_UP,
    MAX_UCI_PACKET_BYTES,
    SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
    SPR_FLAG_X_MSB,
    build_packet,
    chunk_flip,
    chunk_mem_auto,
    chunk_mem_rle,
    chunk_mem_sparse,
    chunk_mem_write,
    chunk_raster_list,
    chunk_sid_frame,
    chunk_sprite_list,
)
from host.python.streamer import to_c64_screen_codes

# Bank 0 layout (zero overlap with engine.prg < $3000 or buffers $C000+):
SCR_A = 0x3000
SCR_B = 0x3400
D018_A = 0xCE      # screen $3000, charset $3800
D018_B = 0xDE      # screen $3400, charset $3800
CHARSET_ADDR = 0x3800  # 128 tiles x 8 B = 1 KB ($3800-$3BFF)
SPR_BASE_ADDR = 0x3C00  # 16 sprites x 64 B = 1 KB ($3C00-$3FFF, ptr $F0-$FF)
COLOR_RAM_ADDR = 0xD800

SPR_HERO_IDLE = 0xF0
SPR_HERO_RUN1 = 0xF1
SPR_HERO_RUN2 = 0xF2
SPR_HERO_JUMP = 0xF3
SPR_SLIME1 = 0xF4
SPR_SLIME2 = 0xF5
SPR_COIN1 = 0xF6
SPR_COIN2 = 0xF7
SPR_FIREBALL = 0xF8
SPR_METEOR = 0xF9
SPR_POP = 0xFA
SPR_BAT1 = 0xFB
SPR_BAT2 = 0xFC
SPR_HOPPER = 0xFD

# Custom tile indices (64..82; 0..63 are crisp uppercase font matching C64 screen codes!)
T_SPACE = 0x20
T_GRASS = 64
T_DIRT = 65
T_BRICK = 66
T_QBLOCK = 67
T_USED = 68
T_PIPE_TL = 69
T_PIPE_TR = 70
T_PIPE_SL = 71
T_PIPE_SR = 72
T_CLOUD_L = 73
T_CLOUD_M = 74
T_CLOUD_R = 75
T_MTN_L = 76
T_MTN_F = 77
T_MTN_R = 78
T_SPIKE = 79
T_LAVA_T = 80
T_LAVA_F = 81
T_COIN = 82

# Minimal crisp 5x7 font mapped into C64 screen codes 0..63
FONT_5X7: dict[int, tuple[int, ...]] = {
    0x20: (0, 0, 0, 0, 0, 0, 0, 0),
    0x21: (0x18, 0x18, 0x18, 0x18, 0x18, 0x00, 0x18, 0),  # !
    0x23: (0x24, 0x7E, 0x24, 0x24, 0x7E, 0x24, 0x00, 0),  # #
    0x2B: (0x00, 0x18, 0x18, 0x7E, 0x18, 0x18, 0x00, 0),  # +
    0x2D: (0x00, 0x00, 0x00, 0x7E, 0x00, 0x00, 0x00, 0),  # -
    0x2E: (0x00, 0x00, 0x00, 0x00, 0x00, 0x18, 0x18, 0),  # .
    0x2F: (0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x00, 0),  # /
    0x30: (0x3C, 0x66, 0x6E, 0x76, 0x66, 0x66, 0x3C, 0),  # 0
    0x31: (0x18, 0x38, 0x18, 0x18, 0x18, 0x18, 0x7E, 0),
    0x32: (0x3C, 0x66, 0x06, 0x1C, 0x30, 0x60, 0x7E, 0),
    0x33: (0x3C, 0x66, 0x06, 0x1C, 0x06, 0x66, 0x3C, 0),
    0x34: (0x0C, 0x1C, 0x3C, 0x6C, 0x7E, 0x0C, 0x0C, 0),
    0x35: (0x7E, 0x60, 0x7C, 0x06, 0x06, 0x66, 0x3C, 0),
    0x36: (0x3C, 0x60, 0x7C, 0x66, 0x66, 0x66, 0x3C, 0),
    0x37: (0x7E, 0x06, 0x0C, 0x18, 0x30, 0x30, 0x30, 0),
    0x38: (0x3C, 0x66, 0x66, 0x3C, 0x66, 0x66, 0x3C, 0),
    0x39: (0x3C, 0x66, 0x66, 0x3E, 0x06, 0x0C, 0x38, 0),  # 9
    0x3A: (0x00, 0x18, 0x18, 0x00, 0x18, 0x18, 0x00, 0),  # :
    0x3F: (0x3C, 0x66, 0x06, 0x1C, 0x18, 0x00, 0x18, 0),  # ?
    0x01: (0x18, 0x3C, 0x66, 0x7E, 0x66, 0x66, 0x66, 0),  # A
    0x02: (0x7C, 0x66, 0x66, 0x7C, 0x66, 0x66, 0x7C, 0),
    0x03: (0x3C, 0x66, 0x60, 0x60, 0x60, 0x66, 0x3C, 0),
    0x04: (0x78, 0x6C, 0x66, 0x66, 0x66, 0x6C, 0x78, 0),
    0x05: (0x7E, 0x60, 0x60, 0x78, 0x60, 0x60, 0x7E, 0),
    0x06: (0x7E, 0x60, 0x60, 0x78, 0x60, 0x60, 0x60, 0),
    0x07: (0x3C, 0x66, 0x60, 0x6E, 0x66, 0x66, 0x3E, 0),
    0x08: (0x66, 0x66, 0x66, 0x7E, 0x66, 0x66, 0x66, 0),
    0x09: (0x3C, 0x18, 0x18, 0x18, 0x18, 0x18, 0x3C, 0),
    0x0A: (0x06, 0x06, 0x06, 0x06, 0x66, 0x66, 0x3C, 0),
    0x0B: (0x66, 0x6C, 0x78, 0x70, 0x78, 0x6C, 0x66, 0),
    0x0C: (0x60, 0x60, 0x60, 0x60, 0x60, 0x60, 0x7E, 0),
    0x0D: (0x63, 0x77, 0x7F, 0x6B, 0x63, 0x63, 0x63, 0),
    0x0E: (0x66, 0x76, 0x7E, 0x7E, 0x6E, 0x66, 0x66, 0),
    0x0F: (0x3C, 0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0),
    0x10: (0x7C, 0x66, 0x66, 0x7C, 0x60, 0x60, 0x60, 0),
    0x11: (0x3C, 0x66, 0x66, 0x66, 0x6E, 0x3C, 0x06, 0),
    0x12: (0x7C, 0x66, 0x66, 0x7C, 0x6C, 0x66, 0x66, 0),
    0x13: (0x3C, 0x66, 0x60, 0x3C, 0x06, 0x66, 0x3C, 0),
    0x14: (0x7E, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0),
    0x15: (0x66, 0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0),
    0x16: (0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0x18, 0),
    0x17: (0x63, 0x63, 0x63, 0x6B, 0x7F, 0x77, 0x63, 0),
    0x18: (0x66, 0x66, 0x3C, 0x18, 0x3C, 0x66, 0x66, 0),
    0x19: (0x66, 0x66, 0x66, 0x3C, 0x18, 0x18, 0x18, 0),
    0x1A: (0x7E, 0x06, 0x0C, 0x18, 0x30, 0x60, 0x7E, 0),  # Z
}

BIOMES = (
    # (name, border, sky_top, sky_mid, sky_bot, minor_music)
    ("DAY", 14, 6, 14, 3, False),
    ("SUNSET", 8, 4, 2, 8, False),
    ("NIGHT", 0, 0, 6, 11, True),
    ("CASTLE", 2, 0, 11, 2, True),
)

SOLID_TILES = {T_GRASS, T_DIRT, T_BRICK, T_QBLOCK, T_USED, T_PIPE_TL, T_PIPE_TR, T_PIPE_SL, T_PIPE_SR}


def build_charset() -> bytes:
    """Build 128 custom 8x8 tiles (1,024 B) placed at $3800-$3BFF."""
    cs = bytearray(128 * 8)
    for code, glyph in FONT_5X7.items():
        cs[code * 8 : code * 8 + 8] = bytes(glyph)

    tiles: dict[int, tuple[int, ...]] = {
        # Crisp, high-contrast 8-bit silhouettes (easy to read at a glance!)
        T_GRASS: (0xFF, 0xFF, 0xDB, 0xFF, 0x66, 0x42, 0x00, 0x00),
        T_DIRT: (0x00, 0x40, 0x00, 0x04, 0x00, 0x20, 0x00, 0x02),
        T_BRICK: (0xFF, 0x81, 0x81, 0xFF, 0xF7, 0x10, 0x10, 0xFF),
        T_QBLOCK: (0xFF, 0xC3, 0x99, 0x89, 0x99, 0x81, 0x99, 0xFF),
        T_USED: (0xFF, 0x81, 0x81, 0x81, 0x81, 0x81, 0x81, 0xFF),
        T_PIPE_TL: (0xFF, 0xFF, 0x80, 0x80, 0x80, 0x80, 0xFF, 0xFF),
        T_PIPE_TR: (0xFF, 0xFF, 0x03, 0x03, 0x03, 0x03, 0xFF, 0xFF),
        T_PIPE_SL: (0x38, 0x38, 0x30, 0x30, 0x30, 0x30, 0x30, 0x30),
        T_PIPE_SR: (0x1C, 0x1C, 0x0C, 0x0C, 0x0C, 0x0C, 0x0C, 0x0C),
        T_CLOUD_L: (0x00, 0x00, 0x03, 0x0C, 0x10, 0x20, 0x40, 0x3F),
        T_CLOUD_M: (0x00, 0x3C, 0x42, 0x81, 0x00, 0x00, 0x00, 0xFF),
        T_CLOUD_R: (0x00, 0x00, 0xC0, 0x30, 0x08, 0x04, 0x02, 0xFC),
        T_MTN_L: (0x00, 0x00, 0x01, 0x02, 0x04, 0x08, 0x10, 0x20),
        T_MTN_F: (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
        T_MTN_R: (0x00, 0x00, 0x80, 0x40, 0x20, 0x10, 0x08, 0x04),
        T_SPIKE: (0x00, 0x18, 0x18, 0x3C, 0x3C, 0x7E, 0x7E, 0xFF),
        T_LAVA_T: (0x00, 0x00, 0x66, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF),
        T_LAVA_F: (0xFF, 0xBD, 0xFF, 0xDB, 0xFF, 0x7E, 0xFF, 0xEF),
        T_COIN: (0x18, 0x3C, 0x66, 0x7E, 0x7E, 0x66, 0x3C, 0x18),
    }
    for tid, rows in tiles.items():
        cs[tid * 8 : tid * 8 + 8] = bytes(rows)
    return bytes(cs)


def build_fixed_color_ram() -> bytes:
    """Build fixed row-banded Color RAM ($D800, 1000 B) so scrolling NEVER causes color streaks!

    Color RAM is not double-buffered on the C64, so keeping colors locked to horizontal
    world bands (clouds=white, blocks=yellow, pipes=lt-green, grass=green, ground=orange)
    eliminates all vertical color ghosting AND cuts per-frame UDP traffic cleanly.
    """
    col = bytearray(1000)
    for r in range(25):
        if r == 0:
            c = 1    # crisp white HUD
        elif r <= 13:
            c = 1    # bright white fluffy clouds against sky
        elif r <= 17:
            c = 7    # golden-yellow bricks & '?' coin blocks
        elif r <= 20:
            c = 13   # bright light-green pipes & subtle hills
        elif r == 21:
            c = 5    # lush green grass horizon rim
        else:
            c = 8    # warm orange-brown earth / lava contrast
        col[r * 40 : (r + 1) * 40] = bytes([c]) * 40
    return bytes(col)


def _pack_sprite(rows: tuple[str, ...]) -> bytes:
    out = bytearray(64)
    for r, row in enumerate(rows[:21]):
        for c, ch in enumerate(row[:24]):
            if ch == "#":
                out[r * 3 + (c // 8)] |= 0x80 >> (c % 8)
    return bytes(out)


def build_sprite_bank() -> list[tuple[int, bytes]]:
    """11 custom 64-byte sprites packed cleanly at $3C00-$3EBF (ptr $F0-$FA)."""
    hero_idle = (
        "....#######.....",
        "...#########....",
        "...##..#..##....",
        "...#########....",
        "....#######.....",
        "..###########...",
        ".#############..",
        "..##.#####.##...",
        "....#######.....",
        "...###...###....",
        "...###...###....",
        "..####...####...",
    )
    hero_run1 = hero_idle[:-3] + (
        "..####..###.....",
        ".####....####...",
        "..........###...",
    )
    hero_run2 = hero_idle[:-3] + (
        "....######......",
        "...###..###.....",
        "...###..###.....",
    )
    hero_jump = (
        "....#######.....",
        "...#########.##.",
        "...##..#..#####.",
        "...#########.##.",
        "..##########....",
        ".###########....",
        "..##.#####......",
        "....########....",
        "..####...####...",
        ".###.......###..",
    )
    slime1 = (
        "....######......",
        "..##########....",
        ".###..##..###...",
        "##############..",
        "###.######.###..",
        "##############..",
        ".###..##..###...",
        "..##..##..##....",
    )
    slime2 = (
        "................",
        "...########.....",
        ".############...",
        ".##..####..##...",
        "##############..",
        "##############..",
        "###.##..##.###..",
        "##...####...##..",
    )
    coin1 = (
        "..####..",
        ".######.",
        "##.##.##",
        "##.##.##",
        "##.##.##",
        "##.##.##",
        ".######.",
        "..####..",
    )
    coin2 = (
        "...##...",
        "..####..",
        "..####..",
        "..####..",
        "..####..",
        "..####..",
        "..####..",
        "...##...",
    )
    fireball = (
        "...####...",
        ".########.",
        "###.##.###",
        "##.####.##",
        "###.##.###",
        ".########.",
        "...####...",
    )
    meteor = (
        "....######..",
        "..##########",
        ".###########",
        "####..######",
        "######.#####",
        ".###########",
        "..###..###..",
        "...#....#...",
    )
    pop = (
        ".#...##...#.",
        "..#.#..#.#..",
        "#..#.##.#..#",
        "..#.#..#.#..",
        ".#...##...#.",
    )
    bat1 = (
        "#..........#",
        "###......###",
        "####.##.####",
        ".##########.",
        "..##.##.##..",
        "...######...",
    )
    bat2 = (
        "...######...",
        "..##.##.##..",
        ".##########.",
        "####.##.####",
        "###......###",
        "#..........#",
    )
    hopper = (
        "..#......#..",
        "...######...",
        "..########..",
        ".##..##..##.",
        ".##########.",
        "..###..###..",
        "...##..##...",
        "..##....##..",
        ".###....###.",
    )
    arts = (hero_idle, hero_run1, hero_run2, hero_jump, slime1, slime2, coin1, coin2, fireball, meteor, pop, bat1, bat2, hopper)
    return [(SPR_HERO_IDLE + i, _pack_sprite(a)) for i, a in enumerate(arts)]


@dataclass
class Actor:
    wx: float   # world X in pixels
    y: float    # screen Y in pixels (0..199)
    vx: float
    vy: float
    kind: str   # "slime", "coin", "fireball", "meteor", "pop"
    age: int = 0


class WorldEngine:
    """Infinite procedurally generated side-scrolling world with live Game Director API."""

    ROWS = 25
    GROUND_ROW = 21

    def __init__(self, ntsc: bool = True, autopilot: bool = False):
        self.ntsc = ntsc
        self.hz = 60 if ntsc else 50
        self.autopilot = autopilot
        self.rng = random.Random(1985)
        self.biome_idx = 0
        self.scroll_speed = 1  # integer px/frame (1, 2, 3, 4) for zero-judder $D016 scroll
        self.toast = ""
        self.toast_tmr = 0
        self.hi_score = 0
        self.reset()

    def reset(self) -> None:
        self.cam_x = 0.0
        self.gen_col = 0
        self.cols: dict[int, list[tuple[int, int]]] = {}
        self.actors: list[Actor] = []
        self.px = 88.0          # player screen X
        self.py = (self.GROUND_ROW - 1.6) * 8.0
        self.vy = 0.0
        self.on_ground = True
        self.coyote = 0
        self.score = 0
        self.coins = 0
        self.lives = 3
        self.invuln = 60
        self.flash = 0
        self.frame = 0
        self.sfx_kind = ""
        self.sfx_tmr = 0
        self.game_over = False
        self.last_jump_held = False
        self.last_terrain = "flat"
        self.flat_run = 0
        for _ in range(60):
            self._generate_next_col()

    def sfx(self, kind: str) -> None:
        self.sfx_kind = kind
        self.sfx_tmr = 12 if kind in ("hurt", "meteor") else (8 if kind in ("coin", "stomp", "cue") else 6)

    def _set_toast(self, msg: str) -> None:
        self.toast = msg[:16]
        self.toast_tmr = 110

    def _blank_col(self) -> list[tuple[int, int]]:
        col = [(T_SPACE, 1)] * self.ROWS
        for r in range(self.GROUND_ROW, self.ROWS):
            col[r] = (T_GRASS if r == self.GROUND_ROW else T_DIRT, 5 if r == self.GROUND_ROW else 9)
        return col

    def _generate_next_col(self) -> None:
        c = self.gen_col
        self.gen_col += 1
        col = self._blank_col()

        # Decorative parallax-ish clouds
        if c % 11 == 3 and c > 6:
            cy = self.rng.randint(3, 6)
            col[cy] = (T_CLOUD_L, 1)
            self._put_future(c + 1, cy, T_CLOUD_M, 1)
            self._put_future(c + 2, cy, T_CLOUD_R, 1)

        # Distant rolling hills
        if c % 16 == 5:
            col[self.GROUND_ROW - 1] = (T_MTN_L, 5)
            self._put_future(c + 1, self.GROUND_ROW - 2, T_MTN_L, 5)
            self._put_future(c + 1, self.GROUND_ROW - 1, T_MTN_F, 5)
            self._put_future(c + 2, self.GROUND_ROW - 2, T_MTN_R, 5)
            self._put_future(c + 2, self.GROUND_ROW - 1, T_MTN_F, 5)
            self._put_future(c + 3, self.GROUND_ROW - 1, T_MTN_R, 5)

        # Safe starting runway
        if c < 18:
            self.cols[c] = col
            return

        # Enemy-driven procedural features (pits are rare & max 2 cols wide!)
        self.flat_run += 1
        if self.flat_run >= 6 and self.rng.random() < 0.30:
            choice = self.rng.choices(
                ("slime", "bat", "hopper", "blocks", "coins", "pipe", "pit"),
                weights=(24, 18, 16, 14, 14, 10, 4),
                k=1,
            )[0]
            self.flat_run = 0
            if choice == "pipe":
                self._place_pipe(c, h=self.rng.choice((2, 3)))
            elif choice == "pit":
                for dx in range(2):
                    for r in range(self.GROUND_ROW, self.ROWS):
                        self._put_future(c + dx, r, T_LAVA_T if r == self.GROUND_ROW + 2 else (T_LAVA_F if r > self.GROUND_ROW + 2 else T_SPACE), 2 if r >= self.GROUND_ROW + 2 else 1)
            elif choice == "blocks":
                by = self.rng.choice((15, 16))
                for dx in range(self.rng.randint(3, 5)):
                    tid = T_QBLOCK if dx == 1 else T_BRICK
                    self._put_future(c + dx, by, tid, 7 if tid == T_QBLOCK else 8)
                    if dx % 2 == 0:
                        self.actors.append(Actor((c + dx) * 8 + 4, (by - 2) * 8, 0.0, 0.0, "coin"))
            elif choice == "coins":
                for dx in range(4):
                    ay = 16 - int(2.5 * math.sin(dx * math.pi / 3.0))
                    self.actors.append(Actor((c + dx) * 8 + 4, ay * 8, 0.0, 0.0, "coin"))
            elif choice == "slime":
                self.actors.append(Actor(c * 8 + 4, (self.GROUND_ROW - 1.2) * 8, -0.6, 0.0, "slime"))
            elif choice == "bat":
                self.actors.append(Actor(c * 8 + 4, self.rng.choice((108.0, 128.0)), -0.9, 0.0, "bat"))
            elif choice == "hopper":
                self.actors.append(Actor(c * 8 + 4, (self.GROUND_ROW - 1.4) * 8, -0.7, -3.4, "hopper"))

        # Merge any pre-placed future tiles
        if c in self.cols:
            for r in range(1, self.ROWS):
                if self.cols[c][r][0] != T_SPACE or r >= self.GROUND_ROW:
                    if self.cols[c][r][0] != T_SPACE or col[r][0] in (T_GRASS, T_DIRT):
                        col[r] = self.cols[c][r]
        self.cols[c] = col

    def _put_future(self, c: int, r: int, tid: int, color: int) -> None:
        if r < 1 or r >= self.ROWS:
            return
        if c not in self.cols:
            self.cols[c] = [(T_SPACE, 1)] * self.ROWS
        self.cols[c][r] = (tid, color)

    def _place_pipe(self, c: int, h: int = 2) -> None:
        top = self.GROUND_ROW - h
        self._put_future(c, top, T_PIPE_TL, 5)
        self._put_future(c + 1, top, T_PIPE_TR, 5)
        for r in range(top + 1, self.GROUND_ROW):
            self._put_future(c, r, T_PIPE_SL, 5)
            self._put_future(c + 1, r, T_PIPE_SR, 5)

    # ---- LIVE HOST "GAME DIRECTOR" COMMANDS ----
    def director_command(self, cmd: str) -> str | None:
        """Apply a live obstacle/world manipulation command from terminal or UDP :6401."""
        ch = cmd.strip().lower()[:1]
        ahead_col = int((self.cam_x + self.px) // 8) + 20
        if ch == "b":  # Brick wall ahead!
            for r in range(self.GROUND_ROW - 3, self.GROUND_ROW):
                self._put_future(ahead_col, r, T_BRICK, 8)
                self._put_future(ahead_col + 1, r, T_BRICK, 8)
            self._set_toast("WALL DROPPED!")
            self.sfx("cue")
        elif ch == "p":  # Warp pipe ahead!
            self._place_pipe(ahead_col, h=3)
            self._set_toast("PIPE SPAWNED!")
            self.sfx("cue")
        elif ch == "g":  # Patrolling slime!
            self.actors.append(Actor(ahead_col * 8, (self.GROUND_ROW - 1.2) * 8, -0.75, 0.0, "slime"))
            self._set_toast("SLIME INBOUND!")
            self.sfx("cue")
        elif ch == "v":  # Swooping bat!
            self.actors.append(Actor(self.cam_x + 312, 118.0, -1.25, 0.0, "bat"))
            self._set_toast("BAT SWOOPING!")
            self.sfx("cue")
        elif ch == "h":  # Bouncing hopper!
            self.actors.append(Actor(ahead_col * 8, (self.GROUND_ROW - 1.5) * 8, -0.9, -3.6, "hopper"))
            self._set_toast("HOPPER SPAWNED!")
            self.sfx("cue")
        elif ch == "s":  # Enemy swarm wave!
            base_x = self.cam_x + 260
            self.actors.append(Actor(base_x, (self.GROUND_ROW - 1.2) * 8, -0.8, 0.0, "slime"))
            self.actors.append(Actor(base_x + 32, 116.0, -1.2, 0.0, "bat"))
            self.actors.append(Actor(base_x + 64, (self.GROUND_ROW - 1.5) * 8, -0.9, -3.6, "hopper"))
            self._set_toast("ENEMY SWARM!")
            self.sfx("meteor")
        elif ch == "a":  # Toggle autopilot!
            self.autopilot = not self.autopilot
            self._set_toast("AI:ON" if self.autopilot else "AI:OFF")
            self.sfx("coin")
        elif ch == "f":  # Fast fireball from right edge!
            self.actors.append(Actor(self.cam_x + 312, self.py + 2, -2.8, 0.0, "fireball"))
            self._set_toast("FIREBALL!")
            self.sfx("meteor")
        elif ch == "m":  # Falling meteor straight ahead!
            mx = self.cam_x + self.px + 52
            self.actors.append(Actor(mx, 20.0, -0.6, 2.8, "meteor"))
            self._set_toast("METEOR STRIKE!")
            self.sfx("meteor")
        elif ch == "c":  # Coin jackpot shower!
            for i in range(6):
                self.actors.append(Actor(self.cam_x + 150 + i * 24, 52.0 + (i % 2) * 16, 0.0, 0.0, "coin"))
            self._set_toast("COIN RAIN!")
            self.sfx("coin")
        elif ch == "t":  # Open a lava pit ahead!
            for dx in range(3):
                for r in range(self.GROUND_ROW, self.ROWS):
                    tid = T_LAVA_T if r == self.GROUND_ROW + 2 else (T_LAVA_F if r > self.GROUND_ROW + 2 else T_SPACE)
                    self._put_future(ahead_col + dx, r, tid, 2 if r >= self.GROUND_ROW + 2 else 1)
            self._set_toast("LAVA PIT!")
            self.sfx("cue")
        elif ch == "n":  # Cycle sky biome!
            self.biome_idx = (self.biome_idx + 1) % len(BIOMES)
            self._set_toast(f"BIOME:{BIOMES[self.biome_idx][0]}")
            self.sfx("coin")
        elif ch == "+":
            self.scroll_speed = min(4, int(self.scroll_speed) + 1)
            self._set_toast(f"SPD:{self.scroll_speed}")
        elif ch == "-":
            self.scroll_speed = max(1, int(self.scroll_speed) - 1)
            self._set_toast(f"SPD:{self.scroll_speed}")
        else:
            return None
        return self.toast

    def _tile_at_world(self, wx: float, wy: float) -> int:
        c = int(wx // 8)
        r = int(wy // 8)
        if r < 1 or r >= self.ROWS:
            return T_SPACE
        col = self.cols.get(c)
        return col[r][0] if col else T_SPACE

    def _is_solid(self, wx: float, wy: float) -> bool:
        return self._tile_at_world(wx, wy) in SOLID_TILES

    def _is_lava(self, wx: float, wy: float) -> bool:
        return self._tile_at_world(wx, wy) in (T_LAVA_T, T_LAVA_F)

    def _hurt(self) -> None:
        if self.invuln > 0:
            return
        self.lives -= 1
        self.invuln = 85
        self.flash = 8
        self.sfx("hurt")
        self.vy = -4.2
        if self.lives <= 0:
            if self.autopilot:
                self.reset()
            else:
                self.game_over = True

    def step(self, joy2: int = 0, joy1: int = 0, keys: bytes = b"\x00" * 8) -> None:
        self.frame += 1
        if self.flash > 0:
            self.flash -= 1
        if self.invuln > 0:
            self.invuln -= 1
        if self.sfx_tmr > 0:
            self.sfx_tmr -= 1
        if self.toast_tmr > 0:
            self.toast_tmr -= 1
            if self.toast_tmr == 0:
                self.toast = ""

        joy = joy2 | joy1
        key_l = bool(keys[1] & 0x04)
        key_r = bool(keys[2] & 0x04)
        key_j = bool((keys[1] & 0x02) or (keys[7] & 0x10))
        key_start = bool(keys[0] & 0x02)

        if self.game_over:
            if (joy & JOY_FIRE) or key_j or key_start:
                self.reset()
            return

        # Auto-disable autopilot the moment a human touches controls!
        if self.autopilot and ((joy & (JOY_LEFT | JOY_RIGHT | JOY_UP | JOY_FIRE)) or key_l or key_r or key_j):
            pass  # keep autopilot if launched with --autopilot explicitly

        # Advance camera scroll & dynamically generate ahead
        self.cam_x += self.scroll_speed
        self.score += 1
        if self.score > self.hi_score:
            self.hi_score = self.score
        while self.gen_col < int(self.cam_x // 8) + 55:
            self._generate_next_col()
        # Drop far-behind columns to keep memory tiny
        cutoff = int(self.cam_x // 8) - 8
        for old_c in [k for k in self.cols if k < cutoff]:
            del self.cols[old_c]

        # Steering (AI autopilot or human!)
        if self.autopilot:
            wx_p = self.cam_x + self.px
            gap_ahead = not self._is_solid(wx_p + 20, self.GROUND_ROW * 8 + 2)
            wall_ahead = self._is_solid(wx_p + 18, self.py + 8)
            threat = any(a.kind in ("slime", "bat", "hopper", "fireball", "meteor") and 0 < (a.wx - wx_p) < 42 and abs(a.y - self.py) < 28 for a in self.actors)
            jump_req = self.on_ground and (gap_ahead or wall_ahead or threat)
            move_x = 0.0
            if self.px < 80:
                move_x = 0.7
            elif self.px > 120:
                move_x = -0.5
        else:
            move_x = (1.5 if ((joy & JOY_RIGHT) or key_r) else 0.0) - (1.8 if ((joy & JOY_LEFT) or key_l) else 0.0)
            jump_now = bool((joy & (JOY_UP | JOY_FIRE)) or key_j)
            jump_req = jump_now and not self.last_jump_held
            self.last_jump_held = jump_now

        self.px = max(24.0, min(220.0, self.px + move_x))
        wx_p = self.cam_x + self.px

        if self.on_ground:
            self.coyote = 6
        elif self.coyote > 0:
            self.coyote -= 1

        if jump_req and self.coyote > 0:
            self.vy = -5.6
            self.on_ground = False
            self.coyote = 0
            self.sfx("jump")

        # Gravity + vertical tile collision
        self.vy = min(6.2, self.vy + 0.30)
        new_py = self.py + self.vy
        if self.vy >= 0 and (self._is_solid(wx_p + 4, new_py + 15) or self._is_solid(wx_p + 11, new_py + 15)):
            self.py = (int((new_py + 15) // 8) * 8) - 15
            self.vy = 0.0
            self.on_ground = True
        else:
            self.py = new_py
            self.on_ground = False

        # Hit `?` block from below -> pop coin!
        if self.vy < 0:
            head_c = int((wx_p + 7) // 8)
            head_r = int(self.py // 8)
            if head_c in self.cols and 1 <= head_r < self.ROWS and self.cols[head_c][head_r][0] == T_QBLOCK:
                self.cols[head_c][head_r] = (T_USED, 12)
                self.score += 200
                self.coins += 1
                self.vy = 0.5
                self.actors.append(Actor(head_c * 8 + 4, (head_r - 2) * 8, 0.0, 0.0, "pop"))
                self.sfx("coin")

        # Lava / pit rescue bounce
        if self.py > 188 or self._is_lava(wx_p + 7, self.py + 12):
            self._hurt()
            self.py = 90.0
            self.vy = -2.0

        # Update dynamic actors (slimes, coins, fireballs, meteors, pops)
        alive: list[Actor] = []
        for a in self.actors:
            a.age += 1
            a.wx += a.vx
            a.y += a.vy
            if a.wx < self.cam_x - 32 or a.y > 220:
                continue
            if a.kind == "pop":
                if a.age < 10:
                    alive.append(a)
                continue
            if a.kind == "bat":
                a.y += math.sin(a.age * 0.22) * 1.4
            elif a.kind == "hopper":
                a.vy = min(5.0, a.vy + 0.28)
                floor_y = (self.GROUND_ROW - 1.4) * 8.0
                if a.y >= floor_y:
                    a.y = floor_y
                    a.vy = -3.8
            if a.kind == "meteor" and self._is_solid(a.wx, a.y + 8):
                # Smash impact explosion!
                alive.append(Actor(a.wx, a.y, 0.0, 0.0, "pop"))
                self.flash = 3
                self.sfx("meteor")
                continue
            dx = (a.wx) - (wx_p + 7)
            dy = a.y - (self.py + 8)
            if dx * dx + dy * dy <= 196.0:
                if a.kind == "coin":
                    self.coins += 1
                    self.score += 100
                    self.sfx("coin")
                    continue
                if a.kind in ("slime", "bat", "hopper") and self.vy > 0 and self.py < a.y:
                    # Classic Mario stomp!
                    self.vy = -4.6
                    self.score += 250
                    alive.append(Actor(a.wx, a.y, 0.0, 0.0, "pop"))
                    self.sfx("stomp")
                    continue
                self._hurt()
                if a.kind in ("fireball", "meteor"):
                    alive.append(Actor(a.wx, a.y, 0.0, 0.0, "pop"))
                    continue
            alive.append(a)
        self.actors = alive

    def viewport_bytes(self, col_offset: int = 0) -> tuple[bytes, bytes]:
        """Return (tiles_960b, colors_960b) for scrolling rows 1..24 starting at `cam_col + col_offset`."""
        start_col = int(self.cam_x // 8) + col_offset
        tiles = bytearray(24 * 40)
        colors = bytearray(24 * 40)
        for c_off in range(40):
            col = self.cols.get(start_col + c_off)
            if col is None:
                continue
            for r in range(1, 25):
                idx = (r - 1) * 40 + c_off
                tid, fg = col[r]
                tiles[idx] = tid
                colors[idx] = fg
        return bytes(tiles), bytes(colors)

    def hud_bytes(self) -> tuple[bytes, bytes]:
        if self.game_over:
            msg = f"GAME OVER  SC:{self.score:06d}  FIRE TO PLAY"
        elif self.toast:
            msg = f"SC:{self.score:06d} C{self.coins:02d} L{self.lives}  {self.toast}"
        else:
            bname = BIOMES[self.biome_idx][0]
            msg = f"SC:{self.score:06d} C{self.coins:02d} L{self.lives}  {bname}"
        return to_c64_screen_codes(msg.ljust(40)[:40]), bytes([1] * 40)

    def build_sprites(self) -> list[tuple[int, int, int, int, int]]:
        out: list[tuple[int, int, int, int, int]] = []
        if not self.game_over and (self.invuln == 0 or (self.frame & 2)):
            if not self.on_ground:
                ptr = SPR_HERO_JUMP
            elif (self.frame // 5) & 1:
                ptr = SPR_HERO_RUN1
            else:
                ptr = SPR_HERO_RUN2
            sx = int(round(self.px)) + 24
            sy = max(50, min(230, int(round(self.py)) + 50))
            out.append((sx & 0xFF, sy, ptr, 1, SPR_FLAG_X_MSB if sx >= 256 else 0))

        for a in self.actors:
            if len(out) >= 8:
                break
            sx = int(round(a.wx - self.cam_x)) + 24
            if sx < 10 or sx > 340:
                continue
            sy = max(50, min(230, int(round(a.y)) + 50))
            if a.kind == "slime":
                ptr, col = (SPR_SLIME1 if (self.frame // 8) & 1 else SPR_SLIME2), 2  # bold red enemy!
            elif a.kind == "bat":
                ptr, col = (SPR_BAT1 if (self.frame // 4) & 1 else SPR_BAT2), 4  # flapping purple bat!
            elif a.kind == "hopper":
                ptr, col = SPR_HOPPER, 3  # bright cyan hopper!
            elif a.kind == "coin":
                ptr, col = (SPR_COIN1 if (self.frame // 8) & 1 else SPR_COIN2), 7
            elif a.kind == "fireball":
                ptr, col = SPR_FIREBALL, (2 if self.frame & 2 else 7)
            elif a.kind == "meteor":
                ptr, col = SPR_METEOR, (8 if self.frame & 2 else 2)
            else:
                ptr, col = SPR_POP, 1
            out.append((sx & 0xFF, sy, ptr, col, SPR_FLAG_X_MSB if sx >= 256 else 0))
        out.sort(key=lambda s: s[1])
        return out

    def build_raster(self) -> list[tuple[int, int, int]]:
        _name, border, top, mid, bot, _min = BIOMES[self.biome_idx]
        # Clean sky bands above ground + steady dark ground line (zero flashing!)
        bcol = 2 if self.flash > 0 else border
        return [
            (58, 0x20, bcol), (58, 0x21, top),
            (116, 0x21, mid),
            (172, 0x21, bot),
            (218, 0x21, 0),
        ]

    def build_sid(self) -> bytes:
        r = bytearray(25)
        clk = SID_CLOCK_NTSC if self.ntsc else SID_CLOCK_PAL

        def f2s(hz: float) -> int:
            return int(hz * 16_777_216.0 / clk) & 0xFFFF

        minor = BIOMES[self.biome_idx][5]
        step = self.frame // 4
        sub = self.frame % 4
        # Bouncy overworld melody (switches to moody minor in NIGHT/CASTLE!)
        mel = (
            (329.63, 0, 392.00, 440.00, 523.25, 0, 493.88, 392.00)
            if not minor
            else (220.00, 0, 261.63, 293.66, 329.63, 0, 311.13, 220.00)
        )
        m = mel[step % len(mel)]
        if m > 0:
            ms = f2s(m)
            r[0], r[1] = ms & 0xFF, ms >> 8
            r[2], r[3] = 0x00, 0x06
            r[4], r[5], r[6] = (0x41 if sub < 5 else 0x40), 0x04, 0x94
        bass = (130.81, 164.81, 196.00, 146.83) if not minor else (110.00, 130.81, 146.83, 103.83)
        bs = f2s(bass[(step // 2) % len(bass)])
        r[7], r[8], r[11], r[12], r[13] = bs & 0xFF, bs >> 8, (0x11 if sub < 6 else 0x10), 0x03, 0x84

        # Voice 3 SFX
        if self.sfx_tmr > 0:
            if self.sfx_kind == "jump":
                js = f2s(280.0 + (6 - self.sfx_tmr) * 75.0)
                r[14], r[15], r[18], r[19], r[20] = js & 0xFF, js >> 8, 0x11, 0x01, 0x83
            elif self.sfx_kind == "coin":
                cs_ = f2s(987.8 if self.sfx_tmr > 4 else 1318.5)
                r[14], r[15], r[18], r[19], r[20] = cs_ & 0xFF, cs_ >> 8, 0x41, 0x00, 0x62
            elif self.sfx_kind in ("stomp", "cue"):
                ps = f2s(180.0 + self.sfx_tmr * 22.0)
                r[14], r[15], r[18], r[19], r[20] = ps & 0xFF, ps >> 8, 0x41, 0x00, 0x52
            elif self.sfx_kind in ("hurt", "meteor"):
                hs = f2s(140.0)
                r[14], r[15], r[18], r[19], r[20] = hs & 0xFF, hs >> 8, 0x81, 0x02, 0x74
        r[24] = 0x0F
        return bytes(r)


def _poll_director_inputs(dir_sock: socket.socket | None, use_stdin: bool) -> list[str]:
    cmds: list[str] = []
    if dir_sock is not None:
        while True:
            try:
                data, _ = dir_sock.recvfrom(64)
                if data:
                    cmds.append(data.decode("ascii", errors="ignore"))
            except (BlockingIOError, OSError):
                break
    if use_stdin:
        while select.select([sys.stdin], [], [], 0)[0]:
            ch = sys.stdin.read(1)
            if not ch:
                break
            cmds.append(ch)
    return cmds


DIRECTOR_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>SKYLINE RUNNER — Game Director</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  *{box-sizing:border-box}
  body{margin:0;padding:18px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;background:#0e0e22;color:#e8eefc}
  h1{margin:0 0 6px;font-size:20px;color:#7df9ff;letter-spacing:1px}
  .sub{color:#8a96bd;font-size:12px;margin-bottom:14px}
  .stats{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:16px}
  .stat{background:#181a36;border:1px solid #2c3163;border-radius:8px;padding:8px 12px;min-width:92px}
  .stat b{display:block;font-size:18px;color:#ffe066}
  .stat span{font-size:11px;color:#8a96bd}
  .sec{margin:14px 0 6px;font-size:12px;color:#8a96bd;text-transform:uppercase;letter-spacing:1.2px}
  .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(145px,1fr));gap:10px}
  button{border:0;border-radius:10px;padding:14px 12px;font:700 14px ui-monospace,monospace;color:#fff;cursor:pointer;box-shadow:0 4px 0 rgba(0,0,0,.35);transition:transform .06s}
  button:active{transform:translateY(2px);box-shadow:0 2px 0 rgba(0,0,0,.35)}
  .en{background:#c0392b}.en.bat{background:#7d3c98}.en.hop{background:#0e8a9c}.en.sw{background:#a93226;border:2px solid #ff9966}
  .wd{background:#2d6a4f}.wd.pit{background:#d35400}.wd.coin{background:#b7950b}.wd.bio{background:#34498e}
  .ct{background:#3b426b}.ct.q{background:#444}
  #toast{margin-top:12px;min-height:20px;color:#7df9ff;font-size:13px}
</style></head><body>
<h1>SKYLINE RUNNER — GAME DIRECTOR</h1>
<div class="sub">Click buttons to spawn enemies, obstacles & events live on the C64!</div>
<div class="stats">
  <div class="stat"><span>SCORE</span><b id="s_score">0</b></div>
  <div class="stat"><span>COINS</span><b id="s_coins">0</b></div>
  <div class="stat"><span>LIVES</span><b id="s_lives">3</b></div>
  <div class="stat"><span>BIOME</span><b id="s_biome">DAY</b></div>
  <div class="stat"><span>SPEED</span><b id="s_speed">2</b></div>
  <div class="stat"><span>ACTORS</span><b id="s_actors">0</b></div>
  <div class="stat"><span>AI</span><b id="s_ai">OFF</b></div>
</div>
<div class="sec">Spawn Enemies</div>
<div class="grid">
  <button class="en" onclick="cmd('g')">SLIME (g)</button>
  <button class="en bat" onclick="cmd('v')">BAT (v)</button>
  <button class="en hop" onclick="cmd('h')">HOPPER (h)</button>
  <button class="en" onclick="cmd('f')">FIREBALL (f)</button>
  <button class="en pit" onclick="cmd('m')">METEOR (m)</button>
  <button class="en sw" onclick="cmd('s')">SWARM! (s)</button>
</div>
<div class="sec">World & Events</div>
<div class="grid">
  <button class="wd coin" onclick="cmd('c')">COIN RAIN (c)</button>
  <button class="wd" onclick="cmd('b')">BRICK WALL (b)</button>
  <button class="wd" onclick="cmd('p')">WARP PIPE (p)</button>
  <button class="wd pit" onclick="cmd('t')">LAVA PIT (t)</button>
  <button class="wd bio" onclick="cmd('n')">NEXT BIOME (n)</button>
</div>
<div class="sec">Controls</div>
<div class="grid">
  <button class="ct" onclick="cmd('-')">SLOWER (-)</button>
  <button class="ct" onclick="cmd('+')">FASTER (+)</button>
  <button class="ct" onclick="cmd('a')">TOGGLE AI (a)</button>
  <button class="ct q" onclick="cmd('q')">QUIT (q)</button>
</div>
<div id="toast"></div>
<script>
async function cmd(c){
  const r = await fetch('/api/cmd?c=' + encodeURIComponent(c), {method:'POST'});
  const j = await r.json();
  document.getElementById('toast').textContent = j.toast ? 'Sent: ' + j.toast : 'Sent: ' + c;
  refresh();
}
async function refresh(){
  try {
    const j = await (await fetch('/api/state')).json();
    document.getElementById('s_score').textContent = j.score;
    document.getElementById('s_coins').textContent = j.coins;
    document.getElementById('s_lives').textContent = j.lives;
    document.getElementById('s_biome').textContent = j.biome;
    document.getElementById('s_speed').textContent = j.speed;
    document.getElementById('s_actors').textContent = j.actors;
    document.getElementById('s_ai').textContent = j.autopilot ? 'ON' : 'OFF';
  } catch (e) {}
}
setInterval(refresh, 400); refresh();
</script></body></html>
"""


def _start_director_gui(host: str, port: int, world: WorldEngine, cmd_queue: list[str], lock: threading.Lock):
    """Launch a zero-dependency local web Game Director panel in a daemon thread."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return  # keep terminal clean

        def do_GET(self):
            if self.path.startswith("/api/state"):
                payload = json.dumps({
                    "score": world.score,
                    "coins": world.coins,
                    "lives": world.lives,
                    "biome": BIOMES[world.biome_idx][0],
                    "speed": world.scroll_speed,
                    "actors": len(world.actors),
                    "autopilot": world.autopilot,
                    "toast": world.toast,
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)
                return
            body = DIRECTOR_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            ch = (q.get("c") or [""])[0][:1]
            if ch:
                with lock:
                    cmd_queue.append(ch)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True, "toast": ch}).encode("utf-8"))

    server = http.server.ThreadingHTTPServer((host, port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def run_self_tests() -> None:
    print("[sidescroller-test] Verifying custom charset, 14 sprites, world gen & Game Director...")
    cs = build_charset()
    assert len(cs) == 1024
    bank = build_sprite_bank()
    assert len(bank) == 14 and all(len(s) == 64 for _, s in bank)
    assert SPR_BASE_ADDR + len(bank) * 64 <= 0x4000

    w = WorldEngine(ntsc=True, autopilot=True)
    for ch in ("b", "p", "g", "v", "h", "s", "f", "m", "c", "t", "n", "a", "+", "-"):
        assert w.director_command(ch) is not None
    for _ in range(180):
        w.step()
    tiles, cols = w.viewport_bytes()
    assert len(tiles) == 960 and len(cols) == 960
    assert len(build_fixed_color_ram()) == 1000
    assert len(w.build_sid()) == 25 and len(w.build_raster()) <= 80 and len(w.build_sprites()) <= 8
    pkt = build_packet(0, [chunk_mem_rle(SCR_A + 40, tiles)])
    assert len(pkt) <= MAX_UCI_PACKET_BYTES
    print(f"[sidescroller-test] Viewport RLE pkt={len(pkt)} B, sprites={len(bank)}, biome={BIOMES[w.biome_idx][0]}: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="SKYLINE RUNNER — Side-Scroller + Live Host Game Director")
    parser.add_argument("--host", default="10.0.0.34", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--director-port", type=int, default=6401, help="Local UDP port for remote Game Director commands")
    parser.add_argument("--gui-host", default="127.0.0.1", help="Bind host for web Game Director GUI (use 0.0.0.0 for phone/LAN)")
    parser.add_argument("--gui-port", type=int, default=8080, help="Port for web Game Director GUI")
    parser.add_argument("--no-gui", action="store_true", help="Disable the web Game Director GUI")
    parser.add_argument("--no-browser", action="store_true", help="Start the web GUI without auto-opening a browser")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC 60 Hz timing (default: PAL 50 Hz)")
    parser.add_argument("--autopilot", action="store_true", help="Let the AI play while you throw obstacles")
    parser.add_argument("--no-sound", action="store_true", help="Disable SID music & SFX")
    parser.add_argument("--dry-run", action="store_true", help="Simulate frames without UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    world = WorldEngine(ntsc=args.ntsc, autopilot=args.autopilot)
    charset = build_charset()
    spr_bank = build_sprite_bank()
    dt = 1.0 / world.hz

    # Optional non-blocking UDP Game Director control socket (e.g. `echo -n m | nc -u -w0 127.0.0.1 6401`)
    dir_sock = None
    if not args.dry_run:
        try:
            dir_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            dir_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            dir_sock.bind(("127.0.0.1", args.director_port))
            dir_sock.setblocking(False)
        except OSError:
            dir_sock = None

    gui_cmds: list[str] = []
    gui_lock = threading.Lock()
    gui_server = None
    if not args.dry_run and not args.no_gui:
        try:
            gui_server = _start_director_gui(args.gui_host, args.gui_port, world, gui_cmds, gui_lock)
            url = f"http://127.0.0.1:{args.gui_port}"
            print(f"[sidescroller] Game Director GUI live at {url}")
            if not args.no_browser:
                threading.Thread(target=lambda: (time.sleep(0.4), webbrowser.open(url)), daemon=True).start()
        except OSError as exc:
            print(f"[sidescroller] NOTE: could not start GUI on port {args.gui_port}: {exc}", file=sys.stderr)

    use_stdin = (not args.dry_run) and sys.stdin.isatty()
    old_term = None
    if use_stdin:
        try:
            import termios
            import tty
            old_term = termios.tcgetattr(sys.stdin.fileno())
            tty.setcbreak(sys.stdin.fileno())
        except Exception:
            use_stdin = False
            old_term = None

    try:
        # Note: real hardware RTT (measured on 10.0.0.34, fw 3.16):
        #   spr+rst+sid+flip ~12.6ms, +top_rle ~25.1ms, +bot_rle ~31.2ms.
        # Fixed row-banded Color RAM eliminates ALL vertical color streaks & cuts UDP traffic.
        # Running at 25 Hz (40ms/tick) gives generous headroom on every frame for metronome timing!
        tick_hz = 25
        dt = 1.0 / tick_hz
        world.scroll_speed = 2  # 2 px/tick * 25 Hz = 50 px/s steady smooth integer scroll
        fixed_colors = build_fixed_color_ram()
        with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True) as c64:
            # 1. Enable INPUT_SUB (interval=2 -> 30 Hz) FIRST so ACK_REQ uses dedicated ZP_TX_SOCK!
            local_ip = c64.enable_input(port=args.port, interval=2)
            if not args.dry_run:
                time.sleep(0.05)

            # 2. ACK-verified upload of custom 128-tile charset ($3800-$3BFF) & 11 sprites ($3C00-$3EBF)
            c64.send_chunks([chunk_mem_auto(CHARSET_ADDR, charset)], wait_ack=not args.dry_run, timeout=0.5)
            for ptr, shape in spr_bank:
                c64.send_chunks([chunk_mem_write(0x3000 + (ptr - 0xC0) * 64, shape)], wait_ack=not args.dry_run, timeout=0.3)

            # 3. ACK-verified initialization of BOTH scroll buffers ($3000/$3400) & FIXED Color RAM
            tiles, _ = world.viewport_bytes(0)
            next_tiles, _ = world.viewport_bytes(1)
            hud_t, _ = world.hud_bytes()
            c64.send_chunks([chunk_mem_rle(SCR_A, hud_t), chunk_mem_rle(SCR_A + 40, tiles)], wait_ack=not args.dry_run, timeout=0.5)
            c64.send_chunks([chunk_mem_rle(SCR_B, hud_t), chunk_mem_rle(SCR_B + 40, next_tiles)], wait_ack=not args.dry_run, timeout=0.5)
            c64.send_chunks([chunk_mem_rle(COLOR_RAM_ADDR, fixed_colors)], wait_ack=not args.dry_run, timeout=0.5)
            c64.send_chunks([chunk_flip(0, D018_A, d016=0x07, d011=0x1B)], wait_ack=not args.dry_run, timeout=0.3)

            print(f"[sidescroller] SKYLINE RUNNER live ({tick_hz} Hz lockstep, C64 TX -> {local_ip}:{args.port})")
            print("[sidescroller] Director keys: b=wall p=pipe g=slime f=fireball m=meteor c=coins t=lava n=biome +/-=speed q=quit")
            if dir_sock is not None:
                print(f"[sidescroller] Remote Director UDP ready on 127.0.0.1:{args.director_port}")

            joy2 = joy1 = 0
            keys = b"\x00" * 8
            front_idx = 0
            last_col = int(world.cam_x // 8)
            preload_stage = 0  # 0=done, 1=top half tiles, 2=bot half tiles, 3=hud
            preload_tiles = next_tiles
            back_ready = True  # B is already preloaded with col 1!
            last_hud = hud_t
            t0 = time.monotonic()

            while True:
                pending_cmds = _poll_director_inputs(dir_sock, use_stdin)
                if gui_cmds:
                    with gui_lock:
                        pending_cmds.extend(gui_cmds)
                        gui_cmds.clear()
                for raw in pending_cmds:
                    if "q" in raw.lower():
                        return
                    for ch in raw:
                        world.director_command(ch)

                st = c64.poll_input()
                if st is not None:
                    joy2, joy1, keys = st.joy2, st.joy1, st.keys

                world.step(joy2=joy2, joy1=joy1, keys=keys)
                cur_col = int(world.cam_x // 8)
                fine_x = 7 - (int(world.cam_x) % 8)  # 38-col masked fine scroll (bit 3 = 0 hides seam)

                chunks: list[bytes] = []
                # Only swap buffers when back buffer is 100% finished preloading (ZERO tearing!)
                if cur_col != last_col:
                    if back_ready:
                        last_col = cur_col
                        front_idx ^= 1
                        back_ready = False
                        preload_tiles, _ = world.viewport_bytes(1)
                        preload_stage = 1
                    else:
                        fine_x = 0

                front_d018 = D018_B if front_idx else D018_A
                chunks.append(chunk_flip(0, front_d018, d016=fine_x, d011=0x1B))
                chunks.append(chunk_sprite_list(world.build_sprites()))
                chunks.append(chunk_raster_list(world.build_raster()))
                if not args.no_sound:
                    chunks.append(chunk_sid_frame(world.build_sid()))

                # Zero Color RAM writes during scroll! Just ACK-verified back-buffer preload.
                need_ack = False
                back_scr = SCR_A if front_idx else SCR_B
                if preload_stage == 1:
                    chunks.append(chunk_mem_rle(back_scr + 40, preload_tiles[:480]))
                    preload_stage = 2
                    need_ack = True
                elif preload_stage == 2:
                    chunks.append(chunk_mem_rle(back_scr + 40 + 480, preload_tiles[480:]))
                    preload_stage = 3
                    need_ack = True
                elif preload_stage == 3:
                    hud_t, _ = world.hud_bytes()
                    if hud_t != last_hud:
                        chunks.append(chunk_mem_write(back_scr, hud_t))
                        last_hud = hud_t
                    preload_stage = 0
                    back_ready = True
                    need_ack = True

                if sum(len(c) for c in chunks) + 4 > MAX_UCI_PACKET_BYTES:
                    chunks = chunks[:4]

                c64.send_chunks(chunks, wait_ack=(need_ack and not args.dry_run), timeout=0.12)
                if args.dry_run:
                    if world.frame >= 16:
                        break
                else:
                    rem = (t0 + world.frame * dt) - time.monotonic()
                    if rem > 0:
                        time.sleep(rem)
            c64.disable_input()
    except KeyboardInterrupt:
        print(f"\n[sidescroller] Final Score: {world.score}  Coins: {world.coins}  HI: {world.hi_score}")
    finally:
        if old_term is not None:
            import termios
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, old_term)
        if dir_sock is not None:
            dir_sock.close()
        if gui_server is not None:
            gui_server.shutdown()
            gui_server.server_close()


if __name__ == "__main__":
    main()
