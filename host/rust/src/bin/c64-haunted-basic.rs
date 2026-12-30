//! Rust equivalent of `host/python/haunted_basic.py` — possessed C64 BASIC V2 horror sequence.

use std::time::Duration;

use c64_host::generators::to_c64_screen_codes;
use c64_host::hires::{HiresSurface, Rng};
use c64_host::{
    has_flag, parse_flag_value, C64RasterEntry, C64Session, PacketWriter, SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
};

fn build_glass_entity(scream: bool) -> c64_host::canvas::C64BitmapFrame {
    let mut rng = Rng::new(if scream { 9999 } else { 1337 });
    let mut s = HiresSurface::new(0x0C);
    let (cx, cy) = (160, 92);
    let (rx, ry) = if scream { (118.0, 98.0) } else { (78.0, 86.0) };
    for y in (cy - ry as i32).max(0)..=(cy + ry as i32).min(199) {
        for x in (cx - rx as i32).max(0)..=(cx + rx as i32).min(319) {
            let d = (((x - cx) as f64) / rx).powi(2) + (((y - cy) as f64) / ry).powi(2);
            if d <= 1.0 && (1.0 - d).powf(0.55) * (if scream { 1.05 } else { 0.88 }) + rng.next_f64() * 0.38 > 0.56 {
                s.pset(x, y, true);
            }
        }
    }
    if !scream {
        for sgn in [-1, 1] {
            let px = cx + sgn * 108;
            s.fill_ellipse(px, 128, 22, 34, true);
            for (fx, fy) in [(-14, -46), (-5, -58), (5, -60), (14, -50)] {
                s.line(px + sgn * (fx / 2), 112, px + sgn * fx, 112 + fy, true);
                s.fill_ellipse(px + sgn * fx, 112 + fy, 4, 5, true);
            }
        }
        s.fill_ellipse(cx - 33, cy - 12, 17, 16, false);
        s.fill_ellipse(cx + 33, cy - 12, 17, 16, false);
        s.fill_rect(cx - 34, cy - 13, cx - 32, cy - 11, true);
        s.fill_rect(cx + 32, cy - 13, cx + 34, cy - 11, true);
        s.fill_ellipse(cx, cy + 40, 44, 14, false);
    } else {
        s.fill_ellipse(cx - 38, cy - 8, 22, 24, false);
        s.fill_ellipse(cx + 38, cy - 8, 22, 24, false);
        s.fill_ellipse(cx, cy + 56, 46, 38, false);
        s.fill_rect(48, 4, 272, 24, false);
        s.text_3x5("BEHIND YOU", 120, 12, true);
    }
    for r in 0..25 {
        for c in 0..40 {
            let fg = if scream {
                if r < 3 || r > 20 || c < 8 || c > 31 { 0x2 } else { 0x1 }
            } else if c < 9 || c > 30 { 0xB } else if (7..=12).contains(&r) && (12..=27).contains(&c) { 0x1 } else { 0xC };
            s.set_cell(c, r, fg);
        }
    }
    s.to_frame()
}

fn flip_reliable(session: &mut C64Session, bank: u8, d018: u8, d016: u8, d011: u8, border: Option<u8>, bg: Option<u8>) {
    let mut buf = [0u8; 64];
    let reps = if session.dry_run { 1 } else { 3 };
    for r in 0..reps {
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        if let Some(b) = border { let _ = w.mem_write(0xD020, &[b]); }
        if let Some(g) = bg { let _ = w.mem_write(0xD021, &[g]); }
        let _ = w.flip(bank, d018, d016, d011);
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        if r + 1 < reps { std::thread::sleep(Duration::from_millis(35)); }
    }
}

fn write_line(session: &mut C64Session, row: u16, text: &str, color: u8, char_ms: u64) {
    let mut codes = to_c64_screen_codes(text);
    let mut buf = [0u8; 128];
    if char_ms == 0 || session.dry_run {
        codes.resize(40, 0x20);
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.mem_write(0x3000 + row * 40, &codes)
            .and_then(|w| w.mem_write(0xD800 + row * 40, &[color; 40]));
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        return;
    }
    for (i, &ch) in codes.iter().enumerate() {
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.mem_write(0x3000 + row * 40 + i as u16, &[ch])
            .and_then(|w| w.mem_write(0xD800 + row * 40 + i as u16, &[color]));
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        std::thread::sleep(Duration::from_millis(char_ms));
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "192.168.1.64".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let hold = has_flag(&args, "--hold");
    let no_sound = has_flag(&args, "--no-sound");
    let no_voice = has_flag(&args, "--no-voice");
    let hz = if ntsc { 60 } else { 50 };
    let clk = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };

    let mut session = C64Session::connect(&host, port, 6400, dry_run, !hold).unwrap().with_ntsc(ntsc);
    session.clear_raster();
    session.clear_sprites();
    session.mute_sid();
    let mut buf = [0u8; 256];
    let seq = session.next_seq();
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    let _ = w.mem_rle(0x3000, &[0x20u8; 1000]).and_then(|w| w.mem_rle(0xD800, &[0x0Eu8; 1000]));
    let pkt = w.as_bytes().to_vec();
    let _ = session.send_raw(&pkt);
    flip_reliable(&mut session, 0, 0xC4, 0x08, 0x1B, Some(0x0E), Some(0x06));
    write_line(&mut session, 1, "    **** COMMODORE 64 BASIC V2 ****", 14, 0);
    write_line(&mut session, 3, " 64K RAM SYSTEM  38911 BASIC BYTES FREE", 14, 0);
    write_line(&mut session, 5, "READY.", 14, 0);

    // Silent preload behind the comforting BASIC screen (no trailing FLIP!)
    session.send_bitmap(&build_glass_entity(false), 0, false, false);
    session.send_bitmap(&build_glass_entity(true), 1, false, false);
    if !dry_run { std::thread::sleep(Duration::from_secs(4)); }
    write_line(&mut session, 6, "LOAD \"HELLO\",8,1", 14, 140);
    if !dry_run { std::thread::sleep(Duration::from_secs(2)); }

    // Act 2: Pure black warning screen + whispered SID voice
    let seq = session.next_seq();
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    let _ = w.mem_rle(0x3000, &[0x20u8; 1000]).and_then(|w| w.mem_rle(0xD800, &[0x01u8; 1000]));
    let pkt = w.as_bytes().to_vec();
    let _ = session.send_raw(&pkt);
    flip_reliable(&mut session, 0, 0xC4, 0x08, 0x1B, Some(0x00), Some(0x00));
    if !dry_run { std::thread::sleep(Duration::from_millis(1500)); }
    write_line(&mut session, 8, "ARE YOU ALONE?", 1, 180);
    if !dry_run { std::thread::sleep(Duration::from_millis(2400)); }
    write_line(&mut session, 11, "I CAN HEAR YOU BREATHING.", 2, 120);
    if !dry_run { std::thread::sleep(Duration::from_millis(2000)); }
    write_line(&mut session, 14, "DON'T TURN AROUND.", 2, 130);
    if !no_sound && !no_voice && !dry_run {
        session.speak_tts("Look... behind you.", 5500, true, 92, 16, 1.9);
    }

    // Act 3: Pressed glass entity -> violent strobe
    flip_reliable(&mut session, 1, 0x08, 0x08, 0x3B, Some(0x00), None);
    if !dry_run { std::thread::sleep(Duration::from_secs(3)); }
    let mut rng = Rng::new(42);
    let frames = (3.6 * hz as f64) as usize;
    for f in 0..frames {
        let bank = if f % 3 < 2 { 2 } else { 1 };
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.flip(bank, 0x08, 0x08 + (rng.next_u64() % 8) as u8, 0x3B);
        let splits: Vec<C64RasterEntry> = [58u8, 92, 126, 162, 196, 228].iter().map(|&gy| {
            C64RasterEntry { line: gy, reg_lo: 0x20, val: if (f + gy as usize) % 2 == 0 { 2 } else { 0 } }
        }).chain(std::iter::once(C64RasterEntry { line: 242, reg_lo: 0x20, val: 0 })).collect();
        let _ = w.raster_list(&splits);
        if !no_sound {
            let sf = 880.0 - 420.0 * (f as f64 / frames as f64);
            let s1 = (sf * 16_777_216.0 / clk) as u16;
            let mut r = [0u8; 25];
            r[0] = s1 as u8; r[1] = (s1 >> 8) as u8; r[4] = 0x21; r[5] = 0x09; r[6] = 0xF9;
            r[14] = 0x80; r[15] = 0x30; r[18] = 0x81; r[19] = 0x04; r[20] = 0xF6; r[24] = 0x1F;
            let _ = w.sid_frame(&r);
        }
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        if dry_run { break; }
        std::thread::sleep(Duration::from_secs_f64(1.0 / hz as f64));
    }

    // Act 4: Dead silence -> READY. / GOODNIGHT.
    session.mute_sid();
    session.clear_raster();
    let seq = session.next_seq();
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    let _ = w.mem_rle(0x3000, &[0x20u8; 1000]).and_then(|w| w.mem_rle(0xD800, &[0x02u8; 1000]));
    let pkt = w.as_bytes().to_vec();
    let _ = session.send_raw(&pkt);
    flip_reliable(&mut session, 0, 0xC4, 0x08, 0x1B, Some(0x00), Some(0x00));
    if !dry_run { std::thread::sleep(Duration::from_secs(2)); }
    write_line(&mut session, 11, "             READY.", 14, 0);
    if !dry_run { std::thread::sleep(Duration::from_secs(2)); }
    write_line(&mut session, 13, "           GOODNIGHT.", 2, 160);
    if !no_sound && !no_voice && !dry_run {
        session.speak_tts("I am right here... sleep well.", 5500, true, 92, 16, 1.9);
    }
    println!("[c64-haunted-basic] Done. Sleep well.");
}
