//! Rust equivalent of `host/python/lcars.py` — Star Trek: TNG LCARS 47092.4 Okudagram console.

use std::time::{Duration, Instant};

use c64_host::hires::{pack_sprite, HiresSurface};
use c64_host::{
    has_flag, parse_flag_value, C64Session, C64SpriteEntry, PacketWriter, SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
};

const SPR_ADDR: u16 = 0x7F80;
const SPR_PTR: u8 = ((SPR_ADDR - 0x4000) / 64) as u8;

fn build_lcars() -> (c64_host::canvas::C64BitmapFrame, [(i32, i32, [u8; 4]); 3]) {
    let mut s = HiresSurface::new(0x08);
    // Top sweeping elbow + header pills
    s.fill_rect(0, 0, 47, 30, true);
    s.fill_rect(24, 0, 127, 13, true);
    s.fill_rect(48, 14, 63, 29, true);
    s.fill_ellipse(63, 29, 15, 15, false);
    s.fill_rect(0, 0, 13, 13, false);
    s.fill_ellipse(13, 13, 13, 13, true);
    s.set_row_cells(0, 0, 15, 0x8);
    s.set_row_cells(1, 0, 15, 0x8);
    s.set_row_cells(2, 0, 7, 0x8);
    s.set_row_cells(3, 0, 7, 0x8);
    s.text_3x5("04-1701", 10, 22, false);

    s.fill_rect(130, 0, 174, 13, true); s.set_row_cells(0, 16, 21, 0xA); s.set_row_cells(1, 16, 21, 0xA); s.text_3x5("MAIN", 145, 4, false);
    s.fill_rect(178, 0, 214, 13, true); s.set_row_cells(0, 22, 26, 0x4); s.set_row_cells(1, 22, 26, 0x4); s.text_3x5("DIAG", 189, 4, false);
    s.text_3x5("LCARS 47092.4", 224, 4, true); s.set_row_cells(0, 28, 34, 0x7); s.set_row_cells(1, 28, 34, 0x7);
    s.fill_rect(282, 0, 319, 13, true); s.set_row_cells(0, 35, 39, 0x8); s.set_row_cells(1, 35, 39, 0x8); s.text_3x5("47-D", 292, 4, false);
    s.text_3x5("USS ENTERPRISE NCC-1701-D  MASTER SYSTEMS", 66, 17, true); s.set_row_cells(2, 8, 30, 0x8);
    s.text_3x5("SD 47634.4", 268, 17, true); s.set_row_cells(2, 33, 39, 0xE);

    for (y0, r0, r1, fg, lbl) in [
        (32, 4, 5, 0x4u8, "01-OPS"),
        (48, 6, 7, 0xA, "02-NAV"),
        (64, 8, 9, 0xE, "03-SCI"),
        (80, 10, 11, 0x7, "04-ENG"),
        (96, 12, 13, 0x8, "05-TAC"),
    ] {
        s.fill_rect(0, y0, 45, y0 + 14, true);
        s.set_row_cells(r0, 0, 5, fg);
        s.set_row_cells(r1, 0, 5, fg);
        s.text_3x5(lbl, 16, y0 + 5, false);
    }

    // Mid divider + lower sweeping elbow
    s.fill_rect(0, 112, 45, 127, true);
    s.fill_rect(24, 118, 118, 127, true);
    s.set_row_cells(14, 0, 14, 0x4); s.set_row_cells(15, 0, 14, 0x4);
    s.fill_rect(122, 118, 182, 127, true); s.set_row_cells(15, 15, 22, 0xE);
    s.fill_rect(186, 118, 238, 127, true); s.set_row_cells(15, 23, 29, 0xA);
    s.fill_rect(242, 118, 294, 127, true); s.set_row_cells(15, 30, 36, 0x8);
    s.fill_rect(298, 118, 319, 127, true); s.set_row_cells(15, 37, 39, 0x7); s.text_3x5("99.4", 301, 120, false);

    s.fill_rect(0, 130, 45, 199, true);
    s.fill_rect(24, 186, 142, 199, true);
    s.fill_rect(0, 186, 13, 199, false);
    s.fill_ellipse(13, 186, 13, 13, true);
    for r in 16..=22 { s.set_row_cells(r, 0, 5, 0xE); }
    s.fill_rect(0, 144, 45, 145, false); s.text_3x5("06-COM", 16, 135, false);
    s.fill_rect(0, 160, 45, 161, false); s.text_3x5("07-AUX", 16, 151, false);
    s.text_3x5("08-SYS", 16, 167, false);
    s.set_row_cells(23, 0, 17, 0xE); s.set_row_cells(24, 0, 17, 0xE);
    s.fill_rect(146, 186, 206, 199, true); s.set_row_cells(23, 18, 25, 0x4); s.set_row_cells(24, 18, 25, 0x4); s.text_3x5("SHLD OK", 162, 190, false);
    s.fill_rect(210, 186, 262, 199, true); s.set_row_cells(23, 26, 32, 0x8); s.set_row_cells(24, 26, 32, 0x8); s.text_3x5("WARP 9.2", 218, 190, false);
    s.fill_rect(266, 186, 319, 199, true); s.set_row_cells(23, 33, 39, 0xA); s.set_row_cells(24, 33, 39, 0xA); s.text_3x5("ALERT GRN", 274, 190, false);

    // Enterprise-D MSD schematic (cyan)
    let (cx, cy) = (124, 70);
    s.ellipse(cx, cy, 56, 39, true);
    s.ellipse(cx, cy, 51, 35, true);
    s.ellipse(cx, cy - 14, 34, 15, true);
    s.ellipse(cx, cy - 14, 26, 10, true);
    s.fill_ellipse(cx, cy - 13, 4, 2, true);
    s.rect(cx - 8, cy + 1, cx + 8, cy + 16, true);
    s.rect(cx - 12, cy + 16, cx + 12, cy + 32, true);
    s.line(cx - 12, cy + 16, cx - 30, cy + 12, true);
    s.line(cx + 12, cy + 16, cx + 30, cy + 12, true);
    for sgn in [-1, 1] {
        let nx = cx + sgn * 30;
        s.rect(nx - 4, cy + 2, nx + 4, cy + 34, true);
        s.fill_rect(nx - 3, cy + 3, nx + 3, cy + 7, true);
    }
    s.set_cells(56, 24, 191, 111, 0x3);
    s.text_3x5("DEF:100%", 58, 30, true); s.set_row_cells(3, 7, 11, 0xE);
    s.text_3x5("HUL:100%", 156, 30, true); s.set_row_cells(3, 19, 23, 0xE);

    // Segmented telemetry meters
    for (lbl, row_idx, frac, fg, pct) in [
        ("WARP", 3usize, 0.94f64, 0x7u8, "94%"),
        ("SHLD", 4, 0.88, 0x3, "88%"),
        ("PHAS", 5, 0.72, 0xA, "72%"),
        ("TORP", 6, 0.80, 0x8, "80%"),
        ("SENS", 7, 0.96, 0xE, "96%"),
        ("LIFE", 8, 1.00, 0x5, "100"),
    ] {
        let by = (row_idx * 8 + 2) as i32;
        s.text_3x5(lbl, 198, by, true);
        let lit = (13.0 * frac).round() as usize;
        for i in 0..13 {
            let sx = 216 + (i * 6) as i32;
            if i < lit { s.fill_rect(sx, by, sx + 4, by + 5, true); } else { s.rect(sx, by, sx + 4, by + 5, true); }
        }
        s.text_3x5(pct, 298, by, true);
        s.set_row_cells(row_idx, 24, 26, 0x1);
        s.set_row_cells(row_idx, 27, 39, fg);
    }

    // Mini radar scope + readouts
    let (rcx, rcy) = (224, 96);
    s.ellipse(rcx, rcy, 16, 14, true);
    s.ellipse(rcx, rcy, 8, 7, true);
    s.line(rcx - 16, rcy, rcx + 16, rcy, true);
    s.line(rcx, rcy - 14, rcx, rcy + 14, true);
    s.set_cells(200, 80, 247, 111, 0x5);
    s.text_3x5("SEC 001", 256, 82, true); s.set_row_cells(10, 32, 39, 0xE);
    s.text_3x5("HDG 274.8", 256, 90, true); s.set_row_cells(11, 32, 39, 0x8);
    s.text_3x5("MAG +0.02", 256, 98, true); s.set_row_cells(12, 32, 39, 0xA);
    s.text_3x5("TMP 312K", 256, 106, true); s.set_row_cells(13, 32, 39, 0x7);

    // Numeric matrix
    for (txt, r, fg) in [
        ("4721 0984 1130", 17usize, 0x8u8),
        ("8842 3107 5561", 18, 0xE),
        ("2091 7440 6128", 19, 0xA),
        ("6510 4747 9023", 20, 0x7),
        ("1337 8204 3819", 21, 0x4),
        ("9480 5612 7704", 22, 0x3),
    ] {
        s.text_3x5(txt, 58, (r * 8 + 2) as i32, true);
        s.set_row_cells(r, 7, 15, fg);
    }

    // Subspace harmonic dual-wave scope
    s.rect(136, 134, 315, 179, true);
    let mut p1 = None;
    let mut p2 = None;
    for x in (142..310).step_by(2) {
        let t = (x - 136) as f64 * 0.085;
        let env = 0.4 + 0.6 * (t * 0.28).sin();
        let y1 = (156.0 + 15.0 * env * (t * 1.45).sin()).round() as i32;
        let y2 = (156.0 + 9.0 * (t * 0.65).cos()).round() as i32;
        if let Some((px, py)) = p1 { s.line(px, py, x, y1, true); }
        if let Some((px, py)) = p2 { s.line(px, py, x, y2, true); }
        p1 = Some((x, y1));
        p2 = Some((x, y2));
    }
    s.set_cells(136, 136, 319, 183, 0x8);
    s.set_cells(144, 144, 311, 175, 0x7);
    s.text_3x5("SUBSPACE HARMONIC", 142, 136, true);
    s.set_row_cells(17, 17, 27, 0xE);

    let pips = [
        (cx - 3 + 24, cy + 20 + 50, [3, 14, 1, 14]),
        (rcx + 3 + 24, rcy - 7 + 50, [5, 13, 1, 13]),
        (28, 135, [7, 8, 7, 1]),
    ];
    (s.to_frame(), pips)
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "192.168.1.64".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let hold = has_flag(&args, "--hold");
    let no_sound = has_flag(&args, "--no-sound");
    let dur: f64 = parse_flag_value(&args, "--duration").and_then(|v| v.parse().ok()).unwrap_or(15.0);

    let (frame, pips) = build_lcars();
    let pip_spr = pack_sprite(&["######", "######", "######", "######", "######"]);
    let mut session = C64Session::connect(&host, port, 6400, dry_run, !hold).unwrap().with_ntsc(ntsc);
    let mut buf = [0u8; 256];
    let seq = session.next_seq();
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    w.mem_write(0xD020, &[0]).unwrap();
    let pkt = w.as_bytes().to_vec();
    let _ = session.send_raw(&pkt);
    session.send_bitmap(&frame, 0, true, true);
    let seq = session.next_seq();
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    w.mem_write(SPR_ADDR, &pip_spr).unwrap();
    let pkt = w.as_bytes().to_vec();
    let _ = session.send_raw(&pkt);

    if !no_sound && !dry_run {
        let clk = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
        for (hz, ms) in [(987.8f64, 60u64), (1318.5, 60), (1568.0, 80), (1975.5, 90)] {
            let f = (hz * 16_777_216.0 / clk) as u16;
            let mut r = [0u8; 25];
            r[0] = f as u8; r[1] = (f >> 8) as u8; r[4] = 0x11; r[5] = 0x04; r[6] = 0xA4; r[24] = 0x0F;
            let seq = session.next_seq();
            let mut w = PacketWriter::new(&mut buf, seq).unwrap();
            w.sid_frame(&r).unwrap();
            let pkt = w.as_bytes().to_vec();
            let _ = session.send_raw(&pkt);
            std::thread::sleep(Duration::from_millis(ms));
        }
        session.mute_sid();
    }

    println!("[c64-lcars] Displayed LCARS 47092.4 -> {host}:{port}");
    if dry_run { return; }
    let start = Instant::now();
    let mut fi = 0usize;
    while dur <= 0.0 || start.elapsed().as_secs_f64() < dur {
        let mut entries: Vec<C64SpriteEntry> = pips.iter().map(|&(sx, sy, cols)| C64SpriteEntry {
            x_lo: (sx & 0xFF) as u8,
            y: (sy & 0xFF) as u8,
            ptr: SPR_PTR,
            color: cols[(fi / 3) % 4],
            flags: if sx >= 256 { 1 } else { 0 },
        }).collect();
        entries.sort_by_key(|e| e.y);
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        w.sprite_list(&entries).unwrap();
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        fi += 1;
        std::thread::sleep(Duration::from_millis(100));
    }
}
