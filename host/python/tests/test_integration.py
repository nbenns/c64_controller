#!/usr/bin/env python3
"""Integration Test Harness for C64 Ultimate II+ Remote Demo Engine.

Simulates the C64 side UCI receiver loop over local UDP loopback (127.0.0.1:6400)
and verifies end-to-end packet processing logic without requiring physical hardware.
"""

import socket
import struct
import sys
import threading
import time

from host.python.decoder import decode_packet_chunks
from host.python.streamer import (
    build_packet,
    build_sid_registers,
    chunk_digi_pcm,
    chunk_flip,
    chunk_mem_rle,
    chunk_mem_sparse,
    chunk_mem_write,
    chunk_ping,
    chunk_raster_list,
    chunk_sid_frame,
    chunk_sprite_list,
    rle_decode,
)

HOST = "127.0.0.1"
PORT = 6400

# Simulated C64 Hardware State
c64_state = {
    "vic_border": 0x00,    # $D020
    "vic_bg0": 0x00,       # $D021
    "vic_bank": 0,         # CIA2 $DD00 bank
    "vic_d018": 0x14,      # VIC setup
    "raster_splits": [],   # Queued RASTER_LIST entries [(line, reg_lo, val), ...]
    "sprites": [],         # Queued SPRITE_LIST entries [(x_lo, y, ptr, color, flags), ...]
    "digi_bytes": bytearray(),  # Queued DIGI_PCM packed bytes
    "ram": {},             # Memory writes
    "sid_regs": [0] * 25,  # $D400-$D418
    "sid_ring_count": 0,
    "flips_count": 0,
    "packets_rx": 0,
    "last_seq": -1,
}

running = True


def c64_simulated_receiver() -> None:
    """Simulates the C64 receiver loop (c64/src/main.c & uci.c & sid.c)."""
    global running, c64_state

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((HOST, PORT))
    sock.settimeout(0.5)

    c64_state["vic_border"] = 0x05  # COLOR_GREEN (socket ready)

    while running:
        try:
            data, _ = sock.recvfrom(1500)
        except socket.timeout:
            continue

        try:
            seq, chunks = decode_packet_chunks(data)
        except ValueError:
            continue

        c64_state["packets_rx"] += 1
        c64_state["last_seq"] = seq

        for chunk in chunks:
            chunk_id = chunk[0]
            if chunk_id == 0x05:  # CHUNK_PING
                c64_state["vic_border"] = chunk[1] & 0x0F
            elif chunk_id == 0x02:  # CHUNK_SID_FRAME
                c64_state["sid_regs"] = list(chunk[1:26])
                c64_state["sid_ring_count"] += 1
            elif chunk_id == 0x01:  # CHUNK_MEM_WRITE
                addr, _ = struct.unpack("<HH", chunk[1:5])
                for idx, b in enumerate(chunk[5:]):
                    c64_state["ram"][addr + idx] = b
            elif chunk_id == 0x04:  # CHUNK_FLIP
                bank, d018, _, _ = struct.unpack("<BBBB", chunk[1:5])
                c64_state["vic_bank"] = bank
                c64_state["vic_d018"] = d018
                c64_state["flips_count"] += 1
            elif chunk_id == 0x03:  # CHUNK_RASTER_LIST
                count = chunk[1]
                c64_state["raster_splits"] = [
                    (chunk[2 + i * 3], chunk[3 + i * 3], chunk[4 + i * 3])
                    for i in range(count)
                ]
            elif chunk_id == 0x06:  # CHUNK_SPRITE_LIST
                count = chunk[1]
                c64_state["sprites"] = [
                    tuple(chunk[2 + i * 5 : 7 + i * 5])
                    for i in range(count)
                ]
            elif chunk_id == 0x07:  # CHUNK_MEM_RLE
                addr, _ = struct.unpack("<HH", chunk[1:5])
                for i, b in enumerate(rle_decode(chunk[5:])):
                    c64_state["ram"][addr + i] = b
            elif chunk_id == 0x08:  # CHUNK_DIGI_PCM
                c64_state["digi_bytes"].extend(chunk[2:])
            elif chunk_id == 0x09:  # CHUNK_MEM_SPARSE
                count = chunk[1]
                for i in range(count):
                    b = 2 + i * 3
                    c64_state["ram"][chunk[b] | (chunk[b + 1] << 8)] = chunk[b + 2]

    sock.close()


def run_integration_test() -> bool:
    global running
    print(f"[integration-test] Starting simulated C64 receiver on {HOST}:{PORT}...")

    server_thread = threading.Thread(target=c64_simulated_receiver, daemon=True)
    server_thread.start()
    time.sleep(0.1)

    print("[integration-test] Border state before packet send:", c64_state["vic_border"])
    assert c64_state["vic_border"] == 0x05, "C64 socket init should set border to GREEN (0x05)"

    # Send PING + SID_FRAME + MEM_WRITE + RASTER_LIST + SPRITE_LIST + FLIP datagram over real UDP socket
    sender_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sid_data = build_sid_registers(440.0, gate=True)
    mem_data = b"DOUBLE BUFFER TEST"
    rle_raw = b"\xAA" * 64 + b"RLE!" + b"\x55" * 32
    expected_splits = [(100, 0x20, 0x02), (180, 0x21, 0x06)]
    expected_sprites = [(120, 90, 0xE0, 0x07, 0x00), (40, 150, 0xE0, 0x03, 0x01)]
    expected_digi = bytes([0x8F, 0x07, 0x4C, 0x2E])
    pkt = build_packet(
        seq=42,
        chunks=[
            chunk_ping(token=0x03),
            chunk_sid_frame(sid_data),
            chunk_mem_write(0x4000, mem_data),
            chunk_mem_rle(0x6000, rle_raw),
            chunk_mem_sparse([(0x3005, 0x0A), (0xD810, 0x0D)]),
            chunk_raster_list(expected_splits),
            chunk_sprite_list(expected_sprites),
            chunk_digi_pcm(expected_digi),
            chunk_flip(vic_bank=1, d018=0x14),
        ],
    )
    sender_sock.sendto(pkt, (HOST, PORT))
    sender_sock.close()

    time.sleep(0.2)

    print("[integration-test] Border state after PING packet send:", c64_state["vic_border"])
    print("[integration-test] SID ring frames received by simulator:", c64_state["sid_ring_count"])
    print("[integration-test] Memory writes received at 0x4000:", bytes([c64_state["ram"].get(0x4000 + i, 0) for i in range(len(mem_data))]))
    print("[integration-test] Raster splits received by simulator:", c64_state["raster_splits"])
    print("[integration-test] Multiplexed sprites received by simulator:", c64_state["sprites"])
    print("[integration-test] Simulated VIC Bank FLIP count:", c64_state["flips_count"])

    rle_got = bytes([c64_state["ram"].get(0x6000 + i, 0) for i in range(len(rle_raw))])
    success = (
        c64_state["packets_rx"] == 1
        and c64_state["last_seq"] == 42
        and c64_state["vic_border"] == 0x03
        and c64_state["sid_ring_count"] == 1
        and rle_got == rle_raw
        and c64_state["raster_splits"] == expected_splits
        and c64_state["sprites"] == expected_sprites
        and c64_state["ram"].get(0x3005) == 0x0A
        and c64_state["ram"].get(0xD810) == 0x0D
        and bytes(c64_state["digi_bytes"]) == expected_digi
        and c64_state["flips_count"] == 1
        and c64_state["vic_bank"] == 1
        and c64_state["vic_d018"] == 0x14
    )

    running = False
    server_thread.join(timeout=1.0)

    if success:
        print("[integration-test] Full MEM_WRITE & FLIP double-buffering integration test PASSED! 🎉")
    else:
        print("[integration-test] Integration test FAILED!")

    return success


if __name__ == "__main__":
    sys.exit(0 if run_integration_test() else 1)
