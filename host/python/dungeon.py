#!/usr/bin/env python3
"""CRYPT OF ETHER — 2-Player Networked C64 Dungeon Crawler (Host-Coordinated).

Host runs an authoritative 4x4 interconnected dungeon (16 distinct rooms) so two heroes
can explore completely separate wings simultaneously, track each other via room coords on
the HUD, meet up in the same room to see each other live, revive each other, collect keys,
and team up against the Sanctum Lich!

Hardware note: VICE does not emulate the Ultimate II+ Command Interface ($DF1C-$DF1F),
so Player 2 defaults to a zero-dependency C64-styled Web CRT client (`http://127.0.0.1:8080`,
40x25 C64 palette + crisp pixel tiles, WASD/Arrows + SPACE attack + E heal/revive).
You can also connect a SECOND real C64 via `--p2-host <IP>`, or play solo via `--solo`.

Usage:
    # P1 on real C64 + P2 in C64-styled Web CRT (auto-opens browser):
    python3 -m host.python.dungeon --host 10.0.0.34 --ntsc

    # Two real C64s over Ethernet:
    python3 -m host.python.dungeon --host 10.0.0.34 --p2-host 10.0.0.35 --ntsc

    # Solo on real C64:
    python3 -m host.python.dungeon --host 10.0.0.34 --ntsc --solo

    # Automated tests:
    python3 -m host.python.dungeon --test
"""

import argparse
import http.server
import json
import math
import os
import random
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass, field

# Allow direct script execution (`python3 host/python/dungeon.py`).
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
    SPR_FLAG_DBL_X,
    SPR_FLAG_DBL_Y,
    SPR_FLAG_X_MSB,
    build_packet,
    chunk_flip,
    chunk_mem_auto,
    chunk_mem_rle,
    chunk_mem_write,
    chunk_raster_list,
    chunk_sid_frame,
    chunk_sprite_list,
)
from host.python.streamer import to_c64_screen_codes

# Bank 0 layout (single static screen per room -> zero scroll tearing, zero Color RAM streaks!)
SCR_ADDR = 0x3000
D018_VAL = 0xCE        # screen $3000, custom charset $3800
CHARSET_ADDR = 0x3800  # 128 tiles x 8 B = 1 KB ($3800-$3BFF)
SPR_BASE_ADDR = 0x3C00  # 16 sprites x 64 B = 1 KB ($3C00-$3FFF, ptr $F0-$FF)
COLOR_RAM_ADDR = 0xD800

ROOM_W = 40
ROOM_H = 24  # rows 1..24 on C64 screen; row 0 is HUD
GRID_W = 4
GRID_H = 4

# Custom sprite pointers ($F0..$F7 at $3C00-$3DFF)
SPR_P1_KNIGHT = 0xF0
SPR_P2_MAGE = 0xF1
SPR_SKELETON = 0xF2
SPR_GOBLIN = 0xF3
SPR_LICH = 0xF4
SPR_SLASH = 0xF5
SPR_BOLT = 0xF6
SPR_ORB = 0xF7

# Tile IDs (64..73; 0..63 are crisp uppercase font matching C64 screen codes!)
T_FLOOR = 0x20
T_WALL = 64
T_PILLAR = 65
T_TORCH = 66
T_KEY = 67
T_POTION = 68
T_GOLD = 69
T_DOOR_LOCK = 70
T_FLOOR_DOT = 71
T_WATER = 72
T_ALTAR = 73

TILE_COLORS: dict[int, int] = {
    T_FLOOR: 0,
    T_WALL: 11,      # dark stone gray
    T_PILLAR: 12,    # mid gray
    T_TORCH: 7,      # warm yellow flame
    T_KEY: 7,        # golden key
    T_POTION: 5,     # emerald heal potion
    T_GOLD: 7,       # treasure gold
    T_DOOR_LOCK: 2,  # crimson sealed door
    T_FLOOR_DOT: 11, # subtle flagstone speck
    T_WATER: 6,      # subterranean pool
    T_ALTAR: 4,      # arcane sanctum altar
}

# Authentic C64 16-color palette (for Web CRT Player 2 client)
C64_HEX = [
    "#000000", "#FFFFFF", "#880000", "#AAFFEE", "#CC44CC", "#00CC55", "#0000AA", "#EEEE77",
    "#DD8855", "#664400", "#FF7777", "#333333", "#777777", "#AAFF66", "#0088FF", "#BBBBBB",
]

FONT_5X7: dict[int, tuple[int, ...]] = {
    0x20: (0, 0, 0, 0, 0, 0, 0, 0),
    0x21: (0x18, 0x18, 0x18, 0x18, 0x18, 0x00, 0x18, 0),
    0x28: (0x0C, 0x18, 0x30, 0x30, 0x30, 0x18, 0x0C, 0),  # (
    0x29: (0x30, 0x18, 0x0C, 0x0C, 0x0C, 0x18, 0x30, 0),  # )
    0x2C: (0x00, 0x00, 0x00, 0x00, 0x18, 0x18, 0x30, 0),  # ,
    0x2D: (0x00, 0x00, 0x00, 0x7E, 0x00, 0x00, 0x00, 0),  # -
    0x2F: (0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x00, 0),  # /
    0x30: (0x3C, 0x66, 0x6E, 0x76, 0x66, 0x66, 0x3C, 0),
    0x31: (0x18, 0x38, 0x18, 0x18, 0x18, 0x18, 0x7E, 0),
    0x32: (0x3C, 0x66, 0x06, 0x1C, 0x30, 0x60, 0x7E, 0),
    0x33: (0x3C, 0x66, 0x06, 0x1C, 0x06, 0x66, 0x3C, 0),
    0x34: (0x0C, 0x1C, 0x3C, 0x6C, 0x7E, 0x0C, 0x0C, 0),
    0x35: (0x7E, 0x60, 0x7C, 0x06, 0x06, 0x66, 0x3C, 0),
    0x36: (0x3C, 0x60, 0x7C, 0x66, 0x66, 0x66, 0x3C, 0),
    0x37: (0x7E, 0x06, 0x0C, 0x18, 0x30, 0x30, 0x30, 0),
    0x38: (0x3C, 0x66, 0x66, 0x3C, 0x66, 0x66, 0x3C, 0),
    0x39: (0x3C, 0x66, 0x66, 0x3E, 0x06, 0x0C, 0x38, 0),
    0x3A: (0x00, 0x18, 0x18, 0x00, 0x18, 0x18, 0x00, 0),  # :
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
    0x1A: (0x7E, 0x06, 0x0C, 0x18, 0x30, 0x60, 0x7E, 0),
}

SOLID_TILES = {T_WALL, T_PILLAR, T_WATER, T_DOOR_LOCK}


def build_charset() -> bytes:
    cs = bytearray(128 * 8)
    for code, glyph in FONT_5X7.items():
        cs[code * 8 : code * 8 + 8] = bytes(glyph)
    tiles = {
        T_WALL: (0xFE, 0x82, 0x82, 0xFE, 0xEF, 0x10, 0x10, 0xFE),
        T_PILLAR: (0x3C, 0x7E, 0x66, 0x66, 0x66, 0x66, 0x7E, 0xFF),
        T_TORCH: (0x10, 0x38, 0x7C, 0x38, 0x10, 0x38, 0x10, 0x10),
        T_KEY: (0x38, 0x44, 0x38, 0x10, 0x10, 0x18, 0x10, 0x18),
        T_POTION: (0x18, 0x18, 0x3C, 0x7E, 0x7E, 0x7E, 0x7E, 0x3C),
        T_GOLD: (0x00, 0x3C, 0x7E, 0x66, 0x7E, 0x7E, 0x3C, 0x00),
        T_DOOR_LOCK: (0xFF, 0xAA, 0xFF, 0xAA, 0xFF, 0xAA, 0xFF, 0xAA),
        T_FLOOR_DOT: (0x00, 0x00, 0x00, 0x08, 0x00, 0x00, 0x00, 0x00),
        T_WATER: (0x00, 0x33, 0xCC, 0x00, 0x66, 0x99, 0x00, 0x33),
        T_ALTAR: (0x3C, 0x7E, 0xDB, 0xFF, 0x7E, 0x3C, 0x7E, 0xFF),
    }
    for tid, rows in tiles.items():
        cs[tid * 8 : tid * 8 + 8] = bytes(rows)
    return bytes(cs)


def _pack_sprite(rows: tuple[str, ...]) -> bytes:
    out = bytearray(64)
    for r, row in enumerate(rows[:21]):
        for c, ch in enumerate(row[:24]):
            if ch == "#":
                out[r * 3 + (c // 8)] |= 0x80 >> (c % 8)
    return bytes(out)


def build_sprite_bank() -> list[tuple[int, bytes]]:
    knight = (
        "...######...",
        "..########..",
        "..##.##.##..",
        "..########..",
        "....####....",
        ".##########.",
        "####.##.####",
        "#.########.#",
        "...######...",
        "..###..###..",
        "..###..###..",
        ".####..####.",
    )
    mage = (
        ".....##.....",
        "....####...",
        "...######...",
        "..########..",
        ".###.##.###.",
        "..########..",
        "..###..###..",
        ".##########.",
        ".###.##.###.",
        "..########..",
        "..########..",
        ".###.##.###.",
    )
    skeleton = (
        "...######...",
        "..##.##.##..",
        "..########..",
        "...##..##...",
        "....####....",
        "..########..",
        ".##.####.##.",
        "...##..##...",
        "..###..###..",
        "..##....##..",
    )
    goblin = (
        "#..######..#",
        ".###.##.###.",
        "..########..",
        "..##.##.##..",
        ".##########.",
        "###.####.###",
        "..###..###..",
        ".###....###.",
    )
    lich = (
        "....########....",
        "..####.##.####..",
        ".###..####..###.",
        ".####.####.####.",
        "..####.##.####..",
        "####..####..####",
        ".###.######.###.",
        "..############..",
        ".###.##..##.###.",
        "..###.####.###..",
        "...##########...",
        "....###..###....",
    )
    slash = (
        "......##",
        ".....###",
        "....###.",
        "...###..",
        "..###...",
        ".###....",
        "###.....",
    )
    bolt = (
        "..##..",
        ".####.",
        "######",
        ".####.",
        "..##..",
    )
    orb = (
        "..####..",
        ".##..##.",
        "##.##.##",
        "##.##.##",
        ".##..##.",
        "..####..",
    )
    return [(SPR_P1_KNIGHT + i, _pack_sprite(a)) for i, a in enumerate((knight, mage, skeleton, goblin, lich, slash, bolt, orb))]


@dataclass
class Enemy:
    x: float
    y: float
    kind: str  # "skeleton", "goblin", "lich"
    hp: int
    cd: int = 40


@dataclass
class Projectile:
    x: float
    y: float
    vx: float
    vy: float
    owner: int  # 1, 2, or 0=enemy
    kind: str   # "slash", "bolt", "orb"
    ttl: int = 12


@dataclass
class Room:
    rx: int
    ry: int
    name: str
    tiles: list[int]
    enemies: list[Enemy] = field(default_factory=list)
    projectiles: list[Projectile] = field(default_factory=list)
    border_color: int = 11


@dataclass
class Player:
    pid: int
    name: str
    rx: int
    ry: int
    x: float = 160.0
    y: float = 104.0
    dx: float = 1.0
    dy: float = 0.0
    hp: int = 6
    max_hp: int = 6
    gold: int = 0
    atk_cd: int = 0
    invuln: int = 0
    downed: bool = False
    last_hit_by_room: int = 0
    room_dirty: bool = True


ROOM_NAMES = [
    ["ENTRY HALL", "BONE GALLERY", "WELL ROOM", "ALCHEMY LAB"],
    ["MOSS CORRIDOR", "TORCH CROSSING", "POCKET VAULT", "ARMORY"],
    ["WEST CATACOMB", "SUNKEN SHRINE", "MIRROR HALL", "NORTH CRYPT"],
    ["GUARD POST", "EMBER PASS", "KEY CHAMBER", "LICH SANCTUM"],
]


class DungeonWorld:
    """Authoritative 4x4 cooperative dungeon world shared by P1 and P2."""

    def __init__(self, ntsc: bool = True, solo: bool = False):
        self.ntsc = ntsc
        self.hz = 60 if ntsc else 50
        self.solo = solo
        self.rng = random.Random(777)
        self.keys_found = 0
        self.keys_needed = 2
        self.victory = False
        self.frame = 0
        self.sfx_kind = ""
        self.sfx_tmr = 0
        self.event_msg = ""
        self.event_tmr = 0
        self.rooms: dict[tuple[int, int], Room] = {}
        self._build_world()

        # P1 starts at Entry Hall (0,0); P2 starts at Guard Post (0,3) so they can explore separately & rendezvous!
        self.p1 = Player(1, "KNIGHT", 0, 0, x=156.0, y=104.0)
        self.p2 = Player(2, "MAGE", 0, 3 if not solo else 0, x=156.0, y=104.0)
        self.players = [self.p1] if solo else [self.p1, self.p2]
        self._met_once = False

    def _say(self, msg: str, sfx: str = "") -> None:
        self.event_msg = msg[:22]
        self.event_tmr = 90
        if sfx:
            self.sfx(sfx)

    def sfx(self, kind: str) -> None:
        self.sfx_kind = kind
        self.sfx_tmr = 12 if kind in ("unlock", "boss", "revive", "victory") else 6

    def _build_world(self) -> None:
        for ry in range(GRID_H):
            for rx in range(GRID_W):
                tiles = [T_FLOOR] * (ROOM_W * ROOM_H)
                # Subtle flagstone dots
                for y in range(2, ROOM_H - 2):
                    for x in range(2, ROOM_W - 2):
                        if (x * 7 + y * 13 + rx * 3 + ry * 5) % 19 == 0:
                            tiles[y * ROOM_W + x] = T_FLOOR_DOT
                # Outer stone walls
                for x in range(ROOM_W):
                    tiles[x] = T_WALL
                    tiles[(ROOM_H - 1) * ROOM_W + x] = T_WALL
                for y in range(ROOM_H):
                    tiles[y * ROOM_W] = T_WALL
                    tiles[y * ROOM_W + (ROOM_W - 1)] = T_WALL
                # Carve doorways to adjacent rooms (all 4 directions inside 4x4 grid!)
                if ry > 0:
                    for x in range(18, 22): tiles[x] = T_FLOOR
                if ry < GRID_H - 1:
                    for x in range(18, 22): tiles[(ROOM_H - 1) * ROOM_W + x] = T_FLOOR
                if rx > 0:
                    for y in range(10, 14): tiles[y * ROOM_W] = T_FLOOR
                if rx < GRID_W - 1:
                    for y in range(10, 14): tiles[y * ROOM_W + (ROOM_W - 1)] = T_FLOOR

                # Corner torches for cozy dungeon atmosphere
                for tx, ty in ((2, 1), (ROOM_W - 3, 1), (2, ROOM_H - 2), (ROOM_W - 3, ROOM_H - 2)):
                    tiles[ty * ROOM_W + tx] = T_TORCH

                # Symmetric pillars / pools for room variety
                if (rx + ry) % 2 == 1 and (rx, ry) != (3, 3):
                    for px, py in ((9, 6), (30, 6), (9, 17), (30, 17)):
                        tiles[py * ROOM_W + px] = T_PILLAR
                if (rx, ry) in ((2, 0), (1, 2)):
                    for wy in range(10, 14):
                        for wx in range(16, 24):
                            tiles[wy * ROOM_W + wx] = T_WATER

                # Place 2 keys in opposite corners so splitting up is rewarded!
                if (rx, ry) in ((3, 0), (2, 3)):
                    tiles[12 * ROOM_W + 20] = T_KEY
                # Health potions & gold treasures
                if (rx, ry) in ((2, 1), (0, 2), (3, 2)):
                    tiles[8 * ROOM_W + 20] = T_POTION
                if (rx, ry) not in ((0, 0), (0, 3), (3, 3)):
                    tiles[6 * ROOM_W + 14] = T_GOLD
                    tiles[17 * ROOM_W + 25] = T_GOLD

                # Seal the Sanctum Boss Room (3, 3) until 2 keys are collected!
                if (rx, ry) == (2, 3):
                    for y in range(10, 14):
                        tiles[y * ROOM_W + (ROOM_W - 1)] = T_DOOR_LOCK
                if (rx, ry) == (3, 2):
                    for x in range(18, 22):
                        tiles[(ROOM_H - 1) * ROOM_W + x] = T_DOOR_LOCK
                if (rx, ry) == (3, 3):
                    tiles[12 * ROOM_W + 20] = T_ALTAR

                room = Room(rx, ry, ROOM_NAMES[ry][rx], tiles)
                if (rx, ry) == (3, 3):
                    room.border_color = 2  # ominous red Sanctum border
                    room.enemies.append(Enemy(200.0, 100.0, "lich", hp=18))
                elif (rx, ry) not in ((0, 0), (0, 3)):
                    n_en = 2 if (rx + ry) < 4 else 3
                    for i in range(n_en):
                        kind = "goblin" if (i + rx) % 2 == 0 else "skeleton"
                        ex = 100.0 + i * 75.0
                        ey = 72.0 + ((i + ry) % 2) * 58.0
                        room.enemies.append(Enemy(ex, ey, kind, hp=2 if kind == "goblin" else 3))
                self.rooms[(rx, ry)] = room

    def _unlock_sanctum(self) -> None:
        for y in range(10, 14):
            self.rooms[(2, 3)].tiles[y * ROOM_W + (ROOM_W - 1)] = T_FLOOR
        for x in range(18, 22):
            self.rooms[(3, 2)].tiles[(ROOM_H - 1) * ROOM_W + x] = T_FLOOR
        for p in self.players:
            if (p.rx, p.ry) in ((2, 3), (3, 2)):
                p.room_dirty = True
        self._say("SANCTUM UNLOCKED!", "unlock")

    def _tile_blocked(self, room: Room, x: float, y: float) -> bool:
        tx = max(0, min(ROOM_W - 1, int(x // 8)))
        ty = max(0, min(ROOM_H - 1, int((y - 8) // 8)))
        return room.tiles[ty * ROOM_W + tx] in SOLID_TILES

    def _step_player(self, p: Player, move_x: float, move_y: float, attack: bool) -> None:
        if p.atk_cd > 0:
            p.atk_cd -= 1
        if p.invuln > 0:
            p.invuln -= 1
        if p.downed:
            return

        room = self.rooms[(p.rx, p.ry)]
        if abs(move_x) > 0.1 or abs(move_y) > 0.1:
            mag = max(1.0, math.hypot(move_x, move_y))
            p.dx, p.dy = move_x / mag, move_y / mag
            nx = p.x + p.dx * 2.4
            ny = p.y + p.dy * 2.4
            if not self._tile_blocked(room, nx, p.y):
                p.x = nx
            if not self._tile_blocked(room, p.x, ny):
                p.y = ny

        # Doorway transitions (each hero has an independent room camera!)
        moved_room = False
        if p.x < 4 and p.rx > 0:
            p.rx -= 1; p.x = 304.0; moved_room = True
        elif p.x > 314 and p.rx < GRID_W - 1:
            p.rx += 1; p.x = 14.0; moved_room = True
        elif p.y < 10 and p.ry > 0:
            p.ry -= 1; p.y = 186.0; moved_room = True
        elif p.y > 194 and p.ry < GRID_H - 1:
            p.ry += 1; p.y = 20.0; moved_room = True
        if moved_room:
            p.room_dirty = True
            self.sfx("step")
            if not self.solo and (self.p1.rx, self.p1.ry) == (self.p2.rx, self.p2.ry):
                self._say("ALLIES REUNITED!", "revive")
                self._met_once = True

        # Pickups on current tile
        room = self.rooms[(p.rx, p.ry)]
        tx = max(0, min(ROOM_W - 1, int(p.x // 8)))
        ty = max(0, min(ROOM_H - 1, int((p.y - 8) // 8)))
        tid = room.tiles[ty * ROOM_W + tx]
        if tid == T_KEY:
            room.tiles[ty * ROOM_W + tx] = T_FLOOR
            p.room_dirty = True
            self.keys_found += 1
            self._say(f"KEY {self.keys_found}/{self.keys_needed}!", "coin")
            if self.keys_found >= self.keys_needed:
                self._unlock_sanctum()
            for q in self.players:
                if (q.rx, q.ry) == (p.rx, p.ry):
                    q.room_dirty = True
        elif tid == T_POTION:
            room.tiles[ty * ROOM_W + tx] = T_FLOOR
            p.hp = p.max_hp
            self._say(f"{p.name} HEALED!", "revive")
            for q in self.players:
                if (q.rx, q.ry) == (p.rx, p.ry):
                    q.room_dirty = True
        elif tid == T_GOLD:
            room.tiles[ty * ROOM_W + tx] = T_FLOOR
            p.gold += 50
            self.sfx("coin")
            for q in self.players:
                if (q.rx, q.ry) == (p.rx, p.ry):
                    q.room_dirty = True

        # Attack (P1 Knight = melee slash, P2 Mage = ranged magic bolt!)
        if attack and p.atk_cd == 0:
            if p.pid == 1:
                room.projectiles.append(Projectile(p.x + p.dx * 14, p.y + p.dy * 14, p.dx * 1.4, p.dy * 1.4, 1, "slash", ttl=8))
                p.atk_cd = 12
                self.sfx("slash")
            else:
                room.projectiles.append(Projectile(p.x + p.dx * 10, p.y + p.dy * 10, p.dx * 4.5, p.dy * 4.5, 2, "bolt", ttl=28))
                p.atk_cd = 14
                self.sfx("bolt")

    def step(
        self,
        p1_in: tuple[float, float, bool] = (0.0, 0.0, False),
        p2_in: tuple[float, float, bool] = (0.0, 0.0, False),
    ) -> None:
        self.frame += 1
        if self.sfx_tmr > 0:
            self.sfx_tmr -= 1
        if self.event_tmr > 0:
            self.event_tmr -= 1
            if self.event_tmr == 0:
                self.event_msg = ""

        self._step_player(self.p1, *p1_in)
        if not self.solo:
            self._step_player(self.p2, *p2_in)
            # Co-op revive when standing next to downed partner!
            if (self.p1.rx, self.p1.ry) == (self.p2.rx, self.p2.ry):
                if (self.p1.x - self.p2.x) ** 2 + (self.p1.y - self.p2.y) ** 2 <= 28 * 28:
                    if self.p1.downed and not self.p2.downed:
                        self.p1.downed = False; self.p1.hp = 4; self._say("KNIGHT REVIVED!", "revive")
                    elif self.p2.downed and not self.p1.downed:
                        self.p2.downed = False; self.p2.hp = 4; self._say("MAGE REVIVED!", "revive")

        # Only simulate active rooms (where at least one player currently stands!)
        active_coords = {(p.rx, p.ry) for p in self.players}
        for coord in active_coords:
            room = self.rooms[coord]
            present = [p for p in self.players if (p.rx, p.ry) == coord and not p.downed]
            if not present:
                continue

            # Move enemies toward closest standing hero
            for en in room.enemies:
                tgt = min(present, key=lambda q: (q.x - en.x) ** 2 + (q.y - en.y) ** 2)
                tx, ty = tgt.x - en.x, tgt.y - en.y
                mag = max(1.0, math.hypot(tx, ty))
                spd = 0.75 if en.kind == "skeleton" else (1.1 if en.kind == "goblin" else 0.55)
                nx, ny = en.x + (tx / mag) * spd, en.y + (ty / mag) * spd
                if not self._tile_blocked(room, nx, en.y):
                    en.x = nx
                if not self._tile_blocked(room, en.x, ny):
                    en.y = ny
                # Lich casts glowing fire orbs!
                if en.kind == "lich":
                    en.cd -= 1
                    if en.cd <= 0:
                        en.cd = 42
                        room.projectiles.append(Projectile(en.x, en.y, (tx / mag) * 2.6, (ty / mag) * 2.6, 0, "orb", ttl=90))
                        self.sfx("boss")
                # Melee contact damage
                if tgt.invuln == 0 and (tgt.x - en.x) ** 2 + (tgt.y - en.y) ** 2 <= 14 * 14:
                    tgt.hp -= 1
                    tgt.invuln = 35
                    self.sfx("hit")
                    if tgt.hp <= 0:
                        tgt.downed = True
                        self._say(f"{tgt.name} DOWN!", "hit")

            # Step projectiles & hit detection
            alive_proj: list[Projectile] = []
            for pr in room.projectiles:
                pr.ttl -= 1
                pr.x += pr.vx
                pr.y += pr.vy
                if pr.ttl <= 0 or self._tile_blocked(room, pr.x, pr.y):
                    continue
                hit = False
                if pr.owner in (1, 2):
                    for en in room.enemies:
                        rad = 18.0 if en.kind == "lich" else 13.0
                        if (pr.x - en.x) ** 2 + (pr.y - en.y) ** 2 <= rad * rad:
                            en.hp -= 1
                            hit = True
                            self.sfx("hit")
                            break
                else:
                    for q in present:
                        if q.invuln == 0 and (pr.x - q.x) ** 2 + (pr.y - q.y) ** 2 <= 12 * 12:
                            q.hp -= 1
                            q.invuln = 35
                            hit = True
                            self.sfx("hit")
                            if q.hp <= 0:
                                q.downed = True
                                self._say(f"{q.name} DOWN!", "hit")
                            break
                if not hit:
                    alive_proj.append(pr)
            room.projectiles = alive_proj

            # Cull defeated enemies (+ co-op bonus if both heroes are in the room!)
            kept: list[Enemy] = []
            for en in room.enemies:
                if en.hp <= 0:
                    bonus = 200 if len(present) == 2 else 0
                    for q in present:
                        q.gold += (500 if en.kind == "lich" else 100) + bonus
                    if en.kind == "lich":
                        self.victory = True
                        self._say("VICTORY! LICH SLAIN!", "victory")
                else:
                    kept.append(en)
            room.enemies = kept

    def room_bytes(self, player: Player) -> tuple[bytes, bytes]:
        room = self.rooms[(player.rx, player.ry)]
        t = bytes(room.tiles)
        c = bytes(TILE_COLORS.get(tid, 1) for tid in room.tiles)
        return t, c

    def hud_text(self, p: Player) -> str:
        if self.victory:
            return "VICTORY!  THE LICH HAS FALLEN!"
        if self.event_msg:
            return f"HP{p.hp} K{self.keys_found}/{self.keys_needed} {self.event_msg}"
        other = self.p2 if p.pid == 1 else self.p1
        if self.solo:
            return f"HP{p.hp} G{p.gold:03d} K{self.keys_found}/{self.keys_needed} ({p.rx},{p.ry})"
        return f"HP{p.hp} K{self.keys_found}/{self.keys_needed} U({p.rx},{p.ry}) A({other.rx},{other.ry})"

    def build_sprites_for(self, viewer: Player) -> list[tuple[int, int, int, int, int]]:
        room = self.rooms[(viewer.rx, viewer.ry)]
        out: list[tuple[int, int, int, int, int]] = []

        def add(x: float, y: float, ptr: int, col: int, flags: int = 0) -> None:
            sx = max(0, min(340, int(round(x)) + 24 - 6))
            sy = max(50, min(232, int(round(y)) + 50 - 6))
            if sx >= 256:
                flags |= SPR_FLAG_X_MSB
            out.append((sx & 0xFF, sy, ptr, col, flags))

        # Show all heroes currently in the SAME room!
        for q in self.players:
            if (q.rx, q.ry) == (viewer.rx, viewer.ry):
                ptr = SPR_P1_KNIGHT if q.pid == 1 else SPR_P2_MAGE
                col = (2 if q.downed else (1 if q.pid == 1 else 7))
                if q.invuln == 0 or (self.frame & 2):
                    add(q.x, q.y, ptr, col)

        for en in room.enemies:
            if len(out) >= 8:
                break
            if en.kind == "skeleton":
                add(en.x, en.y, SPR_SKELETON, 15)
            elif en.kind == "goblin":
                add(en.x, en.y, SPR_GOBLIN, 5)
            else:
                add(en.x, en.y, SPR_LICH, 4 if (self.frame & 4) else 2, SPR_FLAG_DBL_X | SPR_FLAG_DBL_Y)

        for pr in room.projectiles:
            if len(out) >= 8:
                break
            if pr.kind == "slash":
                add(pr.x, pr.y, SPR_SLASH, 3)
            elif pr.kind == "bolt":
                add(pr.x, pr.y, SPR_BOLT, 13)
            else:
                add(pr.x, pr.y, SPR_ORB, 2 if (self.frame & 2) else 7)

        out.sort(key=lambda s: s[1])
        return out

    def build_sid(self) -> bytes:
        r = bytearray(25)
        clk = SID_CLOCK_NTSC if self.ntsc else SID_CLOCK_PAL

        def f2s(hz: float) -> int:
            return int(hz * 16_777_216.0 / clk) & 0xFFFF

        step = self.frame // 6
        sub = self.frame % 6
        mel = (220.0, 0, 261.63, 293.66, 329.63, 293.66, 261.63, 246.94)
        m = mel[step % len(mel)]
        if m > 0:
            ms = f2s(m)
            r[0], r[1], r[4], r[5], r[6] = ms & 0xFF, ms >> 8, (0x11 if sub < 4 else 0x10), 0x05, 0x84
        bs = f2s((110.0, 110.0, 87.31, 98.00)[(step // 4) % 4])
        r[7], r[8], r[11], r[12], r[13] = bs & 0xFF, bs >> 8, (0x21 if sub < 5 else 0x20), 0x04, 0x64
        if self.sfx_tmr > 0:
            if self.sfx_kind == "slash":
                s = f2s(720.0); r[14], r[15], r[18], r[19], r[20] = s & 0xFF, s >> 8, 0x81, 0x00, 0x31
            elif self.sfx_kind == "bolt":
                s = f2s(980.0 - (6 - self.sfx_tmr) * 110); r[14], r[15], r[18], r[19], r[20] = s & 0xFF, s >> 8, 0x41, 0x00, 0x42
            elif self.sfx_kind == "hit":
                s = f2s(180.0); r[14], r[15], r[18], r[19], r[20] = s & 0xFF, s >> 8, 0x81, 0x01, 0x52
            elif self.sfx_kind in ("coin", "revive", "unlock", "victory"):
                s = f2s(880.0 if self.sfx_tmr > 4 else 1174.7); r[14], r[15], r[18], r[19], r[20] = s & 0xFF, s >> 8, 0x11, 0x01, 0x73
            elif self.sfx_kind == "boss":
                s = f2s(150.0); r[14], r[15], r[18], r[19], r[20] = s & 0xFF, s >> 8, 0x21, 0x03, 0x84
        r[24] = 0x0F
        return bytes(r)

    def p2_web_state(self) -> dict:
        room = self.rooms[(self.p2.rx, self.p2.ry)]
        return {
            "hud": self.hud_text(self.p2),
            "room_name": room.name,
            "rx": self.p2.rx,
            "ry": self.p2.ry,
            "tiles": room.tiles,
            "border": room.border_color,
            "players": [
                {"pid": q.pid, "x": q.x, "y": q.y, "downed": q.downed}
                for q in self.players if (q.rx, q.ry) == (self.p2.rx, self.p2.ry)
            ],
            "enemies": [{"x": e.x, "y": e.y, "kind": e.kind} for e in room.enemies],
            "projectiles": [{"x": pr.x, "y": pr.y, "kind": pr.kind} for pr in room.projectiles],
            "p1_room": [self.p1.rx, self.p1.ry],
            "p2_room": [self.p2.rx, self.p2.ry],
            "keys": [self.keys_found, self.keys_needed],
            "victory": self.victory,
        }


WEB_P2_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>CRYPT OF ETHER — Player 2 (C64 CRT)</title>
<style>
  body{margin:0;background:#0a0a16;color:#aaffee;font-family:ui-monospace,monospace;display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:100vh}
  h2{margin:0 0 8px;font-size:15px;letter-spacing:2px;color:#eeee77}
  canvas{border:10px solid #333;border-radius:6px;image-rendering:pixelated;background:#000}
  .hint{margin-top:8px;font-size:12px;color:#8899bb}
</style></head><body>
<h2>PLAYER 2 (MAGE) — CRYPT OF ETHER</h2>
<canvas id="c" width="640" height="400"></canvas>
<div class="hint" id="info">WASD / Arrow Keys to move • SPACE to fire magic bolt • Meet Knight to team up!</div>
<script>
const C = ["#000","#FFF","#800","#AFE","#C4C","#0C5","#00A","#EE7","#D85","#640","#F77","#333","#777","#AF6","#08F","#BBB"];
const keys = {};
addEventListener('keydown', e => { keys[e.code]=true; if(['ArrowUp','ArrowDown','ArrowLeft','ArrowRight','Space'].includes(e.code)) e.preventDefault(); });
addEventListener('keyup', e => { keys[e.code]=false; });
const cv = document.getElementById('c'), ctx = cv.getContext('2d');
function sendInput(){
  const mx = (keys.ArrowRight||keys.KeyD?1:0) - (keys.ArrowLeft||keys.KeyA?1:0);
  const my = (keys.ArrowDown||keys.KeyS?1:0) - (keys.ArrowUp||keys.KeyW?1:0);
  const atk = keys.Space ? 1 : 0;
  fetch(`/api/p2?x=${mx}&y=${my}&a=${atk}`, {method:'POST'}).catch(()=>{});
}
setInterval(sendInput, 40);
async function draw(){
  try {
    const s = await (await fetch('/api/state')).json();
    cv.style.borderColor = C[s.border] || '#333';
    ctx.fillStyle = '#000'; ctx.fillRect(0,0,640,400);
    ctx.fillStyle = '#FFF'; ctx.font = 'bold 14px monospace'; ctx.fillText(s.hud, 10, 14);
    const tc = {64:'#444',65:'#777',66:'#EE7',67:'#EE7',68:'#0C5',69:'#EE7',70:'#800',71:'#222',72:'#00A',73:'#C4C'};
    for(let y=0;y<24;y++) for(let x=0;x<40;x++){
      const t = s.tiles[y*40+x];
      if(t===32) continue;
      ctx.fillStyle = tc[t] || '#333';
      ctx.fillRect(x*16, (y+1)*16, t===71?4:16, t===71?4:16);
      if(t===66){ ctx.fillStyle='#F70'; ctx.fillRect(x*16+4,(y+1)*16+2,8,8); }
      if(t===67){ ctx.fillStyle='#000'; ctx.fillRect(x*16+5,(y+1)*16+5,6,6); }
    }
    for(const e of s.enemies){
      ctx.fillStyle = e.kind==='goblin'?'#0C5':(e.kind==='lich'?'#C4C':'#BBB');
      const sz = e.kind==='lich'?32:20;
      ctx.fillRect(e.x*2-sz/2, e.y*2-sz/2, sz, sz);
    }
    for(const pr of s.projectiles){
      ctx.fillStyle = pr.kind==='slash'?'#AFE':(pr.kind==='bolt'?'#AF6':'#F55');
      ctx.fillRect(pr.x*2-5, pr.y*2-5, 10, 10);
    }
    for(const p of s.players){
      ctx.fillStyle = p.downed?'#800':(p.pid===1?'#FFF':'#EE7');
      ctx.fillRect(p.x*2-10, p.y*2-10, 20, 20);
      ctx.fillStyle='#000'; ctx.font='bold 11px monospace'; ctx.fillText(p.pid===1?'P1':'P2', p.x*2-7, p.y*2+4);
    }
    document.getElementById('info').textContent = `${s.room_name} (${s.rx},${s.ry}) • P1@${s.p1_room} • P2@${s.p2_room} • Keys ${s.keys[0]}/${s.keys[1]} • WASD/Arrows + SPACE`;
  } catch (e) {}
}
setInterval(draw, 45);
</script></body></html>
"""


def _start_p2_web(host: str, port: int, world: DungeonWorld, p2_input: dict):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return

        def do_GET(self):
            if self.path.startswith("/api/state"):
                data = json.dumps(world.p2_web_state()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)
                return
            body = WEB_P2_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            p2_input["x"] = float((q.get("x") or ["0"])[0])
            p2_input["y"] = float((q.get("y") or ["0"])[0])
            p2_input["a"] = (q.get("a") or ["0"])[0] == "1"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

    srv = http.server.ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _decode_c64_input(st) -> tuple[float, float, bool]:
    if st is None:
        return (0.0, 0.0, False)
    joy = st.joy2 | st.joy1
    mx = (1.0 if ((joy & JOY_RIGHT) or (st.keys[2] & 0x04)) else 0.0) - (1.0 if ((joy & JOY_LEFT) or (st.keys[1] & 0x04)) else 0.0)
    my = (1.0 if ((joy & JOY_DOWN) or (st.keys[1] & 0x20)) else 0.0) - (1.0 if ((joy & JOY_UP) or (st.keys[1] & 0x02)) else 0.0)
    atk = bool((joy & JOY_FIRE) or (st.keys[7] & 0x10))
    return (mx, my, atk)


def _upload_player_init(c64: C64Session, charset: bytes, spr_bank: list[tuple[int, bytes]], port: int, dry_run: bool) -> str:
    ip = c64.enable_input(port=port, interval=2)
    if not dry_run:
        time.sleep(0.05)
    c64.send_chunks([chunk_mem_auto(CHARSET_ADDR, charset)], wait_ack=not dry_run, timeout=0.5)
    for ptr, shape in spr_bank:
        c64.send_chunks([chunk_mem_write(0x3000 + (ptr - 0xC0) * 64, shape)], wait_ack=not dry_run, timeout=0.3)
    c64.send_chunks([chunk_flip(0, D018_VAL, d016=0x08, d011=0x1B)], wait_ack=not dry_run, timeout=0.3)
    return ip


def _sync_c64_player(c64: C64Session, world: DungeonWorld, p: Player, last_hud: str, dry_run: bool) -> str:
    if p.room_dirty:
        p.room_dirty = False
        tiles, cols = world.room_bytes(p)
        hud = world.hud_text(p).ljust(40)[:40]
        c64.send_chunks([chunk_mem_rle(SCR_ADDR, to_c64_screen_codes(hud)), chunk_mem_rle(SCR_ADDR + 40, tiles)], wait_ack=not dry_run, timeout=0.5)
        c64.send_chunks([chunk_mem_rle(COLOR_RAM_ADDR, bytes([1] * 40)), chunk_mem_rle(COLOR_RAM_ADDR + 40, cols)], wait_ack=not dry_run, timeout=0.5)
        c64.send_chunks([chunk_mem_write(0xD020, bytes([world.rooms[(p.rx, p.ry)].border_color]))])
        last_hud = hud

    chunks = [chunk_sprite_list(world.build_sprites_for(p)), chunk_sid_frame(world.build_sid())]
    cur_hud = world.hud_text(p).ljust(40)[:40]
    if cur_hud != last_hud:
        chunks.append(chunk_mem_write(SCR_ADDR, to_c64_screen_codes(cur_hud)))
        last_hud = cur_hud
    c64.send_chunks(chunks)
    return last_hud


def run_self_tests() -> None:
    print("[dungeon-test] Verifying 4x4 dungeon, charset, sprites, co-op sync & web P2 API...")
    cs = build_charset()
    assert len(cs) == 1024
    bank = build_sprite_bank()
    assert len(bank) == 8 and all(len(s) == 64 for _, s in bank)
    assert SPR_BASE_ADDR + len(bank) * 64 <= 0x4000

    w = DungeonWorld(ntsc=True, solo=False)
    assert len(w.rooms) == 16
    assert (w.p1.rx, w.p1.ry) != (w.p2.rx, w.p2.ry), "P1 and P2 should start in separate wings!"
    # Walk P2 up 3 rooms to meet P1 in (0, 0) and verify both heroes render together!
    w.p2.rx, w.p2.ry = 0, 0
    assert len(w.build_sprites_for(w.p1)) >= 2
    # Unlock Sanctum with 2 keys
    w.keys_found = 2
    w._unlock_sanctum()
    assert w.rooms[(2, 3)].tiles[12 * ROOM_W + (ROOM_W - 1)] == T_FLOOR
    # Verify room packet stays well under MTU
    t, _ = w.room_bytes(w.p1)
    assert len(build_packet(0, [chunk_mem_rle(SCR_ADDR + 40, t)])) <= MAX_UCI_PACKET_BYTES

    # Verify web P2 server endpoints
    p2_in = {"x": 0.0, "y": 0.0, "a": False}
    srv = _start_p2_web("127.0.0.1", 0, w, p2_in)
    port = srv.server_address[1]
    try:
        import urllib.request
        st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read().decode())
        assert len(st["players"]) == 2
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/p2?x=1&y=0&a=1", method="POST")).read()
        assert p2_in["x"] == 1.0 and p2_in["a"] is True
    finally:
        srv.shutdown(); srv.server_close()
    print("[dungeon-test] 16 rooms, co-op rendezvous, Sanctum unlock & Web P2 API: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="CRYPT OF ETHER — 2-Player C64 Dungeon Crawler")
    parser.add_argument("--host", default="10.0.0.34", help="Player 1 Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port for Player 1")
    parser.add_argument("--p2-host", default="", help="Optional second real C64 IP for Player 2")
    parser.add_argument("--p2-port", type=int, default=6400, help="UDP port for second real C64")
    parser.add_argument("--web-host", default="127.0.0.1", help="Bind host for Player 2 Web CRT client")
    parser.add_argument("--web-port", type=int, default=8080, help="Port for Player 2 Web CRT client")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open P2 browser window")
    parser.add_argument("--solo", action="store_true", help="Single-player mode (P1 only)")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC 60 Hz timing")
    parser.add_argument("--dry-run", action="store_true", help="Simulate frames without UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    world = DungeonWorld(ntsc=args.ntsc, solo=args.solo)
    charset = build_charset()
    spr_bank = build_sprite_bank()
    p2_web_in = {"x": 0.0, "y": 0.0, "a": False}
    web_srv = None

    if not args.solo and not args.p2_host and not args.dry_run:
        web_srv = _start_p2_web(args.web_host, args.web_port, world, p2_web_in)
        url = f"http://127.0.0.1:{args.web_port}"
        print(f"[dungeon] Player 2 Web CRT client live at {url} (WASD/Arrows + SPACE)")
        if not args.no_browser:
            threading.Thread(target=lambda: (time.sleep(0.4), webbrowser.open(url)), daemon=True).start()

    try:
        with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True) as c1:
            ip1 = _upload_player_init(c1, charset, spr_bank, args.port, args.dry_run)
            c2 = None
            if not args.solo and args.p2_host:
                c2 = C64Session(args.p2_host, port=args.p2_port, source_port=6402, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True)
                _upload_player_init(c2, charset, spr_bank, args.p2_port, args.dry_run)

            print(f"[dungeon] CRYPT OF ETHER live! P1(KNIGHT)={args.host} (TX->{ip1}:{args.port}) | 16 rooms, 2 keys unlock Sanctum (3,3)!")
            p1_in = (0.0, 0.0, False)
            p2_in = (0.0, 0.0, False)
            hud1 = ""
            hud2 = ""
            tick_hz = 30
            dt = 1.0 / tick_hz
            t0 = time.monotonic()

            try:
                while True:
                    st1 = c1.poll_input()
                    if st1 is not None:
                        p1_in = _decode_c64_input(st1)
                    if c2 is not None:
                        st2 = c2.poll_input()
                        if st2 is not None:
                            p2_in = _decode_c64_input(st2)
                    elif not args.solo:
                        p2_in = (p2_web_in["x"], p2_web_in["y"], p2_web_in["a"])

                    world.step(p1_in=p1_in, p2_in=p2_in)
                    hud1 = _sync_c64_player(c1, world, world.p1, hud1, args.dry_run)
                    if c2 is not None:
                        hud2 = _sync_c64_player(c2, world, world.p2, hud2, args.dry_run)

                    if args.dry_run:
                        if world.frame >= 10:
                            break
                    else:
                        rem = (t0 + world.frame * dt) - time.monotonic()
                        if rem > 0:
                            time.sleep(rem)
            except KeyboardInterrupt:
                print("\n[dungeon] Exiting Crypt of Ether.")
            finally:
                c1.disable_input()
                if c2 is not None:
                    c2.disable_input()
                    c2.close()
    finally:
        if web_srv is not None:
            web_srv.shutdown()
            web_srv.server_close()


if __name__ == "__main__":
    main()
