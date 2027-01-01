#!/usr/bin/env python3
"""Live camera video + microphone audio streamer for the C64 Ultimate II+ Remote Demo Engine."""

# ruff: noqa: E402

import argparse
import os
import queue
import shutil
import struct
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from host.python.bitmap import build_bitmap_packets
from host.python.decoder import apply_chunk_to_ram, apply_packets_to_ram
from host.python.palette import (
    C64BitmapFrame, encode_hires_color_frame, encode_hires_frame,
    encode_hires_gray_frame, encode_koala_live_frame, temporal_smooth,
)
from host.python.protocol import (
    DIGI_RATE_NTSC, DIGI_RATE_PAL, MAX_UCI_PACKET_BYTES, SID_CLOCK_NTSC,
    SID_CLOCK_PAL, build_packet, chunk_ack_req, chunk_digi_pcm, chunk_flip,
    chunk_input_sub, chunk_mem_auto, pack_u8_to_digi4,
)
from host.python.transport import UdpClient
from host.python.video_codec import (
    COLOR_RAM_ADDR, HIRES_BMP_ADDR, HIRES_SCR_ADDR, IDLE_D016, IDLE_D018, QUARTER_SCR_ADDR,
    build_cleanup_packet, build_delta_chunks, build_delta_packets, build_digi_rate_chunk,
    build_hires_cell_chunks, build_quarter_charset, build_shade_charset,
    build_video_init_packets, build_xor_rle_chunks, encode_color_frame,
    encode_quarter_frame, encode_shade_color_frame, encode_shade_frame,
    generate_test_tone_u8, generate_test_video, pack_chunks_to_packets,
    pack_soft_digi4,
)

def _start_ffmpeg_video(device: str, mode: str, fps: int, mirror: bool) -> subprocess.Popen:
    if mode in ("quarter", "shade"):
        w, h, pix = 80, 50, "gray"
    elif mode == "shade-color":
        w, h, pix = 80, 50, "rgb24"
    elif mode == "color":
        w, h, pix = 40, 25, "rgb24"
    elif mode == "koala":
        w, h, pix = 160, 200, "rgb24"
    elif mode == "hires-color":
        w, h, pix = 320, 200, "rgb24"
    else:
        w, h, pix = 320, 200, "gray"
    vf = f"scale={w}:{h},fps={fps}"
    if mirror:
        vf = f"hflip,{vf}"
    cmd = [
        "ffmpeg", "-nostdin", "-loglevel", "error",
        "-f", "v4l2", "-i", device,
        "-vf", vf,
        "-f", "rawvideo", "-pix_fmt", pix,
        "-",
    ]
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=w * h * (3 if pix == "rgb24" else 1))


def build_audio_filter(
    sample_rate: int,
    raw: bool = False,
    denoise: bool = False,
    gate_threshold: float = 0.010,
) -> str | None:
    """Tuned 4-bit C64 speech/audio chain (matches youtube.py):
    24 dB/oct brickwall anti-alias, +4 dB vocal presence EQ, gentle gate & comp + limiter.
    """
    if raw:
        return None
    lp_hz = min(2250, int(sample_rate * 0.44))
    parts = [
        "highpass=f=220:p=2",
        f"lowpass=f={lp_hz}:p=2",
        f"lowpass=f={lp_hz}:p=2",
        "equalizer=f=1400:t=q:w=1.2:g=4",
    ]
    if denoise:
        parts.append("afftdn=nr=18:nf=-30")
    parts.append(f"agate=threshold={gate_threshold:.3f}:ratio=2:attack=3:release=180")
    parts.append("acompressor=threshold=0.10:ratio=3:attack=6:release=140:makeup=2.8")
    parts.append("alimiter=limit=0.92")
    return ",".join(parts)


def _start_ffmpeg_audio(
    sample_rate: int,
    audio_file: str | None = None,
    audio_device: str = "default",
    raw_audio: bool = False,
    denoise: bool = False,
    gate_threshold: float = 0.035,
) -> subprocess.Popen:
    af = build_audio_filter(sample_rate, raw=raw_audio, denoise=denoise, gate_threshold=gate_threshold)
    af_args = ["-af", af] if af else []
    low_lat = ["-fflags", "nobuffer", "-flags", "low_delay"]
    if audio_file:
        cmd = [
            "ffmpeg", "-nostdin", "-loglevel", "error",
            *low_lat,
            "-re", "-i", audio_file,
            *af_args,
            "-ac", "1", "-ar", str(sample_rate),
            "-f", "u8", "-",
        ]
        return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=0)

    # Prefer PulseAudio/PipeWire on Fedora, fall back to ALSA
    for backend in ("pulse", "alsa"):
        in_opts = ["-fragment_size", "512"] if backend == "pulse" else []
        cmd = [
            "ffmpeg", "-nostdin", "-loglevel", "error",
            *low_lat,
            "-f", backend, *in_opts, "-i", audio_device,
            *af_args,
            "-ac", "1", "-ar", str(sample_rate),
            "-f", "u8", "-",
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        time.sleep(0.15)
        if proc.poll() is None:
            return proc
    raise RuntimeError(f"Could not open microphone '{audio_device}' via ffmpeg (tried pulse and alsa).")


def _reader_thread(proc: subprocess.Popen, frame_bytes: int, q: queue.Queue, stop_evt: threading.Event, latest_only: bool) -> None:
    assert proc.stdout is not None
    while not stop_evt.is_set():
        data = b""
        while len(data) < frame_bytes and not stop_evt.is_set():
            chunk = proc.stdout.read(frame_bytes - len(data))
            if not chunk:
                return
            data += chunk
        if latest_only:
            while not q.empty():
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
        elif q.full():
            # Drop oldest chunk so audio never builds multi-second lag
            try:
                q.get_nowait()
            except queue.Empty:
                pass
        try:
            q.put(data, timeout=0.05)
        except queue.Full:
            pass


def run_self_tests() -> None:
    print("[av-test] Verifying quarter/color/hires encoders, deltas & DIGI_PCM...")
    charset = build_quarter_charset()
    assert len(charset) == 128
    assert charset[0:8] == bytes(8)
    assert charset[15 * 8 : 16 * 8] == bytes([0xFF] * 8)
    assert charset[1 * 8 : 2 * 8] == bytes([0xF0, 0xF0, 0xF0, 0xF0, 0, 0, 0, 0])

    # Test all 4 video modes end-to-end with delta reconstruction
    shade_cs = build_shade_charset()
    assert len(shade_cs) == 2048 and shade_cs[0:8] == bytes(8) and shade_cs[255 * 8 : 256 * 8] == bytes([0xFF] * 8)

    for mode, base_addr in (
        ("shade", QUARTER_SCR_ADDR),
        ("quarter", QUARTER_SCR_ADDR),
        ("color", COLOR_RAM_ADDR),
        ("hires", HIRES_BMP_ADDR),
    ):
        init_pkts, seq = build_video_init_packets(mode, tint_color=13, seq=0)
        for p in init_pkts:
            assert len(p) <= MAX_UCI_PACKET_BYTES

        raw0 = generate_test_video(mode, 0)
        raw1 = generate_test_video(mode, 1)
        enc_fn = (
            encode_shade_frame if mode == "shade"
            else encode_quarter_frame if mode == "quarter"
            else encode_color_frame if mode == "color"
            else encode_hires_frame
        )
        f0 = enc_fn(raw0)
        f1 = enc_fn(raw1)

        pkts0, seq, state = build_delta_packets(base_addr, f0, None, seq, max_packets=30)
        assert state == f0
        pkts1, seq, state1 = build_delta_packets(base_addr, f1, state, seq, max_packets=30)
        assert state1 == f1
        for p in pkts0 + pkts1:
            assert len(p) <= MAX_UCI_PACKET_BYTES

        ram = apply_packets_to_ram(pkts0 + pkts1)
        assert bytes(ram[base_addr : base_addr + len(f1)]) == f1
        print(f"[av-test]   mode={mode:7s}: init={len(init_pkts)}pkts f0={sum(len(p) for p in pkts0):4d}B "
              f"delta_f1={sum(len(p) for p in pkts1):4d}B ({len(pkts1)}pkts)")

    # Verify MEM_NIBBLE cuts full 1000-byte quarter/color keyframes strictly in half (~508 B)
    rand_4bit = bytes([(i * 7 + 3) & 0x0F for i in range(1000)])
    nb_chunks, nb_eff, _, _ = build_delta_chunks(QUARTER_SCR_ADDR, rand_4bit, None, is_nibble=True)
    assert nb_eff == rand_4bit
    assert sum(len(c) for c in nb_chunks) <= 508, f"MEM_NIBBLE keyframe too big: {sum(len(c) for c in nb_chunks)}"

    # Verify hires clean vs wide vs dither: MEM_XOR_RLE round-trip & size comparison
    h_raw0 = generate_test_video("hires", 0)
    h_raw1 = generate_test_video("hires", 1)
    for st in ("clean", "wide", "dither"):
        h0 = encode_hires_frame(h_raw0, style=st)
        h1 = encode_hires_frame(h_raw1, h0, style=st)
        xc, xeff, xcnt, ccnt = build_xor_rle_chunks(HIRES_BMP_ADDR, h1, h0, max_bytes=8000)
        assert xeff == h1
        vram = bytearray(0x10000)
        vram[HIRES_BMP_ADDR : HIRES_BMP_ADDR + 8000] = h0
        for ch in xc:
            apply_chunk_to_ram(ch, vram)
        assert bytes(vram[HIRES_BMP_ADDR : HIRES_BMP_ADDR + 8000]) == h1
        print(f"[av-test]   hires[{st:6s}]: delta_f1={sum(len(c) for c in xc):4d}B "
              f"(xor={xcnt} cell={ccnt})")
    # Verify interlaced hires leaves odd rows unchanged on even parity frame
    hi0 = encode_hires_frame(h_raw0, style="clean")
    hi1 = encode_hires_frame(h_raw1, hi0, style="clean", interlace_parity=0)
    for cell in range(1000):
        for py in (1, 3, 5, 7):
            assert hi1[cell * 8 + py] == hi0[cell * 8 + py], "interlace modified odd scanline on even parity"
    print("[av-test]   hires[interlace]: even/odd row preservation PASSED")

    # Verify p45 auto-threshold resists bright-spot outliers (doesn't crush indoor midtones to black)
    dim_room = bytearray([65] * (320 * 200))
    for i in range(0, 6400, 1):  # bright lamp corner (10% of frame)
        dim_room[i] = 250
    for i in range(10000, 32000, 3):  # slightly brighter face region
        dim_room[i] = 95
    dim_bmp = encode_hires_frame(bytes(dim_room), style="clean")
    lit_px = sum(b.bit_count() for b in dim_bmp)
    assert lit_px >= 13730, f"hires auto-threshold crushed dim room face to black ({lit_px} lit px)"
    print(f"[av-test]   hires[auto-thresh]: bright-spot indoor frame kept {lit_px}/64000 px lit PASSED")

    # Verify hires-color (320x200 16-color per-cell fg/bg) round-trip
    hc_raw0 = generate_test_video("hires-color", 0)
    hc_raw1 = generate_test_video("hires-color", 1)
    hc_b0, hc_s0 = encode_hires_color_frame(hc_raw0, style="clean")
    hc_b1, hc_s1 = encode_hires_color_frame(hc_raw1, hc_b0, hc_s0, style="clean")
    assert len(hc_b0) == 8000 and len(hc_s0) == 1000
    assert len(set(hc_s0)) > 2, "hires-color should produce multiple fg/bg color pairs"
    sc_chunks, sc_eff, _, _ = build_delta_chunks(HIRES_SCR_ADDR, hc_s1, hc_s0, max_bytes=1200)
    assert sc_eff == hc_s1
    print(f"[av-test]   hires-color: {len(set(hc_s0))} unique attr pairs, attr_delta={sum(len(c) for c in sc_chunks)}B PASSED")
    ok_b, ok_s = encode_hires_color_frame(hc_raw0, style="atkinson", solver="oklab")
    assert len(ok_b) == 8000 and len(ok_s) == 1000 and len(set(ok_s)) > 2
    print(f"[av-test]   hires-color[oklab+atkinson]: {len(set(ok_s))} unique attr pairs PASSED")

    # Verify full-frame double-buffered hires-color packetization alternates Bank 1 <-> Bank 2
    ff_frame = C64BitmapFrame(mode="hires", bitmap=hc_b0, screen=hc_s0, color_ram=None, bg_color=0)
    ff_p1, _ = build_bitmap_packets(ff_frame, bank_idx=0, start_seq=0, clear_overlays=False)
    ff_p2, _ = build_bitmap_packets(ff_frame, bank_idx=1, start_seq=10, clear_overlays=False)
    assert ff_p1[-1][-5] == 0x04 and ff_p1[-1][-4] == 1  # FLIP to Bank 1
    assert ff_p2[-1][-5] == 0x04 and ff_p2[-1][-4] == 2  # FLIP to Bank 2
    print(f"[av-test]   full-frame[hires-color]: Bank1={len(ff_p1)}pkts Bank2={len(ff_p2)}pkts PASSED")

    # Verify hires-gray (320x200 true 5-level C64 grayscale, only grays 0/11/12/15/1)
    hg_b0, hg_s0 = encode_hires_gray_frame(h_raw0, style="dither")
    hg_b1, hg_s1 = encode_hires_gray_frame(h_raw1, hg_b0, hg_s0, style="dither")
    allowed_grays = {0, 11, 12, 15, 1}
    assert all(((a >> 4) in allowed_grays) and ((a & 0x0F) in allowed_grays) for a in hg_s0)
    hg_sc, hg_seff, _, _ = build_delta_chunks(HIRES_SCR_ADDR, hg_s1, hg_s0, max_bytes=1200)
    assert hg_seff == hg_s1
    print(f"[av-test]   hires-gray : {len(set(hg_s0))} unique gray pairs, attr_delta={sum(len(c) for c in hg_sc)}B PASSED")

    # Verify per-cell $4000 hysteresis locks noisy boundary walls while switching immediately on real motion
    wall_a = bytes([96] * (320 * 200))   # just below dk-gray(74)/gray(123) midpoint (~98.5)
    wall_b = bytes([101] * (320 * 200))  # ±5 luma webcam noise crosses midpoint!
    wall_c = bytes([145] * (320 * 200))  # real motion jump -> must switch immediately
    wb0, ws0 = encode_hires_gray_frame(wall_a, style="clean", attr_deadband=18)
    wb1, ws1 = encode_hires_gray_frame(wall_b, wb0, ws0, style="clean", attr_deadband=18)
    wb2, ws2 = encode_hires_gray_frame(wall_c, wb1, ws1, style="clean", attr_deadband=18)
    assert ws1 == ws0, "attr_deadband failed to hold noisy boundary wall"
    assert ws2 != ws0, "attr_deadband failed to switch on real motion jump"
    # Verify temporal_smooth blends ±4 noise while passing Δ=40 motion straight through
    sm_base = bytes([100, 100])
    sm_in = bytes([104, 140])
    sm_out = temporal_smooth(sm_in, sm_base, thresh=14)
    assert sm_out == bytes([101, 140]), f"unexpected temporal_smooth output: {list(sm_out)}"
    print("[av-test]   anti-flicker: attr_deadband + motion-adaptive temporal_smooth PASSED")

    # Verify sparse delta wins over span encoding when only a few scattered bytes change
    base_buf = bytes(1000)
    mut = bytearray(base_buf)
    for idx in (5, 111, 300, 742, 999):
        mut[idx] = 0x0A
    sp_chunks, sp_eff, sp_cnt, span_cnt = build_delta_chunks(QUARTER_SCR_ADDR, bytes(mut), base_buf)
    assert sp_cnt == 1 and span_cnt == 0 and sp_chunks[0][0] == 0x09 and len(sp_chunks[0]) == 17
    assert sp_eff == bytes(mut)

    # Test audio packing + packetization + cleanup
    tone = generate_test_tone_u8(200, DIGI_RATE_NTSC, [0.0, 0])
    packed = pack_u8_to_digi4(tone, gain=1.0)
    assert len(packed) == 100
    pkt_a = build_packet(0, [chunk_digi_pcm(packed)])
    assert len(pkt_a) == 106 and pkt_a[4] == 0x08 and pkt_a[5] == 100
    cleanup = build_cleanup_packet(1)
    assert len(cleanup) <= MAX_UCI_PACKET_BYTES and cleanup[4] == 0x08 and cleanup[5] == 0
    # Verify CIA2 Timer A latch calculation for runtime --audio-rate tuning
    r_ntsc = build_digi_rate_chunk(3000, ntsc=True)
    r_pal = build_digi_rate_chunk(3000, ntsc=False)
    assert r_ntsc[:5] == bytes([0x01, 0x04, 0xDD, 0x02, 0x00])
    assert struct.unpack("<H", r_ntsc[5:7])[0] == round(SID_CLOCK_NTSC / 3000)
    assert struct.unpack("<H", r_pal[5:7])[0] == round(SID_CLOCK_PAL / 3000)

    print("[av-test] All live A/V self-tests PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Live Camera Video + Mic Audio Streamer for C64")
    parser.add_argument("--host", default="192.168.1.64", help="C64 Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port on C64")
    parser.add_argument("--source-port", type=int, default=6400, help="Local UDP source port (6400)")
    parser.add_argument("--ntsc", action="store_true", help="NTSC timing (3576 Hz digi); default PAL (3445 Hz)")
    parser.add_argument("--mode", choices=["shade", "shade-color", "quarter", "color", "koala", "hires", "hires-gray", "hires-color"], default="shade",
                        help="Video mode (default: shade 80x50 4-level grayscale)")
    parser.add_argument("--hires-style", choices=["clean", "wide", "dither", "atkinson"], default="clean",
                        help="Hires encoding style: clean, wide (160x100 2x2), dither (Bayer), atkinson (OKLab+k-means)")
    parser.add_argument("--hires-solver", choices=["fast", "oklab"], default="fast",
                        help="Color-pair solver for hires-color (fast=RGB LUT, oklab=perceptual OKLab+2-means)")
    parser.add_argument("--brightness", type=float, default=1.0,
                        help="Luma brightness multiplier for hires / hires-gray / hires-color (e.g. 1.25 lifts shadows; default: 1.0)")
    parser.add_argument("--attr-deadband", type=int, default=18,
                        help="Per-cell $4000 color hysteresis in hires-gray/hires-color delta mode (0 disables; default: 18)")
    parser.add_argument("--no-xor", action="store_true",
                        help="Use stateless cell-aligned updates in hires mode (immune to XOR ghosting)")
    parser.add_argument("--full-frame", action="store_true",
                        help="Send complete full frame every time (no deltas/XOR; double-buffered Bank 1<->2 for hires/hires-color)")
    parser.add_argument("--interlace", action="store_true",
                        help="Alternate even/odd scanlines in hires mode (~2x smaller deltas)")
    parser.add_argument("--pkt-delay-us", type=int, default=85,
                        help="Per-byte pacing delay in microseconds (default: 85; raise if artifacts appear)")
    parser.add_argument("--no-ack", action="store_true",
                        help="Disable ACK_REQ flow-control auto-pacing")
    parser.add_argument("--color", type=int, default=1, help="Tint color for quarter/hires (default: 1 white, 13 green)")
    parser.add_argument("--device", default="/dev/video0", help="V4L2 camera device (default: /dev/video0)")
    parser.add_argument("--fps", type=int, default=0, help="Target video fps (default: 10 quarter/color, 4 hires)")
    parser.add_argument("--threshold", type=int, default=-1, help="Fixed luma threshold for quarter/hires mode (-1 = auto)")
    parser.add_argument("--no-mirror", action="store_true", help="Disable horizontal mirror on webcam")
    parser.add_argument("--no-audio", action="store_true", help="Disable audio streaming")
    parser.add_argument("--audio-only", action="store_true", help="Stream audio only (blanks screen $D011=$0B for zero badline jitter)")
    parser.add_argument("--audio-rate", type=int, default=5000,
                        help="4-bit digi sample rate in Hz (1500..6000, default: 5000 bright voice; 0 = native 3576/3445)")
    parser.add_argument("--audio-device", default="default",
                        help="PulseAudio/PipeWire or ALSA mic source name (default: default)")
    parser.add_argument("--raw-audio", action="store_true",
                        help="Disable real-time highpass/lowpass/EQ/gate/compressor filter chain")
    parser.add_argument("--denoise", action="store_true",
                        help="Enable FFT broadband denoise (afftdn); adds slight extra audio latency")
    parser.add_argument("--gate-threshold", type=float, default=0.010,
                        help="Noise gate threshold (0.01..0.2, raise to suppress speaker echo; default: 0.010)")
    parser.add_argument("--audio-file", help="Stream audio from a file (mp3/wav/etc.) instead of mic")
    parser.add_argument("--gain", type=float, default=2.5, help="Audio gain multiplier for 4-bit digi (default: 2.5, soft tanh)")
    parser.add_argument("--test-pattern", action="store_true", help="Use synthetic video instead of camera")
    parser.add_argument("--test-tone", action="store_true", help="Use synthetic arpeggio instead of mic")
    parser.add_argument("--duration", type=float, default=0.0, help="Duration in seconds (0 = until Ctrl+C)")
    parser.add_argument("--test", action="store_true", help="Run automated A/V self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    if not args.test_pattern and not shutil.which("ffmpeg"):
        print("[av] ERROR: ffmpeg is required for camera/mic capture.", file=sys.stderr)
        sys.exit(1)

    sample_rate = args.audio_rate if args.audio_rate > 0 else (DIGI_RATE_NTSC if args.ntsc else DIGI_RATE_PAL)
    rate_chunk = build_digi_rate_chunk(sample_rate, args.ntsc)
    if args.fps > 0:
        target_fps = args.fps
    elif args.full_frame:
        target_fps = 6 if args.mode == "shade-color" else 8 if args.mode in ("shade", "quarter", "color") else 2
    else:
        target_fps = 10 if args.mode == "shade-color" else 15 if args.mode in ("shade", "quarter", "color") else 6
    video_dt = 1.0 / target_fps
    base_addr = QUARTER_SCR_ADDR if args.mode in ("shade", "shade-color", "quarter") else COLOR_RAM_ADDR if args.mode == "color" else HIRES_BMP_ADDR
    max_vid_bytes = 1200 if args.mode in ("shade", "shade-color", "quarter", "color") else 1400
    thresh_state = [-1.0]

    client = UdpClient(args.host, args.port, args.source_port)
    sock = client.sock
    target = client.target

    stop_evt = threading.Event()
    vid_proc: subprocess.Popen | None = None
    aud_proc: subprocess.Popen | None = None
    vid_q: queue.Queue = queue.Queue(maxsize=2)
    aud_q: queue.Queue = queue.Queue(maxsize=4)  # ~200 ms cap so audio never lags seconds behind

    if args.audio_only and args.no_audio:
        parser.error("Cannot combine --audio-only and --no-audio")

    # Start capture pipelines
    if not args.test_pattern and not args.audio_only:
        if args.mode in ("shade", "quarter"):
            v_bytes = 80 * 50
        elif args.mode == "shade-color":
            v_bytes = 80 * 50 * 3
        elif args.mode == "color":
            v_bytes = 40 * 25 * 3
        elif args.mode == "koala":
            v_bytes = 160 * 200 * 3
        elif args.mode == "hires-color":
            v_bytes = 320 * 200 * 3
        else:
            v_bytes = 320 * 200
        vid_proc = _start_ffmpeg_video(args.device, args.mode, target_fps, mirror=not args.no_mirror)
        threading.Thread(target=_reader_thread, args=(vid_proc, v_bytes, vid_q, stop_evt, True), daemon=True).start()

    # Audio chunk size: ~66 ms, capped safely <= 240 B (480 samples) even at 6000 Hz
    aud_samples_per_pkt = min(480, (sample_rate // 15) & ~1)
    if not args.no_audio and not args.test_tone:
        aud_proc = _start_ffmpeg_audio(
            sample_rate, args.audio_file, args.audio_device,
            args.raw_audio, args.denoise, args.gate_threshold,
        )
        threading.Thread(target=_reader_thread, args=(aud_proc, aud_samples_per_pkt, aud_q, stop_evt, False), daemon=True).start()

    seq = 0
    region = "NTSC" if args.ntsc else "PAL"
    if args.audio_only:
        print(f"[av] Streaming mode=audio-only ({sample_rate} Hz, screen blanked $D011=$0B) -> {target[0]}:{target[1]} ({region})")
    else:
        kind = "full-frame double-buffered" if args.full_frame else "sparse+RLE deltas"
        print(f"[av] Streaming mode={args.mode} ({target_fps} fps, {kind}) + "
              f"{'no audio' if args.no_audio else f'{sample_rate} Hz 4-bit digi'} -> {target[0]}:{target[1]} ({region})")
    print("[av] Press Ctrl+C to stop.")

    try:
        if args.audio_only:
            # Blank VIC-II display ($D011 bit 4 = 0) to eliminate 100% of badline DMA stalls
            sock.sendto(build_packet(seq, [chunk_flip(0, IDLE_D018, d016=IDLE_D016, d011=0x0B)]), target)
            seq = (seq + 1) & 0xFF
            time.sleep(0.025)
        else:
            # Send mode init packets with safe pacing
            init_pkts, seq = build_video_init_packets(args.mode, args.color, seq)
            for p in init_pkts:
                sock.sendto(p, target)
                time.sleep(max(0.015, len(p) * 0.00008))

        tone_state = [0.0, 0]
        prev_encoded: bytes | None = None
        prev_screen: bytes | None = None
        prev_color: bytes | None = None
        prev_raw_v: bytes | None = None
        full_bank_idx = 0
        opened_tx_sock = False
        start_time = time.monotonic()
        next_audio_t = start_time
        next_video_t = start_time
        stat_t = start_time
        stat_frames = 0
        stat_vid_bytes = 0
        stat_aud_bytes = 0
        stat_sparse = 0
        stat_span = 0
        heal_row = 0
        frame = 0
        audio_dt = aud_samples_per_pkt / sample_rate

        # Probe ACK_REQ (0x0C) flow control once after init packets
        ack_active = False
        ack_tok = 0
        ack_waiting: int | None = None
        ack_deadline = 0.0
        if not args.no_ack:
            # Open dedicated TX socket (ZP_TX_SOCK) so Ultimate II+ fw 3.16+ can send ACK_REQ replies
            sock.sendto(build_packet(seq, [chunk_input_sub(client.local_ip_for_target(), port=args.port, interval=255)]), target)
            seq = (seq + 1) & 0xFF
            opened_tx_sock = True
            time.sleep(0.03)
            probe_tok = 1
            sock.sendto(build_packet(seq, [chunk_ack_req(probe_tok)]), target)
            seq = (seq + 1) & 0xFF
            p_end = time.monotonic() + 0.18
            while time.monotonic() < p_end:
                _, tok = client.poll_replies()
                target = client.target
                if tok == probe_tok:
                    ack_active = True
                    ack_tok = 2
                    break
                time.sleep(0.004)
            if ack_active:
                print("[av] ACK flow control ACTIVE (zero-drop auto-pacing!)")
            else:
                print("[av] No ACK reply — using paced mode (--pkt-delay-us)")

        # 3-stage DIGI_PCM prime (~half of 1 KB ring buffer) + ACK'd rate_chunk (exact pitch)
        eff_gain = 1.0 if args.test_tone else args.gain
        stat_aud_sent = 0
        stat_aud_miss = 0
        if not args.no_audio:
            primed = 0
            p_deadline = time.monotonic() + 3.0
            while primed < 3 and time.monotonic() < p_deadline:
                if args.test_tone:
                    raw_a = generate_test_tone_u8(aud_samples_per_pkt, sample_rate, tone_state)
                else:
                    try:
                        raw_a = aud_q.get(timeout=0.3)
                    except queue.Empty:
                        continue
                sock.sendto(build_packet(seq, [chunk_digi_pcm(pack_soft_digi4(raw_a, gain=eff_gain))]), target)
                seq = (seq + 1) & 0xFF
                time.sleep(0.020)
                if primed == 0:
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

        while args.duration <= 0 or (time.monotonic() - start_time) < args.duration:
            _, got_ack = client.poll_replies()
            target = client.target
            if ack_waiting is not None and got_ack == ack_waiting:
                ack_waiting = None

            now = time.monotonic()
            if ack_waiting is not None and now >= ack_deadline:
                ack_waiting = None  # rare dropped ACK -> recover immediately
            sent_something = False

            # Send pending DIGI_PCM audio immediately on its own spaced packet (never starved by video)
            aud_chunk: bytes | None = None
            if not args.no_audio and now >= next_audio_t:
                raw_a = None
                if args.test_tone:
                    raw_a = generate_test_tone_u8(aud_samples_per_pkt, sample_rate, tone_state)
                else:
                    try:
                        raw_a = aud_q.get_nowait()
                    except queue.Empty:
                        pass
                if raw_a is not None:
                    packed_a = pack_soft_digi4(raw_a, gain=eff_gain)
                    aud_chunk = chunk_digi_pcm(packed_a)
                    stat_aud_bytes += len(packed_a)
                    stat_aud_sent += 1
                    next_audio_t += audio_dt
                    if next_audio_t < now - 0.50:
                        next_audio_t = now
                    sock.sendto(build_packet(seq, [aud_chunk]), target)
                    seq = (seq + 1) & 0xFF
                    aud_chunk = None
                    sent_something = True
                    time.sleep(0.010)
                    continue
                else:
                    stat_aud_miss += 1

            # Gather video delta chunks OR full-frame refresh (gated on ACK when active so C64 never drops frames)
            vid_chunks: list[bytes] = []
            full_pkts: list[bytes] | None = None
            if (not args.audio_only) and now >= next_video_t and ack_waiting is None:
                raw_v = None
                if args.test_pattern:
                    raw_v = generate_test_video(args.mode, frame)
                else:
                    try:
                        raw_v = vid_q.get_nowait()
                    except queue.Empty:
                        pass
                if raw_v is not None:
                    sp_cnt = sn_cnt = 0
                    if args.full_frame and args.mode in ("koala", "hires", "hires-gray", "hires-color"):
                        # Full stateless double-buffered keyframe into hidden VIC bank (1 <-> 2), atomic FLIP!
                        if args.mode == "koala":
                            ff_obj = encode_koala_live_frame(raw_v, bg_color=0, cell_diff_bits=0)
                        elif args.mode == "hires-color":
                            ff_bmp, ff_scr = encode_hires_color_frame(
                                raw_v, style=args.hires_style, brightness=args.brightness, cell_diff_bits=0,
                                solver=args.hires_solver,
                            )
                            ff_obj = C64BitmapFrame(mode="hires", bitmap=ff_bmp, screen=ff_scr, color_ram=None, bg_color=0)
                        elif args.mode == "hires-gray":
                            ff_bmp, ff_scr = encode_hires_gray_frame(
                                raw_v, style=args.hires_style, brightness=args.brightness, cell_diff_bits=0,
                            )
                            ff_obj = C64BitmapFrame(mode="hires", bitmap=ff_bmp, screen=ff_scr, color_ram=None, bg_color=0)
                        else:
                            ff_bmp = encode_hires_frame(
                                raw_v, style=args.hires_style, threshold=args.threshold,
                                thresh_state=thresh_state, brightness=args.brightness, cell_diff_bits=0,
                            )
                            tint = args.color & 0x0F
                            ff_scr = bytes([(tint << 4) | 0x00]) * 1000
                            ff_obj = C64BitmapFrame(mode="hires", bitmap=ff_bmp, screen=ff_scr, color_ram=None, bg_color=0)
                        full_bank_idx ^= 1
                        full_pkts, seq = build_bitmap_packets(ff_obj, bank_idx=full_bank_idx, start_seq=seq, clear_overlays=False)
                        sn_cnt = len(full_pkts)
                    elif args.mode == "shade-color":
                        sc_codes, sc_cols = encode_shade_color_frame(
                            raw_v,
                            None if args.full_frame else prev_encoded,
                            None if args.full_frame else prev_color,
                        )
                        c_ch, prev_color, sp_c, sn_c = build_delta_chunks(
                            COLOR_RAM_ADDR, sc_cols, None if args.full_frame else prev_color,
                            max_bytes=600 if args.full_frame else 480, is_nibble=True,
                        )
                        s_budget = max(400, (2000 if args.full_frame else max_vid_bytes) - sum(len(c) for c in c_ch))
                        s_ch, prev_encoded, sp_cnt, sn_cnt = build_delta_chunks(
                            base_addr, sc_codes, None if args.full_frame else prev_encoded, max_bytes=s_budget,
                        )
                        vid_chunks = c_ch + s_ch
                        sp_cnt += sp_c
                        sn_cnt += sn_c
                    elif args.mode == "koala":
                        kf = encode_koala_live_frame(raw_v, bg_color=0, prev_bitmap=prev_encoded, prev_screen=prev_screen, prev_color=prev_color)
                        assert kf.color_ram is not None
                        c_ch, prev_color, sp_c, sn_c = build_delta_chunks(COLOR_RAM_ADDR, kf.color_ram, prev_color, max_bytes=360, is_nibble=True)
                        a_ch, prev_screen, sp_a, sn_a = build_delta_chunks(HIRES_SCR_ADDR, kf.screen, prev_screen, max_bytes=360)
                        b_budget = max(360, max_vid_bytes - sum(len(c) for c in c_ch) - sum(len(c) for c in a_ch))
                        if prev_encoded is None or args.no_xor:
                            b_ch, prev_encoded, sp_cnt, sn_cnt = build_hires_cell_chunks(base_addr, kf.bitmap, prev_encoded, max_bytes=b_budget)
                        else:
                            b_ch, prev_encoded, sp_cnt, sn_cnt = build_xor_rle_chunks(base_addr, kf.bitmap, prev_encoded, max_bytes=b_budget)
                        vid_chunks = c_ch + a_ch + b_ch
                        sp_cnt += sp_c + sp_a
                        sn_cnt += sn_c + sn_a
                    elif args.mode == "shade":
                        encoded = encode_shade_frame(raw_v, None if args.full_frame else prev_encoded)
                        vid_chunks, prev_encoded, sp_cnt, sn_cnt = build_delta_chunks(
                            base_addr, encoded, None if args.full_frame else prev_encoded,
                            max_bytes=2000 if args.full_frame else max_vid_bytes,
                        )
                    elif args.mode == "quarter":
                        encoded = encode_quarter_frame(raw_v, args.threshold, None if args.full_frame else prev_encoded, thresh_state)
                        vid_chunks, prev_encoded, sp_cnt, sn_cnt = build_delta_chunks(
                            base_addr, encoded, None if args.full_frame else prev_encoded,
                            max_bytes=2000 if args.full_frame else max_vid_bytes, is_nibble=True,
                        )
                    elif args.mode == "color":
                        encoded = encode_color_frame(raw_v, None if args.full_frame else prev_encoded)
                        vid_chunks, prev_encoded, sp_cnt, sn_cnt = build_delta_chunks(
                            base_addr, encoded, None if args.full_frame else prev_encoded,
                            max_bytes=2000 if args.full_frame else max_vid_bytes, is_nibble=True,
                        )
                    elif args.mode in ("hires-gray", "hires-color"):
                        # Motion-adaptive temporal denoise kills sensor grain without smearing motion
                        smooth_v = temporal_smooth(raw_v, prev_raw_v, thresh=14)
                        prev_raw_v = raw_v
                        parity = (frame & 1) if (args.interlace and prev_encoded is not None) else None
                        enc_fn = encode_hires_gray_frame if args.mode == "hires-gray" else encode_hires_color_frame
                        extra = {"solver": args.hires_solver} if args.mode == "hires-color" else {}
                        encoded, scr_attr = enc_fn(
                            smooth_v, prev_encoded, prev_screen, style=args.hires_style,
                            interlace_parity=parity, brightness=args.brightness,
                            attr_deadband=args.attr_deadband, **extra,
                        )
                        attr_chunks, prev_screen, sp_a, sn_a = build_delta_chunks(
                            HIRES_SCR_ADDR, scr_attr, prev_screen, max_bytes=450
                        )
                        bmp_budget = max(400, max_vid_bytes - sum(len(c) for c in attr_chunks))
                        if prev_encoded is None or args.no_xor:
                            bmp_chunks, prev_encoded, sp_cnt, sn_cnt = build_hires_cell_chunks(
                                base_addr, encoded, prev_encoded, max_bytes=bmp_budget
                            )
                        else:
                            bmp_chunks, prev_encoded, sp_cnt, sn_cnt = build_xor_rle_chunks(
                                base_addr, encoded, prev_encoded, max_bytes=bmp_budget
                            )
                            # Self-healing rolling keyframe strip (1 row = 320 B bitmap + 40 B attrs)
                            if (frame % 2) == 0 and sum(len(c) for c in attr_chunks) + sum(len(c) for c in bmp_chunks) < max_vid_bytes - 220:
                                r_off = heal_row * 320
                                a_off = heal_row * 40
                                bmp_chunks.append(chunk_mem_auto(HIRES_SCR_ADDR + a_off, scr_attr[a_off : a_off + 40]))
                                bmp_chunks.append(chunk_mem_auto(base_addr + r_off, encoded[r_off : r_off + 320]))
                                heal_row = (heal_row + 1) % 25
                        vid_chunks = attr_chunks + bmp_chunks
                        sp_cnt += sp_a
                        sn_cnt += sn_a
                    else:
                        parity = (frame & 1) if (args.interlace and prev_encoded is not None) else None
                        encoded = encode_hires_frame(
                            raw_v, prev_encoded, style=args.hires_style,
                            threshold=args.threshold, thresh_state=thresh_state,
                            interlace_parity=parity, brightness=args.brightness,
                        )
                        if prev_encoded is None or args.no_xor:
                            vid_chunks, prev_encoded, sp_cnt, sn_cnt = build_hires_cell_chunks(
                                base_addr, encoded, prev_encoded, max_bytes=max_vid_bytes
                            )
                        else:
                            vid_chunks, prev_encoded, sp_cnt, sn_cnt = build_xor_rle_chunks(
                                base_addr, encoded, prev_encoded, max_bytes=max_vid_bytes
                            )
                            # Self-healing rolling keyframe strip (1 row = 320 B every 2nd frame)
                            if (frame % 2) == 0 and sum(len(c) for c in vid_chunks) < max_vid_bytes - 180:
                                r_off = heal_row * 320
                                vid_chunks.append(chunk_mem_auto(base_addr + r_off, encoded[r_off : r_off + 320]))
                                heal_row = (heal_row + 1) % 25
                    stat_sparse += sp_cnt
                    stat_span += sn_cnt
                    stat_frames += 1
                    frame += 1
                next_video_t = now + video_dt

            # Full double-buffered hires / hires-color frame (paced packet-by-packet with ACK_REQ when active)
            if full_pkts is not None:
                us_per_byte = args.pkt_delay_us * (1e-6)
                if aud_chunk is not None:
                    sock.sendto(build_packet(seq, [aud_chunk]), target)
                    seq = (seq + 1) & 0xFF
                    time.sleep(0.008)
                for idx_p, p in enumerate(full_pkts):
                    if ack_active and idx_p + 1 == len(full_pkts):
                        # Last packet includes FLIP; send standalone ACK right after
                        sock.sendto(p, target)
                        time.sleep(0.012)
                        sock.sendto(build_packet(seq, [chunk_ack_req(ack_tok)]), target)
                        seq = (seq + 1) & 0xFF
                        ack_waiting = ack_tok
                        ack_deadline = time.monotonic() + 0.35
                        ack_tok = (ack_tok + 1) & 0xFF
                    elif ack_active:
                        tok = ack_tok
                        ack_tok = (ack_tok + 1) & 0xFF
                        # Pace multi-packet full frame using real ACK_REQ feedback (wait up to 120 ms/pkt)
                        sock.sendto(p, target)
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
                        sock.sendto(p, target)
                        time.sleep(max(0.015, len(p) * us_per_byte))
                    stat_vid_bytes += len(p)
                sent_something = True
            # Coalesce audio + video deltas into minimum UDP packets
            elif aud_chunk is not None or vid_chunks:
                if ack_active and vid_chunks:
                    vid_chunks.append(chunk_ack_req(ack_tok))
                    ack_waiting = ack_tok
                    ack_deadline = now + 0.20
                    ack_tok = (ack_tok + 1) & 0xFF
                pkts, seq = pack_chunks_to_packets(vid_chunks, seq, leading_chunk=aud_chunk)
                us_per_byte = args.pkt_delay_us * (1e-6)
                for idx_p, p in enumerate(pkts):
                    sock.sendto(p, target)
                    if vid_chunks:
                        stat_vid_bytes += len(p)
                    if not ack_active:
                        min_d = 0.015 if args.mode in ("koala", "hires", "hires-gray", "hires-color") else 0.010
                        time.sleep(max(min_d, len(p) * us_per_byte))
                    elif idx_p + 1 < len(pkts):
                        # Tiny spacing only between packets inside a multi-packet burst
                        time.sleep(0.010)
                sent_something = True

            if now - stat_t >= 1.5:
                dt = now - stat_t
                avg_v = (stat_vid_bytes // stat_frames) if stat_frames else 0
                print(f"[av] fps={stat_frames / dt:4.1f} avg_vid={avg_v:3d}B "
                      f"sparse={stat_sparse} span={stat_span} audio={int(stat_aud_bytes / dt)}B/s a_ok={stat_aud_sent} a_miss={stat_aud_miss}")
                stat_t = now
                stat_frames = stat_vid_bytes = stat_aud_bytes = stat_sparse = stat_span = stat_aud_sent = stat_aud_miss = 0

            if not sent_something:
                time.sleep(0.004)
    except KeyboardInterrupt:
        print("\n[av] Stopped by user.")
    finally:
        stop_evt.set()
        for proc in (vid_proc, aud_proc):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        time.sleep(0.10)
        if opened_tx_sock:
            sock.sendto(build_packet(seq, [chunk_input_sub("0.0.0.0", port=0, interval=0)]), target)
            seq = (seq + 1) & 0xFF
            time.sleep(0.03)
        for i in range(3):
            cleanup = build_cleanup_packet((seq + i) & 0xFF)
            sock.sendto(cleanup, target)
            if i < 2:
                time.sleep(0.08)
        client.close()
        print("[av] Stopped digi audio and restored status screen.")


if __name__ == "__main__":
    main()
