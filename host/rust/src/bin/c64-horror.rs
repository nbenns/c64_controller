//! Rust equivalent of `host/python/horror.py` — 4-act haunted CRT horror sequence.

use std::time::{Duration, Instant};

use c64_host::hires::{pack_sprite, HiresSurface, Rng};
use c64_host::{
    has_flag, parse_flag_value, C64RasterEntry, C64Session, C64SpriteEntry, PacketWriter,
    SID_CLOCK_NTSC, SID_CLOCK_PAL,
};

const EYE_PTR: u8 = 0xFE;
const EYE_OFFSET: u16 = 0x3F80;
const EYE_LX: i32 = 144;
const EYE_RX: i32 = 212;
const EYE_Y: u8 = 120;

fn build_skull(scream: bool) -> c64_host::canvas::C64BitmapFrame {
    let mut rng = Rng::new(if scream { 667 } else { 666 });
    let mut s = HiresSurface::new(0x0C);
    let (cx, cy) = (160, 96);
    let (rx, ry) = if scream { (86.0, 92.0) } else { (64.0, 82.0) };
    for y in (cy - ry as i32).max(0)..=(cy + ry as i32).min(199) {
        for x in (cx - rx as i32).max(0)..=(cx + rx as i32).min(319) {
            let d = (((x - cx) as f64) / rx).powi(2) + (((y - cy) as f64) / ry).powi(2);
            if d <= 1.0 {
                let edge = (1.0 - d).powf(0.7);
                let dens = if scream { 0.95 } else { 0.82 };
                if edge * dens + rng.next_f64() * 0.42 > 0.52 {
                    s.pset(x, y, true);
                }
            }
        }
    }
    let (erx, ery) = if scream { (17, 16) } else { (14, 12) };
    s.fill_ellipse(cx - 34, cy - 22, erx, ery, false);
    s.fill_ellipse(cx + 34, cy - 22, erx, ery, false);
    s.fill_ellipse(cx, cy + 8, 8, 9, false);
    if scream {
        s.fill_ellipse(cx, cy + 52, 42, 30, false);
        for tx in (cx - 32..=cx + 32).step_by(8) {
            s.fill_rect(tx - 2, cy + 28, tx + 2, cy + 40, true);
            s.fill_rect(tx - 2, cy + 68, tx + 2, cy + 78, true);
        }
        for rx_c in [cx - 38, cx - 28, cx + 28, cx + 38] {
            s.fill_rect(rx_c, cy - 6, rx_c + 1, (cy + 34).min(199), true);
        }
    } else {
        s.fill_ellipse(cx, cy + 44, 34, 11, false);
        for tx in (cx - 26..=cx + 26).step_by(7) {
            s.fill_rect(tx - 2, cy + 38, tx + 2, cy + 46, true);
        }
    }
    for r in 0..25 {
        for c in 0..40 {
            let fg = if scream {
                if r >= 12 || c < 11 || c > 28 || r == 5 || r == 8 || r == 14 { 0x2 } else { 0x1 }
            } else if r < 4 || r > 20 || c < 11 || c > 28 { 0xB } else if (12..=19).contains(&r) && (15..=24).contains(&c) { 0xF } else { 0xC };
            s.set_cell(c, r, fg);
        }
    }
    s.to_frame()
}

fn horror_sid(f1: f64, f2: f64, noise: f64, vol: u8, cutoff: u16, ntsc: bool) -> [u8; 25] {
    let clk = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
    let f2s = |h: f64| (h * 16_777_216.0 / clk) as u16;
    let mut r = [0u8; 25];
    let s1 = f2s(f1); let s2 = f2s(f2);
    r[0] = s1 as u8; r[1] = (s1 >> 8) as u8; r[4] = 0x21; r[5] = 0x09; r[6] = 0xF9;
    r[7] = s2 as u8; r[8] = (s2 >> 8) as u8; r[11] = 0x21; r[12] = 0x09; r[13] = 0xF9;
    if noise > 0.0 {
        let sn = f2s(noise);
        r[14] = sn as u8; r[15] = (sn >> 8) as u8; r[18] = 0x81; r[19] = 0x04; r[20] = 0xF6;
    }
    let co = cutoff.min(0x7FF);
    r[21] = (co & 7) as u8; r[22] = (co >> 3) as u8; r[23] = 0x77; r[24] = 0x10 | (vol & 0x0F);
    r
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "192.168.1.64".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let hold = has_flag(&args, "--hold");
    let no_sound = has_flag(&args, "--no-sound");
    let hz = if ntsc { 60 } else { 50 };
    let dt = Duration::from_secs_f64(1.0 / hz as f64);

    let eye = pack_sprite(&[
        "...######...", ".##########.", "#####..#####", "#####..#####",
        "#####..#####", "#####..#####", ".##########.", "...######...",
    ]);
    let mut session = C64Session::connect(&host, port, 6400, dry_run, !hold).unwrap().with_ntsc(ntsc);
    session.clear_raster();
    session.clear_sprites();
    session.mute_sid();
    // Silent preload (no trailing FLIP) into both banks!
    session.send_bitmap(&build_skull(true), 1, false, false);
    session.send_bitmap(&build_skull(false), 0, false, false);
    let mut buf = [0u8; 256];
    for base in [0x4000u16, 0x8000] {
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        w.mem_write(base + EYE_OFFSET, &eye).unwrap();
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
    }
    let seq = session.next_seq();
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    w.mem_write(0xD020, &[0]).unwrap().flip(1, 0x08, 0x08, 0x3B).unwrap();
    let pkt = w.as_bytes().to_vec();
    let _ = session.send_raw(&pkt);

    let mut rng = Rng::new(1337);
    let total = (16.0 * hz as f64) as usize;
    let t0 = Instant::now();
    println!("[c64-horror] Running 16s sequence ({hz} Hz) -> {host}:{port}");
    for f in 0..total {
        let t = f as f64 / hz as f64;
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        if t < 4.5 {
            let beat = 0.5 + 0.5 * (t * 2.2 * std::f64::consts::PI).sin();
            if !no_sound { let _ = w.sid_frame(&horror_sid(55.0, 77.78, 180.0 + 80.0 * beat, 12, (180.0 + 220.0 * t / 4.5) as u16, ntsc)); }
            let ox = (6.0 * (t * 1.1).sin()) as i32;
            let ec = if beat < 0.7 { 2 } else { 10 };
            let _ = w.sprite_list(&[
                C64SpriteEntry { x_lo: (EYE_LX + ox) as u8, y: EYE_Y, ptr: EYE_PTR, color: ec, flags: 0 },
                C64SpriteEntry { x_lo: (EYE_RX + ox) as u8, y: EYE_Y, ptr: EYE_PTR, color: ec, flags: 0 },
            ]);
        } else if t < 7.8 {
            let p = (t - 4.5) / 3.3;
            let f1 = 55.0 + 38.0 * p;
            if !no_sound { let _ = w.sid_frame(&horror_sid(f1, f1 * 1.05946, 420.0 + 1200.0 * p, 14, (350.0 + 1200.0 * p) as u16, ntsc)); }
            let fl = if p > 0.55 { 0x0C } else { 0 };
            let _ = w.sprite_list(&[
                C64SpriteEntry { x_lo: (EYE_LX + rng.range_i32(-2, 2)) as u8, y: EYE_Y, ptr: EYE_PTR, color: if f % 6 < 4 { 2 } else { 1 }, flags: fl },
                C64SpriteEntry { x_lo: (EYE_RX + rng.range_i32(-2, 2)) as u8, y: EYE_Y, ptr: EYE_PTR, color: if f % 6 < 4 { 2 } else { 1 }, flags: fl },
            ]);
            let _ = w.flip(if f % 40 == 0 { 2 } else { 1 }, 0x08, 0x08, 0x3B);
        } else if t < 11.2 {
            let bank = if f % 4 < 3 { 2 } else { 1 };
            let _ = w.flip(bank, 0x08, 0x08 + (rng.next_u64() % 8) as u8, 0x3B);
            if !no_sound {
                let sf = 932.0 + 420.0 * (f as f64 * 0.9).sin();
                let _ = w.sid_frame(&horror_sid(sf, sf * 1.414, 3800.0, 15, 2047, ntsc));
            }
            let splits: Vec<C64RasterEntry> = [64u8, 96, 128, 160, 192, 224].iter().map(|&gy| {
                C64RasterEntry { line: gy, reg_lo: 0x20, val: if (f + gy as usize) % 3 == 0 { 2 } else { 0 } }
            }).chain(std::iter::once(C64RasterEntry { line: 240, reg_lo: 0x20, val: 0 })).collect();
            let _ = w.raster_list(&splits);
            let _ = w.sprite_list(&[
                C64SpriteEntry { x_lo: (EYE_LX - 6 + rng.range_i32(-4, 4)) as u8, y: EYE_Y - 4, ptr: EYE_PTR, color: if f % 2 == 0 { 1 } else { 2 }, flags: 0x0C },
                C64SpriteEntry { x_lo: (EYE_RX - 6 + rng.range_i32(-4, 4)) as u8, y: EYE_Y - 4, ptr: EYE_PTR, color: if f % 2 == 0 { 1 } else { 2 }, flags: 0x0C },
            ]);
        } else {
            if f == (11.2 * hz as f64) as usize {
                let _ = w.raster_list(&[]).and_then(|w| w.flip(1, 0x08, 0x08, 0x3B));
                if !no_sound { let _ = w.sid_frame(&horror_sid(41.2, 43.6, 0.0, 6, 120, ntsc)); }
            }
            if (13.0..13.16).contains(&t) || t >= 14.8 {
                let _ = w.sprite_list(&[]);
            }
        }
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        if dry_run && f >= 8 { break; }
        if !dry_run {
            let target = Duration::from_secs_f64((f + 1) as f64 / hz as f64);
            if let Some(rem) = target.checked_sub(t0.elapsed()) {
                std::thread::sleep(rem);
            } else {
                let _ = dt;
            }
        }
    }
    session.mute_sid();
    session.clear_raster();
}
