//! Procedural C64 generators matching `host/python/` (copper bars, sprites, SID, bitmaps, shade).

use std::collections::BTreeMap;

use crate::canvas::{C64BitmapFrame, CanvasMode};
use crate::{C64RasterEntry, C64SpriteEntry, C64_SPR_FLAG_X_MSB, SID_CLOCK_NTSC, SID_CLOCK_PAL, SPRITE_ORB_PTR};

pub const COPPER_BAR_PALETTES: [[u8; 7]; 8] = [
    [6, 14, 3, 1, 3, 14, 6],
    [2, 10, 7, 1, 7, 10, 2],
    [11, 5, 13, 1, 13, 5, 11],
    [9, 8, 7, 1, 7, 8, 9],
    [4, 10, 15, 1, 15, 10, 4],
    [6, 12, 3, 1, 3, 12, 6],
    [2, 4, 10, 1, 10, 4, 2],
    [11, 12, 15, 1, 15, 12, 11],
];

pub const SPRITE_TEST_COLORS: [u8; 8] = [1, 3, 14, 7, 10, 13, 4, 15];

pub const SHADE_QUAD_PATTERNS: [[u8; 4]; 4] = [
    [0x0, 0x0, 0x0, 0x0],
    [0x8, 0x0, 0x2, 0x0],
    [0xA, 0x5, 0xA, 0x5],
    [0xF, 0xF, 0xF, 0xF],
];

pub fn to_c64_screen_codes(text: &str) -> Vec<u8> {
    text.bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' => b & 0x1F,
            b' '..=b'@' => b,
            _ => b & 0x3F,
        })
        .collect()
}

pub fn build_sid_registers(freq_hz: f64, gate: bool, pulse_width: u16, ntsc: bool) -> [u8; 25] {
    let mut regs = [0u8; 25];
    let clock = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
    let sid_freq = ((freq_hz * 16_777_216.0) / clock) as u16;
    regs[0] = (sid_freq & 0xFF) as u8;
    regs[1] = (sid_freq >> 8) as u8;
    regs[2] = (pulse_width & 0xFF) as u8;
    regs[3] = (pulse_width >> 8) as u8;
    regs[4] = if gate { 0x41 } else { 0x40 };
    regs[5] = 0x09;
    regs[6] = 0xE5;
    regs[24] = 0x0F;
    regs
}

pub fn build_orb_sprite() -> [u8; 64] {
    const ROWS: [&str; 21] = [
        "........########........",
        "......############......",
        "....################....",
        "...#####..###########...",
        "..#####....###########..",
        "..####.....###########..",
        ".######...#############.",
        ".######################.",
        "########################",
        "########################",
        "########################",
        "########################",
        "########################",
        ".######################.",
        ".######################.",
        "..####################..",
        "..####################..",
        "...##################...",
        "....################....",
        "......############......",
        "........########........",
    ];
    let mut out = [0u8; 64];
    for (r, row) in ROWS.iter().enumerate() {
        let bytes = row.as_bytes();
        for c in 0..3 {
            let mut v = 0u8;
            for b in 0..8 {
                if bytes[c * 8 + b] == b'#' {
                    v |= 0x80 >> b;
                }
            }
            out[r * 3 + c] = v;
        }
    }
    out
}

pub fn build_test_sprites(count: usize, frame: u32) -> Vec<C64SpriteEntry> {
    let f = frame as f64;
    let mut sprites = Vec::with_capacity(count);
    if count <= 8 {
        for i in 0..count {
            let x = (56.0 + i as f64 * 32.0 + 12.0 * (f * 0.06 + i as f64 * 0.6).sin()) as i32;
            let y = (152.0 + 24.0 * (f * 0.08 + i as f64 * 0.7).sin()) as u8;
            let color = SPRITE_TEST_COLORS[(i + (frame / 8) as usize) % SPRITE_TEST_COLORS.len()];
            sprites.push(C64SpriteEntry {
                x_lo: (x & 0xFF) as u8,
                y,
                ptr: SPRITE_ORB_PTR,
                color,
                flags: if x >= 256 { C64_SPR_FLAG_X_MSB } else { 0 },
            });
        }
        sprites.sort_by_key(|s| s.y);
        return sprites;
    }

    for i in 0..8 {
        let x = (52.0 + i as f64 * 32.0 + 12.0 * (f * 0.06 + i as f64 * 0.5).sin()) as i32;
        let y = (96.0 + 2.0 * (f * 0.10 + i as f64 * 0.8).cos()) as u8;
        let color = SPRITE_TEST_COLORS[(i + (frame / 8) as usize) % SPRITE_TEST_COLORS.len()];
        sprites.push(C64SpriteEntry {
            x_lo: (x & 0xFF) as u8,
            y,
            ptr: SPRITE_ORB_PTR,
            color,
            flags: if x >= 256 { C64_SPR_FLAG_X_MSB } else { 0 },
        });
    }
    sprites.sort_by_key(|s| s.y);

    let mux = count - 8;
    let step = if mux == 1 { 0.0 } else { (107.0 / (mux - 1) as f64).min(14.0) };
    for k in 0..mux {
        let idx = 8 + k;
        let x = (172.0 + 118.0 * (f * 0.055 + idx as f64 * 0.55).sin()) as i32;
        let y = (122.0 + (k as f64 * step).round()).min(229.0) as u8;
        let color = SPRITE_TEST_COLORS[(idx + (frame / 6) as usize) % SPRITE_TEST_COLORS.len()];
        sprites.push(C64SpriteEntry {
            x_lo: (x & 0xFF) as u8,
            y,
            ptr: SPRITE_ORB_PTR,
            color,
            flags: if x >= 256 { C64_SPR_FLAG_X_MSB } else { 0 },
        });
    }
    sprites
}

pub fn build_copper_bars(bar_count: usize, frame: u32, border_only: bool) -> Vec<C64RasterEntry> {
    let mut entries = Vec::new();
    let f = frame as f64;
    if bar_count == 1 {
        let cols = [6u8, 14, 3, 1, 3, 14, 6, 0];
        let base = (134.0 + 80.0 * (f * 0.08).sin()) as u8;
        for (i, &c) in cols.iter().enumerate() {
            let line = base + (i as u8) * 4;
            entries.push(C64RasterEntry { line, reg_lo: 0x20, val: c });
            if !border_only {
                entries.push(C64RasterEntry { line, reg_lo: 0x21, val: c });
            }
        }
        let rline = base + (cols.len() as u8) * 4;
        entries.push(C64RasterEntry { line: rline, reg_lo: 0x20, val: 0 });
        if !border_only {
            entries.push(C64RasterEntry { line: rline, reg_lo: 0x21, val: 0 });
        }
        return entries;
    }

    let n_stripes = if border_only || bar_count <= 4 { 7 } else if bar_count <= 6 { 5 } else { 3 };
    let step = match n_stripes { 7 => 4i32, 5 => 3, _ => 5 };
    let mut line_col: BTreeMap<i32, u8> = BTreeMap::new();
    for b in 0..bar_count {
        let full = COPPER_BAR_PALETTES[b % COPPER_BAR_PALETTES.len()];
        let pal: Vec<u8> = match n_stripes {
            7 => full.to_vec(),
            5 => vec![full[0], full[2], full[3], full[2], full[0]],
            _ => vec![full[0], full[2], full[0]],
        };
        let phase = f * (0.065 + b as f64 * 0.008) + b as f64 * (std::f64::consts::TAU / bar_count as f64);
        let center = (148.0 + 84.0 * phase.sin()) as i32;
        let top = center - (pal.len() as i32 * step) / 2;
        for (i, &c) in pal.iter().enumerate() {
            for dy in 0..step {
                let ln = top + i as i32 * step + dy;
                if (52..246).contains(&ln) {
                    line_col.insert(ln, c);
                }
            }
        }
    }

    let mut prev_col: i32 = -1;
    let mut prev_ln: i32 = -1;
    for (ln, col) in line_col {
        if prev_ln >= 0 && ln > prev_ln + 1 {
            let gap = (prev_ln + 1) as u8;
            entries.push(C64RasterEntry { line: gap, reg_lo: 0x20, val: 0 });
            if !border_only {
                entries.push(C64RasterEntry { line: gap, reg_lo: 0x21, val: 0 });
            }
            prev_col = -1;
        }
        if col as i32 != prev_col {
            entries.push(C64RasterEntry { line: ln as u8, reg_lo: 0x20, val: col });
            if !border_only {
                entries.push(C64RasterEntry { line: ln as u8, reg_lo: 0x21, val: col });
            }
            prev_col = col as i32;
        }
        prev_ln = ln;
    }
    let rl = (prev_ln + 1).min(248) as u8;
    entries.push(C64RasterEntry { line: rl, reg_lo: 0x20, val: 0 });
    if !border_only {
        entries.push(C64RasterEntry { line: rl, reg_lo: 0x21, val: 0 });
    }
    entries
}

pub fn build_palette_demo() -> C64BitmapFrame {
    let mut bitmap = vec![0u8; 8000];
    let mut screen = vec![0u8; 1000];
    let mut color_ram = vec![0u8; 1000];
    for cy in 0..25 {
        for cx in 0..40 {
            let idx = cy * 40 + cx;
            let ca = ((cx / 5) & 0x0F) as u8;
            let cb = (ca + 8) & 0x0F;
            let band = cy / 5;
            screen[idx] = (ca << 4) | cb;
            color_ram[idx] = (ca + band as u8) & 0x0F;
            for py in 0..8 {
                bitmap[idx * 8 + py] = match band {
                    0 => 0x55,
                    1 => 0xAA,
                    2 => 0xFF,
                    3 => if py & 1 != 0 { 0x5A } else { 0xA5 },
                    _ => if py & 2 != 0 { 0xFE } else { 0xBF },
                };
            }
        }
    }
    C64BitmapFrame { mode: CanvasMode::Koala, bitmap, screen, color_ram: Some(color_ram), bg_color: 0 }
}

pub fn build_checker_demo(frame: u32) -> C64BitmapFrame {
    let mut bitmap = vec![0u8; 8000];
    let mut screen = vec![0u8; 1000];
    let pal = [1u8, 3, 14, 13, 7, 10, 15, 3];
    let shift_x = (frame * 2) as i32;
    let phase_y = frame as f64 * 0.14;
    for cy in 0..25 {
        let fg = pal[(cy / 3 + frame as usize / 6) % pal.len()];
        let bg = if (cy / 3) % 2 == 0 { 6 } else { 0 };
        let attr = (fg << 4) | bg;
        for cx in 0..40 {
            let idx = cy * 40 + cx;
            screen[idx] = attr;
            let wx = (12.0 * (phase_y + cx as f64 * 0.28).sin()) as i32;
            for py in 0..8 {
                let y = (cy * 8 + py) as i32;
                let stripe = ((y + wx).div_euclid(16)) & 1;
                let check = ((cx as i32 * 8 + shift_x) / 8 + stripe) & 1;
                bitmap[idx * 8 + py] = if check != 0 { 0xF0 } else { 0x0F };
            }
        }
    }
    C64BitmapFrame { mode: CanvasMode::Hires, bitmap, screen, color_ram: None, bg_color: 0 }
}

pub fn build_plasma_demo(frame: u32) -> C64BitmapFrame {
    let mut bitmap = vec![0u8; 8000];
    let mut screen = vec![0u8; 1000];
    let mut color_ram = vec![0u8; 1000];
    let ramp = [0u8, 6, 14, 3, 13, 1, 7, 10, 2, 4, 6];
    let t = frame as f64 * 0.12;
    let pat = [0x55u8, 0x5A, 0xAA, 0xAF, 0xFF, 0xAF, 0xAA, 0x5A];
    for cy in 0..25 {
        let sy = (cy as f64 * 0.22 + t).sin();
        for cx in 0..40 {
            let v = sy + (cx as f64 * 0.17 - t * 1.1).sin() + ((cx + cy) as f64 * 0.11 + t * 0.7).sin();
            let idx_f = ((v + 3.0) * (ramp.len() - 1) as f64 / 6.0) as i32;
            let clamp = |i: i32| ramp[i.clamp(0, ramp.len() as i32 - 1) as usize];
            let ci = cy * 40 + cx;
            screen[ci] = (clamp(idx_f) << 4) | clamp(idx_f + 1);
            color_ram[ci] = clamp(idx_f - 1);
            bitmap[ci * 8..ci * 8 + 8].copy_from_slice(&pat);
        }
    }
    C64BitmapFrame { mode: CanvasMode::Koala, bitmap, screen, color_ram: Some(color_ram), bg_color: 0 }
}

pub fn build_shade_charset() -> [u8; 2048] {
    let mut out = [0u8; 2048];
    for ch in 0..256 {
        let p0 = SHADE_QUAD_PATTERNS[(ch >> 6) & 3];
        let p1 = SHADE_QUAD_PATTERNS[(ch >> 4) & 3];
        let p2 = SHADE_QUAD_PATTERNS[(ch >> 2) & 3];
        let p3 = SHADE_QUAD_PATTERNS[ch & 3];
        for r in 0..4 {
            out[ch * 8 + r] = (p0[r] << 4) | p1[r];
            out[ch * 8 + 4 + r] = (p2[r] << 4) | p3[r];
        }
    }
    out
}

pub fn encode_shade_frame(gray_80x50: &[u8]) -> [u8; 1000] {
    let mut lo = 255u8;
    let mut hi = 0u8;
    for &v in gray_80x50.iter().step_by(4) {
        lo = lo.min(v);
        hi = hi.max(v);
    }
    let span = (hi.saturating_sub(lo)).max(32) as i32;
    let q = |v: u8| -> u8 {
        let n = ((v.saturating_sub(lo) as i32) * 255 / span).clamp(0, 255);
        if n < 52 { 0 } else if n < 118 { 1 } else if n < 188 { 2 } else { 3 }
    };
    let mut out = [0u8; 1000];
    for cy in 0..25 {
        let r0 = cy * 2 * 80;
        let r1 = r0 + 80;
        for cx in 0..40 {
            let x = cx * 2;
            out[cy * 40 + cx] = (q(gray_80x50[r0 + x]) << 6)
                | (q(gray_80x50[r0 + x + 1]) << 4)
                | (q(gray_80x50[r1 + x]) << 2)
                | q(gray_80x50[r1 + x + 1]);
        }
    }
    out
}
