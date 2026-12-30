//! Rust equivalent of `host/python/cyberpunk.py` — NEO-TOKYO 2084 neon synthwave demo.

use std::time::{Duration, Instant};

use c64_host::hires::{pack_sprite, HiresSurface, Rng};
use c64_host::{
    has_flag, parse_flag_value, C64RasterEntry, C64Session, C64SpriteEntry, PacketWriter,
    SID_CLOCK_NTSC, SID_CLOCK_PAL,
};

const CAR_ADDR: u16 = 0x7F80;
const CAR_PTR: u8 = ((CAR_ADDR - 0x4000) / 64) as u8;

fn build_city() -> c64_host::canvas::C64BitmapFrame {
    let mut rng = Rng::new(2084);
    let mut s = HiresSurface::new(0x04);
    for _ in 0..90 {
        let rx = rng.range_i32(0, 319);
        let ry = rng.range_i32(8, 120);
        s.line(rx, ry, rx - 1, ry + rng.range_i32(2, 5), true);
    }
    s.set_cells(0, 0, 319, 120, 0x6);
    s.fill_ellipse(160, 86, 44, 44, true);
    for (sy, sh) in [(64, 1), (72, 2), (80, 2), (88, 3), (96, 4), (104, 4), (112, 5), (120, 5)] {
        s.fill_rect(114, sy, 206, sy + sh, false);
    }
    s.set_cells(116, 42, 204, 71, 0x7);
    s.set_cells(116, 72, 204, 103, 0x8);
    s.set_cells(116, 104, 204, 132, 0xA);
    s.text_3x5("NEO-TOKYO 2084", 8, 4, true); s.set_row_cells(0, 0, 12, 0x3);
    s.text_3x5("NETLINK ACTIVE", 254, 4, true); s.set_row_cells(0, 31, 39, 0xA);

    for (x0, x1, ty, col, spire, sign) in [
        (0, 31, 68, 0x4u8, false, Some("NET")),
        (32, 55, 96, 0xE, true, None),
        (56, 87, 46, 0xA, true, Some("TYR")),
        (88, 111, 106, 0x3, false, None),
        (112, 135, 82, 0x4, true, None),
        (136, 151, 118, 0xE, false, None),
        (168, 183, 112, 0xA, false, None),
        (184, 215, 58, 0x3, true, Some("CYB")),
        (216, 239, 90, 0x4, false, None),
        (240, 271, 38, 0xE, true, Some("NEO")),
        (272, 295, 76, 0xA, true, None),
        (296, 319, 98, 0x3, false, Some("84")),
    ] {
        s.fill_rect(x0, ty, x1, 144, false);
        s.rect(x0, ty, x1, 144, true);
        s.line(x0 + 1, ty, x0 + 1, 144, true);
        s.set_cells(x0, ty, x1, 143, col);
        let mx = (x0 + x1) / 2;
        if spire {
            s.line(mx, ty - 22, mx, ty, true);
            s.set_cells(mx - 4, ty - 24, mx + 4, ty, col);
        }
        for wy in (ty + 10..138).step_by(5) {
            for wx in (x0 + 4..x1 - 4).step_by(4) {
                if rng.next_f64() < 0.52 { s.fill_rect(wx, wy, wx + 2, wy + 2, true); }
            }
        }
        if let Some(txt) = sign {
            let sw = txt.len() as i32 * 4 + 2;
            s.fill_rect(mx - sw / 2, ty + 3, mx + sw / 2, ty + 11, false);
            s.rect(mx - sw / 2, ty + 3, mx + sw / 2, ty + 11, true);
            s.text_3x5(txt, mx - sw / 2 + 2, ty + 5, true);
            s.set_cells(mx - sw / 2, ty, mx + sw / 2, ty + 15, 0x7);
        }
    }
    s.fill_rect(0, 144, 319, 199, false);
    for gy in [144, 149, 156, 165, 176, 189, 199] { s.line(0, gy, 319, gy, true); }
    for bx in [-220, -120, -40, 20, 72, 118, 160, 202, 248, 300, 360, 440, 540] { s.line(160, 144, bx, 199, true); }
    s.set_row_cells(18, 0, 39, 0x3); s.set_row_cells(19, 0, 39, 0xE);
    s.set_row_cells(20, 0, 39, 0x4); s.set_row_cells(21, 0, 39, 0x4);
    s.set_row_cells(22, 0, 39, 0xA); s.set_row_cells(23, 0, 39, 0xA);
    s.set_row_cells(24, 0, 39, 0x2);
    s.to_frame()
}

fn cyber_sid(frame: usize, ntsc: bool) -> [u8; 25] {
    let clk = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
    let f2s = |h: f64| (h * 16_777_216.0 / clk) as u16;
    let step = frame / 7;
    let sub = frame % 7;
    let mut r = [0u8; 25];
    let roots = [65.41, 65.41, 65.41, 65.41, 51.91, 51.91, 58.27, 49.00];
    let bs = f2s(roots[(step / 4) % roots.len()] * if step % 2 == 1 { 2.0 } else { 1.0 });
    r[0] = bs as u8; r[1] = (bs >> 8) as u8; r[4] = if sub < 5 { 0x21 } else { 0x20 }; r[5] = 0x05; r[6] = 0xA4;
    let arp = [261.63, 311.13, 392.00, 466.16, 587.33, 466.16, 392.00, 311.13];
    let as_ = f2s(arp[step % arp.len()]);
    let pw = (2048.0 + 1100.0 * (frame as f64 * 0.06).sin()) as u16;
    r[7] = as_ as u8; r[8] = (as_ >> 8) as u8; r[9] = pw as u8; r[10] = (pw >> 8) as u8;
    r[11] = if sub < 4 { 0x41 } else { 0x40 }; r[12] = 0x07; r[13] = 0x86;
    let beat = step % 8;
    if (beat == 0 || beat == 4) && sub < 2 {
        let ns = f2s(110.0); r[14] = ns as u8; r[15] = (ns >> 8) as u8; r[18] = 0x81; r[19] = 0x01; r[20] = 0x62;
    } else if (beat == 2 || beat == 6) && sub < 3 {
        let ns = f2s(2400.0); r[14] = ns as u8; r[15] = (ns >> 8) as u8; r[18] = 0x81; r[19] = 0x02; r[20] = 0x54;
    }
    let co = (420.0 + 750.0 * (0.5 + 0.5 * (frame as f64 * 0.035).sin())) as u16 & 0x7FF;
    r[21] = (co & 7) as u8; r[22] = (co >> 3) as u8; r[23] = 0x53; r[24] = 0x1F;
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
    let dur: f64 = parse_flag_value(&args, "--duration").and_then(|v| v.parse().ok()).unwrap_or(18.0);
    let hz = if ntsc { 60 } else { 50 };

    let mut session = C64Session::connect(&host, port, 6400, dry_run, !hold).unwrap().with_ntsc(ntsc);
    session.send_bitmap(&build_city(), 0, true, true);
    let car = pack_sprite(&["...########.....", ".############...", "################", "..##.######.##..", "......####......"]);
    let mut buf = [0u8; 256];
    let seq = session.next_seq();
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    let _ = w.mem_write(CAR_ADDR, &car);
    let pkt = w.as_bytes().to_vec();
    let _ = session.send_raw(&pkt);

    let lanes: [(i32, f64, u8, f64); 6] = [
        (74, 1.4, 2, 10.0), (90, -1.9, 3, 140.0), (112, 2.5, 7, 210.0),
        (132, -2.8, 10, 65.0), (150, 3.2, 1, 290.0), (168, -3.6, 14, 180.0),
    ];
    let t0 = Instant::now();
    let mut f = 0usize;
    println!("[c64-cyberpunk] NEO-TOKYO 2084 ({hz} Hz) -> {host}:{port}");
    while dur <= 0.0 || t0.elapsed().as_secs_f64() < dur {
        let by = (140.0 + 48.0 * (f as f64 * 0.04).sin()) as u8;
        let splits = [
            C64RasterEntry { line: by, reg_lo: 0x20, val: 6 },
            C64RasterEntry { line: by + 6, reg_lo: 0x20, val: 4 },
            C64RasterEntry { line: by + 12, reg_lo: 0x20, val: 10 },
            C64RasterEntry { line: by + 18, reg_lo: 0x20, val: 3 },
            C64RasterEntry { line: by + 24, reg_lo: 0x20, val: 10 },
            C64RasterEntry { line: by + 30, reg_lo: 0x20, val: 4 },
            C64RasterEntry { line: by + 36, reg_lo: 0x20, val: 6 },
            C64RasterEntry { line: by + 42, reg_lo: 0x20, val: 0 },
        ];
        let mut sprites: Vec<C64SpriteEntry> = lanes.iter().map(|&(yb, spd, col, ph)| {
            let x = (ph + f as f64 * spd).rem_euclid(360.0) as i32 - 20;
            let sx = (x + 24).clamp(0, 511);
            C64SpriteEntry { x_lo: sx as u8, y: yb as u8, ptr: CAR_PTR, color: col, flags: if sx >= 256 { 1 } else { 0 } }
        }).collect();
        sprites.sort_by_key(|s| s.y);
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        if !no_sound { let _ = w.sid_frame(&cyber_sid(f, ntsc)); }
        let _ = w.raster_list(&splits).and_then(|w| w.sprite_list(&sprites));
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        f += 1;
        if dry_run && f >= 5 { break; }
        if !dry_run {
            let target = Duration::from_secs_f64(f as f64 / hz as f64);
            if let Some(rem) = target.checked_sub(t0.elapsed()) { std::thread::sleep(rem); }
        }
    }
    session.mute_sid();
    session.clear_raster();
}
