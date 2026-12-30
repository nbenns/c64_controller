//! Shared 320x200 hires surface, 40x25 cell-diffed font canvas, sprite packer, RNG & key decoder.

use crate::canvas::{C64BitmapFrame, CanvasMode};
use crate::{C64InputState, C64_JOY_DOWN, C64_JOY_FIRE, C64_JOY_LEFT, C64_JOY_RIGHT, C64_JOY_UP};

pub const C64_KEY_MATRIX: [[&str; 8]; 8] = [
    ["DEL", "RETURN", "CRSR_R", "F7", "F1", "F3", "F5", "CRSR_D"],
    ["3", "W", "A", "4", "Z", "S", "E", "LSHIFT"],
    ["5", "R", "D", "6", "C", "F", "T", "X"],
    ["7", "Y", "G", "8", "B", "H", "U", "V"],
    ["9", "I", "J", "0", "M", "K", "O", "N"],
    ["+", "P", "L", "-", ".", ":", "@", ","],
    ["POUND", "*", ";", "HOME", "RSHIFT", "=", "UP_ARROW", "/"],
    ["1", "LEFT_ARROW", "CTRL", "2", "SPACE", "C=", "Q", "RUN_STOP"],
];

pub fn pressed_keys(st: &C64InputState) -> Vec<&'static str> {
    let mut out = Vec::new();
    for r in 0..8 {
        let bits = st.keys[r];
        if bits == 0 {
            continue;
        }
        for c in 0..8 {
            if bits & (1 << c) != 0 {
                out.push(C64_KEY_MATRIX[r][c]);
            }
        }
    }
    out
}

pub fn joy_directions(mask: u8) -> Vec<&'static str> {
    let mut out = Vec::new();
    if mask & C64_JOY_UP != 0 { out.push("UP"); }
    if mask & C64_JOY_DOWN != 0 { out.push("DOWN"); }
    if mask & C64_JOY_LEFT != 0 { out.push("LEFT"); }
    if mask & C64_JOY_RIGHT != 0 { out.push("RIGHT"); }
    if mask & C64_JOY_FIRE != 0 { out.push("FIRE"); }
    out
}

/// Tiny deterministic xorshift64 RNG (zero crate deps).
pub struct Rng(pub u64);

impl Rng {
    pub fn new(seed: u64) -> Self {
        Self(if seed == 0 { 0x9E37_79B9_7F4A_7C15 } else { seed })
    }
    pub fn next_u64(&mut self) -> u64 {
        let mut x = self.0;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        self.0 = x;
        x
    }
    pub fn next_f64(&mut self) -> f64 {
        ((self.next_u64() >> 11) as f64) / ((1u64 << 53) as f64)
    }
    pub fn range_i32(&mut self, lo: i32, hi: i32) -> i32 {
        if hi <= lo { return lo; }
        lo + (self.next_u64() % ((hi - lo + 1) as u64)) as i32
    }
}

pub fn pack_sprite(rows: &[&str]) -> [u8; 64] {
    let mut out = [0u8; 64];
    for (r, row) in rows.iter().take(21).enumerate() {
        for (c, b) in row.bytes().take(24).enumerate() {
            if b == b'#' {
                out[r * 3 + (c / 8)] |= 0x80 >> (c % 8);
            }
        }
    }
    out
}

pub fn font_3x5(ch: char) -> [u8; 5] {
    match ch.to_ascii_uppercase() {
        'A' => [0b010, 0b101, 0b111, 0b101, 0b101],
        'B' => [0b110, 0b101, 0b110, 0b101, 0b110],
        'C' => [0b011, 0b100, 0b100, 0b100, 0b011],
        'D' => [0b110, 0b101, 0b101, 0b101, 0b110],
        'E' => [0b111, 0b100, 0b110, 0b100, 0b111],
        'F' => [0b111, 0b100, 0b110, 0b100, 0b100],
        'G' => [0b011, 0b100, 0b101, 0b101, 0b011],
        'H' => [0b101, 0b101, 0b111, 0b101, 0b101],
        'I' => [0b111, 0b010, 0b010, 0b010, 0b111],
        'J' => [0b001, 0b001, 0b001, 0b101, 0b010],
        'K' => [0b101, 0b101, 0b110, 0b101, 0b101],
        'L' => [0b100, 0b100, 0b100, 0b100, 0b111],
        'M' => [0b101, 0b111, 0b111, 0b101, 0b101],
        'N' => [0b101, 0b111, 0b111, 0b111, 0b101],
        'O' => [0b010, 0b101, 0b101, 0b101, 0b010],
        'P' => [0b110, 0b101, 0b110, 0b100, 0b100],
        'Q' => [0b010, 0b101, 0b101, 0b110, 0b011],
        'R' => [0b110, 0b101, 0b110, 0b101, 0b101],
        'S' => [0b011, 0b100, 0b010, 0b001, 0b110],
        'T' => [0b111, 0b010, 0b010, 0b010, 0b010],
        'U' => [0b101, 0b101, 0b101, 0b101, 0b111],
        'V' => [0b101, 0b101, 0b101, 0b101, 0b010],
        'W' => [0b101, 0b101, 0b111, 0b111, 0b101],
        'X' => [0b101, 0b101, 0b010, 0b101, 0b101],
        'Y' => [0b101, 0b101, 0b010, 0b010, 0b010],
        'Z' => [0b111, 0b001, 0b010, 0b100, 0b111],
        '0' => [0b111, 0b101, 0b101, 0b101, 0b111],
        '1' => [0b010, 0b110, 0b010, 0b010, 0b111],
        '2' => [0b111, 0b001, 0b111, 0b100, 0b111],
        '3' => [0b111, 0b001, 0b111, 0b001, 0b111],
        '4' => [0b101, 0b101, 0b111, 0b001, 0b001],
        '5' => [0b111, 0b100, 0b111, 0b001, 0b111],
        '6' => [0b111, 0b100, 0b111, 0b101, 0b111],
        '7' => [0b111, 0b001, 0b010, 0b010, 0b010],
        '8' => [0b111, 0b101, 0b111, 0b101, 0b111],
        '9' => [0b111, 0b101, 0b111, 0b001, 0b111],
        '-' => [0b000, 0b000, 0b111, 0b000, 0b000],
        '+' => [0b000, 0b010, 0b111, 0b010, 0b000],
        '=' => [0b000, 0b111, 0b000, 0b111, 0b000],
        '.' => [0b000, 0b000, 0b000, 0b000, 0b010],
        ':' => [0b000, 0b010, 0b000, 0b010, 0b000],
        '/' => [0b001, 0b001, 0b010, 0b100, 0b100],
        '%' => [0b101, 0b001, 0b010, 0b100, 0b101],
        '(' => [0b001, 0b010, 0b010, 0b010, 0b001],
        ')' => [0b100, 0b010, 0b010, 0b010, 0b100],
        '^' => [0b010, 0b101, 0b000, 0b000, 0b000],
        _ => [0, 0, 0, 0, 0],
    }
}

pub fn font_8x8(ch: char) -> [u8; 8] {
    match ch.to_ascii_uppercase() {
        '0' => [0x3C, 0x66, 0x6E, 0x76, 0x66, 0x66, 0x3C, 0x00],
        '1' => [0x18, 0x38, 0x18, 0x18, 0x18, 0x18, 0x7E, 0x00],
        '2' => [0x3C, 0x66, 0x06, 0x1C, 0x30, 0x60, 0x7E, 0x00],
        '3' => [0x3C, 0x66, 0x06, 0x1C, 0x06, 0x66, 0x3C, 0x00],
        '4' => [0x0C, 0x1C, 0x3C, 0x6C, 0x7E, 0x0C, 0x0C, 0x00],
        '5' => [0x7E, 0x60, 0x7C, 0x06, 0x06, 0x66, 0x3C, 0x00],
        '6' => [0x3C, 0x60, 0x7C, 0x66, 0x66, 0x66, 0x3C, 0x00],
        '7' => [0x7E, 0x06, 0x0C, 0x18, 0x30, 0x30, 0x30, 0x00],
        '8' => [0x3C, 0x66, 0x66, 0x3C, 0x66, 0x66, 0x3C, 0x00],
        '9' => [0x3C, 0x66, 0x66, 0x3E, 0x06, 0x0C, 0x38, 0x00],
        'A' => [0x18, 0x3C, 0x66, 0x7E, 0x66, 0x66, 0x66, 0x00],
        'B' => [0x7C, 0x66, 0x66, 0x7C, 0x66, 0x66, 0x7C, 0x00],
        'C' => [0x3C, 0x66, 0x60, 0x60, 0x60, 0x66, 0x3C, 0x00],
        'D' => [0x78, 0x6C, 0x66, 0x66, 0x66, 0x6C, 0x78, 0x00],
        'E' => [0x7E, 0x60, 0x60, 0x78, 0x60, 0x60, 0x7E, 0x00],
        'F' => [0x7E, 0x60, 0x60, 0x78, 0x60, 0x60, 0x60, 0x00],
        'G' => [0x3C, 0x66, 0x60, 0x6E, 0x66, 0x66, 0x3E, 0x00],
        'H' => [0x66, 0x66, 0x66, 0x7E, 0x66, 0x66, 0x66, 0x00],
        'I' => [0x3C, 0x18, 0x18, 0x18, 0x18, 0x18, 0x3C, 0x00],
        'J' => [0x1E, 0x0C, 0x0C, 0x0C, 0x6C, 0x6C, 0x38, 0x00],
        'K' => [0x66, 0x6C, 0x78, 0x70, 0x78, 0x6C, 0x66, 0x00],
        'L' => [0x60, 0x60, 0x60, 0x60, 0x60, 0x60, 0x7E, 0x00],
        'M' => [0x63, 0x77, 0x7F, 0x6B, 0x63, 0x63, 0x63, 0x00],
        'N' => [0x66, 0x76, 0x7E, 0x7E, 0x6E, 0x66, 0x66, 0x00],
        'O' => [0x3C, 0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0x00],
        'P' => [0x7C, 0x66, 0x66, 0x7C, 0x60, 0x60, 0x60, 0x00],
        'Q' => [0x3C, 0x66, 0x66, 0x66, 0x6E, 0x3C, 0x06, 0x00],
        'R' => [0x7C, 0x66, 0x66, 0x7C, 0x6C, 0x66, 0x66, 0x00],
        'S' => [0x3C, 0x66, 0x60, 0x3C, 0x06, 0x66, 0x3C, 0x00],
        'T' => [0x7E, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x00],
        'U' => [0x66, 0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0x00],
        'V' => [0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0x18, 0x00],
        'W' => [0x63, 0x63, 0x63, 0x6B, 0x7F, 0x77, 0x63, 0x00],
        'X' => [0x66, 0x66, 0x3C, 0x18, 0x3C, 0x66, 0x66, 0x00],
        'Y' => [0x66, 0x66, 0x66, 0x3C, 0x18, 0x18, 0x18, 0x00],
        'Z' => [0x7E, 0x06, 0x0C, 0x18, 0x30, 0x60, 0x7E, 0x00],
        ':' => [0x00, 0x18, 0x18, 0x00, 0x18, 0x18, 0x00, 0x00],
        '.' => [0x00, 0x00, 0x00, 0x00, 0x00, 0x18, 0x18, 0x00],
        ',' => [0x00, 0x00, 0x00, 0x00, 0x18, 0x18, 0x30, 0x00],
        '-' => [0x00, 0x00, 0x00, 0x7E, 0x00, 0x00, 0x00, 0x00],
        '+' => [0x00, 0x18, 0x18, 0x7E, 0x18, 0x18, 0x00, 0x00],
        '/' => [0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x00, 0x00],
        '%' => [0x62, 0x64, 0x08, 0x10, 0x26, 0x46, 0x00, 0x00],
        '*' => [0x00, 0x24, 0x18, 0x7E, 0x18, 0x24, 0x00, 0x00],
        '_' => [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x7E, 0x00],
        '|' => [0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x00],
        '[' => [0x3C, 0x30, 0x30, 0x30, 0x30, 0x30, 0x3C, 0x00],
        ']' => [0x3C, 0x0C, 0x0C, 0x0C, 0x0C, 0x0C, 0x3C, 0x00],
        '(' => [0x0C, 0x18, 0x30, 0x30, 0x30, 0x18, 0x0C, 0x00],
        ')' => [0x30, 0x18, 0x0C, 0x0C, 0x0C, 0x18, 0x30, 0x00],
        '!' => [0x18, 0x18, 0x18, 0x18, 0x18, 0x00, 0x18, 0x00],
        '=' => [0x00, 0x00, 0x7E, 0x00, 0x7E, 0x00, 0x00, 0x00],
        '?' => [0x3C, 0x66, 0x06, 0x1C, 0x18, 0x00, 0x18, 0x00],
        '#' => [0xFE, 0xFE, 0xFE, 0xFE, 0xFE, 0xFE, 0x00, 0x00],
        '~' => [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xFF, 0x00],
        _ => [0; 8],
    }
}

/// 320x200 1-bit hires pixel surface + 40x25 cell-aligned foreground color table.
pub struct HiresSurface {
    pub bitmap: Vec<u8>,
    pub screen: Vec<u8>,
}

impl HiresSurface {
    pub fn new(default_fg: u8) -> Self {
        Self {
            bitmap: vec![0u8; 8000],
            screen: vec![(default_fg & 0x0F) << 4; 1000],
        }
    }

    pub fn set_cell(&mut self, c: usize, r: usize, fg: u8) {
        if c < 40 && r < 25 {
            self.screen[r * 40 + c] = (fg & 0x0F) << 4;
        }
    }

    pub fn set_cells(&mut self, x0: i32, y0: i32, x1: i32, y1: i32, fg: u8) {
        let c0 = (x0 / 8).clamp(0, 39) as usize;
        let c1 = (x1 / 8).clamp(0, 39) as usize;
        let r0 = (y0 / 8).clamp(0, 24) as usize;
        let r1 = (y1 / 8).clamp(0, 24) as usize;
        for r in r0..=r1 {
            for c in c0..=c1 {
                self.screen[r * 40 + c] = (fg & 0x0F) << 4;
            }
        }
    }

    pub fn set_row_cells(&mut self, r: usize, c0: usize, c1: usize, fg: u8) {
        if r >= 25 { return; }
        for c in c0..=c1.min(39) {
            self.screen[r * 40 + c] = (fg & 0x0F) << 4;
        }
    }

    pub fn pset(&mut self, x: i32, y: i32, val: bool) {
        if !(0..320).contains(&x) || !(0..200).contains(&y) { return; }
        let (cx, px) = ((x >> 3) as usize, (x & 7) as usize);
        let (cy, py) = ((y >> 3) as usize, (y & 7) as usize);
        let off = (cy * 40 + cx) * 8 + py;
        let mask = 0x80u8 >> px;
        if val { self.bitmap[off] |= mask; } else { self.bitmap[off] &= !mask; }
    }

    pub fn line(&mut self, mut x0: i32, mut y0: i32, x1: i32, y1: i32, val: bool) {
        let dx = (x1 - x0).abs();
        let dy = -(y1 - y0).abs();
        let sx = if x0 < x1 { 1 } else { -1 };
        let sy = if y0 < y1 { 1 } else { -1 };
        let mut err = dx + dy;
        loop {
            self.pset(x0, y0, val);
            if x0 == x1 && y0 == y1 { break; }
            let e2 = err * 2;
            if e2 >= dy { err += dy; x0 += sx; }
            if e2 <= dx { err += dx; y0 += sy; }
        }
    }

    pub fn rect(&mut self, x0: i32, y0: i32, x1: i32, y1: i32, val: bool) {
        self.line(x0, y0, x1, y0, val);
        self.line(x0, y1, x1, y1, val);
        self.line(x0, y0, x0, y1, val);
        self.line(x1, y0, x1, y1, val);
    }

    pub fn fill_rect(&mut self, x0: i32, y0: i32, x1: i32, y1: i32, val: bool) {
        for y in y0.max(0)..=y1.min(199) {
            for x in x0.max(0)..=x1.min(319) {
                self.pset(x, y, val);
            }
        }
    }

    pub fn fill_ellipse(&mut self, cx: i32, cy: i32, rx: i32, ry: i32, val: bool) {
        let rxf = rx.max(1) as f64;
        let ryf = ry.max(1) as f64;
        for y in (cy - ry).max(0)..=(cy + ry).min(199) {
            let dy = (y - cy) as f64 / ryf;
            for x in (cx - rx).max(0)..=(cx + rx).min(319) {
                let dx = (x - cx) as f64 / rxf;
                if dx * dx + dy * dy <= 1.0 {
                    self.pset(x, y, val);
                }
            }
        }
    }

    pub fn ellipse(&mut self, cx: i32, cy: i32, rx: i32, ry: i32, val: bool) {
        let steps = ((rx + ry) * 4).max(36);
        for i in 0..steps {
            let a = (i as f64) * std::f64::consts::TAU / (steps as f64);
            self.pset(cx + (rx as f64 * a.cos()).round() as i32, cy + (ry as f64 * a.sin()).round() as i32, val);
        }
    }

    pub fn text_3x5(&mut self, s: &str, x0: i32, y0: i32, val: bool) {
        let mut cx = x0;
        for ch in s.chars() {
            let g = font_3x5(ch);
            for (ry, row) in g.iter().enumerate() {
                for rx in 0..3 {
                    if (row >> (2 - rx)) & 1 != 0 {
                        self.pset(cx + rx, y0 + ry as i32, val);
                    }
                }
            }
            cx += 4;
        }
    }

    pub fn to_frame(&self) -> C64BitmapFrame {
        C64BitmapFrame {
            mode: CanvasMode::Hires,
            bitmap: self.bitmap.clone(),
            screen: self.screen.clone(),
            color_ram: None,
            bg_color: 0,
        }
    }
}

/// 40x25 cell-diffed hires text/dashboard canvas (matches `host/python/dashboard.py`).
pub struct FontCanvas {
    pub cells: Vec<[u8; 8]>,
    pub screen: Vec<u8>,
    pub last_sent: Vec<[u8; 8]>,
}

pub const G_BOX_TL: [u8; 8] = [0x00, 0x00, 0x00, 0x0F, 0x18, 0x18, 0x18, 0x18];
pub const G_BOX_TR: [u8; 8] = [0x00, 0x00, 0x00, 0xF0, 0x18, 0x18, 0x18, 0x18];
pub const G_BOX_BL: [u8; 8] = [0x18, 0x18, 0x18, 0x18, 0x0F, 0x00, 0x00, 0x00];
pub const G_BOX_BR: [u8; 8] = [0x18, 0x18, 0x18, 0x18, 0xF0, 0x00, 0x00, 0x00];
pub const G_BOX_H: [u8; 8] = [0x00, 0x00, 0x00, 0xFF, 0x00, 0x00, 0x00, 0x00];
pub const G_BOX_V: [u8; 8] = [0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18];

impl FontCanvas {
    pub fn new() -> Self {
        Self {
            cells: vec![[0; 8]; 1000],
            screen: vec![0x10; 1000],
            last_sent: vec![[0; 8]; 1000],
        }
    }

    pub fn set_color_rect(&mut self, c0: usize, r0: usize, c1: usize, r1: usize, fg: u8) {
        let attr = (fg & 0x0F) << 4;
        for r in r0..=r1.min(24) {
            for c in c0..=c1.min(39) {
                self.screen[r * 40 + c] = attr;
            }
        }
    }

    pub fn put_glyph(&mut self, col: usize, row: usize, glyph: [u8; 8]) {
        if col < 40 && row < 25 {
            self.cells[row * 40 + col] = glyph;
        }
    }

    pub fn put_text(&mut self, col: usize, row: usize, text: &str, max_w: Option<usize>) {
        let up = text.to_ascii_uppercase();
        let s = match max_w {
            Some(w) => format!("{up:<w$}").chars().take(w).collect::<String>(),
            None => up,
        };
        for (i, ch) in s.chars().enumerate() {
            self.put_glyph(col + i, row, font_8x8(ch));
        }
    }

    pub fn put_glyphs(&mut self, col: usize, row: usize, glyphs: &[[u8; 8]]) {
        for (i, &g) in glyphs.iter().enumerate() {
            self.put_glyph(col + i, row, g);
        }
    }

    pub fn draw_box(&mut self, c0: usize, r0: usize, c1: usize, r1: usize, title: &str, fg: u8) {
        self.set_color_rect(c0, r0, c1, r1, fg);
        self.put_glyph(c0, r0, G_BOX_TL);
        self.put_glyph(c1, r0, G_BOX_TR);
        self.put_glyph(c0, r1, G_BOX_BL);
        self.put_glyph(c1, r1, G_BOX_BR);
        for c in (c0 + 1)..c1 {
            self.put_glyph(c, r0, G_BOX_H);
            self.put_glyph(c, r1, G_BOX_H);
        }
        for r in (r0 + 1)..r1 {
            self.put_glyph(c0, r, G_BOX_V);
            self.put_glyph(c1, r, G_BOX_V);
        }
        self.put_text(c0 + 2, r0, &format!(" {title} "), None);
    }

    pub fn mark_all_sent(&mut self) {
        self.last_sent = self.cells.clone();
    }

    pub fn to_frame(&self) -> C64BitmapFrame {
        let mut bmp = Vec::with_capacity(8000);
        for c in &self.cells {
            bmp.extend_from_slice(c);
        }
        C64BitmapFrame {
            mode: CanvasMode::Hires,
            bitmap: bmp,
            screen: self.screen.clone(),
            color_ram: None,
            bg_color: 0,
        }
    }

    /// Returns `(addr, data)` spans of changed 8-byte cells (<= 200 B per span).
    pub fn diff_spans(&self) -> Vec<(u16, Vec<u8>)> {
        let mut out = Vec::new();
        let mut i = 0;
        while i < 1000 {
            if self.cells[i] != self.last_sent[i] {
                let start = i;
                let mut data = Vec::from(self.cells[i]);
                i += 1;
                while i < 1000 && self.cells[i] != self.last_sent[i] && data.len() < 200 {
                    data.extend_from_slice(&self.cells[i]);
                    i += 1;
                }
                out.push((0x6000 + (start * 8) as u16, data));
            } else {
                i += 1;
            }
        }
        out
    }
}

impl Default for FontCanvas {
    fn default() -> Self {
        Self::new()
    }
}

pub fn bar_glyphs(pct: f64, width: usize) -> Vec<[u8; 8]> {
    let total_px = ((pct * (width * 8) as f64) / 100.0).round().clamp(0.0, (width * 8) as f64) as usize;
    let mut out = Vec::with_capacity(width);
    for i in 0..width {
        let fill = total_px.saturating_sub(i * 8).min(8);
        if fill == 0 {
            out.push([0x00, 0xFF, 0x00, 0x00, 0x00, 0x00, 0xFF, 0x00]);
        } else {
            let row = ((0xFFu16) << (8 - fill)) as u8;
            out.push([0x00, 0xFF, row, row, row, row, 0xFF, 0x00]);
        }
    }
    out
}

pub fn sparkline_glyphs(values: &[f64], max_val: f64, width: usize) -> Vec<[u8; 8]> {
    let m = max_val.max(1.0);
    let need = width * 4;
    let mut padded = vec![0.0; need.saturating_sub(values.len())];
    let tail_start = values.len().saturating_sub(need);
    padded.extend_from_slice(&values[tail_start..]);
    let mut out = Vec::with_capacity(width);
    for ci in 0..width {
        let mut cell = [0u8; 8];
        for bi in 0..4 {
            let h = ((padded[ci * 4 + bi] / m) * 7.0).round().clamp(0.0, 7.0) as usize;
            if h > 0 {
                for y in (7 - h)..8 {
                    cell[y] |= 0x80 >> (bi * 2);
                }
            }
        }
        cell[7] |= 0xFF;
        out.push(cell);
    }
    out
}
