//! Rust equivalent of `host/python/streamer.py`.

use std::time::Duration;

use c64_host::canvas::{C64Canvas, CanvasMode};
use c64_host::generators::{
    build_copper_bars, build_orb_sprite, build_sid_registers, build_test_sprites, to_c64_screen_codes,
};
use c64_host::{has_flag, parse_flag_value, C64Session, PacketWriter, SPRITE_MAX_COUNT, SPRITE_SHAPE_ADDR};

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "10.0.0.34".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let src_port: u16 = parse_flag_value(&args, "--source-port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let frame_hz: u32 = if ntsc { 60 } else { 50 };
    let frame_dt = Duration::from_secs_f64(1.0 / frame_hz as f64);

    if has_flag(&args, "--exit") {
        let mut session = C64Session::connect(&host, port, src_port, dry_run, false).unwrap();
        let mut buf = [0u8; 16];
        let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
        w.exit_cmd(0).unwrap();
        if dry_run {
            println!("[dry-run] EXIT {:02x?}", w.as_bytes());
        } else {
            session.send_raw(w.as_bytes()).unwrap();
            println!("[c64-streamer] Sent EXIT (0x0F) -> {host}:{port}");
        }
        return;
    }

    if has_flag(&args, "--stream-input") {
        let dur: f64 = parse_flag_value(&args, "--duration").and_then(|v| v.parse().ok()).unwrap_or(20.0);
        let mut session = C64Session::connect(&host, port, src_port, dry_run, false).unwrap();
        let ip = session.enable_input(&host, port, 1);
        if dry_run {
            println!("[dry-run] INPUT_SUB -> {}.{}.{}.{}:{}", ip[0], ip[1], ip[2], ip[3], port);
            session.disable_input();
            return;
        }
        let mut buf = [0u8; 64];
        std::thread::sleep(Duration::from_millis(50));
        let tok = session.next_ack_tok();
        let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
        w.ping(5).unwrap().ack_req(tok).unwrap();
        session.send_raw(w.as_bytes()).unwrap();
        let ok = session.wait_ack(tok, Duration::from_millis(500));
        println!("[c64-streamer] INPUT_SUB -> {}.{}.{}.{}:{}, ACK_REQ={}", ip[0], ip[1], ip[2], ip[3], port, if ok { "OK" } else { "TIMEOUT" });
        let start = std::time::Instant::now();
        let mut prev = (0u8, 0u8, [0u8; 8]);
        while dur <= 0.0 || start.elapsed().as_secs_f64() < dur {
            if let Some(st) = session.poll_input() {
                let sig = (st.joy2, st.joy1, st.keys);
                if sig != prev {
                    prev = sig;
                    let j2 = c64_host::hires::joy_directions(st.joy2);
                    let j1 = c64_host::hires::joy_directions(st.joy1);
                    let ks = c64_host::hires::pressed_keys(&st);
                    println!("[input] seq={:3} joy2={j2:?} joy1={j1:?} keys={ks:?}", st.seq);
                    let col = if (st.joy2 | st.joy1) & 0x10 != 0 { 1 } else if st.joy2 != 0 || st.joy1 != 0 || st.keys.iter().any(|&k| k != 0) { 3 } else { 5 };
                    let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
                    w.ping(col).unwrap();
                    let _ = session.send_raw(w.as_bytes());
                }
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        session.disable_input();
        return;
    }

    if has_flag(&args, "--stream-canvas") {
        let mode = match parse_flag_value(&args, "--canvas-mode").as_deref() {
            Some("koala") => CanvasMode::Koala,
            _ => CanvasMode::Hires,
        };
        let mut session = C64Session::connect(&host, port, src_port, dry_run, true).unwrap();
        let mut cv = C64Canvas::new(mode, 1, if mode == CanvasMode::Hires { 6 } else { 0 });
        cv.render_anim_frame(0);
        cv.present(&mut session, 0);
        for frame in 1..150u32 {
            cv.render_anim_frame(frame);
            let n = cv.flush(&mut session, frame % 15 == 0);
            if dry_run && frame <= 5 {
                println!("[dry-run] frame={frame} delta_pkts={n}");
            }
        }
        return;
    }

    let mut session = C64Session::connect(&host, port, src_port, dry_run, false).unwrap();
    let mut buf = [0u8; 512];

    if has_flag(&args, "--stream-sprites") {
        let count: usize = parse_flag_value(&args, "--sprite-count").and_then(|v| v.parse().ok()).unwrap_or(16);
        if !(1..=SPRITE_MAX_COUNT).contains(&count) {
            eprintln!("--sprite-count must be 1..={SPRITE_MAX_COUNT}");
            std::process::exit(2);
        }
        let shape = build_orb_sprite();
        let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
        w.mem_write(SPRITE_SHAPE_ADDR, &shape).unwrap();
        session.send_raw(w.as_bytes()).unwrap();
        session.sleep_polling(Duration::from_millis(30));
        for frame in 0..(frame_hz * 10) {
            let sprites = build_test_sprites(count, frame);
            let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
            w.sprite_list(&sprites).unwrap();
            session.send_raw(w.as_bytes()).unwrap();
            session.sleep_polling(frame_dt);
        }
        let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
        w.sprite_list(&[]).unwrap().ping(5).unwrap();
        let _ = session.send_raw(w.as_bytes());
        return;
    }

    if has_flag(&args, "--stream-copper") {
        let bars: usize = parse_flag_value(&args, "--copper-bars").and_then(|v| v.parse().ok()).unwrap_or(1).clamp(1, 8);
        let border_only = has_flag(&args, "--border-only");
        for frame in 0..(frame_hz * 10) {
            let entries = build_copper_bars(bars, frame, border_only);
            let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
            w.raster_list(&entries).unwrap();
            if dry_run && frame < 5 {
                println!("[dry-run] frame={frame} bars={bars} splits={} len={}", entries.len(), w.len());
            } else {
                session.send_raw(w.as_bytes()).unwrap();
            }
            session.sleep_polling(frame_dt);
        }
        let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
        w.raster_list(&[]).unwrap().ping(5).unwrap();
        let _ = session.send_raw(w.as_bytes());
        return;
    }

    if has_flag(&args, "--stream-audio") {
        let notes = [261.63, 329.63, 392.00, 523.25];
        for frame in 0..(frame_hz * 12) {
            let freq = notes[((frame / 12) as usize) % notes.len()];
            let regs = build_sid_registers(freq, frame % 12 < 9, 0x0800, ntsc);
            let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
            w.sid_frame(&regs).unwrap().ping((frame & 0x0F) as u8).unwrap();
            session.send_raw(w.as_bytes()).unwrap();
            session.sleep_polling(frame_dt);
        }
        return;
    }

    if has_flag(&args, "--stream-text") {
        let color = [1u8; 40];
        let msgs = ["FRAME A: RUST UDP STREAM ACTIVE", "FRAME B: C64 REMOTE DEMO ENGINE"];
        for idx in 0..40u8 {
            let msg = format!("{} #{idx:02}", msgs[(idx % 2) as usize]);
            let codes = to_c64_screen_codes(&msg);
            let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
            w.mem_write(0xD800, &color)
                .unwrap()
                .mem_write(0x0400, &codes)
                .unwrap()
                .flip(0, 0x14, 0x08, 0x1B)
                .unwrap()
                .ping((idx % 15) + 1)
                .unwrap();
            session.send_raw(w.as_bytes()).unwrap();
            session.sleep_polling(Duration::from_millis(300));
        }
        return;
    }

    // Default: --ping
    let token: u8 = parse_flag_value(&args, "--token").and_then(|v| v.parse().ok()).unwrap_or(5);
    let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
    w.ping(token).unwrap();
    if dry_run {
        println!("[dry-run] {:02x?}", w.as_bytes());
    } else {
        session.send_raw(w.as_bytes()).unwrap();
    }
}
