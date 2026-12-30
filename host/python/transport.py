"""Shared UDP transport & upstream INPUT_STATE (0xB6) decoder for C64 Ultimate II+."""

from dataclasses import dataclass
import socket
import sys
import time

HELLO_MAGIC = b"C64U-HELLO"
ACK_MAGIC = 0xA6
INPUT_MAGIC = 0xB6

# Active-high joystick bits (inverted from CIA1 $DC00/$DC01)
JOY_UP = 0x01
JOY_DOWN = 0x02
JOY_LEFT = 0x04
JOY_RIGHT = 0x08
JOY_FIRE = 0x10

# Standard C64 8x8 keyboard matrix (row = $DC00 driven low, col = $DC01 bit)
C64_KEY_MATRIX: tuple[tuple[str, ...], ...] = (
    ("DEL", "RETURN", "CRSR_R", "F7", "F1", "F3", "F5", "CRSR_D"),
    ("3", "W", "A", "4", "Z", "S", "E", "LSHIFT"),
    ("5", "R", "D", "6", "C", "F", "T", "X"),
    ("7", "Y", "G", "8", "B", "H", "U", "V"),
    ("9", "I", "J", "0", "M", "K", "O", "N"),
    ("+", "P", "L", "-", ".", ":", "@", ","),
    ("POUND", "*", ";", "HOME", "RSHIFT", "=", "UP_ARROW", "/"),
    ("1", "LEFT_ARROW", "CTRL", "2", "SPACE", "C=", "Q", "RUN_STOP"),
)


@dataclass(frozen=True)
class C64InputState:
    """Decoded 13-byte upstream INPUT_STATE (0xB6) datagram from the C64."""

    seq: int
    joy2: int
    joy1: int
    keys: bytes
    flags: int = 0

    def pressed_keys(self) -> list[str]:
        """Return names of all currently held keys from the 8x8 C64 matrix."""
        out: list[str] = []
        for row in range(8):
            bits = self.keys[row]
            if not bits:
                continue
            for col in range(8):
                if bits & (1 << col):
                    out.append(C64_KEY_MATRIX[row][col])
        return out

    def joy_directions(self, port: int = 2) -> list[str]:
        """Return active directions/fire for joystick port 2 (default) or port 1."""
        mask = self.joy2 if port == 2 else self.joy1
        out: list[str] = []
        if mask & JOY_UP:
            out.append("UP")
        if mask & JOY_DOWN:
            out.append("DOWN")
        if mask & JOY_LEFT:
            out.append("LEFT")
        if mask & JOY_RIGHT:
            out.append("RIGHT")
        if mask & JOY_FIRE:
            out.append("FIRE")
        return out


class UdpClient:
    """Non-blocking UDP client bound to source port 6400 (required by UCI UDP filtering).

    Handles firmware < 3.16 C64U-HELLO port switching, ACK_REQ (0x0C) replies, and
    upstream INPUT_STATE (0xB6) joystick + keyboard datagrams on the same socket.
    """

    def __init__(self, host: str, port: int = 6400, source_port: int = 6400, quiet: bool = False):
        self.expected_host = host if all(c.isdigit() or c == "." for c in host) else None
        self.target: tuple[str, int] = (host, port)
        self.quiet = quiet
        self.last_input: C64InputState | None = None
        self._pending_input: C64InputState | None = None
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

    def local_ip_for_target(self) -> str:
        """Determine the host's outgoing IPv4 address toward `self.target`."""
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(self.target)
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"
        finally:
            probe.close()

    def send(self, packet: bytes) -> None:
        self.sock.sendto(packet, self.target)

    def poll_replies(self) -> tuple[tuple[str, int] | None, int | None]:
        """Drain queued replies, returning (hello_peer, latest_ack_token).

        Any upstream INPUT_STATE (0xB6) datagrams are cached in `self.last_input`
        and surfaced once via `poll_input()`.
        """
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
            elif len(data) == 13 and data[0] == INPUT_MAGIC:
                st = C64InputState(seq=data[1], joy2=data[2], joy1=data[3], keys=bytes(data[4:12]), flags=data[12])
                self.last_input = st
                self._pending_input = st
        return hello_peer, last_tok

    def poll_input(self) -> C64InputState | None:
        """Drain socket replies and return the latest new INPUT_STATE (0xB6), if any."""
        self.poll_replies()
        st = self._pending_input
        self._pending_input = None
        return st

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
