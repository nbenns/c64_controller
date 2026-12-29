#!/usr/bin/env python3
"""Host streamer CLI & python bindings for the C64 Ultimate II+ Remote Demo Engine."""

# ruff: noqa: E402

import argparse
import ctypes
import os
import socket
import struct
import sys
import time

class _C64RasterEntry(ctypes.Structure):
    _fields_ = [("line", ctypes.c_uint8), ("reg_lo", ctypes.c_uint8), ("val", ctypes.c_uint8)]


def _configure_c64_lib(lib: ctypes.CDLL) -> None:
    lib.c64_packet_init.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8]
    lib.c64_packet_init.restype = ctypes.c_int
    lib.c64_packet_add_ping.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8]
    lib.c64_packet_add_ping.restype = ctypes.c_int
    lib.c64_packet_add_sid_frame.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    lib.c64_packet_add_sid_frame.restype = ctypes.c_int
    lib.c64_packet_add_mem_write.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_void_p
    ]
    lib.c64_packet_add_mem_write.restype = ctypes.c_int
    lib.c64_packet_add_flip.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t,
        ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint8,
    ]
    lib.c64_packet_add_flip.restype = ctypes.c_int
    lib.c64_packet_add_raster_list.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8, ctypes.POINTER(_C64RasterEntry)
    ]
    lib.c64_packet_add_raster_list.restype = ctypes.c_int


LIB_PATH = os.path.join(os.path.dirname(__file__), "c", "libc64streamer.so")


def _load_c64_lib() -> ctypes.CDLL:
    if not os.path.exists(LIB_PATH):
        raise RuntimeError(
            f"Required library {LIB_PATH} not found. Build it with `make host-lib` "
            "(requires gcc: sudo dnf install gcc)."
        )
    lib = ctypes.CDLL(LIB_PATH)
    _configure_c64_lib(lib)
    return lib


c64_lib = _load_c64_lib()

MAGIC = 0xC6
VERSION = 0x01
HELLO_MAGIC = b"C64U-HELLO"

CHUNK_MEM_WRITE = 0x01
CHUNK_SID_FRAME = 0x02
CHUNK_RASTER_LIST = 0x03
CHUNK_FLIP = 0x04
CHUNK_PING = 0x05


def build_packet(seq: int, chunks: list[bytes]) -> bytes:
    """Build packed datagram via libc64streamer.so (magic=0xC6, version=0x01, seq, chunk_count)."""
    total = 4 + sum(len(c) for c in chunks)
    buf = ctypes.create_string_buffer(max(total, 4))
    n = c64_lib.c64_packet_init(buf, len(buf), seq & 0xFF)
    if n < 0:
        raise RuntimeError("c64_packet_init failed")
    for chunk in chunks:
        if not chunk:
            raise ValueError("Empty chunk")
        cid = chunk[0]
        if cid == CHUNK_PING and len(chunk) == 2:
            n = c64_lib.c64_packet_add_ping(buf, len(buf), chunk[1])
        elif cid == CHUNK_SID_FRAME and len(chunk) == 26:
            n = c64_lib.c64_packet_add_sid_frame(buf, len(buf), chunk[1:])
        elif cid == CHUNK_MEM_WRITE and len(chunk) >= 5:
            addr, data_len = struct.unpack("<HH", chunk[1:5])
            if len(chunk) != 5 + data_len:
                raise ValueError(f"MEM_WRITE length mismatch: expected {5 + data_len}, got {len(chunk)}")
            n = c64_lib.c64_packet_add_mem_write(buf, len(buf), addr, data_len, chunk[5:] if data_len else None)
        elif cid == CHUNK_FLIP and len(chunk) == 5:
            n = c64_lib.c64_packet_add_flip(buf, len(buf), chunk[1], chunk[2], chunk[3], chunk[4])
        elif cid == CHUNK_RASTER_LIST and len(chunk) >= 2:
            count = chunk[1]
            if len(chunk) != 2 + count * 3:
                raise ValueError(f"RASTER_LIST length mismatch: expected {2 + count * 3}, got {len(chunk)}")
            if count > 0:
                arr = (_C64RasterEntry * count)()
                for i in range(count):
                    arr[i] = _C64RasterEntry(chunk[2 + i * 3], chunk[3 + i * 3], chunk[4 + i * 3])
                n = c64_lib.c64_packet_add_raster_list(buf, len(buf), count, arr)
            else:
                n = c64_lib.c64_packet_add_raster_list(buf, len(buf), 0, None)
        else:
            raise ValueError(f"Unsupported chunk id=0x{cid:02X} len={len(chunk)}")
        if n < 0:
            raise RuntimeError(f"libc64streamer failed adding chunk id=0x{cid:02X}")
    return buf.raw[:n]


def chunk_ping(token: int = 0) -> bytes:
    """Build CHUNK_PING payload (chunk_id=0x05, token)."""
    return struct.pack("<BB", CHUNK_PING, token & 0xFF)


def chunk_sid_frame(regs: bytes) -> bytes:
    """Build CHUNK_SID_FRAME payload (chunk_id=0x02, regs[25])."""
    if len(regs) != 25:
        raise ValueError("SID frame must be exactly 25 bytes ($D400-$D418)")
    return struct.pack("<B", CHUNK_SID_FRAME) + regs


def chunk_mem_write(addr: int, data: bytes) -> bytes:
    """Build CHUNK_MEM_WRITE payload (chunk_id=0x01, addr:u16, len:u16, data)."""
    return struct.pack("<BHH", CHUNK_MEM_WRITE, addr & 0xFFFF, len(data) & 0xFFFF) + data


def chunk_flip(vic_bank: int, d018: int, d016: int = 0x08, d011: int = 0x1B) -> bytes:
    """Build CHUNK_FLIP payload (chunk_id=0x04, bank, d018, d016, d011)."""
    return struct.pack("<BBBBB", CHUNK_FLIP, vic_bank & 0x03, d018 & 0xFF, d016 & 0xFF, d011 & 0xFF)


def chunk_raster_list(entries: list[tuple[int, int, int]]) -> bytes:
    """Build CHUNK_RASTER_LIST payload (chunk_id=0x03, count:u8, [line, reg, val]*count)."""
    if len(entries) > 80:
        raise ValueError("Too many raster splits")
    out = bytearray(struct.pack("<BB", CHUNK_RASTER_LIST, len(entries) & 0xFF))
    for line, reg, val in entries:
        out.extend(struct.pack("<BBB", line & 0xFF, reg & 0xFF, val & 0xFF))
    return bytes(out)


def to_c64_screen_codes(text: str) -> bytes:
    """Convert ASCII text string to native C64 screen codes."""
    res = bytearray()
    for ch in text:
        if "A" <= ch <= "Z":
            res.append(ord(ch) - ord("A") + 1)
        elif "a" <= ch <= "z":
            res.append(ord(ch) - ord("a") + 1)
        elif "0" <= ch <= "9":
            res.append(ord(ch) - ord("0") + 48)
        elif ch == " ":
            res.append(32)
        elif ch == ":":
            res.append(58)
        elif ch == "(":
            res.append(40)
        elif ch == ")":
            res.append(41)
        elif ch == "$":
            res.append(36)
        else:
            res.append(ord(ch) & 0x3F)
    return bytes(res)


SID_CLOCK_PAL = 985248.0
SID_CLOCK_NTSC = 1022727.0


def build_sid_registers(freq_hz: float, gate: bool = True, pulse_width: int = 0x0800, ntsc: bool = False) -> bytes:
    """Generate 25 SID register bytes for Voice 1 pulse wave note."""
    regs = bytearray(25)
    clock_hz = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL
    sid_freq = int((freq_hz * 16777216.0) / clock_hz) & 0xFFFF
    
    # Voice 1 Freq
    regs[0] = sid_freq & 0xFF
    regs[1] = (sid_freq >> 8) & 0xFF
    
    # Voice 1 Pulse Width
    regs[2] = pulse_width & 0xFF
    regs[3] = (pulse_width >> 8) & 0xFF
    
    # Voice 1 Control (Pulse Wave 0x40 + Gate 0x01)
    regs[4] = 0x41 if gate else 0x40
    
    # Voice 1 Attack/Decay (A=0, D=9) & Sustain/Release (S=14, R=5)
    regs[5] = 0x09
    regs[6] = 0xE5
    
    # Master Volume max (0x0F)
    regs[24] = 0x0F
    
    return bytes(regs)


def run_unit_tests() -> None:
    """Run automated byte-exact unit tests."""
    print("[test] Running serialization unit tests...")
    
    # Test PING
    pkt_ping = build_packet(1, [chunk_ping(0x42)])
    expected_ping = bytes.fromhex("c60101010542")
    assert pkt_ping == expected_ping, f"Expected {expected_ping.hex()}, got {pkt_ping.hex()}"
    
    # Test SID FRAME (PAL default and NTSC clock)
    sid_regs = build_sid_registers(440.0, gate=True)
    pkt_sid = build_packet(2, [chunk_sid_frame(sid_regs)])
    assert len(pkt_sid) == 4 + 1 + 25
    assert pkt_sid[0] == 0xC6 and pkt_sid[1] == 0x01 and pkt_sid[3] == 0x01
    assert pkt_sid[4] == CHUNK_SID_FRAME
    sid_freq_pal = struct.unpack("<H", sid_regs[0:2])[0]
    sid_regs_ntsc = build_sid_registers(440.0, gate=True, ntsc=True)
    sid_freq_ntsc = struct.unpack("<H", sid_regs_ntsc[0:2])[0]
    assert sid_freq_pal == int((440.0 * 16777216.0) / SID_CLOCK_PAL)
    assert sid_freq_ntsc == int((440.0 * 16777216.0) / SID_CLOCK_NTSC)
    assert sid_freq_ntsc < sid_freq_pal, "NTSC SID frequency value must be lower than PAL for same pitch"

    # Test MEM_WRITE
    mem_payload = to_c64_screen_codes("C64 ENGINE DOUBLE BUFFER TEST")
    pkt_mem = build_packet(3, [chunk_mem_write(0x0400, mem_payload)])
    assert pkt_mem[4] == CHUNK_MEM_WRITE
    addr_unpacked = struct.unpack("<H", pkt_mem[5:7])[0]
    len_unpacked = struct.unpack("<H", pkt_mem[7:9])[0]
    assert addr_unpacked == 0x0400
    assert len_unpacked == len(mem_payload)

    # Test FLIP
    pkt_flip = build_packet(4, [chunk_flip(vic_bank=0, d018=0x14)])
    assert pkt_flip[4] == CHUNK_FLIP
    assert pkt_flip[5] == 0 and pkt_flip[6] == 0x14
    
    # Test RASTER_LIST
    pkt_raster = build_packet(5, [chunk_raster_list([(150, 0x20, 0x02), (200, 0x20, 0x00)])])
    assert pkt_raster[4] == CHUNK_RASTER_LIST
    assert pkt_raster[5] == 2
    assert pkt_raster[6] == 150
    assert pkt_raster[7] == 0x20
    assert pkt_raster[8] == 0x02
    assert pkt_raster[9] == 200
    
    # Test C64U-HELLO discovery (older firmware with ephemeral local UDP port)
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        rx.bind(("127.0.0.1", 0))
        rx.setblocking(False)
        tx.sendto(HELLO_MAGIC, rx.getsockname())
        peer = poll_hello(rx)
        assert peer is not None and peer[0] == "127.0.0.1", "C64U-HELLO discovery failed"
        assert poll_hello(rx) is None, "HELLO queue was not drained"
    finally:
        rx.close()
        tx.close()

    print("[test] PING, SID FRAME, MEM_WRITE & FLIP packet serialization verified!")
    print("[test] C64U-HELLO discovery verified!")
    print("[test] All unit tests passed successfully!")


def poll_hello(sock: socket.socket, expected_host: str | None = None):
    """Return (ip, port) of a C64 that announced itself with C64U-HELLO, else None.

    On firmware before 3.16, OPEN_UDP ($03 $08) binds an ephemeral local port that
    the C64 cannot report. The PRG sends C64U-HELLO to the host so the host can
    learn and switch to that port while still sending from source port 6400.
    """
    peer = None
    while True:
        try:
            data, addr = sock.recvfrom(512)
        except (BlockingIOError, OSError):
            break
        if data.startswith(HELLO_MAGIC):
            if expected_host is None or addr[0] == expected_host:
                peer = addr
    return peer


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 Ultimate II+ UDP Demo Streamer")
    parser.add_argument("--host", default="192.168.1.64", help="C64 Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port on C64")
    parser.add_argument("--source-port", type=int, default=6400,
                        help="Local UDP source port (Ultimate II+ UCI filters by source port)")
    parser.add_argument("--ping", action="store_true", help="Send PING datagrams")
    parser.add_argument("--stream-audio", action="store_true", help="Stream real-time SID audio frames")
    parser.add_argument("--stream-text", action="store_true", help="Stream double-buffered text frames")
    parser.add_argument("--stream-copper", action="store_true", help="Stream animated RASTER_LIST copper bars")
    parser.add_argument("--token", type=int, default=0x05, help="PING token value for border color")
    parser.add_argument("--ntsc", action="store_true",
                        help="Use NTSC timing (60 fps, 1,022,727 Hz SID clock); default is PAL (50 fps)")
    parser.add_argument("--wait-hello", action="store_true",
                        help="Wait up to 10s for C64U-HELLO (firmware < 3.16 ephemeral local port)")
    parser.add_argument("--dry-run", action="store_true", help="Print packet hex instead of sending")
    parser.add_argument("--test", action="store_true", help="Run automated serialization tests")
    args = parser.parse_args()

    if args.test:
        run_unit_tests()
        return

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", args.source_port))
    except OSError as exc:
        print(f"[streamer] WARNING: could not bind local source port {args.source_port}: {exc}", file=sys.stderr)
        print("[streamer] Ultimate II+ UCI socket filters datagrams by source port; packets may be dropped.",
              file=sys.stderr)

    expected_host = args.host if all(c.isdigit() or c == "." for c in args.host) else None
    target = (args.host, args.port)
    port_changed = False
    sock.setblocking(False)

    print(f"[streamer] sending from {sock.getsockname()[0]}:{sock.getsockname()[1]} "
          f"to {target[0]}:{target[1]}", file=sys.stderr)

    hello_seen = False

    def learn_hello() -> bool:
        nonlocal target, port_changed, hello_seen
        peer = poll_hello(sock, expected_host)
        if peer is not None:
            hello_seen = True
            if peer[1] != target[1]:
                print(f"[streamer] C64U-HELLO from {peer[0]}:{peer[1]}: switching destination "
                      f"{target[0]}:{target[1]} -> {target[0]}:{peer[1]}", file=sys.stderr)
                target = (target[0], peer[1])
                port_changed = True
        return peer is not None

    def sleep_polling(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            learn_hello()
            time.sleep(min(0.02, remaining))

    frame_hz = 60 if args.ntsc else 50
    frame_dt = 1.0 / frame_hz
    region = "NTSC" if args.ntsc else "PAL"

    if args.stream_copper:
        import math
        print(f"[streamer] Streaming animated RASTER_LIST copper bars to {target[0]}:{target[1]} ({frame_hz} fps {region})...")
        # Classic symmetric copper gradient (dark -> bright -> dark)
        bar_colors = [6, 14, 3, 1, 3, 14, 6, 0]
        seq = 0
        try:
            for frame in range(frame_hz * 10):  # ~10 seconds
                learn_hello()
                base_line = int(125 + 45 * math.sin(frame * 0.08))
                entries = []
                for i, col in enumerate(bar_colors):
                    line = base_line + i * 4
                    entries.append((line, 0x20, col))  # $D020 border
                    entries.append((line, 0x21, col))  # $D021 background (same-line coalesced!)
                # Restore default idle border (green) & bg0 (black) below the bar
                restore_line = base_line + len(bar_colors) * 4
                entries.append((restore_line, 0x20, 0x05))
                entries.append((restore_line, 0x21, 0x00))

                pkt = build_packet(seq, [chunk_raster_list(entries)])
                if args.dry_run:
                    print(f"[dry-run] frame={frame} line={base_line} splits={len(entries)} len={len(pkt)}")
                else:
                    sock.sendto(pkt, target)
                seq = (seq + 1) & 0xFF
                sleep_polling(frame_dt)
        except KeyboardInterrupt:
            print("[streamer] Copper bar streaming stopped.")
        finally:
            if not args.dry_run:
                sock.sendto(build_packet(seq, [chunk_raster_list([]), chunk_ping(0x05)]), target)
        return

    if args.stream_text:
        print(f"[streamer] Streaming double-buffered text frames to {target[0]}:{target[1]}...")
        seq = 0

        # Color RAM payload: 40 bytes of WHITE (1)
        color_payload = bytes([1] * 40)
        color_chunk = chunk_mem_write(0xD800, color_payload)

        messages = [
            (0x0400, 0, 0x14, "FRAME A: ETHERNET UDP STREAM ACTIVE"),
            (0x0400, 0, 0x14, "FRAME B: C64 REMOTE DEMO ENGINE ONLINE"),
        ]

        for idx in range(40):
            learn_hello()
            addr, bank, d018, msg_text = messages[idx % 2]
            screen_codes = to_c64_screen_codes(f"{msg_text} #{idx:02d}")
            screen_chunk = chunk_mem_write(addr, screen_codes)
            flip_chunk = chunk_flip(bank, d018)

            pkt = build_packet(seq, [color_chunk, screen_chunk, flip_chunk, chunk_ping((idx % 15) + 1)])
            if args.dry_run:
                print(f"[dry-run] frame={idx} msg='{msg_text}' len={len(pkt)} hex={pkt[:16].hex()}...")
            else:
                sock.sendto(pkt, target)
                print(f"Sent Frame {idx:02d}: '{msg_text}' to {target[0]}:{target[1]}")

            seq = (seq + 1) & 0xFF
            sleep_polling(0.3)
        return

    if args.stream_audio:
        print(f"[streamer] Streaming SID audio frames to {target[0]}:{target[1]} ({frame_hz} fps {region} sync)...")
        notes = [261.63, 329.63, 392.00, 523.25]  # C-4, E-4, G-4, C-5 arpeggio
        seq = 0
        note_idx = 0
        try:
            for frame in range(frame_hz * 12):  # ~12 seconds, covers older firmware's HELLO delay
                learn_hello()
                if frame % 12 == 0:
                    note_idx = (note_idx + 1) % len(notes)

                freq = notes[note_idx]
                gate = (frame % 12) < 9
                sid_bytes = build_sid_registers(freq, gate=gate, ntsc=args.ntsc)

                pkt = build_packet(seq, [chunk_sid_frame(sid_bytes), chunk_ping(frame & 0x0F)])
                if args.dry_run:
                    print(f"[dry-run] frame={frame} freq={freq:.2f}Hz len={len(pkt)} hex={pkt[:10].hex()}...")
                else:
                    sock.sendto(pkt, target)

                seq = (seq + 1) & 0xFF
                sleep_polling(frame_dt)
        except KeyboardInterrupt:
            print("[streamer] Audio streaming stopped.")
        return

    def send_ping_burst(count: int, start_seq: int) -> int:
        seq = start_seq
        for _ in range(count):
            learn_hello()
            token = (args.token + seq) & 0x0F
            pkt = build_packet(seq, [chunk_ping(token)])
            if args.dry_run:
                print(f"[dry-run] seq={seq} len={len(pkt)} hex={pkt.hex()}")
            else:
                sock.sendto(pkt, target)
                print(f"Sent PING seq={seq} token={token} to {target[0]}:{target[1]}")
            seq = (seq + 1) & 0xFF
            sleep_polling(0.1)
        return seq

    seq = send_ping_burst(5, 0)
    if not port_changed and args.wait_hello and not args.dry_run:
        # Firmware < 3.16 uses an ephemeral local port; wait for C64U-HELLO.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not port_changed:
            sock.sendto(build_packet(seq, [chunk_ping(args.token & 0x0F)]), target)
            seq = (seq + 1) & 0xFF
            sleep_polling(0.25)
    if port_changed and not args.dry_run:
        send_ping_burst(5, seq)
    elif not hello_seen and not args.dry_run and args.wait_hello:
        print("[streamer] No C64U-HELLO seen; if ping failed on firmware < 3.16 check Ultimate II+ settings.", file=sys.stderr)


if __name__ == "__main__":
    main()
