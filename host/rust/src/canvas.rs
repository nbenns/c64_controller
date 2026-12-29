//! C64 bitmap drawing primitives (`point`, `line`, `rect`, `circle`, `ellipse`) with delta flushing.

use std::collections::HashMap;
use std::time::Duration;

use crate::ffi::C64SparseEntry;
use crate::{
    rle_encode, C64Session, PacketWriter, BG0_REG_ADDR, COLOR_RAM_ADDR, MAX_UCI_PACKET_BYTES,
};

pub const BITMAP_BANKS: [(u8, u16, u16); 2] = [(1, 0x4000, 0x6000), (2, 0x8000, 0xA000)];
pub const BITMAP_D018: u8 = 0x08;
pub const HIRES_D016: u8 = 0x08;
pub const KOALA_D016: u8 = 0x18;
pub const BITMAP_D011: u8 = 0x3B;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CanvasMode {
    Hires,
    Koala,
}

#[derive(Clone, Debug)]
pub struct C64BitmapFrame {
    pub mode: CanvasMode,
    pub bitmap: Vec<u8>,
    pub screen: Vec<u8>,
    pub color_ram: Option<Vec<u8>>,
    pub bg_color: u8,
}

pub struct C64Canvas {
    pub mode: CanvasMode,
    pub width: i32,
    pub height: i32,
    pub default_fg: u8,
    pub bg_color: u8,
    pub bitmap: Vec<u8>,
    pub screen: Vec<u8>,
    pub color_ram: Option<Vec<u8>>,
    koala_slots: Vec<Vec<u8>>,
    last_bmp: HashMap<usize, Vec<u8>>,
    last_scr: HashMap<usize, Vec<u8>>,
    last_col: Option<Vec<u8>>,
    last_bg: Option<u8>,
    bank_idx: usize,
}

impl C64Canvas {
    pub fn new(mode: CanvasMode, fg: u8, bg: u8) -> Self {
        let width = if mode == CanvasMode::Hires { 320 } else { 160 };
        let mut cv = Self {
            mode,
            width,
            height: 200,
            default_fg: fg & 0x0F,
            bg_color: bg & 0x0F,
            bitmap: vec![0u8; 8000],
            screen: vec![0u8; 1000],
            color_ram: if mode == CanvasMode::Koala { Some(vec![0u8; 1000]) } else { None },
            koala_slots: vec![Vec::new(); 1000],
            last_bmp: HashMap::new(),
            last_scr: HashMap::new(),
            last_col: None,
            last_bg: None,
            bank_idx: 0,
        };
        cv.clear(bg, fg);
        cv
    }

    pub fn clear(&mut self, bg: u8, fg: u8) {
        self.bg_color = bg & 0x0F;
        self.default_fg = fg & 0x0F;
        self.bitmap.fill(0);
        if self.mode == CanvasMode::Hires {
            self.screen.fill((self.default_fg << 4) | self.bg_color);
        } else {
            self.screen.fill(0);
            if let Some(c) = &mut self.color_ram {
                c.fill(0);
            }
            for s in &mut self.koala_slots {
                s.clear();
            }
        }
    }

    fn koala_slot(&mut self, cell: usize, color: u8) -> u8 {
        let col = color & 0x0F;
        if col == self.bg_color {
            return 0;
        }
        if let Some(pos) = self.koala_slots[cell].iter().position(|&c| c == col) {
            return (pos + 1) as u8;
        }
        if self.koala_slots[cell].len() < 3 {
            self.koala_slots[cell].push(col);
            let slot = self.koala_slots[cell].len() as u8;
            match slot {
                1 => self.screen[cell] = (col << 4) | (self.screen[cell] & 0x0F),
                2 => self.screen[cell] = (self.screen[cell] & 0xF0) | col,
                _ => {
                    if let Some(c) = &mut self.color_ram {
                        c[cell] = col;
                    }
                }
            }
            return slot;
        }
        3
    }

    pub fn point(&mut self, x: i32, y: i32, color: u8) {
        if x < 0 || x >= self.width || y < 0 || y >= self.height {
            return;
        }
        let (cy, py) = ((y >> 3) as usize, (y & 7) as usize);
        if self.mode == CanvasMode::Hires {
            let (cx, px) = ((x >> 3) as usize, (x & 7) as usize);
            let off = (cy * 40 + cx) * 8 + py;
            let mask = 0x80u8 >> px;
            if color != 0 {
                self.bitmap[off] |= mask;
            } else {
                self.bitmap[off] &= !mask;
            }
        } else {
            let (cx, px) = ((x >> 2) as usize, (x & 3) as usize);
            let cell = cy * 40 + cx;
            let off = cell * 8 + py;
            let slot = self.koala_slot(cell, color);
            let shift = 6 - px * 2;
            self.bitmap[off] = (self.bitmap[off] & !(0x03u8 << shift)) | (slot << shift);
        }
    }

    pub fn line(&mut self, mut x0: i32, mut y0: i32, x1: i32, y1: i32, color: u8) {
        let dx = (x1 - x0).abs();
        let dy = -(y1 - y0).abs();
        let sx = if x0 < x1 { 1 } else { -1 };
        let sy = if y0 < y1 { 1 } else { -1 };
        let mut err = dx + dy;
        loop {
            self.point(x0, y0, color);
            if x0 == x1 && y0 == y1 {
                break;
            }
            let e2 = err * 2;
            if e2 >= dy {
                err += dy;
                x0 += sx;
            }
            if e2 <= dx {
                err += dx;
                y0 += sy;
            }
        }
    }

    fn hline(&mut self, mut x0: i32, mut x1: i32, y: i32, color: u8) {
        if y < 0 || y >= self.height {
            return;
        }
        if x0 > x1 {
            std::mem::swap(&mut x0, &mut x1);
        }
        let x0 = x0.max(0);
        let x1 = x1.min(self.width - 1);
        for x in x0..=x1 {
            self.point(x, y, color);
        }
    }

    pub fn rect(&mut self, x: i32, y: i32, w: i32, h: i32, color: u8, fill: bool) {
        if w <= 0 || h <= 0 {
            return;
        }
        let x1 = x + w - 1;
        let y1 = y + h - 1;
        if fill {
            for py in y.max(0)..=y1.min(self.height - 1) {
                self.hline(x, x1, py, color);
            }
        } else {
            self.hline(x, x1, y, color);
            if y1 != y {
                self.hline(x, x1, y1, color);
            }
            for py in (y + 1)..y1 {
                self.point(x, py, color);
                if x1 != x {
                    self.point(x1, py, color);
                }
            }
        }
    }

    pub fn circle(&mut self, cx: i32, cy: i32, r: i32, color: u8, fill: bool) {
        if r < 0 {
            return;
        }
        if r == 0 {
            self.point(cx, cy, color);
            return;
        }
        let mut x = r;
        let mut y = 0;
        let mut err = 1 - r;
        while x >= y {
            if fill {
                self.hline(cx - x, cx + x, cy + y, color);
                self.hline(cx - x, cx + x, cy - y, color);
                self.hline(cx - y, cx + y, cy + x, color);
                self.hline(cx - y, cx + y, cy - x, color);
            } else {
                for (px, py) in [
                    (x, y), (-x, y), (x, -y), (-x, -y),
                    (y, x), (-y, x), (y, -x), (-y, -x),
                ] {
                    self.point(cx + px, cy + py, color);
                }
            }
            y += 1;
            if err < 0 {
                err += 2 * y + 1;
            } else {
                x -= 1;
                err += 2 * (y - x + 1);
            }
        }
    }

    pub fn ellipse(&mut self, cx: i32, cy: i32, rx: i32, ry: i32, color: u8, fill: bool) {
        if rx < 0 || ry < 0 {
            return;
        }
        if rx == 0 && ry == 0 {
            self.point(cx, cy, color);
            return;
        }
        if rx == 0 {
            self.line(cx, cy - ry, cx, cy + ry, color);
            return;
        }
        if ry == 0 {
            self.hline(cx - rx, cx + rx, cy, color);
            return;
        }
        let rx2 = (rx * rx) as f64;
        let ry2 = (ry * ry) as f64;
        let two_rx2 = 2.0 * rx2;
        let two_ry2 = 2.0 * ry2;
        let mut plot4 = |px: i32, py: i32| {
            if fill {
                self.hline(cx - px, cx + px, cy + py, color);
                if py != 0 {
                    self.hline(cx - px, cx + px, cy - py, color);
                }
            } else {
                self.point(cx + px, cy + py, color);
                self.point(cx - px, cy + py, color);
                self.point(cx + px, cy - py, color);
                self.point(cx - px, cy - py, color);
            }
        };
        let mut x = 0i32;
        let mut y = ry;
        let mut px = 0.0;
        let mut py = two_rx2 * y as f64;
        let mut p = ry2 - (rx2 * ry as f64) + 0.25 * rx2;
        while px < py {
            plot4(x, y);
            x += 1;
            px += two_ry2;
            if p < 0.0 {
                p += ry2 + px;
            } else {
                y -= 1;
                py -= two_rx2;
                p += ry2 + px - py;
            }
        }
        p = ry2 * (x as f64 + 0.5).powi(2) + rx2 * (y as f64 - 1.0).powi(2) - rx2 * ry2;
        while y >= 0 {
            plot4(x, y);
            y -= 1;
            py -= two_rx2;
            if p > 0.0 {
                p += rx2 - py;
            } else {
                x += 1;
                px += two_ry2;
                p += rx2 - py + px;
            }
        }
    }

    pub fn to_bitmap_frame(&self) -> C64BitmapFrame {
        C64BitmapFrame {
            mode: self.mode,
            bitmap: self.bitmap.clone(),
            screen: self.screen.clone(),
            color_ram: self.color_ram.clone(),
            bg_color: self.bg_color,
        }
    }

    pub fn render_anim_frame(&mut self, frame: u32) {
        self.clear(if self.mode == CanvasMode::Hires { 6 } else { 0 }, 1);
        let t = frame as f64 * 0.14;
        if self.mode == CanvasMode::Hires {
            self.rect(2, 2, 316, 196, 1, false);
            for s in 0..12i32 {
                let sx = ((s * 73 + frame as i32 * (5 + (s % 4))) % 308) + 6;
                let sy = ((s * 41 + (20.0 * (t + s as f64).sin()) as i32).rem_euclid(184)) + 8;
                self.point(sx, sy, 1);
            }
            for k in 0..6 {
                let ang = t * 0.6 + k as f64 * (std::f64::consts::PI / 3.0);
                self.line(160, 100, 160 + (88.0 * ang.cos()) as i32, 100 + (58.0 * ang.sin()) as i32, 1);
            }
            let rw = (60.0 + 24.0 * (t * 1.1).sin()) as i32;
            let rh = (34.0 + 14.0 * (t * 0.9).cos()) as i32;
            self.rect(160 - rw / 2, 100 - rh / 2, rw, rh, 1, false);
            let bx = 160 + (115.0 * (t * 0.85).sin()) as i32;
            let by = 100 + (62.0 * (t * 1.25).cos()) as i32;
            self.circle(bx, by, 14, 1, true);
            let ex = 160 - (95.0 * (t * 0.7).cos()) as i32;
            let ey = 100 + (50.0 * (t * 0.7).sin()) as i32;
            self.ellipse(ex, ey, 28, 12, 1, false);
        } else {
            self.rect(2, 2, 156, 196, 14, false);
            for s in 0..10i32 {
                let sx = ((s * 43 + frame as i32 * 3) % 150) + 5;
                let sy = ((s * 37 + (12.0 * (t + s as f64).sin()) as i32).rem_euclid(186)) + 7;
                self.point(sx, sy, 1);
            }
            let lx = 80 + (68.0 * t.sin()) as i32;
            self.line(4, 4, lx, 195, 13);
            self.line(155, 4, 159 - lx, 195, 10);
            let rw = (26.0 + 12.0 * (t * 1.2).sin()) as i32;
            let rh = (20.0 + 8.0 * t.cos()) as i32;
            self.rect(80 - rw / 2, 100 - rh / 2, rw, rh, 2, true);
            let bx = 80 + (54.0 * (t * 0.9).sin()) as i32;
            let by = 100 + (62.0 * (t * 1.3).cos()) as i32;
            self.circle(bx, by, 11, 7, true);
            let ex = 80 - (44.0 * (t * 0.75).cos()) as i32;
            let ey = 100 + (42.0 * (t * 0.75).sin()) as i32;
            self.ellipse(ex, ey, 22, 11, 3, false);
        }
    }

    pub fn present(&mut self, session: &mut C64Session, bank_idx: usize) {
        let pkts = build_bitmap_packets(&self.to_bitmap_frame(), bank_idx, session.seq, true);
        session.seq = session.seq.wrapping_add(pkts.len() as u8);
        self.bank_idx = bank_idx & 1;
        self.last_bmp.insert(self.bank_idx, self.bitmap.clone());
        self.last_scr.insert(self.bank_idx, self.screen.clone());
        self.last_col = self.color_ram.clone();
        self.last_bg = Some(self.bg_color);
        for (i, pkt) in pkts.iter().enumerate() {
            let last = i + 1 == pkts.len();
            let repeats = if last && !session.dry_run { 3 } else { 1 };
            for r in 0..repeats {
                let _ = session.send_raw(pkt);
                if r + 1 < repeats {
                    std::thread::sleep(Duration::from_millis(35));
                }
            }
            if !last && !session.dry_run {
                let ms = (pkt.len() as u64 / 10).max(15);
                std::thread::sleep(Duration::from_millis(ms));
            }
        }
    }

    pub fn flush(&mut self, session: &mut C64Session, emit_flip: bool) -> usize {
        let bi = self.bank_idx;
        let (vic_bank, scr_addr, bmp_addr) = BITMAP_BANKS[bi];
        let mut pkts: Vec<Vec<u8>> = Vec::new();
        let prev_bmp = self.last_bmp.get(&bi).map(|v| v.as_slice()).unwrap_or(&[]);
        let prev_scr = self.last_scr.get(&bi).map(|v| v.as_slice()).unwrap_or(&[]);
        pkts.extend(pack_region_delta(bmp_addr, &self.bitmap, prev_bmp, session));
        pkts.extend(pack_region_delta(scr_addr, &self.screen, prev_scr, session));
        if let Some(col) = &self.color_ram {
            let prev_col = self.last_col.as_deref().unwrap_or(&[]);
            pkts.extend(pack_region_delta(COLOR_RAM_ADDR, col, prev_col, session));
        }
        if emit_flip || self.last_bg != Some(self.bg_color) {
            let mut buf = [0u8; 64];
            let seq = session.next_seq();
            let mut w = PacketWriter::new(&mut buf, seq).unwrap();
            if self.mode == CanvasMode::Koala && self.last_bg != Some(self.bg_color) {
                let _ = w.mem_write(BG0_REG_ADDR, &[self.bg_color]);
            }
            if emit_flip {
                let d016 = if self.mode == CanvasMode::Koala { KOALA_D016 } else { HIRES_D016 };
                let _ = w.raster_list(&[]).and_then(|w| w.sprite_list(&[])).and_then(|w| w.flip(vic_bank, BITMAP_D018, d016, BITMAP_D011));
            }
            pkts.push(w.as_bytes().to_vec());
        }
        self.last_bmp.insert(bi, self.bitmap.clone());
        self.last_scr.insert(bi, self.screen.clone());
        self.last_col = self.color_ram.clone();
        self.last_bg = Some(self.bg_color);
        for pkt in &pkts {
            let _ = session.send_raw(pkt);
            if !session.dry_run {
                let ms = (pkt.len() as u64 / 10).max(15);
                std::thread::sleep(Duration::from_millis(ms));
            }
        }
        pkts.len()
    }
}

pub fn build_region_packets(base_addr: u16, data: &[u8], start_seq: u8) -> Vec<Vec<u8>> {
    let max_payload = MAX_UCI_PACKET_BYTES - 9;
    let mut pkts = Vec::new();
    let mut seq = start_seq;
    let mut pos = 0;
    while pos < data.len() {
        let mut end = (pos + max_payload).min(data.len());
        let raw = &data[pos..end];
        let mut enc = rle_encode(raw).unwrap();
        let mut buf = [0u8; MAX_UCI_PACKET_BYTES];
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        if enc.len() < raw.len() {
            let mut probe = end;
            while probe < data.len() && (probe - pos) < 4096 {
                let next = (probe + 128).min(data.len());
                let next_enc = rle_encode(&data[pos..next]).unwrap();
                if next_enc.len() <= max_payload {
                    probe = next;
                    enc = next_enc;
                } else {
                    break;
                }
            }
            end = probe;
            w.mem_rle_preencoded(base_addr + pos as u16, &enc).unwrap();
        } else {
            w.mem_write(base_addr + pos as u16, raw).unwrap();
        }
        pkts.push(w.as_bytes().to_vec());
        seq = seq.wrapping_add(1);
        pos = end;
    }
    pkts
}

pub fn build_bitmap_packets(bmp: &C64BitmapFrame, bank_idx: usize, start_seq: u8, clear_overlays: bool) -> Vec<Vec<u8>> {
    let (vic_bank, scr_addr, bmp_addr) = BITMAP_BANKS[bank_idx & 1];
    let mut pkts = Vec::new();
    let mut seq = start_seq;
    let bp = build_region_packets(bmp_addr, &bmp.bitmap, seq);
    seq = seq.wrapping_add(bp.len() as u8);
    pkts.extend(bp);
    let sp = build_region_packets(scr_addr, &bmp.screen, seq);
    seq = seq.wrapping_add(sp.len() as u8);
    pkts.extend(sp);
    if let Some(col) = &bmp.color_ram {
        let cp = build_region_packets(COLOR_RAM_ADDR, col, seq);
        seq = seq.wrapping_add(cp.len() as u8);
        pkts.extend(cp);
    }
    let mut buf = [0u8; 64];
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    if clear_overlays {
        w.raster_list(&[]).unwrap().sprite_list(&[]).unwrap();
    }
    if bmp.mode == CanvasMode::Koala {
        w.mem_write(BG0_REG_ADDR, &[bmp.bg_color & 0x0F]).unwrap();
    }
    let d016 = if bmp.mode == CanvasMode::Koala { KOALA_D016 } else { HIRES_D016 };
    w.flip(vic_bank, BITMAP_D018, d016, BITMAP_D011).unwrap();
    pkts.push(w.as_bytes().to_vec());
    pkts
}

fn pack_region_delta(base_addr: u16, data: &[u8], prev: &[u8], session: &mut C64Session) -> Vec<Vec<u8>> {
    if prev.len() != data.len() {
        let pkts = build_region_packets(base_addr, data, session.seq);
        session.seq = session.seq.wrapping_add(pkts.len() as u8);
        return pkts;
    }
    let diffs: Vec<C64SparseEntry> = data
        .iter()
        .zip(prev.iter())
        .enumerate()
        .filter_map(|(i, (&n, &p))| if n != p { Some(C64SparseEntry { addr: base_addr + i as u16, val: n }) } else { None })
        .collect();
    if diffs.is_empty() {
        return Vec::new();
    }
    let sparse_cost = diffs.len() * 3 + 2 * ((diffs.len() + 249) / 250);
    // Quick fallback to RLE/MEM_WRITE spans when many bytes changed
    let rle_pkts = build_region_packets(base_addr, data, session.seq);
    let rle_cost: usize = rle_pkts.iter().map(|p| p.len()).sum();
    if rle_cost < sparse_cost {
        session.seq = session.seq.wrapping_add(rle_pkts.len() as u8);
        return rle_pkts;
    }
    let mut out = Vec::new();
    let mut buf = [0u8; MAX_UCI_PACKET_BYTES];
    for chunk in diffs.chunks(250) {
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        w.mem_sparse(chunk).unwrap();
        out.push(w.as_bytes().to_vec());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_canvas_primitives_hires_and_koala() {
        let mut cv = C64Canvas::new(CanvasMode::Hires, 1, 6);
        cv.point(5, 5, 1);
        cv.point(-1, 999, 1);
        cv.line(0, 0, 100, 50, 1);
        cv.rect(20, 20, 40, 30, 1, false);
        cv.circle(160, 100, 30, 1, true);
        cv.ellipse(240, 60, 40, 20, 1, false);
        let pkts = build_bitmap_packets(&cv.to_bitmap_frame(), 0, 0, true);
        assert!(pkts.iter().all(|p| p.len() <= MAX_UCI_PACKET_BYTES));

        let mut kv = C64Canvas::new(CanvasMode::Koala, 1, 0);
        kv.render_anim_frame(0);
        let kpkts = build_bitmap_packets(&kv.to_bitmap_frame(), 0, 0, true);
        assert!(!kpkts.is_empty());
    }
}
