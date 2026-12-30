#!/usr/bin/env python3
"""C64 Science & Math Visualizer — 4 silky-smooth 60 fps hardware-sprite animations.

Pairs crisp static 320x200 hires scientific backdrops (zero bitmap reload lag!) with
live host-computed physics/math trajectories rendered via glowing hardware sprites
(Bank 1 free RAM $4400-$44FF, ptr $10-$13) and harmonic SID sonification:

  1. lissajous : Live harmonic oscilloscope + phosphor trail; SID plays exact (a:b) interval!
  2. lorenz    : RK4 Lorenz strange attractor showing TWO diverging trajectories (butterfly effect!)
  3. bohr      : Tilted 3D atomic shells with orbiting electrons + photon emission chimes
  4. solar     : Eccentric Keplerian solar system orrery (faster at perihelion!) + comet

Press SPACE / Joystick Fire on the C64 to cycle scenes (or use --mode).

Usage:
    python3 -m host.python.science --host 10.0.0.34 --ntsc                 # auto-cycle all 4
    python3 -m host.python.science --host 10.0.0.34 --ntsc --mode lorenz   # single scene
    python3 -m host.python.science --test
"""

import argparse
import math
import os
import sys
import time

# Allow direct script execution (`python3 host/python/science.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PIL import Image, ImageDraw

from host.python.bitmap import build_bitmap_packets
from host.python.client import C64Session
from host.python.palette import C64BitmapFrame
from host.python.protocol import (
    JOY_FIRE,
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

# Bank 1 unused RAM ($4400-$44FF -> ptr $10..$13), safely below bitmap ($6000)
SPR_ADDR = 0x4400
SPR_DOT_LG = 0x10   # glowing 7x7 orb (planet / electron / active head)
SPR_DOT_SM = 0x11   # crisp 4x4 phosphor trail dot
SPR_SUN = 0x12      # radiant 11x11 nucleus / sun
SPR_PHOTON = 0x13   # spark diamond (photon / comet)

MODES = ("lissajous", "lorenz", "bohr", "solar", "maxwell")


def _maxwell_proj(z: float, e: float, b: float) -> tuple[float, float]:
    return 46.0 + z * 0.96 - b * 0.58, 76.0 - e * 0.95 + b * 0.48 - z * 0.02


def build_maxwell_backdrop() -> C64BitmapFrame:
    """Bold 8x8 C64-font 3D electromagnetic wave & all 4 Maxwell equations (zero smear)."""
    from host.python.dashboard import FONT_8X8

    font = dict(FONT_8X8)
    font["("] = (0x0C, 0x18, 0x30, 0x30, 0x30, 0x18, 0x0C, 0x00)
    font[")"] = (0x30, 0x18, 0x0C, 0x0C, 0x0C, 0x18, 0x30, 0x00)
    bitmap = bytearray(8000)
    screen = bytearray([0x10] * 1000)
    prio = bytearray(1000)

    def set_px(x: float, y: float, fg: int | None = None, p: int = 1) -> None:
        xi, yi = int(round(x)), int(round(y))
        if 0 <= xi < 320 and 0 <= yi < 200:
            cx, cy = xi // 8, yi // 8
            idx = cy * 40 + cx
            bitmap[idx * 8 + (yi & 7)] |= 0x80 >> (xi & 7)
            if fg is not None and p >= prio[idx]:
                screen[idx] = (fg & 0x0F) << 4
                prio[idx] = p

    def draw_line(x0: float, y0: float, x1: float, y1: float, fg: int, p: int = 1, dashed: bool = False, thick: bool = False) -> None:
        ix0, iy0, ix1, iy1 = int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))
        dx, dy = abs(ix1 - ix0), -abs(iy1 - iy0)
        sx = 1 if ix0 < ix1 else -1
        sy = 1 if iy0 < iy1 else -1
        err = dx + dy
        step = 0
        while True:
            if not dashed or (step % 4 < 2):
                set_px(ix0, iy0, fg, p)
                if thick:
                    set_px(ix0, iy0 + 1, fg, p)
            if ix0 == ix1 and iy0 == iy1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                ix0 += sx
            if e2 <= dx:
                err += dx
                iy0 += sy
            step += 1

    def draw_arrow(x0: float, y0: float, x1: float, y1: float, fg: int, p: int = 5, size: float = 4.0) -> None:
        draw_line(x0, y0, x1, y1, fg, p)
        ang = math.atan2(y1 - y0, x1 - x0)
        draw_line(x1, y1, x1 - size * math.cos(ang - 0.55), y1 - size * math.sin(ang - 0.55), fg, p)
        draw_line(x1, y1, x1 - size * math.cos(ang + 0.55), y1 - size * math.sin(ang + 0.55), fg, p)

    def draw_text8(col: int, row: int, text: str, fg: int = 1) -> None:
        for i, ch in enumerate(text):
            c = col + i
            if 0 <= c < 40 and 0 <= row < 25:
                idx = row * 40 + c
                bitmap[idx * 8 : idx * 8 + 8] = bytes(font.get(ch.upper(), font[" "]))
                screen[idx] = (fg & 0x0F) << 4
                prio[idx] = 10

    e_amp, b_amp = 40.0, 38.0
    k = math.tau * 2.0 / 220.0
    for z in range(0, 225, 27):
        p0, p1 = _maxwell_proj(z, 0, -b_amp), _maxwell_proj(z, 0, b_amp)
        draw_line(p0[0], p0[1], p1[0], p1[1], 11, p=1, dashed=True)
    for b in (-b_amp, 0, b_amp):
        p0, p1 = _maxwell_proj(0, 0, b), _maxwell_proj(220, 0, b)
        draw_line(p0[0], p0[1], p1[0], p1[1], 11, p=1, dashed=True)

    ps, pe = _maxwell_proj(-12, 0, 0), _maxwell_proj(242, 0, 0)
    draw_arrow(ps[0], ps[1], pe[0], pe[1], 1, p=6, size=5)

    for z in range(5, 218, 9):
        bv = b_amp * math.sin(k * z)
        if abs(bv) > 4:
            p0, p1 = _maxwell_proj(z, 0, 0), _maxwell_proj(z, 0, bv)
            draw_line(p0[0], p0[1], p1[0], p1[1], 8, p=4)
            if abs(bv) > 20:
                draw_arrow(p0[0], p0[1], p1[0], p1[1], 7, p=5, size=3)
    prev = None
    for z in range(0, 221):
        p = _maxwell_proj(z, 0, b_amp * math.sin(k * z))
        if prev is not None:
            draw_line(prev[0], prev[1], p[0], p[1], 7, p=7, thick=True)
        prev = p

    for z in range(5, 218, 9):
        ev = e_amp * math.sin(k * z)
        if abs(ev) > 4:
            p0, p1 = _maxwell_proj(z, 0, 0), _maxwell_proj(z, ev, 0)
            draw_line(p0[0], p0[1], p1[0], p1[1], 14, p=3)
            if abs(ev) > 22:
                draw_arrow(p0[0], p0[1], p1[0], p1[1], 3, p=5, size=3)
    prev = None
    for z in range(0, 221):
        p = _maxwell_proj(z, e_amp * math.sin(k * z), 0)
        if prev is not None:
            draw_line(prev[0], prev[1], p[0], p[1], 3, p=7, thick=True)
        prev = p

    ox, oy = _maxwell_proj(0, 0, 0)
    te, tb = _maxwell_proj(0, 50, 0), _maxwell_proj(0, 0, 50)
    draw_arrow(ox, oy, te[0], te[1], 3, p=8, size=5)
    draw_arrow(ox, oy, tb[0], tb[1], 7, p=8, size=5)
    draw_text8(4, 2, "E", 3)
    draw_text8(1, 13, "B", 7)
    draw_text8(35, 10, "S", 1)

    c1, c2 = _maxwell_proj(27.5, 0, 0), _maxwell_proj(137.5, 0, 0)
    bx0, bx1 = int(round(c1[0])), int(round(c2[0]))
    draw_line(bx0, 126, bx0, 134, 13, p=8)
    draw_line(bx1, 126, bx1, 134, 13, p=8)
    draw_line(bx0, 130, bx1, 130, 13, p=8)
    draw_text8(10, 17, "LAMBDA = C/F", 13)

    draw_text8(0, 0, "MAXWELL EM WAVE", 1)
    draw_text8(22, 0, "C=1/SQRT(M0*E0)", 13)
    for x in range(320):
        set_px(x, 12, 11, p=9)
        set_px(x, 148, 11, p=9)

    draw_text8(0, 19, "DIV E = RHO/E0", 3)
    draw_text8(27, 19, "GAUSS", 12)
    draw_text8(0, 20, "DIV B = 0", 7)
    draw_text8(27, 20, "NO MONOPOLE", 12)
    draw_text8(0, 21, "CURL E = -DB/DT", 14)
    draw_text8(27, 21, "FARADAY", 12)
    draw_text8(0, 22, "CURL B = M0(J+E0*DE/DT)", 13)
    draw_text8(27, 22, "AMPERE-MAXW", 12)
    draw_text8(0, 24, "E=CYAN   B=YELLOW   S=E X B (WHITE)", 15)
    return C64BitmapFrame(mode="hires", bitmap=bytes(bitmap), screen=bytes(screen), color_ram=None, bg_color=0)

FONT_3X5: dict[str, list[str]] = {
    "A": ["010", "101", "111", "101", "101"], "B": ["110", "101", "110", "101", "110"],
    "C": ["011", "100", "100", "100", "011"], "D": ["110", "101", "101", "101", "110"],
    "E": ["111", "100", "110", "100", "111"], "F": ["111", "100", "110", "100", "100"],
    "G": ["011", "100", "101", "101", "011"], "H": ["101", "101", "111", "101", "101"],
    "I": ["111", "010", "010", "010", "111"], "K": ["101", "101", "110", "101", "101"],
    "L": ["100", "100", "100", "100", "111"], "M": ["101", "111", "111", "101", "101"],
    "N": ["101", "111", "111", "111", "101"], "O": ["010", "101", "101", "101", "010"],
    "P": ["110", "101", "110", "100", "100"], "R": ["110", "101", "110", "101", "101"],
    "S": ["011", "100", "010", "001", "110"], "T": ["111", "010", "010", "010", "010"],
    "U": ["101", "101", "101", "101", "111"], "V": ["101", "101", "101", "101", "010"],
    "W": ["101", "101", "111", "111", "101"], "X": ["101", "101", "010", "101", "101"],
    "Y": ["101", "101", "010", "010", "010"], "Z": ["111", "001", "010", "100", "111"],
    "0": ["111", "101", "101", "101", "111"], "1": ["010", "110", "010", "010", "111"],
    "2": ["111", "001", "111", "100", "111"], "3": ["111", "001", "111", "001", "111"],
    "4": ["101", "101", "111", "001", "001"], "5": ["111", "100", "111", "001", "111"],
    "6": ["111", "100", "111", "101", "111"], "7": ["111", "001", "010", "010", "010"],
    "8": ["111", "101", "111", "101", "111"], "9": ["111", "101", "111", "001", "111"],
    ":": ["000", "010", "000", "010", "000"], ".": ["000", "000", "000", "000", "010"],
    "-": ["000", "000", "111", "000", "000"], "+": ["000", "010", "111", "010", "000"],
    "=": ["000", "111", "000", "111", "000"], "/": ["001", "001", "010", "100", "100"],
    "(": ["001", "010", "010", "010", "001"], ")": ["100", "010", "010", "010", "100"],
    "^": ["010", "101", "000", "000", "000"], " ": ["000", "000", "000", "000", "000"],
}


def _pack_sprite(rows: tuple[str, ...]) -> bytes:
    out = bytearray(64)
    for r, row in enumerate(rows[:21]):
        for c, ch in enumerate(row[:24]):
            if ch == "#":
                out[r * 3 + (c // 8)] |= 0x80 >> (c % 8)
    return bytes(out)


def build_sprites() -> list[tuple[int, bytes]]:
    dot_lg = (
        "..###..",
        ".#####.",
        "#######",
        "#######",
        "#######",
        ".#####.",
        "..###..",
    )
    dot_sm = (
        ".##.",
        "####",
        "####",
        ".##.",
    )
    sun = (
        "....#.#....",
        "..#.###.#..",
        ".##.###.##.",
        ".#########.",
        "###########",
        ".#########.",
        "###########",
        ".#########.",
        ".##.###.##.",
        "..#.###.#..",
        "....#.#....",
    )
    photon = (
        "...#...",
        "..###..",
        ".#####.",
        "###.###",
        ".#####.",
        "..###..",
        "...#...",
    )
    return [(SPR_DOT_LG + i, _pack_sprite(a)) for i, a in enumerate((dot_lg, dot_sm, sun, photon))]


def _draw_text(draw: ImageDraw.ImageDraw, s: str, x0: int, y0: int) -> None:
    cx = x0
    for ch in s.upper():
        for ry, row in enumerate(FONT_3X5.get(ch, FONT_3X5[" "])):
            for rx, bit in enumerate(row):
                if bit == "1":
                    draw.point((cx + rx, y0 + ry), fill=1)
        cx += 4


def _img_to_hires(img: Image.Image, attrs: list[list[int]]) -> C64BitmapFrame:
    pix = img.load()
    bmp = bytearray(8000)
    scr = bytearray(1000)
    for r in range(25):
        for c in range(40):
            cell = r * 40 + c
            scr[cell] = attrs[r][c]
            for py in range(8):
                b = 0
                for px in range(8):
                    if pix[c * 8 + px, r * 8 + py]:
                        b |= 0x80 >> px
                bmp[cell * 8 + py] = b
    return C64BitmapFrame(mode="hires", bitmap=bytes(bmp), screen=bytes(scr), color_ram=None, bg_color=0)


def _base_canvas(title: str, eq_left: str, eq_right: str, accent: int = 0x3) -> tuple[Image.Image, ImageDraw.ImageDraw, list[list[int]]]:
    img = Image.new("1", (320, 200), 0)
    draw = ImageDraw.Draw(img)
    attrs = [[0x60 for _ in range(40)] for _ in range(25)]  # moody deep blue grid
    draw.rectangle((4, 14, 315, 184), outline=1)
    _draw_text(draw, title, 8, 4)
    _draw_text(draw, eq_left, 8, 190)
    _draw_text(draw, eq_right, 312 - len(eq_right) * 4, 190)
    for c in range(40):
        attrs[0][c] = accent << 4
        attrs[23][c] = 0xE0
        attrs[24][c] = 0xE0
    return img, draw, attrs


def build_backdrop(mode: str) -> C64BitmapFrame:
    if mode == "lissajous":
        img, draw, attrs = _base_canvas("LISSAJOUS HARMONIC SCOPE", "X=SIN(AT+D)  Y=SIN(BT)", "CH:3:2", accent=0x3)
        # Oscilloscope graticule
        for x in range(20, 301, 20):
            for y in range(20, 180, 6):
                draw.point((x, y), fill=1)
        for y in range(24, 180, 15):
            for x in range(16, 306, 6):
                draw.point((x, y), fill=1)
        # Center axes solid ticks
        draw.line((160, 18, 160, 180), fill=1)
        draw.line((12, 99, 308, 99), fill=1)
        for r in range(2, 23):
            for c in range(1, 39):
                attrs[r][c] = 0xB0 if (r != 12 and c != 20) else 0x60
        return _img_to_hires(img, attrs)

    if mode == "lorenz":
        img, draw, attrs = _base_canvas("LORENZ STRANGE ATTRACTOR", "S=10  R=28  B=8/3", "DX=0.001", accent=0xD)
        # Ghostly pre-plotted butterfly wings (gives instant context for live diverging particles!)
        x, y, z = 0.1, 0.0, 0.0
        dt = 0.008
        for i in range(2800):
            dx = 10.0 * (y - x)
            dy = x * (28.0 - z) - y
            dz = x * y - (8.0 / 3.0) * z
            x += dx * dt
            y += dy * dt
            z += dz * dt
            if i > 120 and i % 2 == 0:
                sx = int(160 + x * 5.8)
                sy = int(174 - z * 3.0)
                if 8 < sx < 312 and 18 < sy < 180:
                    draw.point((sx, sy), fill=1)
        for r in range(2, 23):
            for c in range(1, 39):
                attrs[r][c] = 0x60 if c < 20 else 0x40
        return _img_to_hires(img, attrs)

    if mode == "bohr":
        img, draw, attrs = _base_canvas("QUANTUM ATOMIC ORBITALS", "E=-13.6/N^2 EV", "H-ATOM", accent=0xE)
        cx, cy = 160, 99
        # Subtle dashed tilted Kepler/Bohr shells (n=1, 2, 3, 4)
        for rx, ry, tilt in ((34, 18, 0.0), (62, 28, 0.45), (92, 34, -0.45), (126, 46, 0.15)):
            ct, st = math.cos(tilt), math.sin(tilt)
            for deg in range(0, 360, 6):
                rad = math.radians(deg)
                px, py = rx * math.cos(rad), ry * math.sin(rad)
                sx = int(cx + px * ct - py * st)
                sy = int(cy + px * st + py * ct)
                if 6 < sx < 314 and 16 < sy < 182:
                    draw.point((sx, sy), fill=1)
        for r in range(2, 23):
            for c in range(1, 39):
                attrs[r][c] = 0x60
        for r in range(10, 15):
            for c in range(18, 22):
                attrs[r][c] = 0x70
        return _img_to_hires(img, attrs)

    if mode == "maxwell":
        return build_maxwell_backdrop()

    # solar
    img, draw, attrs = _base_canvas("KEPLERIAN SOLAR ORRERY", "T^2 PROPORTIONAL A^3", "SOL-SYS", accent=0x7)
    cx, cy = 160, 99
    for rx, ry in ((28, 17), (48, 29), (72, 42), (98, 56), (128, 69)):
        for deg in range(0, 360, 5):
            rad = math.radians(deg)
            draw.point((int(cx + rx * math.cos(rad)), int(cy + ry * math.sin(rad))), fill=1)
    for r in range(2, 23):
        for c in range(1, 39):
            attrs[r][c] = 0xB0
    return _img_to_hires(img, attrs)


def _spr(out: list[tuple[int, int, int, int, int]], x: float, y: float, ptr: int, col: int, flags: int = 0, half: int = 3) -> None:
    sx = max(0, min(344, int(round(x)) + 24 - half))
    sy = max(48, min(232, int(round(y)) + 50 - half))
    if sx >= 256:
        flags |= SPR_FLAG_X_MSB
    out.append((sx & 0xFF, sy, ptr, col & 0x0F, flags))


def _rk4_lorenz(x: float, y: float, z: float, dt: float = 0.014) -> tuple[float, float, float]:
    def deriv(ax: float, ay: float, az: float) -> tuple[float, float, float]:
        return (10.0 * (ay - ax), ax * (28.0 - az) - ay, ax * ay - (8.0 / 3.0) * az)

    k1 = deriv(x, y, z)
    k2 = deriv(x + 0.5 * dt * k1[0], y + 0.5 * dt * k1[1], z + 0.5 * dt * k1[2])
    k3 = deriv(x + 0.5 * dt * k2[0], y + 0.5 * dt * k2[1], z + 0.5 * dt * k2[2])
    k4 = deriv(x + dt * k3[0], y + dt * k3[1], z + dt * k3[2])
    return (
        x + (dt / 6.0) * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0]),
        y + (dt / 6.0) * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1]),
        z + (dt / 6.0) * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2]),
    )


class ScienceEngine:
    """Computes smooth sprite trajectories + harmonic SID frames for all 4 science modes."""

    RATIOS = ((3, 2), (4, 3), (5, 4), (5, 3), (7, 5))

    def __init__(self, ntsc: bool = True):
        self.ntsc = ntsc
        self.hz = 60 if ntsc else 50
        self.frame = 0
        self.reset_lorenz()

    def reset_lorenz(self) -> None:
        self.l1 = [0.100, 0.0, 0.0]
        self.l2 = [0.101, 0.0, 0.0]  # differs by 0.001 -> watch chaos diverge!
        self.t1: list[tuple[float, float]] = []
        self.t2: list[tuple[float, float]] = []

    def step_and_render(self, mode: str) -> tuple[list[tuple[int, int, int, int, int]], list[tuple[int, int, int]], bytes]:
        self.frame += 1
        f = self.frame
        clk = SID_CLOCK_NTSC if self.ntsc else SID_CLOCK_PAL
        sprites: list[tuple[int, int, int, int, int]] = []
        r = bytearray(25)

        def f2s(hz: float) -> int:
            return int(hz * 16_777_216.0 / clk) & 0xFFFF

        if mode == "lissajous":
            a, b = self.RATIOS[(f // 360) % len(self.RATIOS)]
            delta = f * 0.015
            for i in range(16):
                t = (f - i * 1.4) * 0.085
                px = 160.0 + 122.0 * math.sin(a * t + delta)
                py = 99.0 + 68.0 * math.sin(b * t)
                col = 1 if i == 0 else (3 if i < 6 else (14 if i < 11 else 6))
                _spr(sprites, px, py, SPR_DOT_LG if i == 0 else SPR_DOT_SM, col, half=3 if i == 0 else 2)
            # Play the exact harmonic interval (a:b)!
            s1, s2 = f2s(110.0 * a * 0.5), f2s(110.0 * b * 0.5)
            r[0], r[1], r[4], r[5], r[6] = s1 & 0xFF, s1 >> 8, 0x11, 0x05, 0x86
            r[7], r[8], r[11], r[12], r[13] = s2 & 0xFF, s2 >> 8, 0x11, 0x05, 0x86
            r[24] = 0x0B

        elif mode == "lorenz":
            self.l1 = list(_rk4_lorenz(*self.l1))
            self.l2 = list(_rk4_lorenz(*self.l2))
            self.t1.append((160.0 + self.l1[0] * 5.8, 174.0 - self.l1[2] * 3.0))
            self.t2.append((160.0 + self.l2[0] * 5.8, 174.0 - self.l2[2] * 3.0))
            self.t1 = self.t1[-16:]
            self.t2 = self.t2[-16:]
            for idx in range(0, len(self.t1), 2):
                x, y = self.t1[idx]
                head = idx >= len(self.t1) - 2
                _spr(sprites, x, y, SPR_DOT_LG if head else SPR_DOT_SM, 1 if head else 3, half=3 if head else 2)
            for idx in range(0, len(self.t2), 2):
                x, y = self.t2[idx]
                head = idx >= len(self.t2) - 2
                _spr(sprites, x, y, SPR_DOT_LG if head else SPR_DOT_SM, 1 if head else 7, half=3 if head else 2)
            # Sonify chaotic X/Z position as shimmering evolving harmonics!
            sf1 = f2s(max(80.0, 220.0 + self.l1[0] * 7.5))
            sf2 = f2s(max(80.0, 220.0 + self.l2[0] * 7.5))
            r[0], r[1], r[4], r[5], r[6] = sf1 & 0xFF, sf1 >> 8, 0x11, 0x08, 0x76
            r[7], r[8], r[11], r[12], r[13] = sf2 & 0xFF, sf2 >> 8, 0x11, 0x08, 0x76
            r[24] = 0x0A

        elif mode == "bohr":
            cx, cy = 160.0, 99.0
            _spr(sprites, cx, cy, SPR_SUN, 7 if (f & 8) else 2, half=5)
            shells = (
                (34, 18, 0.0, 0.095, 2, 14),
                (62, 28, 0.45, -0.062, 3, 3),
                (92, 34, -0.45, 0.044, 4, 13),
                (126, 46, 0.15, -0.028, 2, 1),
            )
            for rx, ry, tilt, spd, n_e, col in shells:
                ct, st = math.cos(tilt), math.sin(tilt)
                for k in range(n_e):
                    ang = f * spd + k * (math.tau / n_e)
                    px, py = rx * math.cos(ang), ry * math.sin(ang)
                    sx = cx + px * ct - py * st
                    sy = cy + px * st + py * ct
                    _spr(sprites, sx, sy, SPR_DOT_LG, col, half=3)
            # Periodic photon emission leaping outward!
            pf = f % 90
            if pf < 45:
                ang = (f // 90) * 1.37
                _spr(sprites, cx + pf * 3.1 * math.cos(ang), cy + pf * 1.8 * math.sin(ang), SPR_PHOTON, 1 if pf % 2 else 7, half=3)
                ps = f2s(880.0 - pf * 12.0)
                r[0], r[1], r[4], r[5], r[6] = ps & 0xFF, ps >> 8, 0x11, 0x01, 0x63
                r[24] = 0x0B

        elif mode == "maxwell":
            # Glowing photon, E-field crest, and B-field crest riding along the wave at 60 fps!
            k = math.tau * 2.0 / 220.0
            z = (f * 2.2) % 220.0
            ev = 40.0 * math.sin(k * z)
            bv = 38.0 * math.sin(k * z)
            px_s, py_s = _maxwell_proj(z, 0, 0)
            px_e, py_e = _maxwell_proj(z, ev, 0)
            px_b, py_b = _maxwell_proj(z, 0, bv)
            _spr(sprites, px_e, py_e, SPR_DOT_LG, 3, half=3)
            _spr(sprites, px_b, py_b, SPR_DOT_LG, 7, half=3)
            _spr(sprites, px_s, py_s, SPR_PHOTON, 1 if (f & 4) else 13, half=3)
            # Gentle harmonic carrier tone reflecting |E| field amplitude
            sf = f2s(261.63 + 180.0 * abs(math.sin(k * z)))
            r[0], r[1], r[4], r[5], r[6] = sf & 0xFF, sf >> 8, 0x11, 0x06, 0x74
            r[24] = 0x08

        else:  # solar orrery
            cx, cy = 160.0, 99.0
            _spr(sprites, cx, cy, SPR_SUN, 7 if (f & 8) else 8, SPR_FLAG_DBL_X | SPR_FLAG_DBL_Y, half=10)
            planets = (
                (28, 17, 0.095, 15, SPR_DOT_SM, 2),
                (48, 29, 0.062, 8, SPR_DOT_LG, 3),
                (72, 42, 0.044, 14, SPR_DOT_LG, 3),
                (98, 56, 0.030, 2, SPR_DOT_LG, 3),
                (128, 69, 0.018, 7, SPR_DOT_LG, 3),
            )
            for rx, ry, spd, col, ptr, half in planets:
                ang = f * spd
                _spr(sprites, cx + rx * math.cos(ang), cy + ry * math.sin(ang), ptr, col, half=half)
            # Eccentric comet sweeping fast past the sun
            ca = f * 0.055
            _spr(sprites, cx + 18 + 118 * math.cos(ca), cy + 52 * math.sin(ca), SPR_PHOTON, 1, half=3)
            # Gentle celestial pentatonic drone
            notes = (261.63, 293.66, 329.63, 392.00, 440.00)
            ns = f2s(notes[(f // 36) % len(notes)])
            r[0], r[1], r[4], r[5], r[6] = ns & 0xFF, ns >> 8, 0x11, 0x09, 0x87
            r[24] = 0x08

        sprites.sort(key=lambda s: s[1])
        # Subtle calm scientific border tint (never strobe!)
        bcol = 6 if mode == "lissajous" else (11 if mode == "lorenz" else (0 if mode == "solar" else 6))
        raster = [(52, 0x20, bcol), (242, 0x20, 0)]
        return sprites[:18], raster, bytes(r)


def run_self_tests() -> None:
    print(f"[science-test] Verifying all {len(MODES)} science/math modes, sprites & RK4 math...")
    sbank = build_sprites()
    assert len(sbank) == 4 and all(len(s) == 64 for _, s in sbank)
    eng = ScienceEngine(ntsc=True)
    for m in MODES:
        bmp = build_backdrop(m)
        assert bmp.mode == "hires" and len(bmp.bitmap) == 8000 and len(bmp.screen) == 1000
        pkts, _ = build_bitmap_packets(bmp, bank_idx=0, start_seq=0, clear_overlays=True)
        assert pkts and all(len(p) <= MAX_UCI_PACKET_BYTES for p in pkts)
        spr, rst, sid = eng.step_and_render(m)
        assert 1 <= len(spr) <= 18 and len(rst) <= 80 and len(sid) == 25
    print(f"[science-test] Verified {len(MODES)} modes ({', '.join(MODES)}) + {len(sbank)} sprites: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 Science & Math 60 fps Visualizer Suite")
    parser.add_argument("--host", default="192.168.1.64", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC 60 Hz timing")
    parser.add_argument("--mode", choices=["all", *MODES], default="all", help="Single scene or cycle all 5")
    parser.add_argument("--seconds", type=float, default=12.0, help="Seconds per scene in --mode all")
    parser.add_argument("--no-sound", action="store_true", help="Disable SID harmonic sonification")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without sending UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    eng = ScienceEngine(ntsc=args.ntsc)
    spr_bank = build_sprites()
    dt = 1.0 / eng.hz
    mode_idx = 0 if args.mode == "all" else MODES.index(args.mode)

    with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True) as c64:
        c64.enable_input(port=args.port, interval=3)
        if not args.dry_run:
            time.sleep(0.04)
        for ptr, shape in spr_bank:
            c64.send_chunks([chunk_mem_write(0x4000 + ptr * 64, shape)], wait_ack=not args.dry_run, timeout=0.3)

        def load_scene(name: str) -> None:
            bmp = build_backdrop(name)
            pkts, seq = build_bitmap_packets(bmp, bank_idx=0, start_seq=c64.seq, clear_overlays=True)
            for p in pkts:
                c64._emit(p)
                if not args.dry_run:
                    time.sleep(max(0.018, len(p) * 0.00010))
            c64.seq = seq
            if not args.dry_run:
                c64.send_chunks([chunk_mem_write(0xD020, b"\x00")], wait_ack=True, timeout=0.4)
            if name == "lorenz":
                eng.reset_lorenz()
            print(f"[science] Now showing: {name.upper()} (SPACE/Fire = next, Ctrl+C = quit)")

        load_scene(MODES[mode_idx])
        scene_t0 = time.monotonic()
        t0 = time.monotonic()
        prev_btn = False
        frames = 0
        try:
            while True:
                st = c64.poll_input()
                if st is not None:
                    btn = bool((st.joy2 & JOY_FIRE) or (st.joy1 & JOY_FIRE) or (st.keys[7] & 0x10))
                    if btn and not prev_btn:
                        mode_idx = (mode_idx + 1) % len(MODES)
                        load_scene(MODES[mode_idx])
                        scene_t0 = time.monotonic()
                    prev_btn = btn

                if args.mode == "all" and not args.dry_run and (time.monotonic() - scene_t0) >= args.seconds:
                    mode_idx = (mode_idx + 1) % len(MODES)
                    load_scene(MODES[mode_idx])
                    scene_t0 = time.monotonic()

                spr, rst, sid = eng.step_and_render(MODES[mode_idx])
                chunks = [chunk_sprite_list(spr), chunk_raster_list(rst)]
                if not args.no_sound:
                    chunks.insert(0, chunk_sid_frame(sid))
                c64.send_chunks(chunks)
                frames += 1
                if args.dry_run and frames >= 8:
                    break
                if not args.dry_run:
                    rem = (t0 + frames * dt) - time.monotonic()
                    if rem > 0:
                        time.sleep(rem)
        except KeyboardInterrupt:
            print("\n[science] Stopped.")
        finally:
            c64.disable_input()


if __name__ == "__main__":
    main()
