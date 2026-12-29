//! Rust equivalent of `host/python/av_stream.py`: live webcam + low-latency 4-bit digi audio via `ffmpeg`.

use std::io::Read;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use c64_host::generators::{build_shade_charset, encode_shade_frame};
use c64_host::{
    has_flag, pack_u8_to_digi4, parse_flag_value, C64Session, C64SparseEntry, PacketWriter,
    COLOR_RAM_ADDR, MAX_UCI_PACKET_BYTES, SID_CLOCK_NTSC, SID_CLOCK_PAL,
};

fn spawn_video(device: &str, fps: u32, mirror: bool) -> std::process::Child {
    let vf = if mirror {
        format!("hflip,scale=80:50,fps={fps}")
    } else {
        format!("scale=80:50,fps={fps}")
    };
    Command::new("ffmpeg")
        .args(["-loglevel", "error", "-f", "v4l2", "-i", device, "-vf", &vf, "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        .stdout(Stdio::piped())
        .spawn()
        .expect("failed to start ffmpeg for video")
}

fn spawn_audio(rate: u32, device: &str, gate: f32, raw: bool) -> std::process::Child {
    let mut args = vec!["-loglevel".into(), "error".into(), "-fflags".into(), "nobuffer".into(), "-flags".into(), "low_delay".into(), "-f".into(), "pulse".into(), "-fragment_size".into(), "512".into(), "-i".into(), device.into()];
    if !raw {
        let lp = ((rate as f32 * 0.43) as u32).min(2600);
        args.push("-af".into());
        args.push(format!("highpass=f=180,lowpass=f={lp},agate=threshold={gate:.3}:ratio=6:attack=3:release=90,acompressor=threshold=0.12:ratio=4:attack=5:release=80:makeup=2"));
    }
    args.extend(["-ac".into(), "1".into(), "-ar".into(), rate.to_string(), "-f".into(), "u8".into(), "-".into()]);
    Command::new("ffmpeg").args(&args).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().expect("failed to start ffmpeg for audio")
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "10.0.0.34".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let no_audio = has_flag(&args, "--no-audio");
    let no_mirror = has_flag(&args, "--no-mirror");
    let raw_audio = has_flag(&args, "--raw-audio");
    let tint: u8 = parse_flag_value(&args, "--color").and_then(|v| v.parse().ok()).unwrap_or(13);
    let rate: u32 = parse_flag_value(&args, "--audio-rate").and_then(|v| v.parse().ok()).unwrap_or(3000);
    let gain: f32 = parse_flag_value(&args, "--gain").and_then(|v| v.parse().ok()).unwrap_or(1.4);
    let gate: f32 = parse_flag_value(&args, "--gate-threshold").and_then(|v| v.parse().ok()).unwrap_or(0.035);
    let device = parse_flag_value(&args, "--device").unwrap_or_else(|| "/dev/video0".into());
    let audio_dev = parse_flag_value(&args, "--audio-device").unwrap_or_else(|| "default".into());
    let fps: u32 = parse_flag_value(&args, "--fps").and_then(|v| v.parse().ok()).unwrap_or(15);
    let dur: f64 = parse_flag_value(&args, "--duration").and_then(|v| v.parse().ok()).unwrap_or(0.0);

    let mut session = C64Session::connect(&host, port, 6400, false, true).unwrap();
    let mut buf = [0u8; MAX_UCI_PACKET_BYTES];

    // Upload 256-char 4-level shaded grayscale charset ($3800) and flip to $3000/$3800 ($D018=$CE)
    let charset = build_shade_charset();
    let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
    w.raster_list(&[]).unwrap().sprite_list(&[]).unwrap().mem_write(0x3800, &charset[..1024]).unwrap();
    session.send_raw(w.as_bytes()).unwrap();
    std::thread::sleep(Duration::from_millis(80));
    let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
    w.mem_write(0x3C00, &charset[1024..]).unwrap();
    session.send_raw(w.as_bytes()).unwrap();
    std::thread::sleep(Duration::from_millis(80));
    let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
    w.mem_rle(COLOR_RAM_ADDR, &vec![tint & 0x0F; 1000]).unwrap()
        .mem_rle(0x3000, &[0u8; 1000]).unwrap()
        .mem_write(0xD021, &[0]).unwrap()
        .flip(0, 0xCE, 0x08, 0x1B).unwrap();
    session.send_raw(w.as_bytes()).unwrap();

    let mut vid = spawn_video(&device, fps, !no_mirror);
    let mut vid_out = vid.stdout.take().unwrap();
    let (v_tx, v_rx) = mpsc::sync_channel::<Vec<u8>>(2);
    thread::spawn(move || {
        let mut frame = vec![0u8; 80 * 50];
        while vid_out.read_exact(&mut frame).is_ok() {
            let _ = v_tx.try_send(frame.clone());
        }
    });

    let mut aud = if !no_audio { Some(spawn_audio(rate, &audio_dev, gate, raw_audio)) } else { None };
    let (a_tx, a_rx) = mpsc::sync_channel::<Vec<u8>>(4);
    let chunk_samples = ((rate / 20) & !1) as usize;
    if let Some(child) = &mut aud {
        let mut aud_out = child.stdout.take().unwrap();
        thread::spawn(move || {
            let mut seg = vec![0u8; chunk_samples];
            while aud_out.read_exact(&mut seg).is_ok() {
                let _ = a_tx.try_send(seg.clone());
            }
        });
    }

    if !no_audio {
        let clock = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
        let latch = (clock / rate as f64).round().clamp(170.0, 65535.0) as u16;
        let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
        w.digi_pcm(&[0x88; 4]).unwrap().mem_write(0xDD04, &latch.to_le_bytes()).unwrap();
        let _ = session.send_raw(w.as_bytes());
    }

    println!("[c64-av] Streaming shade 80x50 ({fps} fps) + {rate} Hz digi -> {host}:{port}");
    let start = Instant::now();
    let mut prev = [0u8; 1000];
    let mut first = true;
    while dur <= 0.0 || start.elapsed().as_secs_f64() < dur {
        session.poll_replies();
        let mut sent = false;
        let mut w = PacketWriter::new(&mut buf, session.next_seq()).unwrap();
        if let Ok(a_raw) = a_rx.try_recv() {
            if let Ok(packed) = pack_u8_to_digi4(&a_raw, gain) {
                let _ = w.digi_pcm(&packed);
                sent = true;
            }
        }
        if let Ok(v_raw) = v_rx.try_recv() {
            let enc = encode_shade_frame(&v_raw);
            if first {
                let _ = w.mem_auto(0x3000, &enc);
                first = false;
            } else {
                let diffs: Vec<C64SparseEntry> = enc
                    .iter()
                    .zip(prev.iter())
                    .enumerate()
                    .filter_map(|(i, (&n, &p))| if n != p { Some(C64SparseEntry { addr: 0x3000 + i as u16, val: n }) } else { None })
                    .collect();
                if !diffs.is_empty() && diffs.len() * 3 < 950 {
                    for chunk in diffs.chunks(250) {
                        let _ = w.mem_sparse(chunk);
                    }
                } else if !diffs.is_empty() {
                    let _ = w.mem_auto(0x3000, &enc);
                }
            }
            prev = enc;
            sent = true;
        }
        if sent {
            let _ = session.send_raw(w.as_bytes());
        } else {
            thread::sleep(Duration::from_millis(4));
        }
    }

    let _ = vid.kill();
    if let Some(mut c) = aud {
        let _ = c.kill();
    }
}
