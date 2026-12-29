#!/usr/bin/env python3
"""REU movie encoder, FTP uploader, and remote UDP player for C64 + Ultimate II+.

Packs full-screen Koala multicolor (160x200) or Hires (320x200) video frames with
optional synchronized 4-bit PCM digi audio into a "C64M" .reu image (10,240 B/frame):

  Header (256 B at REU $000000):
    +0..3   "C64M" magic
    +4      version (0x01)
    +5      mode (0=koala, 1=hires)
    +6      vblanks_per_frame (1=60fps, 2=30fps, 3=20fps, 4=15fps on NTSC)
    +7      audio_bytes_per_frame (0..220 packed 4-bit samples)
    +8..9   frame_count (u16 LE)
    +10..11 audio_timer_reload (u16 LE, CIA2 Timer A latch)

  Each frame (10,240 B = $2800 starting at REU $000100):
    +0x0000  8000 B bitmap
    +0x1F40  1000 B screen RAM
    +0x2328  1000 B Color RAM (koala)
    +0x2710     1 B bg color ($D021, koala)
    +0x2711     1 B reserved
    +0x2712     1 B audio byte count
    +0x2713   220 B max packed 4-bit PCM audio (hi nibble first)

Usage:
  # 1. Build a 5-second 30 fps Koala demo movie with chiptune audio & upload to /Temp/movie.reu:
  python3 host/movie.py --demo --duration 5 --ntsc --upload --host 10.0.0.34

  # 2. Convert any real video file (mp4/mkv/gif/etc.) & upload:
  python3 host/movie.py --input clip.mp4 --duration 10 --fps 20 --ntsc --upload --host 10.0.0.34

  # 3. On Ultimate II+: Enable REU (16 MB), select /Temp/movie.reu -> "Load into REU",
  #    run /Temp/engine.prg, then trigger playback remotely:
  python3 host/movie.py --loop --host 10.0.0.34
  python3 host/movie.py --stop --host 10.0.0.34

  # Self-test:
  python3 host/movie.py --test
"""

# ruff: noqa: E402

import argparse
import ftplib
import math
import os
import shutil
import socket
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from host.bitmap import C64BitmapFrame, convert_image_to_c64
from host.streamer import (
    SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
    build_packet,
    chunk_reu_play,
    pack_u8_to_digi4,
)

MOVIE_MAGIC = b"C64M"
MOVIE_VERSION = 1
HEADER_SIZE = 256
FRAME_SIZE = 10240  # $2800 (40 pages)
MAX_AUDIO_BYTES = 220


def build_movie_header(
    mode: str,
    vblanks_per_frame: int,
    audio_bytes_per_frame: int,
    frame_count: int,
    audio_timer_reload: int,
) -> bytes:
    """Build 256-byte REU movie header ('C64M')."""
    hdr = bytearray(HEADER_SIZE)
    hdr[0:4] = MOVIE_MAGIC
    hdr[4] = MOVIE_VERSION
    hdr[5] = 0 if mode == "koala" else 1
    hdr[6] = vblanks_per_frame & 0xFF
    hdr[7] = audio_bytes_per_frame & 0xFF
    struct.pack_into("<HH", hdr, 8, frame_count & 0xFFFF, audio_timer_reload & 0xFFFF)
    return bytes(hdr)


def pack_movie_frame(bmp: C64BitmapFrame, audio_packed: bytes = b"") -> bytes:
    """Pack one C64BitmapFrame + optional 4-bit audio into exactly 10,240 bytes ($2800)."""
    if len(bmp.bitmap) != 8000 or len(bmp.screen) != 1000:
        raise ValueError("Invalid bitmap/screen size")
    if len(audio_packed) > MAX_AUDIO_BYTES:
        audio_packed = audio_packed[:MAX_AUDIO_BYTES]
    out = bytearray(FRAME_SIZE)
    out[0x0000:0x1F40] = bmp.bitmap
    out[0x1F40:0x2328] = bmp.screen
    if bmp.mode == "koala" and bmp.color_ram is not None:
        out[0x2328:0x2710] = bmp.color_ram
        out[0x2710] = bmp.bg_color & 0x0F
    out[0x2712] = len(audio_packed)
    out[0x2713 : 0x2713 + len(audio_packed)] = audio_packed
    return bytes(out)


def build_demo_movie_frame(frame: int, mode: str = "koala") -> C64BitmapFrame:
    """Fast procedural 3D plasma-tunnel demo frame (generates in ~1 ms/frame!)."""
    bitmap = bytearray(8000)
    screen = bytearray(1000)
    color_ram = bytearray(1000) if mode == "koala" else None
    t = frame * 0.14
    ramp = [0, 6, 14, 3, 13, 1, 7, 10, 2, 4]
    for cy in range(25):
        dy = cy - 12.0
        for cx in range(40):
            dx = cx - 19.5
            dist = math.sqrt(dx * dx + dy * dy)
            ang = math.atan2(dy, dx)
            v = math.sin(dist * 0.55 - t * 1.8) + math.cos(ang * 3.0 + t * 0.9)
            idx = int((v + 2.0) * (len(ramp) - 1) / 4.0)
            idx = max(0, min(len(ramp) - 1, idx))
            c1 = ramp[idx]
            c2 = ramp[(idx + 1) % len(ramp)]
            cell_idx = cy * 40 + cx
            screen[cell_idx] = (c1 << 4) | c2
            base = cell_idx * 8
            if mode == "koala":
                color_ram[cell_idx] = ramp[(idx + 3) % len(ramp)]
                pat = (0x55, 0x5A, 0xAA, 0xAF, 0xFF, 0xAF, 0xAA, 0x5A)
                shift = (frame + cx) & 7
                for r in range(8):
                    bitmap[base + r] = pat[(r + shift) & 7]
            else:
                stripe = 0xF0 if ((int(dist + t * 2) + cx) & 1) else 0x0F
                for r in range(8):
                    bitmap[base + r] = stripe if (r & 2) else (~stripe & 0xFF)
    return C64BitmapFrame(
        mode=mode,
        bitmap=bytes(bitmap),
        screen=bytes(screen),
        color_ram=bytes(color_ram) if color_ram is not None else None,
        bg_color=0,
    )


def build_demo_audio_u8(num_samples: int, sample_rate: int, frame_idx: int) -> bytes:
    """Upbeat synth bass + arpeggio soundtrack in unsigned 8-bit PCM."""
    notes = (110.0, 130.81, 164.81, 196.0, 220.0, 196.0, 164.81, 130.81)
    start_s = frame_idx * num_samples
    out = bytearray(num_samples)
    for i in range(num_samples):
        s = start_s + i
        t = s / sample_rate
        step = int(t * 6.0)
        freq = notes[step % len(notes)]
        lead = math.sin(2.0 * math.pi * freq * 2.0 * t)
        bass = 0.7 if (t * freq) % 1.0 < 0.5 else -0.7
        env = max(0.25, 1.0 - ((t * 6.0) % 1.0) * 0.75)
        val = (0.55 * lead + 0.45 * bass) * env
        out[i] = max(0, min(255, int(128 + 100 * val)))
    return bytes(out)


def encode_movie_from_file(
    path: str,
    out_path: str,
    mode: str,
    duration: float,
    fps: int,
    ntsc: bool,
    reu_mb: int,
    with_audio: bool,
    dither: bool,
    mono: bool = False,
    crop_43: bool = False,
    audio_rate: int = 3600,
) -> int:
    """Convert any video file into a packed 'C64M' .reu movie using ffmpeg + Pillow."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is required to convert video files.")
    from PIL import Image

    screen_hz = 60 if ntsc else 50
    vpf = max(1, min(6, round(screen_hz / fps)))
    actual_fps = screen_hz / vpf
    max_frames = (reu_mb * 1024 * 1024 - HEADER_SIZE) // FRAME_SIZE
    target_frames = min(max_frames, max(1, int(duration * actual_fps)))

    clock = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL
    # Target ~3600 Hz (safe buzz-free CIA2 NMI rate on both 6581 and 8580)
    aud_bytes = 0
    aud_reload = 286
    aud_rate = 0
    aud_raw = b""
    if with_audio:
        target_rate = max(1500, min(8000, audio_rate))
        aud_bytes = min(MAX_AUDIO_BYTES, max(1, int(round((target_rate / actual_fps) / 2.0))))
        aud_rate = int(round(aud_bytes * 2 * actual_fps))
        aud_reload = int(round(clock / aud_rate))
        lp_hz = min(3400, int(aud_rate * 0.44))
        a_cmd = [
            "ffmpeg", "-loglevel", "error", "-i", path,
            "-t", f"{target_frames / actual_fps:.3f}",
            "-af", f"highpass=f=120,lowpass=f={lp_hz},dynaudnorm=f=100:g=7,volume=1.5",
            "-ac", "1", "-ar", str(aud_rate), "-f", "u8", "-",
        ]
        res = subprocess.run(a_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        aud_raw = res.stdout if res.returncode == 0 else b""
        if not aud_raw:
            print("[movie] No audio track decoded; creating silent movie.")
            aud_bytes = 0

    if aud_raw:
        # Remove DC offset and peak-normalize so quiet sources use the full 0..15 4-bit range!
        mean = sum(aud_raw) / len(aud_raw)
        peak = max(1.0, max(abs(x - mean) for x in aud_raw))
        scale = 120.0 / peak
        aud_raw = bytes(max(0, min(255, int(round(128.0 + (x - mean) * scale)))) for x in aud_raw)

    w, h = (160, 200) if mode == "koala" else (320, 200)
    pix = "gray" if (mono and mode == "hires") else "rgb24"
    frame_bytes = w * h * (1 if pix == "gray" else 3)
    vf_parts = []
    if crop_43:
        vf_parts.append("crop=ih*4/3:ih")
    if mono and mode == "hires":
        vf_parts.append("eq=contrast=1.5:brightness=0.06")
    vf_parts.append(f"scale={w}:{h}")
    vf_parts.append(f"fps={actual_fps:.3f}")
    v_cmd = [
        "ffmpeg", "-loglevel", "error", "-i", path,
        "-vf", ",".join(vf_parts),
        "-frames:v", str(target_frames),
        "-f", "rawvideo", "-pix_fmt", pix, "-",
    ]
    proc = subprocess.Popen(v_cmd, stdout=subprocess.PIPE)
    assert proc.stdout is not None

    from host.av_stream import encode_hires_frame
    mono_screen = bytes([0x10] * 1000)

    frames_written = 0
    tmp_path = out_path + ".tmp"
    with open(tmp_path, "wb") as f:
        f.write(b"\x00" * HEADER_SIZE)
        while frames_written < target_frames:
            raw = b""
            while len(raw) < frame_bytes:
                chunk = proc.stdout.read(frame_bytes - len(raw))
                if not chunk:
                    break
                raw += chunk
            if len(raw) < frame_bytes:
                break
            if mono and mode == "hires":
                # Crisp pure white-on-black hires (zero 16-color grey-pair shimmer!)
                bmap = encode_hires_frame(raw, style="dither" if dither else "clean", cell_diff_bits=0)
                bmp = C64BitmapFrame(mode="hires", bitmap=bmap, screen=mono_screen, color_ram=None)
            else:
                img = Image.frombytes("RGB", (w, h), raw)
                bmp = convert_image_to_c64(img, mode=mode, dither=dither)
            aud_packed = b""
            if aud_bytes > 0:
                s0 = frames_written * aud_bytes * 2
                seg = aud_raw[s0 : s0 + aud_bytes * 2]
                if len(seg) < aud_bytes * 2:
                    seg = seg + bytes([128] * (aud_bytes * 2 - len(seg)))
                aud_packed = pack_u8_to_digi4(seg, gain=1.0)
            f.write(pack_movie_frame(bmp, aud_packed))
            frames_written += 1
            if frames_written % 25 == 0:
                print(f"[movie] Encoded {frames_written}/{target_frames} frames...")
        f.seek(0)
        f.write(build_movie_header(mode, vpf, aud_bytes, frames_written, aud_reload))
    proc.wait()
    os.replace(tmp_path, out_path)
    return frames_written


def encode_demo_movie(
    out_path: str,
    mode: str,
    duration: float,
    fps: int,
    ntsc: bool,
    reu_mb: int,
    with_audio: bool,
    audio_rate: int = 3600,
) -> int:
    """Generate a built-in procedural 3D plasma-tunnel REU movie."""
    screen_hz = 60 if ntsc else 50
    vpf = max(1, min(6, round(screen_hz / fps)))
    actual_fps = screen_hz / vpf
    max_frames = (reu_mb * 1024 * 1024 - HEADER_SIZE) // FRAME_SIZE
    count = min(max_frames, max(1, int(duration * actual_fps)))
    clock = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL
    target_rate = max(1500, min(8000, audio_rate))
    aud_bytes = min(MAX_AUDIO_BYTES, max(1, int(round((target_rate / actual_fps) / 2.0)))) if with_audio else 0
    aud_rate = int(round(aud_bytes * 2 * actual_fps)) if aud_bytes else 3600
    aud_reload = int(round(clock / aud_rate))

    with open(out_path, "wb") as f:
        f.write(build_movie_header(mode, vpf, aud_bytes, count, aud_reload))
        for i in range(count):
            bmp = build_demo_movie_frame(i, mode=mode)
            aud_packed = pack_u8_to_digi4(build_demo_audio_u8(aud_bytes * 2, aud_rate, i), gain=1.4) if aud_bytes else b""
            f.write(pack_movie_frame(bmp, aud_packed))
    return count


def upload_reu_ftp(local_path: str, host: str, remote_name: str = "movie.reu") -> None:
    size = os.path.getsize(local_path)
    print(f"[movie] Uploading {local_path} ({size:,} bytes) -> ftp://{host}/Temp/{remote_name}...")
    ftp = ftplib.FTP(host, timeout=15)
    ftp.login()
    ftp.cwd("/Temp")
    with open(local_path, "rb") as f:
        ftp.storbinary(f"STOR {remote_name}", f)
    ftp.quit()
    print(f"[movie] Uploaded! On Ultimate II+: select /Temp/{remote_name} -> 'Load into REU'.")


def send_reu_cmd(host: str, port: int, cmd: int) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", 6400))
    except OSError:
        pass
    pkt = build_packet(0, [chunk_reu_play(cmd)])
    sock.sendto(pkt, (host, port))
    sock.close()
    label = {0: "STOP", 1: "PLAY", 2: "LOOP"}.get(cmd, str(cmd))
    print(f"[movie] Sent REU_PLAY({label}) -> {host}:{port}")


def run_self_tests() -> None:
    import tempfile
    print("[movie-test] Verifying 'C64M' REU movie header, frame packing & audio sync...")
    with tempfile.NamedTemporaryFile(suffix=".reu") as tmp:
        n = encode_demo_movie(tmp.name, mode="koala", duration=0.5, fps=30, ntsc=True, reu_mb=16, with_audio=True)
        assert n == 15, f"expected 15 frames (0.5s @ 30fps), got {n}"
        data = open(tmp.name, "rb").read()
        assert len(data) == HEADER_SIZE + n * FRAME_SIZE
        assert data[0:4] == b"C64M" and data[4] == 1 and data[5] == 0 and data[6] == 2
        aud_len = data[7]
        assert aud_len == 60  # 120 samples * 30 fps = 3600 Hz
        f_count, reload_val = struct.unpack_from("<HH", data, 8)
        assert f_count == 15 and 280 <= reload_val <= 290
        f0 = data[HEADER_SIZE : HEADER_SIZE + FRAME_SIZE]
        assert f0[0x2712] == aud_len
    # Verify higher-rate 6000 Hz audio option (150 B/frame @ 20 fps)
    with tempfile.NamedTemporaryFile(suffix=".reu") as tmp:
        n = encode_demo_movie(tmp.name, mode="koala", duration=0.25, fps=20, ntsc=True, reu_mb=16, with_audio=True, audio_rate=6000)
        hdr = open(tmp.name, "rb").read(16)
        assert n == 5 and hdr[7] == 150
        _, rel = struct.unpack_from("<HH", hdr, 8)
        assert rel == round(SID_CLOCK_NTSC / 6000), f"unexpected 6000 Hz reload: {rel}"
    print("[movie-test] All REU movie encoder self-tests PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="REU Movie Encoder & Remote Player for C64 + Ultimate II+")
    parser.add_argument("--input", help="Input video file (.mp4/.mkv/.mov/.gif/.webm)")
    parser.add_argument("--demo", action="store_true", help="Generate procedural 3D plasma-tunnel movie")
    parser.add_argument("--output", default="/tmp/opencode/movie.reu", help="Output .reu file path")
    parser.add_argument("--mode", choices=["koala", "hires"], default="koala", help="Bitmap mode (default: koala)")
    parser.add_argument("--fps", type=int, default=30, help="Target FPS (15/20/30/60, default: 30)")
    parser.add_argument("--duration", type=float, default=6.0, help="Max movie duration in seconds (default: 6)")
    parser.add_argument("--reu-mb", type=int, default=16, help="REU size in MB (default: 16)")
    parser.add_argument("--ntsc", action="store_true", help="NTSC timing (60 Hz); default PAL (50 Hz)")
    parser.add_argument("--no-audio", action="store_true", help="Encode video without digi audio")
    parser.add_argument("--audio-rate", type=int, default=3600,
                        help="Target 4-bit digi audio rate in Hz (1500..8000, default: 3600; auto-capped to 220 B/frame)")
    parser.add_argument("--no-dither", action="store_true", help="Disable dithering")
    parser.add_argument("--mono", action="store_true", help="Clean monochrome white-on-black hires (best for B&W films)")
    parser.add_argument("--crop-43", action="store_true", help="Center-crop source video to 4:3 (removes pillarboxes)")
    parser.add_argument("--upload", action="store_true", help="Upload .reu to /Temp/movie.reu via FTP")
    parser.add_argument("--host", default="10.0.0.34", help="C64 Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="C64 engine UDP port")
    parser.add_argument("--play", action="store_true", help="Send REU_PLAY(1) (play once) over UDP")
    parser.add_argument("--loop", action="store_true", help="Send REU_PLAY(2) (loop) over UDP")
    parser.add_argument("--stop", action="store_true", help="Send REU_PLAY(0) (stop) over UDP")
    parser.add_argument("--test", action="store_true", help="Run automated movie self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    if args.stop:
        send_reu_cmd(args.host, args.port, 0)
        return
    if args.play or args.loop:
        send_reu_cmd(args.host, args.port, 2 if args.loop else 1)
        return

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    if args.input:
        print(f"[movie] Converting {args.input} -> {args.output} ({args.mode}, target {args.fps} fps)...")
        n = encode_movie_from_file(
            args.input, args.output, args.mode, args.duration, args.fps,
            args.ntsc, args.reu_mb, not args.no_audio, not args.no_dither,
            mono=args.mono, crop_43=args.crop_43, audio_rate=args.audio_rate,
        )
    else:
        print(f"[movie] Generating procedural demo -> {args.output} ({args.mode}, target {args.fps} fps)...")
        n = encode_demo_movie(
            args.output, args.mode, args.duration, args.fps,
            args.ntsc, args.reu_mb, not args.no_audio, audio_rate=args.audio_rate,
        )
    size = os.path.getsize(args.output)
    print(f"[movie] Wrote {n} frames ({size:,} bytes) to {args.output}")
    if args.upload:
        upload_reu_ftp(args.output, args.host)


if __name__ == "__main__":
    main()
