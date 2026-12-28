#!/usr/bin/env python3
"""Host Network Diagnostic Tool for C64 Ultimate II+ UDP Remote Engine."""

import socket
import struct
import time

MAGIC = 0xC6
VERSION = 0x01

def build_ping_pkt(seq: int = 1, token: int = 3) -> bytes:
    hdr = struct.pack("<BBBB", MAGIC, VERSION, seq & 0xFF, 1)
    chunk = struct.pack("<BB", 0x05, token & 0xFF)
    return hdr + chunk

def main() -> None:
    target_ip = "10.0.0.34"
    ports = [6400, 6401, 25, 1024, 5000, 8080]

    print(f"[net-diag] Testing UDP packet transmission to {target_ip}...")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

    pkt = build_ping_pkt(seq=1, token=3)

    for p in ports:
        sock.sendto(pkt, (target_ip, p))
        print(f"[net-diag] Sent UDP PING (token=3) to {target_ip}:{p}")

    # Broadcast to subnet
    broadcast_ip = "10.0.0.255"
    sock.sendto(pkt, (broadcast_ip, 6400))
    print(f"[net-diag] Sent Broadcast UDP PING (token=3) to {broadcast_ip}:6400")

    sock.close()
    print("[net-diag] Diagnostics complete.")

if __name__ == "__main__":
    main()
