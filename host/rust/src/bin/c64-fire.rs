//! Rust equivalent of `host/python/fire.py` — DOOM-style C64 fire effect (MEM_NIBBLE double-buffered).

use std::time::{Duration, Instant};

use c64_host::hires::Rng;
use c64_host::{
    has_flag, parse_flag_value, C64Session, PacketWriter, C64_JOY_DOWN, C64_JOY_FIRE, C64_JOY_LEFT,
    C64_JOY_RIGHT, C64_JOY_UP, SID_CLOCK_NTSC, SID_CLOCK_PAL,
};

const SCR_A: u16 = 0x3000;
const SCR_B: u16 = 0x3400;
const D018_A: u8 = 0xCE;
const D018_B: u8 = 0xDE;
const CHARSET_ADDR: u16 = 0x3800;
const COLOR_RAM_ADDR: u16 = 0xD800;
const GRID_W: usize = 40;
const FIRE_TOP: usize = 5;
const FIRE_ROWS: usize = 20;
const SIM_H: usize = FIRE_ROWS + 1;

const BAYER: [[u8; 4]; 4] = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]];
const PALETTES: [(&str, [u8; 5]); 5] = [
    ("fire", [11, 2, 8, 7, 1]),
    ("plasma", [11, 6, 14, 3, 1]),
    ("arcane", [11, 4, 10, 7, 1]),
    ("venom", [11, 5, 13, 7, 1]),
    ("crimson", [0, 11, 2, 10, 7]),
];

fn build_charset() -> [u8; 128] {
    let mut cs = [0u8; 128];
    for lv in 1..16usize {
        if lv == 15 {
            cs[lv * 8..(lv + 1) * 8].fill(0xFF);
            continue;
        }
        for y in 0..8 {
            let mut row = 0u8;
            for x in 0..8 {
                if (BAYER[y & 3][x & 3] as usize) < lv { row |= 0x80 >> x; }
            }
            cs[lv * 8 + y] = row;
        }
    }
    cs
}

fn build_colors(bands: [u8; 5]) -> [u8; 1000] {
    let mut out = [0u8; 1000];
    for r in 0..25 {
        let c = if r < 6 { bands[0] } else if r < 11 { bands[1] } else if r < 16 { bands[2] } else if r < 21 { bands[3] } else { bands[4] };
        out[r * 40..(r + 1) * 40].fill(c);
    }
    out
}

fn step_fire(grid: &mut [u8], rng: &mut Rng, intensity: i32, wind: i32) {
    let base = (SIM_H - 1) * GRID_W;
    for x in 0..GRID_W {
        let edge = ((x as f64 - 19.5).abs() / 20.0).powf(2.4);
        let cap = (intensity as f64 - edge * 5.0).round().clamp(0.0, 15.0) as u8;
        grid[base + x] = if cap > 0 { cap.saturating_sub((rng.next_u64() & 1) as u8) } else { 0 };
    }
    for y in 0..(SIM_H - 1) {
        let row = y * GRID_W;
        let below = (y + 1) * GRID_W;
        for x in 0..GRID_W {
            let h = grid[below + x];
            if h == 0 { grid[row + x] = 0; continue; }
            let mut d = if rng.next_f64() < 0.42 { 1u8 } else { 0 };
            if rng.next_f64() < 0.08 { d += 1; }
            let dst = x as i32 + rng.range_i32(-1, 1) + wind;
            if (0..GRID_W as i32).contains(&dst) {
                grid[row + dst as usize] = h.saturating_sub(d);
            }
        }
    }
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
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "192.168.1.64".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let no_sound = has_flag(&args, "--no-sound");
    let dur: f64 = parse_flag_value(&args, "--duration").and_then(|v| v.parse().ok()).unwrap_or(0.0);
    let pal_name = parse_flag_value(&args, "--palette").unwrap_or_else(|| "fire".into());
    let mut pi = PALETTES.iter().position(|(n, _)| *n == pal_name).unwrap_or(0);

    let mut grid = [0u8; GRID_W * SIM_H];
    let mut rng = Rng::new(1982);
    let (mut intensity, mut wind) = (15i32, 0i32);
    for _ in 0..28 { step_fire(&mut grid, &mut rng, intensity, wind); }

    let mut session = C64Session::connect(&host, port, 6400, dry_run, true).unwrap().with_ntsc(ntsc);
    session.enable_input(&host, port, 3);
    let mut buf = [0u8; 640];
    let seq = session.next_seq();
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    let _ = w.mem_auto(CHARSET_ADDR, &build_charset())
        .and_then(|w| w.mem_rle(SCR_A, &[0u8; 1000]))
        .and_then(|w| w.mem_rle(SCR_B, &[0u8; 1000]))
        .and_then(|w| w.mem_rle(COLOR_RAM_ADDR, &build_colors(PALETTES[pi].1)))
        .and_then(|w| w.mem_write(0xD021, &[0]))
        .and_then(|w| w.mem_write(0xD020, &[0]))
        .and_then(|w| w.flip(0, D018_A, 0x08, 0x1B));
    let pkt = w.as_bytes().to_vec();
    let _ = session.send_raw(&pkt);
    if !dry_run { std::thread::sleep(Duration::from_millis(60)); }

    println!("[c64-fire] Live on {host}:{port} (palette={}; Up/Down=heat, L/R=wind, Fire=palette)", PALETTES[pi].0);
    let mut buf_idx = 0usize;
    let mut prev_fire = false;
    let t0 = Instant::now();
    let mut f = 0usize;
    let dt = Duration::from_millis(40);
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
                let seq = session.next_seq();
                let mut w = PacketWriter::new(&mut buf, seq).unwrap();
                let _ = w.mem_rle(COLOR_RAM_ADDR, &build_colors(PALETTES[pi].1));
                let pkt = w.as_bytes().to_vec();
                let _ = session.send_raw(&pkt);
            }
            prev_fire = fb;
        }
        step_fire(&mut grid, &mut rng, intensity, wind);
        buf_idx ^= 1;
        let back = if buf_idx != 0 { SCR_B } else { SCR_A };
        let d018 = if buf_idx != 0 { D018_B } else { D018_A };
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.mem_nibble(back + (FIRE_TOP * 40) as u16, &grid[..400])
            .and_then(|w| w.mem_nibble(back + ((FIRE_TOP + 10) * 40) as u16, &grid[400..800]))
            .and_then(|w| w.flip(0, d018, 0x08, 0x1B));
        if !no_sound { let _ = w.sid_frame(&crackle_sid(&mut rng, ntsc, intensity)); }
        let pkt = w.as_bytes().to_vec();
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
