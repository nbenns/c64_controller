"""Shared UDP transport helper for C64 Ultimate II+ host controllers."""

import socket
import sys
import time

HELLO_MAGIC = b"C64U-HELLO"
ACK_MAGIC = 0xA6


class UdpClient:
    """Non-blocking UDP client bound to source port 6400 (required by UCI UDP filtering).

    Automatically handles firmware < 3.16 C64U-HELLO port switching and ACK_REQ (0x0C)
    replies on the same socket without discarding either datagram type.
    """

    def __init__(self, host: str, port: int = 6400, source_port: int = 6400, quiet: bool = False):
        self.expected_host = host if all(c.isdigit() or c == "." for c in host) else None
        self.target: tuple[str, int] = (host, port)
        self.quiet = quiet
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.sock.bind(("0.0.0.0", source_port))
        except OSError as exc:
            if not quiet:
                print(f"[udp] WARNING: could not bind local source port {source_port}: {exc}", file=sys.stderr)
                print("[udp] Ultimate II+ UCI filters datagrams by source port; packets may be dropped.",
                      file=sys.stderr)
        self.sock.setblocking(False)

    @property
    def local_addr(self) -> tuple[str, int]:
        return self.sock.getsockname()

    def send(self, packet: bytes) -> None:
        self.sock.sendto(packet, self.target)

    def poll_replies(self) -> tuple[tuple[str, int] | None, int | None]:
        """Drain queued replies, returning (hello_peer, latest_ack_token)."""
        hello_peer = None
        last_tok = None
        while True:
            try:
                data, addr = self.sock.recvfrom(512)
            except (BlockingIOError, OSError):
                break
            if self.expected_host is not None and addr[0] != self.expected_host:
                continue
            if data.startswith(HELLO_MAGIC):
                hello_peer = addr
                if addr[1] != self.target[1]:
                    if not self.quiet:
                        print(f"[udp] C64U-HELLO: switched destination port {self.target[1]} -> {addr[1]}",
                              file=sys.stderr)
                    self.target = (self.target[0], addr[1])
            elif len(data) == 2 and data[0] == ACK_MAGIC:
                last_tok = data[1]
        return hello_peer, last_tok

    def sleep_polling(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.poll_replies()
            time.sleep(min(0.02, remaining))

    def close(self) -> None:
        self.sock.close()

    def __enter__(self) -> "UdpClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
