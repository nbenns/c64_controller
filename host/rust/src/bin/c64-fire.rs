//! Rust equivalent of `host/python/fire.py` — Denthor/Asphyxia #19 (`--res low|high`).

use std::time::{Duration, Instant};

use c64_host::generators::{build_shade_charset, SHADE_QUAD_PATTERNS};
use c64_host::hires::Rng;
use c64_host::{
    has_flag, parse_flag_value, C64Session, PacketWriter, C64_JOY_DOWN, C64_JOY_FIRE, C64_JOY_LEFT,
    C64_JOY_RIGHT, C64_JOY_UP, SID_CLOCK_NTSC, SID_CLOCK_PAL,
};

const SCR_A: u16 = 0x3000;
const SCR_B: u16 = 0x3400;
const D018_ROM: u8 = 0xC4;
const D018_SHADE_A: u8 = 0xCE;
const D018_SHADE_B: u8 = 0xDE;
const CHARSET_ADDR: u16 = 0x3800;
const COLOR_RAM_ADDR: u16 = 0xD800;

const PALETTES: [(&str, [u8; 16]); 5] = [
    ("denthor", [0, 0, 6, 6, 2, 2, 2, 8, 8, 8, 7, 7, 7, 1, 1, 1]),
    ("fire",    [0, 0, 0, 9, 9, 2, 2, 2, 8, 8, 8, 7, 7, 7, 1, 1]),
    ("plasma",  [0, 0, 6, 6, 6, 14, 14, 14, 3, 3, 3, 13, 13, 1, 1, 1]),
    ("arcane",  [0, 0, 6, 4, 4, 4, 10, 10, 10, 7, 7, 7, 1, 1, 1, 1]),
    ("venom",   [0, 0, 11, 5, 5, 5, 13, 13, 13, 7, 7, 7, 1, 1, 1, 1]),
];

fn highres_colors(lut: &[u8; 16]) -> [u8; 1000] {
    let mut out = [0u8; 1000];
    for r in 0..25 {
        let idx = (2 + (r * 13) / 24).clamp(2, 15);
        out[r * 40..(r + 1) * 40].fill(lut[idx]);
    }
    out
}

fn step_fire(grid: &mut [u8], w: usize, h: usize, cooling: u16, rng: &mut Rng, intensity: i32, wind: i32) {
    let sim_h = h + 2;
    let r1_s = (sim_h - 2) * w;
    let r2_s = (sim_h - 1) * w;
    let hot_prob = 0.58 * (intensity as f64 / 15.0);
    for x in 0..w {
        let edge = ((x as f64 - (w - 1) as f64 * 0.5).abs() / (w as f64 * 0.5)).powi(3);
        let p = hot_prob * (1.0 - 0.35 * edge);
        grid[r1_s + x] = if rng.next_f64() < p { rng.range_i32(200, 255) as u8 } else { rng.range_i32(0, 24) as u8 };
        grid[r2_s + x] = if rng.next_f64() < p { rng.range_i32(200, 255) as u8 } else { rng.range_i32(0, 24) as u8 };
    }
    for y in 0..(sim_h - 2) {
        let row = y * w;
        let r1 = (y + 1) * w;
        let r2 = (y + 2) * w;
        for x in 0..w {
            let xl = (x as i32 - 1 - wind).rem_euclid(w as i32) as usize;
            let xc = (x as i32 - wind).rem_euclid(w as i32) as usize;
            let xr = (x as i32 + 1 - wind).rem_euclid(w as i32) as usize;
            let avg = (grid[r1 + xl] as u16 + grid[r1 + xc] as u16 + grid[r1 + xr] as u16 + grid[r2 + xc] as u16) >> 2;
            grid[row + x] = avg.saturating_sub(cooling) as u8;
        }
    }
}

fn shade_screen(grid: &[u8], lut: &[u8; 16]) -> ([u8; 1000], [u8; 1000]) {
    let q = |v: u8| if v < 36 { 0u8 } else if v < 84 { 1 } else if v < 140 { 2 } else { 3 };
    let mut scr = [0u8; 1000];
    let mut col = [0u8; 1000];
    for cy in 0..25 {
        let r0 = cy * 2 * 80;
        let r1 = r0 + 80;
        for cx in 0..40 {
            let x = cx * 2;
            let (a, b, c, d) = (grid[r0 + x], grid[r0 + x + 1], grid[r1 + x], grid[r1 + x + 1]);
            let idx = cy * 40 + cx;
            scr[idx] = (q(a) << 6) | (q(b) << 4) | (q(c) << 2) | q(d);
            let avg = (a as u16 + b as u16 + c as u16 + d as u16) >> 2;
            col[idx] = lut[(avg >> 4).min(15) as usize];
        }
    }
    (scr, col)
}

fn crackle_sid(rng: &mut Rng, ntsc: bool, intensity: i32) -> [u8; 25] {
    let clk = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
    let f2s = |h: f64| (h * 16_777_216.0 / clk) as u16;
    let mut r = [0u8; 25];
    let rum = f2s(95.0 + rng.next_f64() * 45.0);
    r[0] = rum as u8; r[1] = (rum >> 8) as u8; r[4] = 0x81; r[5] = 0x0A; r[6] = 0x8A;
    if rng.next_f64() < 0.14 * (intensity as f64 / 15.0) {
        let pop = f2s(1800.0 + rng.next_f64() * 2600.0);
        r[14] = pop as u8; r[15] = (pop >> 8) as u8; r[18] = 0x81; r[19] = 0x00; r[20] = 0x21;
    }
    let co = (160.0 + 110.0 * (intensity as f64 / 15.0)) as u16 & 0x7FF;
    r[21] = (co & 7) as u8; r[22] = (co >> 3) as u8; r[23] = 0x21; r[24] = 0x10 | (4 + intensity as u8 / 2).min(15);
    r
}

fn main() {
    let _ = SHADE_QUAD_PATTERNS;
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "192.168.1.64".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let no_sound = has_flag(&args, "--no-sound");
    let high = parse_flag_value(&args, "--res").as_deref() == Some("high");
    let dur: f64 = parse_flag_value(&args, "--duration").and_then(|v| v.parse().ok()).unwrap_or(0.0);
    let pal_name = parse_flag_value(&args, "--palette").unwrap_or_else(|| "denthor".into());
    let mut pi = PALETTES.iter().position(|(n, _)| *n == pal_name).unwrap_or(0);

    let (w, h, cooling) = if high { (80usize, 50usize, 3u16) } else { (40, 25, 5) };
    let mut grid = vec![0u8; w * (h + 2)];
    let mut rng = Rng::new(1994);
    let (mut intensity, mut wind) = (15i32, 0i32);
    for _ in 0..(if high { 70 } else { 45 }) { step_fire(&mut grid, w, h, cooling, &mut rng, intensity, wind); }

    let mut session = C64Session::connect(&host, port, 6400, dry_run, true).unwrap().with_ntsc(ntsc);
    session.enable_input(&host, port, 3);
    let mut buf = [0u8; 1400];
    if high {
        let cs = build_shade_charset();
        for (off, chunk) in [(0u16, &cs[..1024]), (1024, &cs[1024..])] {
            let seq = session.next_seq();
            let mut wr = PacketWriter::new(&mut buf, seq).unwrap();
            let _ = wr.mem_auto(CHARSET_ADDR + off, chunk);
            let pkt = wr.as_bytes().to_vec();
            let _ = session.send_raw(&pkt);
            if !dry_run { std::thread::sleep(Duration::from_millis(60)); }
        }
        let seq = session.next_seq();
        let mut wr = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = wr.mem_rle(SCR_A, &[0u8; 1000])
            .and_then(|wr| wr.mem_rle(SCR_B, &[0u8; 1000]))
            .and_then(|wr| wr.mem_rle(COLOR_RAM_ADDR, &highres_colors(&PALETTES[pi].1)))
            .and_then(|wr| wr.mem_write(0xD021, &[0]))
            .and_then(|wr| wr.mem_write(0xD020, &[0]))
            .and_then(|wr| wr.flip(0, D018_SHADE_A, 0x08, 0x1B));
        let pkt = wr.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
    } else {
        let seq = session.next_seq();
        let mut wr = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = wr.mem_rle(SCR_A, &[0xA0u8; 1000])
            .and_then(|wr| wr.mem_rle(COLOR_RAM_ADDR, &[0u8; 1000]))
            .and_then(|wr| wr.mem_write(0xD021, &[0]))
            .and_then(|wr| wr.mem_write(0xD020, &[0]))
            .and_then(|wr| wr.flip(0, D018_ROM, 0x08, 0x1B));
        let pkt = wr.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
    }
    if !dry_run { std::thread::sleep(Duration::from_millis(60)); }

    println!("[c64-fire] Denthor #19 ({}) live on {host}:{port}", if high { "80x50 HIGH" } else { "40x25 LOW" });
    let mut prev_fire = false;
    let mut buf_idx = 0usize;
    let mut mapped = [0u8; 1000];
    let t0 = Instant::now();
    let mut f = 0usize;
    let dt = Duration::from_millis(if high { 62 } else { 40 });
    while dur <= 0.0 || t0.elapsed().as_secs_f64() < dur {
        if let Some(st) = session.poll_input() {
            let joy = st.joy2 | st.joy1;
            if joy & C64_JOY_UP != 0 || st.keys[1] & 0x02 != 0 { intensity = (intensity + 1).min(15); }
            if joy & C64_JOY_DOWN != 0 || st.keys[1] & 0x20 != 0 { intensity = (intensity - 1).max(0); }
            wind = if joy & C64_JOY_LEFT != 0 || st.keys[1] & 0x04 != 0 { -1 }
                else if joy & C64_JOY_RIGHT != 0 || st.keys[2] & 0x04 != 0 { 1 } else { 0 };
            let fb = joy & C64_JOY_FIRE != 0 || st.keys[7] & 0x10 != 0;
            if fb && !prev_fire {
                pi = (pi + 1) % PALETTES.len();
            }
            prev_fire = fb;
        }
        step_fire(&mut grid, w, h, cooling, &mut rng, intensity, wind);
        let seq = session.next_seq();
        let mut wr = PacketWriter::new(&mut buf, seq).unwrap();
        if high {
            buf_idx ^= 1;
            let back = if buf_idx != 0 { SCR_B } else { SCR_A };
            let d018 = if buf_idx != 0 { D018_SHADE_B } else { D018_SHADE_A };
            let (scr, col) = shade_screen(&grid, &PALETTES[pi].1);
            let _ = wr.mem_auto(back, &scr)
                .and_then(|wr| wr.mem_nibble(COLOR_RAM_ADDR, &col[..500]))
                .and_then(|wr| wr.mem_nibble(COLOR_RAM_ADDR + 500, &col[500..]))
                .and_then(|wr| wr.flip(0, d018, 0x08, 0x1B));
        } else {
            let lut = &PALETTES[pi].1;
            for i in 0..1000 { mapped[i] = lut[(grid[i] >> 4) as usize]; }
            let _ = wr.mem_nibble(COLOR_RAM_ADDR, &mapped[..500])
                .and_then(|wr| wr.mem_nibble(COLOR_RAM_ADDR + 500, &mapped[500..1000]));
        }
        if !no_sound { let _ = wr.sid_frame(&crackle_sid(&mut rng, ntsc, intensity)); }
        let pkt = wr.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        f += 1;
        if dry_run && f >= 8 { break; }
        if !dry_run {
            let target = dt.mul_f64(f as f64);
            if let Some(rem) = target.checked_sub(t0.elapsed()) { std::thread::sleep(rem); }
        }
    }
    session.mute_sid();
    session.disable_input();
}
