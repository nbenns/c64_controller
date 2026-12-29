//! Rust equivalent of `host/python/movie.py` (demo REU encoder + remote REU_PLAY controller).

use std::fs::File;
use std::io::Write;

use c64_host::canvas::CanvasMode;
use c64_host::generators::build_plasma_demo;
use c64_host::movie::{build_movie_header, pack_movie_frame};
use c64_host::{
    has_flag, pack_u8_to_digi4, parse_flag_value, C64Session, PacketWriter, SID_CLOCK_NTSC, SID_CLOCK_PAL,
};

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "10.0.0.34".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);

    if has_flag(&args, "--stop") || has_flag(&args, "--play") || has_flag(&args, "--loop") {
        let cmd = if has_flag(&args, "--stop") { 0 } else if has_flag(&args, "--loop") { 2 } else { 1 };
        let mut session = C64Session::connect(&host, port, 6400, false, false).unwrap();
        let mut buf = [0u8; 32];
        let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
        w.reu_play(cmd).unwrap();
        session.send_raw(w.as_bytes()).unwrap();
        println!("[c64-movie] Sent REU_PLAY({cmd}) -> {host}:{port}");
        return;
    }

    let out_path = parse_flag_value(&args, "--output").unwrap_or_else(|| "media/movie.reu".into());
    let ntsc = has_flag(&args, "--ntsc");
    let fps: u32 = parse_flag_value(&args, "--fps").and_then(|v| v.parse().ok()).unwrap_or(30);
    let dur: f64 = parse_flag_value(&args, "--duration").and_then(|v| v.parse().ok()).unwrap_or(6.0);
    let rate: u32 = parse_flag_value(&args, "--audio-rate").and_then(|v| v.parse().ok()).unwrap_or(3600);
    let screen_hz = if ntsc { 60.0 } else { 50.0 };
    let vpf = ((screen_hz / fps as f64).round() as u8).clamp(1, 6);
    let actual_fps = screen_hz / vpf as f64;
    let count = ((dur * actual_fps) as u16).max(1);
    let clock = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
    let aud_bytes = ((rate as f64 / actual_fps / 2.0).round() as usize).clamp(1, 220);
    let aud_rate = aud_bytes as f64 * 2.0 * actual_fps;
    let reload = (clock / aud_rate).round() as u16;

    if let Some(parent) = std::path::Path::new(&out_path).parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let mut f = File::create(&out_path).expect("failed to create output .reu");
    f.write_all(&build_movie_header(CanvasMode::Koala, vpf, aud_bytes as u8, count, reload)).unwrap();
    let notes = [110.0, 130.81, 164.81, 196.0, 220.0, 196.0, 164.81, 130.81];
    let ns = aud_bytes * 2;
    for i in 0..count {
        let bmp = build_plasma_demo(i as u32);
        let mut pcm = vec![128u8; ns];
        for s in 0..ns {
            let t = (i as usize * ns + s) as f64 / aud_rate;
            let freq = notes[(t * 6.0) as usize % notes.len()];
            let lead = (std::f64::consts::TAU * freq * 2.0 * t).sin();
            let bass = if (t * freq) % 1.0 < 0.5 { 0.7 } else { -0.7 };
            pcm[s] = (128.0 + 95.0 * (0.55 * lead + 0.45 * bass)).clamp(0.0, 255.0) as u8;
        }
        let digi = pack_u8_to_digi4(&pcm, 1.3).unwrap();
        f.write_all(&pack_movie_frame(&bmp, &digi)).unwrap();
    }
    println!("[c64-movie] Wrote {count} frames to {out_path}");
}
