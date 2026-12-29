//! Rust equivalent of `host/python/bitmap.py` (demos + native `.kla`/`.koa` files).

use std::time::{Duration, Instant};

use c64_host::canvas::{build_bitmap_packets, C64BitmapFrame, CanvasMode};
use c64_host::generators::{build_checker_demo, build_palette_demo, build_plasma_demo};
use c64_host::{has_flag, parse_flag_value, C64Session};

fn load_koala(path: &str) -> Result<C64BitmapFrame, String> {
    let raw = std::fs::read(path).map_err(|e| e.to_string())?;
    let body = if raw.len() == 10003 { &raw[2..] } else { &raw[..] };
    if body.len() != 10001 {
        return Err(format!("expected 10003 or 10001 byte Koala file, got {}", raw.len()));
    }
    Ok(C64BitmapFrame {
        mode: CanvasMode::Koala,
        bitmap: body[0..8000].to_vec(),
        screen: body[8000..9000].to_vec(),
        color_ram: Some(body[9000..10000].to_vec()),
        bg_color: body[10000] & 0x0F,
    })
}

fn send_burst(session: &mut C64Session, pkts: &[Vec<u8>], repeat_last: usize) {
    for (i, pkt) in pkts.iter().enumerate() {
        session.poll_replies();
        if !session.dry_run {
            let times = if i + 1 == pkts.len() { repeat_last } else { 1 };
            for r in 0..times {
                let _ = session.send_raw(pkt);
                if r + 1 < times {
                    std::thread::sleep(Duration::from_millis(40));
                }
            }
            let delay_ms = (pkt.len() as u64 * 80 / 1000).max(10);
            std::thread::sleep(Duration::from_millis(delay_ms));
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "10.0.0.34".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let dry_run = has_flag(&args, "--dry-run");
    let dur: f64 = parse_flag_value(&args, "--duration").and_then(|v| v.parse().ok()).unwrap_or(12.0);
    let file = parse_flag_value(&args, "--file");
    let demo = parse_flag_value(&args, "--demo").unwrap_or_else(|| "palette".into());

    let mut session = C64Session::connect(&host, port, 6400, dry_run, true).unwrap();
    if let Some(path) = file {
        let bmp = load_koala(&path).unwrap();
        let pkts = build_bitmap_packets(&bmp, 0, session.seq, true);
        session.seq = session.seq.wrapping_add(pkts.len() as u8);
        send_burst(&mut session, &pkts, 2);
        if !dry_run && dur > 0.0 { std::thread::sleep(Duration::from_secs_f64(dur)); }
        return;
    }

    match demo.as_str() {
        "checker" | "plasma" => {
            let start = Instant::now();
            let mut frame = 0u32;
            while dur <= 0.0 || start.elapsed().as_secs_f64() < dur {
                let bmp = if demo == "checker" { build_checker_demo(frame) } else { build_plasma_demo(frame) };
                let pkts = build_bitmap_packets(&bmp, (frame & 1) as usize, session.seq, frame == 0);
                session.seq = session.seq.wrapping_add(pkts.len() as u8);
                if dry_run {
                    println!("[dry-run] frame={frame} pkts={}", pkts.len());
                    if frame >= 4 { break; }
                } else {
                    send_burst(&mut session, &pkts, 1);
                }
                frame += 1;
            }
        }
        _ => {
            let bmp = build_palette_demo();
            let pkts = build_bitmap_packets(&bmp, 0, session.seq, true);
            session.seq = session.seq.wrapping_add(pkts.len() as u8);
            send_burst(&mut session, &pkts, 2);
            if !dry_run && dur > 0.0 { std::thread::sleep(Duration::from_secs_f64(dur)); }
        }
    }
}
