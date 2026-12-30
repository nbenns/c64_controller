//! Rust equivalent of `host/python/science.py` — 4-mode 60 fps science & math visualizer.

use std::time::{Duration, Instant};

use c64_host::hires::{pack_sprite, HiresSurface};
use c64_host::{
    has_flag, parse_flag_value, C64RasterEntry, C64Session, C64SpriteEntry, PacketWriter,
    C64_JOY_FIRE, C64_SPR_FLAG_DBL_X, C64_SPR_FLAG_DBL_Y, SID_CLOCK_NTSC, SID_CLOCK_PAL,
};

const SPR_ADDR: u16 = 0x4400;
const SPR_LG: u8 = 0x10;
const SPR_SM: u8 = 0x11;
const SPR_SUN: u8 = 0x12;
const SPR_PHOTON: u8 = 0x13;
const MODES: [&str; 4] = ["lissajous", "lorenz", "bohr", "solar"];

fn build_backdrop(mode: &str) -> c64_host::canvas::C64BitmapFrame {
    let mut s = HiresSurface::new(0x06);
    s.rect(4, 14, 315, 184, true);
    let (title, eq_l, eq_r, acc) = match mode {
        "lissajous" => ("LISSAJOUS HARMONIC SCOPE", "X=SIN(AT+D)  Y=SIN(BT)", "CH:3:2", 0x3),
        "lorenz" => ("LORENZ STRANGE ATTRACTOR", "S=10  R=28  B=8/3", "DX=0.001", 0xD),
        "bohr" => ("QUANTUM ATOMIC ORBITALS", "E=-13.6/N^2 EV", "H-ATOM", 0xE),
        _ => ("KEPLERIAN SOLAR ORRERY", "T^2 PROPORTIONAL A^3", "SOL-SYS", 0x7),
    };
    s.text_3x5(title, 8, 4, true);
    s.text_3x5(eq_l, 8, 190, true);
    s.text_3x5(eq_r, 312 - eq_r.len() as i32 * 4, 190, true);
    s.set_row_cells(0, 0, 39, acc);
    s.set_row_cells(23, 0, 39, 0xE);
    s.set_row_cells(24, 0, 39, 0xE);
    match mode {
        "lissajous" => {
            s.line(160, 18, 160, 180, true);
            s.line(12, 99, 308, 99, true);
        }
        "lorenz" => {
            let (mut x, mut y, mut z) = (0.1f64, 0.0, 0.0);
            for i in 0..2400 {
                let dx = 10.0 * (y - x);
                let dy = x * (28.0 - z) - y;
                let dz = x * y - (8.0 / 3.0) * z;
                x += dx * 0.008; y += dy * 0.008; z += dz * 0.008;
                if i > 120 && i % 2 == 0 { s.pset((160.0 + x * 5.8) as i32, (174.0 - z * 3.0) as i32, true); }
            }
            s.set_cells(160, 16, 319, 183, 0x4);
        }
        "bohr" => {
            for (rx, ry, tilt) in [(34.0, 18.0, 0.0f64), (62.0, 28.0, 0.45), (92.0, 34.0, -0.45), (126.0, 46.0, 0.15)] {
                let (ct, st) = (tilt.cos(), tilt.sin());
                for d in (0..360).step_by(6) {
                    let r = (d as f64).to_radians();
                    let (px, py) = (rx * r.cos(), ry * r.sin());
                    s.pset((160.0 + px * ct - py * st) as i32, (99.0 + px * st + py * ct) as i32, true);
                }
            }
            s.set_cells(144, 80, 175, 119, 0x7);
        }
        _ => {
            for (rx, ry) in [(28, 17), (48, 29), (72, 42), (98, 56), (128, 69)] { s.ellipse(160, 99, rx, ry, true); }
            s.set_cells(8, 16, 311, 183, 0xB);
        }
    }
    s.to_frame()
}

fn rk4(x: f64, y: f64, z: f64, dt: f64) -> (f64, f64, f64) {
    let d = |a: f64, b: f64, c: f64| (10.0 * (b - a), a * (28.0 - c) - b, a * b - (8.0 / 3.0) * c);
    let k1 = d(x, y, z);
    let k2 = d(x + 0.5 * dt * k1.0, y + 0.5 * dt * k1.1, z + 0.5 * dt * k1.2);
    let k3 = d(x + 0.5 * dt * k2.0, y + 0.5 * dt * k2.1, z + 0.5 * dt * k2.2);
    let k4 = d(x + dt * k3.0, y + dt * k3.1, z + dt * k3.2);
    (
        x + dt / 6.0 * (k1.0 + 2.0 * k2.0 + 2.0 * k3.0 + k4.0),
        y + dt / 6.0 * (k1.1 + 2.0 * k2.1 + 2.0 * k3.1 + k4.1),
        z + dt / 6.0 * (k1.2 + 2.0 * k2.2 + 2.0 * k3.2 + k4.2),
    )
}

fn spr(out: &mut Vec<C64SpriteEntry>, x: f64, y: f64, ptr: u8, color: u8, flags: u8, half: i32) {
    let sx = (x.round() as i32 + 24 - half).clamp(0, 344);
    let sy = (y.round() as i32 + 50 - half).clamp(48, 232) as u8;
    out.push(C64SpriteEntry { x_lo: sx as u8, y: sy, ptr, color, flags: flags | if sx >= 256 { 1 } else { 0 } });
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "192.168.1.64".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let no_sound = has_flag(&args, "--no-sound");
    let mode_arg = parse_flag_value(&args, "--mode").unwrap_or_else(|| "all".into());
    let seconds: f64 = parse_flag_value(&args, "--seconds").and_then(|v| v.parse().ok()).unwrap_or(12.0);
    let hz = if ntsc { 60 } else { 50 };
    let clk = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
    let f2s = |h: f64| (h * 16_777_216.0 / clk) as u16;

    let mut session = C64Session::connect(&host, port, 6400, dry_run, true).unwrap().with_ntsc(ntsc);
    session.enable_input(&host, port, 3);
    let mut buf = [0u8; 256];
    let shapes = [
        pack_sprite(&["..###..", ".#####.", "#######", "#######", "#######", ".#####.", "..###.."]),
        pack_sprite(&[".##.", "####", "####", ".##."]),
        pack_sprite(&["...###...", ".#######.", "#########", "#########", "#########", ".#######.", "...###..."]),
        pack_sprite(&["...#...", "..###..", ".#####.", "###.###", ".#####.", "..###..", "...#..."]),
    ];
    for (i, sh) in shapes.iter().enumerate() {
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.mem_write(SPR_ADDR + (i * 64) as u16, sh);
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
    }

    let mut mi = MODES.iter().position(|&m| m == mode_arg).unwrap_or(0);
    session.send_bitmap(&build_backdrop(MODES[mi]), 0, true, true);
    let mut l1 = (0.100f64, 0.0, 0.0);
    let mut l2 = (0.101f64, 0.0, 0.0);
    let (mut t1, mut t2) = (Vec::new(), Vec::new());
    let mut prev_btn = false;
    let mut f = 0usize;
    let mut scene_t0 = Instant::now();
    let t0 = Instant::now();

    println!("[c64-science] Now showing: {} (SPACE/Fire = next)", MODES[mi].to_uppercase());
    loop {
        if let Some(st) = session.poll_input() {
            let btn = (st.joy2 | st.joy1) & C64_JOY_FIRE != 0 || st.keys[7] & 0x10 != 0;
            if btn && !prev_btn {
                mi = (mi + 1) % MODES.len();
                session.send_bitmap(&build_backdrop(MODES[mi]), 0, true, true);
                l1 = (0.100, 0.0, 0.0); l2 = (0.101, 0.0, 0.0); t1.clear(); t2.clear();
                scene_t0 = Instant::now();
            }
            prev_btn = btn;
        }
        if mode_arg == "all" && !dry_run && scene_t0.elapsed().as_secs_f64() >= seconds {
            mi = (mi + 1) % MODES.len();
            session.send_bitmap(&build_backdrop(MODES[mi]), 0, true, true);
            l1 = (0.100, 0.0, 0.0); l2 = (0.101, 0.0, 0.0); t1.clear(); t2.clear();
            scene_t0 = Instant::now();
        }
        let mut sprites = Vec::with_capacity(18);
        let mut sid = [0u8; 25];
        match MODES[mi] {
            "lissajous" => {
                let (a, b) = [(3.0, 2.0), (4.0, 3.0), (5.0, 4.0)][(f / 360) % 3];
                let delta = f as f64 * 0.015;
                for i in 0..16 {
                    let t = (f as f64 - i as f64 * 1.4) * 0.085;
                    spr(&mut sprites, 160.0 + 122.0 * (a * t + delta).sin(), 99.0 + 68.0 * (b * t).sin(), if i == 0 { SPR_LG } else { SPR_SM }, if i == 0 { 1 } else if i < 6 { 3 } else { 14 }, 0, 2);
                }
                let (s1, s2) = (f2s(55.0 * a), f2s(55.0 * b));
                sid[0] = s1 as u8; sid[1] = (s1 >> 8) as u8; sid[4] = 0x11; sid[5] = 0x05; sid[6] = 0x86;
                sid[7] = s2 as u8; sid[8] = (s2 >> 8) as u8; sid[11] = 0x11; sid[12] = 0x05; sid[13] = 0x86; sid[24] = 0x0B;
            }
            "lorenz" => {
                l1 = rk4(l1.0, l1.1, l1.2, 0.014);
                l2 = rk4(l2.0, l2.1, l2.2, 0.014);
                t1.push((160.0 + l1.0 * 5.8, 174.0 - l1.2 * 3.0));
                t2.push((160.0 + l2.0 * 5.8, 174.0 - l2.2 * 3.0));
                if t1.len() > 16 { t1.remove(0); }
                if t2.len() > 16 { t2.remove(0); }
                for (i, &(x, y)) in t1.iter().step_by(2).enumerate() { spr(&mut sprites, x, y, SPR_SM, if i >= 7 { 1 } else { 3 }, 0, 2); }
                for (i, &(x, y)) in t2.iter().step_by(2).enumerate() { spr(&mut sprites, x, y, SPR_SM, if i >= 7 { 1 } else { 7 }, 0, 2); }
                let s1 = f2s((220.0 + l1.0 * 7.5).max(80.0));
                sid[0] = s1 as u8; sid[1] = (s1 >> 8) as u8; sid[4] = 0x11; sid[5] = 0x08; sid[6] = 0x76; sid[24] = 0x0A;
            }
            "bohr" => {
                spr(&mut sprites, 160.0, 99.0, SPR_SUN, if f & 8 != 0 { 7 } else { 2 }, 0, 5);
                for (rx, ry, tilt, spd, n, col) in [(34.0, 18.0, 0.0f64, 0.095, 2, 14), (62.0, 28.0, 0.45, -0.062, 3, 3), (92.0, 34.0, -0.45, 0.044, 4, 13)] {
                    let (ct, st) = (tilt.cos(), tilt.sin());
                    for k in 0..n {
                        let a = f as f64 * spd + k as f64 * std::f64::consts::TAU / n as f64;
                        let (px, py) = (rx * a.cos(), ry * a.sin());
                        spr(&mut sprites, 160.0 + px * ct - py * st, 99.0 + px * st + py * ct, SPR_LG, col, 0, 3);
                    }
                }
                let pf = f % 90;
                if pf < 45 {
                    let a = (f / 90) as f64 * 1.37;
                    spr(&mut sprites, 160.0 + pf as f64 * 3.1 * a.cos(), 99.0 + pf as f64 * 1.8 * a.sin(), SPR_PHOTON, 1, 0, 3);
                }
            }
            _ => {
                spr(&mut sprites, 160.0, 99.0, SPR_SUN, if f & 8 != 0 { 7 } else { 8 }, C64_SPR_FLAG_DBL_X | C64_SPR_FLAG_DBL_Y, 10);
                for (rx, ry, spd, col) in [(28.0, 17.0, 0.095, 15), (48.0, 29.0, 0.062, 8), (72.0, 42.0, 0.044, 14), (98.0, 56.0, 0.030, 2), (128.0, 69.0, 0.018, 7)] {
                    let a = f as f64 * spd;
                    spr(&mut sprites, 160.0 + rx * a.cos(), 99.0 + ry * a.sin(), SPR_LG, col, 0, 3);
                }
                let ca = f as f64 * 0.055;
                spr(&mut sprites, 178.0 + 118.0 * ca.cos(), 99.0 + 52.0 * ca.sin(), SPR_PHOTON, 1, 0, 3);
            }
        }
        sprites.sort_by_key(|s| s.y);
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        if !no_sound { let _ = w.sid_frame(&sid); }
        let _ = w.raster_list(&[C64RasterEntry { line: 52, reg_lo: 0x20, val: 6 }, C64RasterEntry { line: 242, reg_lo: 0x20, val: 0 }])
            .and_then(|w| w.sprite_list(&sprites[..sprites.len().min(18)]));
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        f += 1;
        if dry_run && f >= 8 { break; }
        if !dry_run {
            let target = Duration::from_secs_f64(f as f64 / hz as f64);
            if let Some(rem) = target.checked_sub(t0.elapsed()) { std::thread::sleep(rem); }
        }
    }
    session.disable_input();
}
