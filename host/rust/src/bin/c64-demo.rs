//! Rust equivalent of `host/python/demo.py`: 3-voice SID, copper bars, 16 sprites, double-buffered scroller.

use std::time::{Duration, Instant};

use c64_host::generators::{build_orb_sprite, to_c64_screen_codes, SPRITE_TEST_COLORS};
use c64_host::{
    has_flag, parse_flag_value, C64RasterEntry, C64Session, C64SpriteEntry, PacketWriter,
    C64_SPR_FLAG_X_MSB, SID_CLOCK_NTSC, SID_CLOCK_PAL, SPRITE_ORB_PTR, SPRITE_SHAPE_ADDR,
};

const BUF_A: (u16, u8) = (0x3000, 0xC4);
const BUF_B: (u16, u8) = (0x3400, 0xD4);
const SCROLLER_OFF: usize = 18 * 40;
const BANNER: &str = "C64 ULTIMATE II+ RUST DEMO";
const MESSAGE: &str = "        *** C64 ULTIMATE II+ RUST DEMO ***   LINKED DIRECTLY TO LIBC64STREAMER.SO   SID + COPPER + 16 SPRITES + DOUBLE-BUFFERED SCROLLER!        ";

fn freq_to_sid(hz: f64, clock: f64) -> u16 {
    ((hz * 16_777_216.0) / clock) as u16
}

fn build_music(frame: u32, ntsc: bool) -> [u8; 25] {
    let clock = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
    let lead = [440.0, 0.0, 523.25, 659.25, 880.0, 659.25, 523.25, 659.25];
    let bass = [110.0, 220.0, 110.0, 220.0, 174.61, 130.81, 196.0, 146.83];
    let step = ((frame / 7) as usize) % lead.len();
    let sub = frame % 7;
    let mut r = [0u8; 25];
    if lead[step] > 0.0 {
        let f = freq_to_sid(lead[step], clock);
        let pw = (2048.0 + 1280.0 * (frame as f64 * 0.09).sin()) as u16;
        r[0] = f as u8;
        r[1] = (f >> 8) as u8;
        r[2] = pw as u8;
        r[3] = (pw >> 8) as u8;
        r[4] = if sub < 5 { 0x41 } else { 0x40 };
        r[5] = 0x08;
        r[6] = 0xA6;
    }
    let f2 = freq_to_sid(bass[step], clock);
    r[7] = f2 as u8;
    r[8] = (f2 >> 8) as u8;
    r[11] = if sub < 6 { 0x21 } else { 0x20 };
    r[12] = 0x06;
    r[13] = 0xC4;
    let cutoff = (700.0 + 500.0 * (frame as f64 * 0.04).sin()) as u16 & 0x7FF;
    r[21] = (cutoff & 7) as u8;
    r[22] = (cutoff >> 3) as u8;
    r[23] = 0x62;
    r[24] = 0x1F;
    r
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "10.0.0.34".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let dur: f64 = parse_flag_value(&args, "--duration").and_then(|v| v.parse().ok()).unwrap_or(30.0);
    let hz = if ntsc { 60 } else { 50 };
    let dt = Duration::from_secs_f64(1.0 / hz as f64);

    let mut session = C64Session::connect(&host, port, 6400, dry_run, true).unwrap();
    let mut buf = [0u8; 512];
    let blank = [0x20u8; 200];
    let banner_codes = to_c64_screen_codes(BANNER);
    let banner_off = (2 * 40 + (40 - BANNER.len()) / 2) as u16;
    for (scr, _) in [BUF_A, BUF_B] {
        for off in (0..1000u16).step_by(200) {
            let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
            w.mem_write(scr + off, &blank).unwrap();
            let _ = session.send_raw(w.as_bytes());
            if !dry_run { std::thread::sleep(Duration::from_millis(12)); }
        }
        let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
        w.mem_write(scr + banner_off, &banner_codes).unwrap();
        let _ = session.send_raw(w.as_bytes());
    }
    let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
    w.mem_write(0xD800 + banner_off, &vec![1u8; banner_codes.len()]).unwrap()
        .mem_write(0xD800 + SCROLLER_OFF as u16, &[3u8; 40]).unwrap()
        .mem_write(SPRITE_SHAPE_ADDR, &build_orb_sprite()).unwrap();
    let _ = session.send_raw(w.as_bytes());

    let mut scroll = to_c64_screen_codes(MESSAGE);
    let base_len = scroll.len();
    scroll.extend_from_slice(&scroll[..40].to_vec());

    let start = Instant::now();
    let mut next_tick = start;
    let mut frame = 0u32;
    let grad = [6u8, 14, 3, 1, 3, 14, 6];

    while dur <= 0.0 || start.elapsed().as_secs_f64() < dur {
        session.poll_replies();
        let total_px = (frame * 2) as usize;
        let ch = (total_px / 8) % base_len;
        let fine_x = (7 - (total_px % 8)) as u8;
        let bi = (total_px / 8) & 1;
        let (front_scr, front_d018) = if bi == 0 { BUF_A } else { BUF_B };
        let (back_scr, _) = if bi == 0 { BUF_B } else { BUF_A };

        let mut splits = Vec::with_capacity(24);
        let bl = (122.0 + 26.0 * (frame as f64 * 0.07).sin()) as u8;
        for (i, &c) in grad.iter().enumerate() {
            let ln = bl + i as u8 * 3;
            splits.push(C64RasterEntry { line: ln, reg_lo: 0x20, val: c });
            splits.push(C64RasterEntry { line: ln, reg_lo: 0x21, val: c });
        }
        splits.push(C64RasterEntry { line: bl + grad.len() as u8 * 3, reg_lo: 0x20, val: 0 });
        splits.push(C64RasterEntry { line: bl + grad.len() as u8 * 3, reg_lo: 0x21, val: 0 });
        splits.push(C64RasterEntry { line: 193, reg_lo: 0x16, val: fine_x });
        splits.push(C64RasterEntry { line: 193, reg_lo: 0x21, val: 6 });
        splits.push(C64RasterEntry { line: 203, reg_lo: 0x16, val: 8 });
        splits.push(C64RasterEntry { line: 203, reg_lo: 0x21, val: 0 });

        let mut sprites = Vec::with_capacity(16);
        let y0 = (82.0 + 5.0 * (frame as f64 * 0.08).sin()) as i32;
        for i in 0..8 {
            let x = (52.0 + i as f64 * 32.0 + 12.0 * (frame as f64 * 0.06 + i as f64 * 0.5).sin()) as i32;
            let y = (y0 + (3.0 * (frame as f64 * 0.10 + i as f64 * 0.8).cos()) as i32) as u8;
            sprites.push(C64SpriteEntry { x_lo: x as u8, y, ptr: SPRITE_ORB_PTR, color: SPRITE_TEST_COLORS[(i + frame as usize / 8) % 8], flags: if x >= 256 { C64_SPR_FLAG_X_MSB } else { 0 } });
        }
        sprites.sort_by_key(|s| s.y);
        for i in 0..8 {
            let x = (172.0 + 118.0 * (frame as f64 * 0.055 + i as f64 * 0.55).sin()) as i32;
            sprites.push(C64SpriteEntry { x_lo: x as u8, y: 118 + i as u8 * 7, ptr: SPRITE_ORB_PTR, color: SPRITE_TEST_COLORS[(8 + i + frame as usize / 6) % 8], flags: if x >= 256 { C64_SPR_FLAG_X_MSB } else { 0 } });
        }

        let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
        w.sid_frame(&build_music(frame, ntsc)).unwrap();
        if frame == 0 {
            w.mem_write(front_scr + SCROLLER_OFF as u16, &scroll[ch..ch + 40]).unwrap()
                .flip(0, front_d018, 0x08, 0x1B).unwrap();
        } else if total_px % 8 < 2 {
            w.flip(0, front_d018, 0x08, 0x1B).unwrap();
        } else if total_px % 8 == 2 {
            let np = (ch + 1) % base_len;
            w.mem_write(back_scr + SCROLLER_OFF as u16, &scroll[np..np + 40]).unwrap();
        }
        w.raster_list(&splits).unwrap().sprite_list(&sprites).unwrap();
        let _ = session.send_raw(w.as_bytes());
        if dry_run && frame >= 5 { break; }

        frame += 1;
        next_tick += dt;
        if let Some(rem) = next_tick.checked_duration_since(Instant::now()) {
            std::thread::sleep(rem);
        }
    }
}
