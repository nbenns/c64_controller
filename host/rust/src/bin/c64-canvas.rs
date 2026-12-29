//! Rust equivalent of `host/python/canvas.py` progressive drawing primitives demo.

use std::time::Duration;

use c64_host::canvas::{C64Canvas, CanvasMode};
use c64_host::{has_flag, parse_flag_value, C64Session};

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "10.0.0.34".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let dry_run = has_flag(&args, "--dry-run");
    let dur: f64 = parse_flag_value(&args, "--duration").and_then(|v| v.parse().ok()).unwrap_or(6.0);
    let mode = match parse_flag_value(&args, "--mode").as_deref() {
        Some("koala") => CanvasMode::Koala,
        _ => CanvasMode::Hires,
    };

    let mut session = C64Session::connect(&host, port, 6400, dry_run, true).unwrap();
    if mode == CanvasMode::Hires {
        let mut cv = C64Canvas::new(CanvasMode::Hires, 1, 6);
        cv.present(&mut session, 0);
        cv.rect(4, 4, 312, 192, 1, false);
        cv.flush(&mut session, false);
        for deg in (0..360).step_by(30) {
            let rad = (deg as f64).to_radians();
            cv.line(160, 100, 160 + (140.0 * rad.cos()) as i32, 100 + (85.0 * rad.sin()) as i32, 1);
            cv.flush(&mut session, false);
            if !dry_run { std::thread::sleep(Duration::from_millis(80)); }
        }
        cv.circle(160, 100, 48, 1, false);
        cv.ellipse(160, 100, 110, 42, 1, false);
        cv.ellipse(160, 100, 42, 80, 1, false);
        cv.flush(&mut session, false);
        cv.rect(16, 16, 48, 32, 1, true);
        cv.circle(280, 160, 22, 1, true);
        cv.ellipse(276, 40, 28, 14, 1, true);
        cv.flush(&mut session, false);
    } else {
        let mut cv = C64Canvas::new(CanvasMode::Koala, 1, 0);
        cv.present(&mut session, 0);
        cv.rect(2, 2, 156, 196, 14, false);
        cv.flush(&mut session, false);
        cv.rect(14, 14, 40, 32, 2, true);
        cv.rect(106, 14, 40, 32, 5, true);
        cv.flush(&mut session, false);
        cv.circle(80, 100, 52, 3, false);
        cv.circle(80, 100, 30, 7, true);
        cv.flush(&mut session, false);
        cv.ellipse(80, 100, 68, 28, 1, false);
        cv.ellipse(80, 100, 28, 72, 10, false);
        cv.line(4, 195, 155, 4, 13);
        cv.flush(&mut session, false);
    }
    if !dry_run && dur > 0.0 {
        std::thread::sleep(Duration::from_secs_f64(dur));
    }
}
