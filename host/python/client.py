#!/usr/bin/env python3
"""High-level Python SDK (C64Session) for writing C64 Ultimate II+ controllers cleanly.

Hides raw VIC-II register bits, C64 memory map addresses, rolling sequence numbers,
packet chunking, and exit cleanup behind a simple context-managed API:

    from host.python.client import C64Session

    with C64Session("10.0.0.34", ntsc=True) as c64:
        c64.ping(3)
        c64.set_copper_bars(4, border_only=True)
        c64.show_image("logo.png", mode="koala")
"""

import os
import time

from host.python.bitmap import build_bitmap_packets
from host.python.palette import C64BitmapFrame, convert_image_to_c64, load_koala
from host.python.protocol import (
    SPRITE_SHAPE_ADDR,
    build_packet,
    chunk_ack_req,
    chunk_digi_pcm,
    chunk_exit,
    chunk_flip,
    chunk_input_sub,
    chunk_mem_rle,
    chunk_mem_write,
    chunk_ping,
    chunk_raster_list,
    chunk_reu_play,
    chunk_sid_frame,
    chunk_sprite_list,
    pack_u8_to_digi4,
)
from host.python.streamer import build_copper_bars, build_orb_sprite
from host.python.transport import UdpClient
from host.python.video_codec import COLOR_RAM_ADDR, IDLE_D011, IDLE_D016, IDLE_D018, build_digi_rate_chunk


class C64Session:
    """Context-managed remote control session for a C64 running c64/engine.prg."""

    def __init__(
        self,
        host: str,
        port: int = 6400,
        source_port: int = 6400,
        ntsc: bool = False,
        dry_run: bool = False,
        auto_restore: bool = True,
    ):
        self.host = host
        self.port = port
        self.ntsc = ntsc
        self.dry_run = dry_run
        self.auto_restore = auto_restore
        self.seq = 0
        self.sent_packets: list[bytes] = []
        self._ack_tok = 1
        self._client = None if dry_run else UdpClient(host, port, source_port)

    def _emit(self, packet: bytes) -> None:
        self.sent_packets.append(packet)
        if self._client is not None:
            self._client.poll_replies()
            self._client.send(packet)

    def send_chunks(self, chunks: list[bytes], wait_ack: bool = False, timeout: float = 0.2) -> bool:
        """Build and transmit one packet with rolling sequence number."""
        tok = None
        if wait_ack:
            tok = self._ack_tok
            self._ack_tok = (self._ack_tok + 1) & 0xFF
            chunks = [*chunks, chunk_ack_req(tok)]
        pkt = build_packet(self.seq, chunks)
        self.seq = (self.seq + 1) & 0xFF
        self._emit(pkt)
        if not wait_ack or self._client is None:
            return True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            _, got = self._client.poll_replies()
            if got == tok:
                return True
            time.sleep(0.003)
        return False

    def ping(self, token: int = 5) -> None:
        self.send_chunks([chunk_ping(token)])

    def set_copper_bars(
        self,
        bar_count: int = 1,
        frame: int = 0,
        border_only: bool = False,
        stripes: str = "auto",
    ) -> None:
        self.send_chunks([chunk_raster_list(build_copper_bars(bar_count, frame, border_only=border_only, stripes=stripes))])

    def clear_raster(self) -> None:
        self.send_chunks([chunk_raster_list([])])

    def upload_sprite_shape(self, shape_64b: bytes | None = None, addr: int = SPRITE_SHAPE_ADDR) -> None:
        data = build_orb_sprite() if shape_64b is None else shape_64b
        if len(data) != 64:
            raise ValueError(f"VIC-II sprite shape must be 64 bytes (got {len(data)})")
        self.send_chunks([chunk_mem_write(addr, data)])

    def set_sprites(self, entries: list[tuple[int, int, int, int, int]]) -> None:
        self.send_chunks([chunk_sprite_list(entries)])

    def clear_sprites(self) -> None:
        self.send_chunks([chunk_sprite_list([])])

    def play_sid(self, regs_25b: bytes) -> None:
        self.send_chunks([chunk_sid_frame(regs_25b)])

    def mute_sid(self) -> None:
        self.send_chunks([chunk_sid_frame(bytes(25))])

    def set_digi_rate(self, sample_rate_hz: int) -> None:
        self.send_chunks([build_digi_rate_chunk(sample_rate_hz, ntsc=self.ntsc)])

    def play_digi(self, pcm_u8: bytes, gain: float = 2.0) -> None:
        packed = pack_u8_to_digi4(pcm_u8, gain=gain)
        for off in range(0, len(packed), 240):
            self.send_chunks([chunk_digi_pcm(packed[off : off + 240])])

    def stop_digi(self) -> None:
        self.send_chunks([chunk_digi_pcm(b"")])

    def show_bitmap(
        self,
        bmp: C64BitmapFrame,
        bank_idx: int = 0,
        clear_overlays: bool = True,
        pkt_delay: float | None = None,
    ) -> None:
        pkts, self.seq = build_bitmap_packets(bmp, bank_idx=bank_idx, start_seq=self.seq, clear_overlays=clear_overlays)
        for idx, pkt in enumerate(pkts):
            self._emit(pkt)
            if self._client is not None and idx + 1 < len(pkts):
                delay = max(0.010, len(pkt) * 0.00008) if pkt_delay is None else pkt_delay
                time.sleep(delay)

    def show_image(self, path: str, mode: str = "koala", dither: bool = True) -> None:
        ext = os.path.splitext(path)[1].lower()
        bmp = load_koala(path) if ext in (".kla", ".koa") else convert_image_to_c64(path, mode=mode, dither=dither)
        self.show_bitmap(bmp)

    def play_reu_movie(self, loop: bool = True) -> None:
        self.send_chunks([chunk_reu_play(2 if loop else 1)])

    def stop_reu_movie(self) -> None:
        self.send_chunks([chunk_reu_play(0)])

    def enable_input(self, host_ip: str | None = None, port: int = 6400, interval: int = 1) -> str:
        """Subscribe to upstream INPUT_STATE (0xB6) joystick + keyboard packets via INPUT_SUB (0x0E).

        Also opens the C64's dedicated TX socket (fixing ACK_REQ replies on firmware 3.16+).
        Returns the IPv4 address sent to the C64.
        """
        if host_ip is None:
            host_ip = self._client.local_ip_for_target() if self._client is not None else "127.0.0.1"
        self.send_chunks([chunk_input_sub(host_ip, port=port, interval=max(1, interval))])
        return host_ip

    def disable_input(self) -> None:
        """Stop upstream INPUT_STATE (0xB6) streaming and close the C64 TX socket."""
        self.send_chunks([chunk_input_sub("0.0.0.0", port=0, interval=0)])

    def exit_engine(self, mode: int = 0) -> None:
        """Gracefully shut down engine.prg, close BOTH UCI UDP sockets, and reset C64 to READY."""
        self.auto_restore = False
        self.send_chunks([chunk_exit(mode)])

    def poll_input(self):
        """Return the latest received C64InputState (or None)."""
        if self._client is None:
            return None
        return self._client.poll_input()

    def canvas(self, mode: str = "hires", fg: int = 1, bg: int = 0):
        """Create a C64Canvas ready to draw points/lines/rects/circles/ellipses and flush()."""
        from host.python.canvas import C64Canvas
        return C64Canvas(mode=mode, fg=fg, bg=bg)

    def restore_status_screen(self) -> None:
        """Stop digi/REU, mute SID, clear overlays, restore white Color RAM and Bank 0 status UI."""
        self.send_chunks([
            chunk_reu_play(0),
            chunk_digi_pcm(b""),
            chunk_sid_frame(bytes(25)),
            chunk_raster_list([]),
            chunk_sprite_list([]),
            chunk_mem_rle(COLOR_RAM_ADDR, b"\x01" * 1000),
            chunk_mem_write(0xD021, b"\x00"),
            chunk_flip(0, IDLE_D018, d016=IDLE_D016, d011=IDLE_D011),
            chunk_ping(0x05),
        ])

    def close(self) -> None:
        if self.auto_restore:
            self.restore_status_screen()
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self) -> "C64Session":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def run_self_tests() -> None:
    from host.python.bitmap import build_palette_demo
    from host.python.decoder import decode_packet_chunks

    print("[client-test] Verifying high-level C64Session API (dry-run)...")
    with C64Session("127.0.0.1", ntsc=True, dry_run=True) as c64:
        c64.ping(3)
        c64.set_copper_bars(4, border_only=True)
        c64.upload_sprite_shape()
        c64.set_sprites([(100, 120, 0xE0, 7, 0)])
        c64.play_digi(bytes([0, 255, 128, 128]), gain=1.0)
        c64.show_bitmap(build_palette_demo())
        c64.play_reu_movie(loop=True)
    pkts = list(c64.sent_packets)

    # Every packet emitted (including auto-restore on __exit__) must decode cleanly
    for expected_seq, pkt in enumerate(pkts):
        seq, chunks = decode_packet_chunks(pkt)
        assert seq == (expected_seq & 0xFF) and len(chunks) >= 1
    # Final packet must be auto-restore cleanup
    _, last_chunks = decode_packet_chunks(pkts[-1])
    chunk_ids = [c[0] for c in last_chunks]
    assert 0x0D in chunk_ids and 0x08 in chunk_ids and 0x04 in chunk_ids and 0x05 in chunk_ids
    print(f"[client-test] Verified {len(pkts)} session packets incl. auto-restore: PASSED!")


if __name__ == "__main__":
    import sys
    if "--test" in sys.argv:
        run_self_tests()
    else:
        print("Import C64Session from host.python.client (or run with --test).")
