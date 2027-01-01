#!/usr/bin/env python3
"""Stream YouTube videos (or any URL/local video file) live to a Commodore 64.

Resolves stream URLs via `yt-dlp` (optional for direct URLs/local files), decodes
video & audio in real time with `ffmpeg`, and streams to `c64/engine.prg` using the
same codecs and ACK_REQ flow control as `av_stream.py` (shade, quarter, color, hires,
hires-gray, hires-color, plus --full-frame double buffering and --crop-43!).

Prerequisites:
    sudo dnf install -y yt-dlp ffmpeg    # Fedora (or: pip install yt-dlp)

Usage:
    python3 -m host.python.youtube --host <C64_IP> --ntsc "https://www.youtube.com/watch?v=..."
    python3 -m host.python.youtube --host <C64_IP> --ntsc --mode shade --crop-43 "<URL>"
    python3 -m host.python.youtube --host <C64_IP> --ntsc --mode color --crop-43 "<URL>"
    python3 -m host.python.youtube --host <C64_IP> --ntsc --mode hires-gray --full-frame "<URL>"
    python3 -m host.python.youtube --host <C64_IP> --ntsc --start 0:30 --duration 60 "<URL>"
    python3 -m host.python.youtube --host <C64_IP> --ntsc local_clip.mp4
    python3 -m host.python.youtube --test
"""

import argparse
import math
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

# Allow direct script execution (`python3 host/python/youtube.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from host.python.av_stream import _reader_thread
from host.python.bitmap import build_bitmap_packets
from host.python.palette import (
    C64BitmapFrame,
    encode_hires_color_frame,
    encode_hires_frame,
    encode_hires_gray_frame,
    encode_koala_live_frame,
    temporal_smooth,
)
from host.python.protocol import (
    DIGI_RATE_NTSC,
    DIGI_RATE_PAL,
    MAX_UCI_PACKET_BYTES,
    build_packet,
    chunk_ack_req,
    chunk_digi_pcm,
    chunk_flip,
    chunk_input_sub,
    chunk_mem_auto,
    pack_u8_to_digi4,
)
from host.python.transport import UdpClient
from host.python.video_codec import (
    COLOR_RAM_ADDR,
    HIRES_BMP_ADDR,
    HIRES_SCR_ADDR,
    IDLE_D016,
    IDLE_D018,
    QUARTER_SCR_ADDR,
    build_cleanup_packet,
    build_delta_chunks,
    build_digi_rate_chunk,
    build_hires_cell_chunks,
    build_video_init_packets,
    build_xor_rle_chunks,
    encode_color_frame,
    encode_quarter_frame,
    encode_shade_color_frame,
    encode_shade_frame,
    generate_test_tone_u8,
    generate_test_video,
    pack_chunks_to_packets,
    pack_soft_digi4,
)

VIDEO_MODES = ("shade", "shade-color", "quarter", "color", "koala", "hires", "hires-gray", "hires-color")


def mode_geometry(mode: str) -> tuple[int, int, str]:
    """Return (width, height, ffmpeg pix_fmt) for a C64 video mode."""
    if mode in ("shade", "quarter"):
        return 80, 50, "gray"
    if mode == "shade-color":
        return 80, 50, "rgb24"
    if mode == "color":
        return 40, 25, "rgb24"
    if mode == "koala":
        return 160, 200, "rgb24"
    if mode == "hires-color":
        return 320, 200, "rgb24"
    return 320, 200, "gray"


def is_youtube_or_page_url(source: str) -> bool:
    """True for URLs that should be resolved via yt-dlp rather than opened directly."""
    low = source.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return False
    # Direct media files can go straight to ffmpeg without yt-dlp
    path_only = low.split("?", 1)[0]
    if path_only.endswith((".mp4", ".mkv", ".webm", ".mov", ".avi", ".gif", ".m3u8")):
        return False
    return True


def parse_ytdlp_urls(stdout: str) -> tuple[str, str]:
    """Parse `yt-dlp -g` output into (video_url, audio_url)."""
    urls = [ln.strip() for ln in stdout.splitlines() if ln.strip().startswith(("http://", "https://"))]
    if not urls:
        raise RuntimeError("yt-dlp did not return any playable stream URL")
    if len(urls) == 1:
        return urls[0], urls[0]
    return urls[0], urls[1]


def resolve_stream_urls(source: str, max_height: int = 480) -> tuple[str, str, str]:
    """Return (video_url, audio_url, title) for a YouTube URL, direct URL, or local file."""
    if not is_youtube_or_page_url(source):
        return source, source, os.path.basename(source) or source

    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        raise RuntimeError(
            "yt-dlp is required for YouTube URLs. Install it with:\n"
            "  sudo dnf install -y yt-dlp    (or: pip install --user yt-dlp)"
        )
    fmt = f"bv*[height<={max_height}]+ba/b[height<={max_height}]/best"
    print(f"[yt] Resolving stream via yt-dlp (<= {max_height}p)...")
    res = subprocess.run(
        [ytdlp, "--no-playlist", "-f", fmt, "--print", "title", "-g", source],
        capture_output=True,
        text=True,
        timeout=45,
    )
    if res.returncode != 0:
        err = (res.stderr or res.stdout).strip().splitlines()
        raise RuntimeError(f"yt-dlp failed: {err[-1] if err else res.returncode}")
    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    title = next((ln for ln in lines if not ln.startswith(("http://", "https://"))), source)
    v_url, a_url = parse_ytdlp_urls(res.stdout)
    return v_url, a_url, title


def build_ytdlp_video_cmd(
    source: str,
    max_height: int = 360,
    start: str | None = None,
    cookies_from_browser: str | None = None,
    temp_dir: str | None = None,
) -> list[str]:
    """Stream video-only to stdout, preferring HLS (m3u8) to avoid YouTube DASH 403s."""
    fmt = f"bv*[height<={max_height}][protocol^=m3u8]/b[height<={max_height}]/bv*[height<={max_height}]/bv*/b"
    cmd = ["yt-dlp", "--no-playlist", "--quiet", "--no-warnings", "-f", fmt]
    if temp_dir:
        cmd.extend(["-P", f"temp:{temp_dir}"])
    if start:
        cmd.extend(["--download-sections", f"*{start}-inf"])
    if cookies_from_browser:
        cmd.extend(["--cookies-from-browser", cookies_from_browser])
    cmd.extend(["-o", "-", source])
    return cmd


def build_ytdlp_audio_cmd(
    source: str,
    start: str | None = None,
    cookies_from_browser: str | None = None,
    temp_dir: str | None = None,
) -> list[str]:
    """Stream audio-only to stdout, preferring HLS (m3u8) to avoid YouTube HTTPS DASH 403s.

    Each yt-dlp process runs in its own isolated temp_dir + cwd, so HLS fragments never collide.
    """
    fmt = "ba[protocol^=m3u8]/ba[ext=webm]/ba[ext=m4a]/ba"
    cmd = ["yt-dlp", "--no-playlist", "--quiet", "--no-warnings", "-f", fmt]
    if temp_dir:
        cmd.extend(["-P", f"temp:{temp_dir}"])
    if start:
        cmd.extend(["--download-sections", f"*{start}-inf"])
    if cookies_from_browser:
        cmd.extend(["--cookies-from-browser", cookies_from_browser])
    cmd.extend(["-o", "-", source])
    return cmd


def build_ffmpeg_video_cmd(
    input_spec: str,
    mode: str,
    fps: int,
    crop_43: bool = False,
    start: str | None = None,
    duration: float = 0.0,
    brightness: float = 1.0,
) -> list[str]:
    w, h, pix = mode_geometry(mode)
    v_filters: list[str] = []
    if crop_43:
        v_filters.append("crop=ih*4/3:ih")
    v_filters.append(f"scale={w}:{h}:flags=area")
    if brightness != 1.0:
        # Gamma + mild contrast lift makes dark games/movies pop cleanly in all C64 modes
        gamma = max(0.3, min(3.0, brightness))
        v_filters.append(f"eq=gamma={gamma:.2f}:contrast=1.18")
    v_filters.append(f"fps={fps}")
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-re"]
    if input_spec.startswith(("http://", "https://")):
        cmd.extend(["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"])
    if start and input_spec != "pipe:0":
        cmd.extend(["-ss", start])
    cmd.extend(["-i", input_spec])
    if duration > 0:
        cmd.extend(["-t", f"{duration:.3f}"])
    cmd.extend(["-an", "-vf", ",".join(v_filters), "-f", "rawvideo", "-pix_fmt", pix, "pipe:1"])
    return cmd


def build_ffmpeg_audio_cmd(
    input_spec: str,
    sample_rate: int,
    start: str | None = None,
    duration: float = 0.0,
) -> list[str]:
    # Keep the 24 dB/oct brickwall that eliminated beeps/boops, relax agate (so soft words
    # never cut out), and lift speech makeup slightly so quiet syllables stay above 4-bit 1-LSB.
    # Steep 24 dB/oct brickwall + gentle vocal presence EQ (keeps voices bright & intelligible,
    # while blocking >Nyquist aliases that cause beeps/boops).
    lp = min(2250, int(sample_rate * 0.44))
    af = (
        f"highpass=f=220:p=2,lowpass=f={lp}:p=2,lowpass=f={lp}:p=2,"
        "equalizer=f=1400:t=q:w=1.2:g=4,"
        "agate=threshold=0.010:ratio=2:attack=3:release=180,"
        "acompressor=threshold=0.10:ratio=3:attack=6:release=140:makeup=2.8,"
        "alimiter=limit=0.92"
    )
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error"]
    if input_spec.startswith(("http://", "https://")):
        cmd.extend(["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"])
    if start and input_spec != "pipe:0":
        cmd.extend(["-ss", start])
    cmd.extend(["-i", input_spec])
    if duration > 0:
        cmd.extend(["-t", f"{duration:.3f}"])
    cmd.extend(["-vn", "-af", af, "-f", "u8", "-ac", "1", "-ar", str(sample_rate), "pipe:1"])
    return cmd


def get_ytdlp_title(source: str) -> str:
    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        return source
    try:
        res = subprocess.run(
            [ytdlp, "--no-playlist", "--no-warnings", "--print", "title", source],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip().splitlines()[0]
    except Exception:
        pass
    return source


def pack_soft_digi4(pcm_u8: bytes, gain: float = 2.2) -> bytes:
    """DC-center and soft-limit (tanh) before 4-bit packing for clean 8580 SID playback."""
    if gain <= 1.05:
        return pack_u8_to_digi4(pcm_u8, gain=gain)
    mean = sum(pcm_u8) / max(1, len(pcm_u8))
    scale = gain / 120.0
    shaped = bytes(
        max(0, min(255, int(round(128.0 + 120.0 * math.tanh((b - mean) * scale)))))
        for b in pcm_u8
    )
    return pack_u8_to_digi4(shaped, gain=1.0)


def _audio_reader_thread(
    proc: subprocess.Popen,
    frame_bytes: int,
    q: queue.Queue,
    stop_evt: threading.Event,
    eof_evt: threading.Event,
) -> None:
    """Lossless blocking audio reader: applies pipe backpressure instead of dropping chunks."""
    assert proc.stdout is not None
    try:
        while not stop_evt.is_set():
            data = bytearray()
            while len(data) < frame_bytes and not stop_evt.is_set():
                chunk = proc.stdout.read(frame_bytes - len(data))
                if not chunk:
                    return
                data.extend(chunk)
            while not stop_evt.is_set():
                try:
                    q.put(bytes(data), timeout=0.05)
                    break
                except queue.Full:
                    continue
    finally:
        eof_evt.set()


def run_self_tests() -> None:
    print("[yt-test] Verifying YouTube URL parser, ffmpeg builders & all C64 video modes...")
    assert is_youtube_or_page_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert is_youtube_or_page_url("https://youtu.be/dQw4w9WgXcQ")
    assert not is_youtube_or_page_url("clip.mp4")
    assert not is_youtube_or_page_url("https://example.com/video.mp4")

    v1, a1 = parse_ytdlp_urls("My Video Title\nhttps://example.com/muxed.mp4\n")
    assert v1 == a1 == "https://example.com/muxed.mp4"
    v2, a2 = parse_ytdlp_urls("My Video Title\nhttps://example.com/v.mp4\nhttps://example.com/a.m4a\n")
    assert v2 == "https://example.com/v.mp4" and a2 == "https://example.com/a.m4a"

    vcmd = build_ffmpeg_video_cmd("pipe:0", "hires-gray", 6, crop_43=True, duration=15)
    assert "-re" in vcmd and "pipe:0" in vcmd and "crop=ih*4/3:ih" in ",".join(vcmd)
    acmd = build_ffmpeg_audio_cmd("pipe:0", 3600, duration=15)
    assert "pipe:0" in acmd and "3600" in acmd
    yv = build_ytdlp_video_cmd("https://youtu.be/abc", max_height=360, start="0:30", cookies_from_browser="firefox", temp_dir="/tmp/v")
    assert "protocol^=m3u8" in " ".join(yv) and "temp:/tmp/v" in yv and "--cookies-from-browser" in yv
    ya = build_ytdlp_audio_cmd("https://youtu.be/abc", start="0:30", temp_dir="/tmp/a")
    assert "ba[protocol^=m3u8]" in " ".join(ya) and "temp:/tmp/a" in ya

    for mode in VIDEO_MODES:
        w, h, pix = mode_geometry(mode)
        raw = generate_test_video(mode, 0)
        assert len(raw) == w * h * (3 if pix == "rgb24" else 1), f"bad frame size for {mode}"
        init_pkts, _ = build_video_init_packets(mode, 1, 0)
        assert init_pkts and all(len(p) <= MAX_UCI_PACKET_BYTES for p in init_pkts)
    sc_codes, sc_cols = encode_shade_color_frame(generate_test_video("shade-color", 0))
    assert len(sc_codes) == 1000 and len(sc_cols) == 1000 and len(set(sc_cols)) > 2
    kf = encode_koala_live_frame(generate_test_video("koala", 0))
    assert kf.mode == "koala" and len(kf.bitmap) == 8000 and kf.color_ram is not None and len(kf.color_ram) == 1000
    ok_b, ok_s = encode_hires_color_frame(generate_test_video("hires-color", 0), style="atkinson", solver="oklab")
    assert len(ok_b) == 8000 and len(ok_s) == 1000 and len(set(ok_s)) > 2
    # Soft tanh limiter packs 256 samples -> 128 pairs without hard clipping
    test_pcm = bytes([0, 128, 255, 128] * 64)
    sp = pack_soft_digi4(test_pcm, gain=2.5)
    assert len(sp) == 128
    print(f"[yt-test] URL parsing, ffmpeg cmds & all {len(VIDEO_MODES)} modes: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Stream YouTube videos (or local/URL clips) live to a C64")
    parser.add_argument("source", nargs="?", help="YouTube URL, direct video URL, or local file path")
    parser.add_argument("--host", default="192.168.1.64", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--source-port", type=int, default=6400, help="Local UDP source port")
    parser.add_argument("--ntsc", action="store_true", help="NTSC timing (default PAL)")
    parser.add_argument("--mode", choices=VIDEO_MODES, default="shade",
                        help="Video mode (default: shade 80x50 4-level grayscale)")
    parser.add_argument("--hires-style", choices=["clean", "wide", "dither", "atkinson"], default="wide",
                        help="Hires encoding style for hires* modes (default: wide; atkinson uses OKLab+k-means)")
    parser.add_argument("--hires-solver", choices=["fast", "oklab"], default="fast",
                        help="Color-pair solver for hires-color (fast=RGB LUT, oklab=perceptual OKLab+2-means)")
    parser.add_argument("--brightness", type=float, default=1.0,
                        help="Gamma/brightness lift for ALL modes (e.g. 1.35 for dark games; default: 1.0)")
    parser.add_argument("--attr-deadband", type=int, default=18,
                        help="Per-cell $4000 color hysteresis in hires-gray/color delta mode (default: 18)")
    parser.add_argument("--full-frame", action="store_true",
                        help="Double-buffered full frame refresh (zero artifacts, Bank 1<->2 for hires*)")
    parser.add_argument("--no-xor", action="store_true", help="Stateless cell-aligned updates in hires* delta mode")
    parser.add_argument("--interlace", action="store_true", help="Alternate even/odd scanlines in hires* delta mode")
    parser.add_argument("--crop-43", action="store_true", help="Center-crop 16:9 video to 4:3 C64 aspect ratio")
    parser.add_argument("--color", type=int, default=1, help="Tint color 0..15 for quarter/hires (default: 1 white)")
    parser.add_argument("--fps", type=int, default=0, help="Target FPS (0 = auto per mode)")
    parser.add_argument("--start", help="Start timestamp (e.g. 0:30 or 01:15:00)")
    parser.add_argument("--duration", type=float, default=0.0, help="Max playback seconds (0 = full video)")
    parser.add_argument("--max-height", type=int, default=360, help="Max yt-dlp source height (default: 360)")
    parser.add_argument("--cookies-from-browser", help="Pass browser cookies to yt-dlp (e.g. firefox, chrome)")
    parser.add_argument("--no-audio", action="store_true", help="Disable 4-bit DIGI_PCM audio")
    parser.add_argument("--audio-only", action="store_true", help="Stream audio only (skips video init & frames for isolation testing)")
    parser.add_argument("--audio-rate", type=int, default=5000,
                        help="4-bit digi sample rate in Hz (1500..6000, default: 5000 bright voice; 0 = native 3576/3445)")
    parser.add_argument("--gain", type=float, default=2.5, help="Audio gain multiplier for 4-bit digi (default: 2.5, soft tanh)")
    parser.add_argument("--pkt-delay-us", type=int, default=85, help="Open-loop pacing delay us/byte (no-ack)")
    parser.add_argument("--no-ack", action="store_true", help="Disable ACK_REQ flow control")
    parser.add_argument("--test-pattern", action="store_true", help="Stream synthetic test video/audio (no URL needed)")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    if args.audio_only and args.no_audio:
        parser.error("Cannot combine --audio-only and --no-audio")

    if not args.test_pattern and not args.source:
        parser.error("Provide a YouTube URL / video file path (or pass --test-pattern / --test)")

    if not args.test_pattern and not shutil.which("ffmpeg"):
        print("[yt] ERROR: ffmpeg is required. Install with: sudo dnf install -y ffmpeg", file=sys.stderr)
        sys.exit(1)

    use_ytdlp = (not args.test_pattern) and is_youtube_or_page_url(args.source)
    if args.test_pattern:
        title = "TEST PATTERN"
    elif use_ytdlp:
        if not shutil.which("yt-dlp"):
            print(
                "[yt] ERROR: yt-dlp is required for YouTube URLs. Install with:\n"
                "  sudo dnf install -y yt-dlp    (or: pip install --user yt-dlp)",
                file=sys.stderr,
            )
            sys.exit(1)
        print(f"[yt] Fetching title & streaming via yt-dlp -> ffmpeg (<= {args.max_height}p, no 403s)...")
        title = get_ytdlp_title(args.source)
    else:
        title = os.path.basename(args.source) or args.source

    sample_rate = max(1500, min(6000, args.audio_rate if args.audio_rate > 0 else (DIGI_RATE_NTSC if args.ntsc else DIGI_RATE_PAL)))
    rate_chunk = build_digi_rate_chunk(sample_rate, args.ntsc)
    if args.fps > 0:
        target_fps = args.fps
    elif args.full_frame:
        target_fps = 6 if args.mode == "shade-color" else 8 if args.mode in ("shade", "quarter", "color") else 2
    else:
        target_fps = 10 if args.mode == "shade-color" else 12 if args.mode in ("shade", "quarter", "color") else 5

    w, h, pix = mode_geometry(args.mode)
    v_bytes = w * h * (3 if pix == "rgb24" else 1)
    # Keep chunk_digi payload strictly <= 240 B (480 samples) even at 6000 Hz!
    aud_samples_per_pkt = min(480, (sample_rate // 15) & ~1)
    base_addr = QUARTER_SCR_ADDR if args.mode in ("shade", "shade-color", "quarter") else COLOR_RAM_ADDR if args.mode == "color" else HIRES_BMP_ADDR
    max_vid_bytes = 1200 if args.mode in ("shade", "shade-color", "quarter", "color") else 1400

    client = UdpClient(args.host, args.port, args.source_port)
    sock = client.sock
    target = client.target
    stop_evt = threading.Event()
    vid_q: queue.Queue = queue.Queue(maxsize=2)
    aud_q: queue.Queue = queue.Queue(maxsize=16)
    ytv_proc: subprocess.Popen | None = None
    yta_proc: subprocess.Popen | None = None
    vid_proc: subprocess.Popen | None = None
    aud_proc: subprocess.Popen | None = None
    ytv_tmp: str | None = None
    yta_tmp: str | None = None
    vid_eof = threading.Event()
    aud_eof = threading.Event()

    def reader_with_eof(proc: subprocess.Popen, nbytes: int, q: queue.Queue, eof_evt: threading.Event, drop_old: bool) -> None:
        _reader_thread(proc, nbytes, q, stop_evt, drop_old)
        eof_evt.set()

    if not args.test_pattern:
        if not args.audio_only:
            if use_ytdlp:
                ytv_tmp = tempfile.mkdtemp(prefix="c64_ytv_")
                ytv_proc = subprocess.Popen(
                    build_ytdlp_video_cmd(args.source, max_height=args.max_height, start=args.start, cookies_from_browser=args.cookies_from_browser, temp_dir=ytv_tmp),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    cwd=ytv_tmp,
                    start_new_session=True,
                )
                vid_proc = subprocess.Popen(
                    build_ffmpeg_video_cmd("pipe:0", args.mode, target_fps, args.crop_43, None, args.duration, brightness=args.brightness),
                    stdin=ytv_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=v_bytes,
                    start_new_session=True,
                )
                assert ytv_proc.stdout is not None
                ytv_proc.stdout.close()
            else:
                vid_proc = subprocess.Popen(
                    build_ffmpeg_video_cmd(args.source, args.mode, target_fps, args.crop_43, args.start, args.duration, brightness=args.brightness),
                    stdout=subprocess.PIPE,
                    bufsize=v_bytes,
                    start_new_session=True,
                )
            threading.Thread(target=reader_with_eof, args=(vid_proc, v_bytes, vid_q, vid_eof, True), daemon=True).start()
        else:
            vid_eof.set()

        if not args.no_audio:
            if use_ytdlp:
                yta_tmp = tempfile.mkdtemp(prefix="c64_yta_")
                yta_proc = subprocess.Popen(
                    build_ytdlp_audio_cmd(args.source, start=args.start, cookies_from_browser=args.cookies_from_browser, temp_dir=yta_tmp),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    cwd=yta_tmp,
                    start_new_session=True,
                )
                aud_proc = subprocess.Popen(
                    build_ffmpeg_audio_cmd("pipe:0", sample_rate, None, args.duration),
                    stdin=yta_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=aud_samples_per_pkt,
                    start_new_session=True,
                )
                assert yta_proc.stdout is not None
                yta_proc.stdout.close()
            else:
                aud_proc = subprocess.Popen(
                    build_ffmpeg_audio_cmd(args.source, sample_rate, args.start, args.duration),
                    stdout=subprocess.PIPE,
                    bufsize=aud_samples_per_pkt,
                    start_new_session=True,
                )
            threading.Thread(target=_audio_reader_thread, args=(aud_proc, aud_samples_per_pkt, aud_q, stop_evt, aud_eof), daemon=True).start()
        else:
            aud_eof.set()

    seq = 0
    opened_tx_sock = False
    region = "NTSC" if args.ntsc else "PAL"
    print(f"[yt] '{title}' -> {target[0]}:{target[1]} ({region})")
    if args.audio_only:
        print(f"[yt] mode=audio-only audio={sample_rate} Hz (screen blanked $D011=$0B for zero badline jitter)")
    else:
        print(f"[yt] mode={args.mode} ({target_fps} fps, {'full-frame' if args.full_frame else 'deltas'}) "
              f"audio={'off' if args.no_audio else f'{sample_rate} Hz'} crop43={args.crop_43}")
    print("[yt] Press Ctrl+C to stop.")

    try:
        if args.audio_only:
            # Blank VIC-II display ($D011 bit 4 = 0) to eliminate 100% of badline DMA stalls
            sock.sendto(build_packet(seq, [chunk_flip(0, IDLE_D018, d016=IDLE_D016, d011=0x0B)]), target)
            seq = (seq + 1) & 0xFF
            time.sleep(0.025)
        else:
            init_pkts, seq = build_video_init_packets(args.mode, args.color, seq)
            for p in init_pkts:
                sock.sendto(p, target)
                time.sleep(max(0.015, len(p) * 0.00008))

        ack_active = False
        ack_tok = 2
        ack_waiting: int | None = None
        ack_deadline = 0.0
        if not args.no_ack:
            sock.sendto(build_packet(seq, [chunk_input_sub(client.local_ip_for_target(), port=args.port, interval=255)]), target)
            seq = (seq + 1) & 0xFF
            opened_tx_sock = True
            time.sleep(0.03)
            sock.sendto(build_packet(seq, [chunk_ack_req(1)]), target)
            seq = (seq + 1) & 0xFF
            p_end = time.monotonic() + 0.20
            while time.monotonic() < p_end:
                _, tok = client.poll_replies()
                target = client.target
                if tok == 1:
                    ack_active = True
                    break
                time.sleep(0.004)
            print(f"[yt] ACK flow control: {'ACTIVE' if ack_active else 'OFF (paced)'}")

        # Wait briefly for the first video frame before priming audio so A/V start in sync at t=0
        if not args.test_pattern and not args.audio_only:
            v_wait = time.monotonic() + 10.0
            while vid_q.empty() and not vid_eof.is_set() and time.monotonic() < v_wait:
                time.sleep(0.02)

        # Three-stage DIGI_PCM prime (~480 B = ~200-300 ms cushion, half of the 1 KB C64 ring buffer)
        # sent BEFORE setting custom CIA2 Timer A rate so engine.prg doesn't reset $DD04/$DD05.
        eff_gain = 1.0 if args.test_pattern else args.gain
        tone_state = [0.0, 0]
        if not args.no_audio:
            primed = 0
            p_deadline = time.monotonic() + 8.0
            while primed < 3 and time.monotonic() < p_deadline:
                if args.test_pattern:
                    raw_a = generate_test_tone_u8(aud_samples_per_pkt, sample_rate, tone_state)
                else:
                    if aud_eof.is_set() and aud_q.empty():
                        break
                    try:
                        raw_a = aud_q.get(timeout=0.2)
                    except queue.Empty:
                        continue
                sock.sendto(build_packet(seq, [chunk_digi_pcm(pack_soft_digi4(raw_a, gain=eff_gain))]), target)
                seq = (seq + 1) & 0xFF
                time.sleep(0.020)
                if primed == 0:
                    # Send rate_chunk reliably (twice, with ACK wait when active) so pitch is exact
                    for _ in range(2 if not ack_active else 1):
                        sock.sendto(build_packet(seq, [rate_chunk]), target)
                        seq = (seq + 1) & 0xFF
                        time.sleep(0.020)
                    if ack_active:
                        sock.sendto(build_packet(seq, [rate_chunk, chunk_ack_req(ack_tok)]), target)
                        seq = (seq + 1) & 0xFF
                        w_end = time.monotonic() + 0.15
                        while time.monotonic() < w_end:
                            _, got_t = client.poll_replies()
                            target = client.target
                            if got_t == ack_tok:
                                break
                            time.sleep(0.003)
                        ack_tok = (ack_tok + 1) & 0xFF
                primed += 1

        prev_encoded: bytes | None = None
        prev_screen: bytes | None = None
        prev_color: bytes | None = None
        prev_raw_v: bytes | None = None
        thresh_state = [-1.0]
        full_bank_idx = 0
        heal_row = 0
        frame = 0
        video_dt = 1.0 / target_fps
        audio_dt = aud_samples_per_pkt / sample_rate
        start_t = time.monotonic()
        next_v = start_t
        next_a = start_t
        stat_t = start_t
        stat_frames = 0
        stat_vbytes = 0
        stat_aud_miss = 0
        stat_aud_sent = 0

        while True:
            now = time.monotonic()
            if args.duration > 0 and (now - start_t) >= args.duration:
                break
            if not args.test_pattern and vid_eof.is_set() and vid_q.empty() and (args.no_audio or (aud_eof.is_set() and aud_q.empty())):
                print("\n[yt] Playback finished.")
                break

            _, got_ack = client.poll_replies()
            target = client.target
            if ack_waiting is not None and (got_ack == ack_waiting or now >= ack_deadline):
                ack_waiting = None

            sent_any = False
            aud_chunk: bytes | None = None
            if not args.no_audio and now >= next_a:
                if args.test_pattern:
                    raw_a = generate_test_tone_u8(aud_samples_per_pkt, sample_rate, tone_state)
                else:
                    try:
                        raw_a = aud_q.get_nowait()
                    except queue.Empty:
                        raw_a = None
                if raw_a:
                    aud_chunk = chunk_digi_pcm(pack_soft_digi4(raw_a, gain=eff_gain))
                    stat_aud_sent += 1
                    next_a += audio_dt
                    if next_a < now - 0.50:
                        next_a = now
                    # Send audio immediately on its own tiny packet with spacing so it never collides with video
                    sock.sendto(build_packet(seq, [aud_chunk]), target)
                    seq = (seq + 1) & 0xFF
                    aud_chunk = None
                    sent_any = True
                    time.sleep(0.010)
                    continue
                else:
                    stat_aud_miss += 1

            vid_chunks: list[bytes] = []
            full_pkts: list[bytes] | None = None
            if (not args.audio_only) and now >= next_v and ack_waiting is None:
                if args.test_pattern:
                    raw_v = generate_test_video(args.mode, frame)
                else:
                    try:
                        raw_v = vid_q.get_nowait()
                    except queue.Empty:
                        raw_v = None
                if raw_v is not None:
                    if args.full_frame and args.mode in ("koala", "hires", "hires-gray", "hires-color"):
                        if args.mode == "koala":
                            ff_obj = encode_koala_live_frame(raw_v, bg_color=0, cell_diff_bits=0)
                        elif args.mode == "hires-color":
                            ff_bmp, ff_scr = encode_hires_color_frame(raw_v, style=args.hires_style, brightness=1.0, cell_diff_bits=0, solver=args.hires_solver)
                            ff_obj = C64BitmapFrame(mode="hires", bitmap=ff_bmp, screen=ff_scr, color_ram=None, bg_color=0)
                        elif args.mode == "hires-gray":
                            ff_bmp, ff_scr = encode_hires_gray_frame(raw_v, style=args.hires_style, brightness=1.0, cell_diff_bits=0)
                            ff_obj = C64BitmapFrame(mode="hires", bitmap=ff_bmp, screen=ff_scr, color_ram=None, bg_color=0)
                        else:
                            ff_bmp = encode_hires_frame(raw_v, style=args.hires_style, thresh_state=thresh_state, brightness=1.0, cell_diff_bits=0)
                            ff_scr = bytes([((args.color & 0x0F) << 4)]) * 1000
                            ff_obj = C64BitmapFrame(mode="hires", bitmap=ff_bmp, screen=ff_scr, color_ram=None, bg_color=0)
                        full_bank_idx ^= 1
                        full_pkts, seq = build_bitmap_packets(ff_obj, bank_idx=full_bank_idx, start_seq=seq, clear_overlays=False)
                    elif args.mode == "shade-color":
                        sc_codes, sc_cols = encode_shade_color_frame(
                            raw_v,
                            None if args.full_frame else prev_encoded,
                            None if args.full_frame else prev_color,
                        )
                        c_ch, prev_color, _, _ = build_delta_chunks(
                            COLOR_RAM_ADDR, sc_cols, None if args.full_frame else prev_color,
                            max_bytes=600 if args.full_frame else 480, is_nibble=True,
                        )
                        s_budget = max(400, (2000 if args.full_frame else max_vid_bytes) - sum(len(c) for c in c_ch))
                        s_ch, prev_encoded, _, _ = build_delta_chunks(
                            base_addr, sc_codes, None if args.full_frame else prev_encoded, max_bytes=s_budget,
                        )
                        vid_chunks = c_ch + s_ch
                    elif args.mode == "koala":
                        kf = encode_koala_live_frame(raw_v, bg_color=0, prev_bitmap=prev_encoded, prev_screen=prev_screen, prev_color=prev_color)
                        assert kf.color_ram is not None
                        c_ch, prev_color, _, _ = build_delta_chunks(COLOR_RAM_ADDR, kf.color_ram, prev_color, max_bytes=360, is_nibble=True)
                        a_ch, prev_screen, _, _ = build_delta_chunks(HIRES_SCR_ADDR, kf.screen, prev_screen, max_bytes=360)
                        b_budget = max(360, max_vid_bytes - sum(len(c) for c in c_ch) - sum(len(c) for c in a_ch))
                        if prev_encoded is None or args.no_xor:
                            b_ch, prev_encoded, _, _ = build_hires_cell_chunks(base_addr, kf.bitmap, prev_encoded, max_bytes=b_budget)
                        else:
                            b_ch, prev_encoded, _, _ = build_xor_rle_chunks(base_addr, kf.bitmap, prev_encoded, max_bytes=b_budget)
                        vid_chunks = c_ch + a_ch + b_ch
                    elif args.mode == "shade":
                        enc = encode_shade_frame(raw_v, None if args.full_frame else prev_encoded)
                        vid_chunks, prev_encoded, _, _ = build_delta_chunks(base_addr, enc, None if args.full_frame else prev_encoded, max_bytes=2000 if args.full_frame else max_vid_bytes)
                    elif args.mode == "quarter":
                        enc = encode_quarter_frame(raw_v, -1, None if args.full_frame else prev_encoded, thresh_state)
                        vid_chunks, prev_encoded, _, _ = build_delta_chunks(base_addr, enc, None if args.full_frame else prev_encoded, max_bytes=2000 if args.full_frame else max_vid_bytes, is_nibble=True)
                    elif args.mode == "color":
                        enc = encode_color_frame(raw_v, None if args.full_frame else prev_encoded)
                        vid_chunks, prev_encoded, _, _ = build_delta_chunks(base_addr, enc, None if args.full_frame else prev_encoded, max_bytes=2000 if args.full_frame else max_vid_bytes, is_nibble=True)
                    elif args.mode in ("hires-gray", "hires-color"):
                        smooth_v = temporal_smooth(raw_v, prev_raw_v, thresh=14)
                        prev_raw_v = raw_v
                        parity = (frame & 1) if (args.interlace and prev_encoded is not None) else None
                        enc_fn = encode_hires_gray_frame if args.mode == "hires-gray" else encode_hires_color_frame
                        extra = {"solver": args.hires_solver} if args.mode == "hires-color" else {}
                        enc, scr_attr = enc_fn(smooth_v, prev_encoded, prev_screen, style=args.hires_style, interlace_parity=parity, brightness=1.0, attr_deadband=args.attr_deadband, **extra)
                        a_ch, prev_screen, _, _ = build_delta_chunks(HIRES_SCR_ADDR, scr_attr, prev_screen, max_bytes=450)
                        b_budget = max(400, max_vid_bytes - sum(len(c) for c in a_ch))
                        if prev_encoded is None or args.no_xor:
                            b_ch, prev_encoded, _, _ = build_hires_cell_chunks(base_addr, enc, prev_encoded, max_bytes=b_budget)
                        else:
                            b_ch, prev_encoded, _, _ = build_xor_rle_chunks(base_addr, enc, prev_encoded, max_bytes=b_budget)
                            if (frame % 2) == 0 and sum(len(c) for c in a_ch) + sum(len(c) for c in b_ch) < max_vid_bytes - 220:
                                r_off, a_off = heal_row * 320, heal_row * 40
                                b_ch.append(chunk_mem_auto(HIRES_SCR_ADDR + a_off, scr_attr[a_off : a_off + 40]))
                                b_ch.append(chunk_mem_auto(base_addr + r_off, enc[r_off : r_off + 320]))
                                heal_row = (heal_row + 1) % 25
                        vid_chunks = a_ch + b_ch
                    else:  # mono hires
                        parity = (frame & 1) if (args.interlace and prev_encoded is not None) else None
                        enc = encode_hires_frame(raw_v, prev_encoded, style=args.hires_style, thresh_state=thresh_state, interlace_parity=parity, brightness=1.0)
                        if prev_encoded is None or args.no_xor:
                            vid_chunks, prev_encoded, _, _ = build_hires_cell_chunks(base_addr, enc, prev_encoded, max_bytes=max_vid_bytes)
                        else:
                            vid_chunks, prev_encoded, _, _ = build_xor_rle_chunks(base_addr, enc, prev_encoded, max_bytes=max_vid_bytes)
                            if (frame % 2) == 0 and sum(len(c) for c in vid_chunks) < max_vid_bytes - 180:
                                r_off = heal_row * 320
                                vid_chunks.append(chunk_mem_auto(base_addr + r_off, enc[r_off : r_off + 320]))
                                heal_row = (heal_row + 1) % 25
                    stat_frames += 1
                    frame += 1
                next_v = now + video_dt

            us_per_byte = args.pkt_delay_us * 1e-6
            if full_pkts is not None:
                if aud_chunk is not None:
                    sock.sendto(build_packet(seq, [aud_chunk]), target)
                    seq = (seq + 1) & 0xFF
                    time.sleep(0.008)
                for idx_p, p in enumerate(full_pkts):
                    sock.sendto(p, target)
                    stat_vbytes += len(p)
                    if ack_active and idx_p + 1 == len(full_pkts):
                        time.sleep(0.012)
                        sock.sendto(build_packet(seq, [chunk_ack_req(ack_tok)]), target)
                        seq = (seq + 1) & 0xFF
                        ack_waiting = ack_tok
                        ack_deadline = time.monotonic() + 0.35
                        ack_tok = (ack_tok + 1) & 0xFF
                    elif ack_active:
                        tok = ack_tok
                        ack_tok = (ack_tok + 1) & 0xFF
                        time.sleep(0.005)
                        sock.sendto(build_packet(seq, [chunk_ack_req(tok)]), target)
                        seq = (seq + 1) & 0xFF
                        w_end = time.monotonic() + 0.15
                        while time.monotonic() < w_end:
                            _, got_t = client.poll_replies()
                            target = client.target
                            if got_t == tok:
                                break
                            time.sleep(0.003)
                    else:
                        time.sleep(max(0.015, len(p) * us_per_byte))
                sent_any = True
            elif aud_chunk is not None or vid_chunks:
                if ack_active and vid_chunks:
                    vid_chunks.append(chunk_ack_req(ack_tok))
                    ack_waiting = ack_tok
                    ack_deadline = now + 0.20
                    ack_tok = (ack_tok + 1) & 0xFF
                pkts, seq = pack_chunks_to_packets(vid_chunks, seq, leading_chunk=aud_chunk)
                for idx_p, p in enumerate(pkts):
                    sock.sendto(p, target)
                    if vid_chunks:
                        stat_vbytes += len(p)
                    if not ack_active:
                        min_d = 0.015 if args.mode in ("koala", "hires", "hires-gray", "hires-color") else 0.010
                        time.sleep(max(min_d, len(p) * us_per_byte))
                    elif idx_p + 1 < len(pkts):
                        time.sleep(0.010)
                sent_any = True

            if now - stat_t >= 2.0:
                dt = now - stat_t
                avg_v = (stat_vbytes // stat_frames) if stat_frames else 0
                a_info = "" if args.no_audio else f" a_ok={stat_aud_sent} a_miss={stat_aud_miss}"
                print(f"[yt] t={int(now - start_t):3d}s fps={stat_frames / dt:4.1f} avg_vid={avg_v:4d}B{a_info}")
                stat_t = now
                stat_frames = stat_vbytes = stat_aud_miss = stat_aud_sent = 0

            if not sent_any:
                time.sleep(0.004)
    except KeyboardInterrupt:
        print("\n[yt] Stopped by user.")
    finally:
        stop_evt.set()
        for proc in (vid_proc, aud_proc, ytv_proc, yta_proc):
            if proc is not None and proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except OSError:
                    proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        proc.kill()
        for td in (ytv_tmp, yta_tmp):
            if td:
                shutil.rmtree(td, ignore_errors=True)
        time.sleep(0.10)
        if opened_tx_sock:
            sock.sendto(build_packet(seq, [chunk_input_sub("0.0.0.0", port=0, interval=0)]), target)
            seq = (seq + 1) & 0xFF
            time.sleep(0.03)
        for i in range(3):
            sock.sendto(build_cleanup_packet((seq + i) & 0xFF), target)
            if i < 2:
                time.sleep(0.08)
        client.close()
        print("[yt] Restored C64 status screen.")


if __name__ == "__main__":
    main()
