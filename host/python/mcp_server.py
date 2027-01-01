#!/usr/bin/env python3
"""Zero-dependency MCP (Model Context Protocol) stdio server for the C64 Ultimate II+.

Exposes the C64 remote demo engine over newline-delimited JSON-RPC 2.0 (stdio),
reusing `host/python/client.py`, `host/python/canvas.py`, `host/python/bitmap.py`,
`host/python/streamer.py`, and `host/c/libc64streamer.so`.

The UDP socket (source port 6400) is opened lazily on the first hardware command
so keeping the MCP server registered in OpenCode never monopolizes port 6400 when idle.
Call `c64_disconnect` when finished to restore the status screen and free port 6400.

Environment defaults (all optional):
    C64_HOST    Target Ultimate II+ IP (default: 10.0.0.34)
    C64_PORT    Target UDP port (default: 6400)
    C64_NTSC    1/true for NTSC 60 Hz, 0/false for PAL 50 Hz (default: 1)
    C64_DRY_RUN 1/true to skip UDP transmission (default: 0)

Usage:
    python3 -m host.python.mcp_server
    python3 -m host.python.mcp_server --test
"""

import atexit
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
from typing import Any

# Allow direct script execution (`python3 host/python/mcp_server.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from host.python.bitmap import build_checker_demo, build_palette_demo, build_plasma_demo
from host.python.canvas import C64Canvas
from host.python.client import C64Session
from host.python.protocol import (
    SPRITE_MAX_COUNT,
    SPRITE_ORB_PTR,
    SPRITE_SHAPE_ADDR,
    chunk_digi_pcm,
    chunk_flip,
    chunk_mem_write,
    chunk_ping,
    pack_u8_to_digi4,
)
from host.python.streamer import build_sid_registers, build_test_sprites, to_c64_screen_codes
from host.python.video_codec import COLOR_RAM_ADDR, IDLE_D011, IDLE_D016, IDLE_D018

SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "c64-ultimate-demo-engine"
SERVER_VERSION = "0.1.0"
SERVER_INSTRUCTIONS = (
    "Controls a Commodore 64 running c64/engine.prg over UDP via an Ultimate II+ cartridge. "
    "C64 colors are 0..15 (0=black, 1=white, 2=red, 3=cyan, 4=purple, 5=green, 6=blue, 7=yellow, "
    "8=orange, 9=brown, 10=lt-red, 11=dk-gray, 12=gray, 13=lt-green, 14=lt-blue, 15=lt-gray). "
    "Canvas modes: 'hires' (320x200, 1 fg/bg pair per 8x8 cell) and 'koala' (160x200 multicolor, "
    "bg + 3 colors per 8x8 cell). "
    "UDP port 6400 is opened lazily on first send; call c64_disconnect to restore the status screen "
    "and release port 6400 before running standalone streamers or tests."
)


def _env_bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _parse_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer or hex string")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value.strip(), 0)
    raise ValueError(f"{name} must be an integer or hex string")


def _parse_hex(hex_str: str, name: str) -> bytes:
    cleaned = hex_str.replace(" ", "").replace(":", "").replace("_", "")
    if cleaned.startswith(("0x", "0X")):
        cleaned = cleaned[2:]
    if len(cleaned) % 2 != 0:
        raise ValueError(f"{name} must have an even number of hex characters")
    return bytes.fromhex(cleaned)


class C64McpState:
    """Persistent lazy-connected C64 session and drawing canvas."""

    def __init__(self) -> None:
        self.host = os.environ.get("C64_HOST", "10.0.0.34")
        self.port = int(os.environ.get("C64_PORT", "6400"))
        self.source_port = int(os.environ.get("C64_SOURCE_PORT", "6400"))
        self.ntsc = _env_bool("C64_NTSC", True)
        self.dry_run = _env_bool("C64_DRY_RUN", False)
        self.session: C64Session | None = None
        self.canvas: C64Canvas | None = None
        self.canvas_presented = False
        self.sprite_shape_uploaded = False

    def ensure_session(self) -> C64Session:
        if self.session is None:
            self.session = C64Session(
                host=self.host,
                port=self.port,
                source_port=self.source_port,
                ntsc=self.ntsc,
                dry_run=self.dry_run,
                auto_restore=False,
            )
            self.sprite_shape_uploaded = False
        return self.session

    def close_session(self, restore: bool = False) -> bool:
        if self.session is None:
            return False
        if restore:
            with contextlib.suppress(Exception):
                self.session.restore_status_screen()
            self.canvas_presented = False
        self.session.close()
        self.session = None
        self.sprite_shape_uploaded = False
        return True

    def status(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "source_port": self.source_port,
            "ntsc": self.ntsc,
            "dry_run": self.dry_run,
            "connected": self.session is not None,
            "seq": self.session.seq if self.session is not None else 0,
            "sent_packets": len(self.session.sent_packets) if self.session is not None else 0,
            "canvas": (
                {
                    "mode": self.canvas.mode,
                    "width": self.canvas.width,
                    "height": self.canvas.height,
                    "fg": self.canvas.default_fg,
                    "bg": self.canvas.bg_color,
                    "presented": self.canvas_presented,
                }
                if self.canvas is not None
                else None
            ),
        }

    def configure(self, args: dict[str, Any]) -> dict[str, Any]:
        reconnect_needed = False
        for key in ("host", "port", "source_port", "dry_run"):
            if key in args:
                new_val = args[key]
                if key in ("port", "source_port"):
                    new_val = int(new_val)
                elif key == "dry_run":
                    new_val = bool(new_val)
                if getattr(self, key) != new_val:
                    setattr(self, key, new_val)
                    reconnect_needed = True
        if "ntsc" in args:
            self.ntsc = bool(args["ntsc"])
            if self.session is not None:
                self.session.ntsc = self.ntsc
        if reconnect_needed:
            self.close_session(restore=False)
        return self.status()

    def ensure_canvas(self, mode: str = "hires", fg: int = 1, bg: int = 6) -> C64Canvas:
        if self.canvas is None:
            self.canvas = C64Canvas(mode=mode, fg=fg, bg=bg)
            self.canvas_presented = False
        return self.canvas


def _apply_canvas_op(cv: C64Canvas, op: dict[str, Any]) -> None:
    kind = op.get("op")
    if kind == "clear":
        bg = op.get("bg")
        fg = op.get("fg")
        cv.clear(bg=None if bg is None else int(bg), fg=None if fg is None else int(fg))
    elif kind == "point":
        cv.point(int(op["x"]), int(op["y"]), int(op.get("color", 1)))
    elif kind == "line":
        cv.line(int(op["x0"]), int(op["y0"]), int(op["x1"]), int(op["y1"]), int(op.get("color", 1)))
    elif kind == "rect":
        cv.rect(
            int(op["x"]),
            int(op["y"]),
            int(op["w"]),
            int(op["h"]),
            int(op.get("color", 1)),
            fill=bool(op.get("fill", False)),
        )
    elif kind == "circle":
        cv.circle(
            int(op["cx"]),
            int(op["cy"]),
            int(op["r"]),
            int(op.get("color", 1)),
            fill=bool(op.get("fill", False)),
        )
    elif kind == "ellipse":
        cv.ellipse(
            int(op["cx"]),
            int(op["cy"]),
            int(op["rx"]),
            int(op["ry"]),
            int(op.get("color", 1)),
            fill=bool(op.get("fill", False)),
        )
    else:
        raise ValueError(f"Unknown canvas op: {kind!r}")


TOOLS: list[dict[str, Any]] = [
    {
        "name": "c64_status",
        "description": "Return current C64 connection settings, sequence counter, sent packet count, and active canvas state.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "c64_configure",
        "description": "Update target C64 IP, port, NTSC/PAL timing, or dry_run mode. Does not open a UDP socket until a send tool runs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "Ultimate II+ IP address (e.g. 10.0.0.34)"},
                "port": {"type": "integer", "description": "Target UDP port (default 6400)"},
                "source_port": {"type": "integer", "description": "Local UDP source port (default 6400)"},
                "ntsc": {"type": "boolean", "description": "true for NTSC 60 Hz, false for PAL 50 Hz"},
                "dry_run": {"type": "boolean", "description": "true to build packets without sending UDP"},
            },
        },
    },
    {
        "name": "c64_discover",
        "description": "Scan local /24 subnets for Ultimate II+ FTP servers (port 21).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "c64_ping",
        "description": "Send a PING chunk to the C64 (flashes border $D020 when on the status screen). Optionally request ACK_REQ (0x0C) flow-control echo.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "token": {"type": "integer", "minimum": 0, "maximum": 255, "default": 5},
                "wait_ack": {"type": "boolean", "default": False, "description": "Append ACK_REQ (0x0C) and wait for [0xA6, token] reply"},
                "ack_timeout": {"type": "number", "minimum": 0.05, "maximum": 5.0, "default": 0.5},
            },
        },
    },
    {
        "name": "c64_read_input",
        "description": "Subscribe via INPUT_SUB (0x0E) and read live C64 joystick ($DC00/$DC01) and 8x8 keyboard state via INPUT_STATE (0xB6).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout": {"type": "number", "minimum": 0.05, "maximum": 30.0, "default": 1.0, "description": "Max seconds to wait for an INPUT_STATE packet"},
                "interval": {"type": "integer", "minimum": 1, "maximum": 60, "default": 2, "description": "Minimum vblanks between upstream polls"},
                "keep_subscribed": {"type": "boolean", "default": False, "description": "Keep INPUT_SUB active after returning (also keeps TX socket open for fw 3.16+ ACK_REQ)"},
                "host_ip": {"type": "string", "description": "Optional override callback IPv4 address for the C64"},
            },
        },
    },
    {
        "name": "c64_exit_engine",
        "description": "Send EXIT (0x0F) to stop IRQs/NMI/SID/sprites, close BOTH UCI UDP sockets on the C64, warm-reset to READY., and release host port 6400.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "integer", "minimum": 0, "maximum": 255, "default": 0, "description": "EXIT mode byte (0 = clean reset to READY.)"},
            },
        },
    },
    {
        "name": "c64_disconnect",
        "description": "Optionally restore the Bank 0 status screen (stopping audio/REU/overlays) and close the UDP socket to release port 6400.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "restore": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "c64_canvas_init",
        "description": "Create or reset the persistent bitmap drawing canvas ('hires' 320x200 or 'koala' 160x200 multicolor).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["hires", "koala"], "default": "hires"},
                "fg": {"type": "integer", "minimum": 0, "maximum": 15, "default": 1},
                "bg": {"type": "integer", "minimum": 0, "maximum": 15, "default": 6},
                "present": {"type": "boolean", "default": True, "description": "Send full bitmap and switch VIC-II to canvas mode"},
            },
        },
    },
    {
        "name": "c64_canvas_draw",
        "description": "Draw a batch of primitives (clear, point, line, rect, circle, ellipse) on the active canvas and flush minimal deltas to the C64.",
        "inputSchema": {
            "type": "object",
            "required": ["ops"],
            "properties": {
                "ops": {
                    "type": "array",
                    "description": (
                        "Operations in order. Each object requires 'op': "
                        "'clear' ({bg?, fg?}), "
                        "'point' ({x, y, color?}), "
                        "'line' ({x0, y0, x1, y1, color?}), "
                        "'rect' ({x, y, w, h, color?, fill?}), "
                        "'circle' ({cx, cy, r, color?, fill?}), "
                        "'ellipse' ({cx, cy, rx, ry, color?, fill?})."
                    ),
                    "items": {"type": "object"},
                },
                "flush": {"type": "boolean", "default": True},
                "emit_flip": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "c64_canvas_present",
        "description": "Send the entire active canvas bitmap and switch VIC-II to display it (retries final FLIP 3x).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bank_idx": {"type": "integer", "enum": [0, 1], "default": 0},
            },
        },
    },
    {
        "name": "c64_canvas_flush",
        "description": "Push minimal delta updates (MEM_SPARSE/MEM_RLE/MEM_WRITE) from the active canvas to the C64.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "emit_flip": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "c64_write_text",
        "description": "Write ASCII text (converted to C64 screen codes) to screen RAM (default $0400) with optional color and flip to Bank 0 text mode.",
        "inputSchema": {
            "type": "object",
            "required": ["text"],
            "properties": {
                "text": {"type": "string"},
                "row": {"type": "integer", "minimum": 0, "maximum": 24, "default": 10},
                "col": {"type": "integer", "minimum": 0, "maximum": 39, "default": 0},
                "color": {"type": "integer", "minimum": 0, "maximum": 15, "default": 1},
                "screen_addr": {"type": ["integer", "string"], "default": "0x0400"},
                "flip_to_text": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "c64_show_bitmap",
        "description": "Display a built-in demo bitmap ('palette', 'checker', 'plasma') or convert/load a .kla/.koa/image file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "demo": {"type": "string", "enum": ["palette", "checker", "plasma"]},
                "frame": {"type": "integer", "default": 0},
                "path": {"type": "string", "description": "Path to .kla, .koa, .png, .jpg, or .bmp image"},
                "mode": {"type": "string", "enum": ["koala", "hires"], "default": "koala"},
                "dither": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "c64_set_copper_bars",
        "description": "Display waving copper bars via RASTER_LIST (bar_count=0 clears active raster splits).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bar_count": {"type": "integer", "minimum": 0, "maximum": 8, "default": 4},
                "frame": {"type": "integer", "default": 0},
                "border_only": {"type": "boolean", "default": False},
                "stripes": {"type": "string", "enum": ["auto", "3", "5", "7"], "default": "auto"},
            },
        },
    },
    {
        "name": "c64_set_sprites",
        "description": "Display multiplexed hardware sprites (up to 48). Pass count=0 to disable sprites, count=1..48 for orb layout, or explicit sprites array.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "count": {"type": "integer", "minimum": 0, "maximum": SPRITE_MAX_COUNT},
                "frame": {"type": "integer", "default": 0},
                "upload_orb": {"type": "boolean", "default": True},
                "sprites": {
                    "type": "array",
                    "description": "Explicit Y-sorted entries: {x, y, color?, ptr?, flags?}",
                    "items": {"type": "object"},
                },
            },
        },
    },
    {
        "name": "c64_play_sid_note",
        "description": "Play a SID tone (freq_hz), mute all SID voices (mute=true), or send raw 25-byte SID registers (regs_hex).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "freq_hz": {"type": "number", "default": 440.0},
                "gate": {"type": "boolean", "default": True},
                "pulse_width": {"type": "integer", "minimum": 0, "maximum": 4095, "default": 2048},
                "mute": {"type": "boolean", "default": False},
                "regs_hex": {"type": "string", "description": "Optional 25-byte hex string for $D400-$D418"},
            },
        },
    },
    {
        "name": "c64_reu_movie",
        "description": "Control REU movie playback from the 'C64M' image loaded at REU $000000.",
        "inputSchema": {
            "type": "object",
            "required": ["cmd"],
            "properties": {
                "cmd": {"type": "string", "enum": ["play", "loop", "stop"]},
            },
        },
    },
    {
        "name": "c64_mem_write",
        "description": "Write raw bytes to C64 RAM or I/O registers via MEM_WRITE (max 1390 bytes per call).",
        "inputSchema": {
            "type": "object",
            "required": ["addr", "data_hex"],
            "properties": {
                "addr": {"type": ["integer", "string"], "description": "Target address (e.g. 0xD020 or 53280)"},
                "data_hex": {"type": "string", "description": "Hex bytes to write (e.g. '01 02 03')"},
            },
        },
    },
    {
        "name": "c64_flip",
        "description": "Send an atomic vblank FLIP chunk updating VIC-II bank ($DD00), $D018, $D016, and $D011.",
        "inputSchema": {
            "type": "object",
            "required": ["vic_bank", "d018"],
            "properties": {
                "vic_bank": {"type": "integer", "minimum": 0, "maximum": 3},
                "d018": {"type": ["integer", "string"]},
                "d016": {"type": ["integer", "string"], "default": IDLE_D016},
                "d011": {"type": ["integer", "string"], "default": IDLE_D011},
            },
        },
    },
    {
        "name": "c64_speak",
        "description": "Synthesize speech (espeak-ng or flite) and stream it out of the C64 SID chip via 4-bit DIGI_PCM.",
        "inputSchema": {
            "type": "object",
            "required": ["text"],
            "properties": {
                "text": {"type": "string", "description": "Phrase for the C64 to speak"},
                "engine": {"type": "string", "enum": ["espeak-ng", "flite"], "default": "flite"},
                "voice": {"type": "string", "description": "Voice name (flite default 'slt'; also rms/awb/kal16; espeak-ng default 'en-us')"},
                "rate_hz": {"type": "integer", "minimum": 1500, "maximum": 6000, "default": 5500},
                "speed": {"type": "integer", "minimum": 80, "maximum": 260, "default": 120},
                "pitch": {"type": "integer", "minimum": 0, "maximum": 99, "default": 42},
                "gain": {"type": "number", "minimum": 0.2, "maximum": 4.0, "default": 1.8},
            },
        },
    },
    {
        "name": "c64_deploy",
        "description": "Upload c64/engine.prg to the Ultimate II+ over Ethernet FTP (/Temp/engine.prg).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "Override target IP (defaults to configured host)"},
            },
        },
    },
]


def call_tool(state: C64McpState, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
    """Execute one MCP tool and return a JSON-serializable result dict."""
    a = args or {}

    if name == "c64_status":
        return state.status()

    if name == "c64_configure":
        return state.configure(a)

    if name == "c64_discover":
        from tools import discover_c64

        discover_c64.found_ips.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            discover_c64.discover_subnets()
        return {"found": [{"ip": ip, "banner": banner} for ip, banner in discover_c64.found_ips]}

    if name == "c64_ping":
        s = state.ensure_session()
        tok = int(a.get("token", 5)) & 0xFF
        wait_ack = bool(a.get("wait_ack", False))
        if wait_ack:
            ack_timeout = max(0.05, min(5.0, float(a.get("ack_timeout", 0.5))))
            t0 = time.monotonic()
            ack_ok = s.send_chunks([chunk_ping(tok)], wait_ack=True, timeout=ack_timeout)
            rtt_ms = round((time.monotonic() - t0) * 1000.0, 2) if ack_ok else None
            return {
                "sent": "PING",
                "token": tok,
                "wait_ack": True,
                "ack_ok": ack_ok,
                "rtt_ms": rtt_ms,
                "host": state.host,
                "dry_run": state.dry_run,
            }
        s.ping(tok)
        return {"sent": "PING", "token": tok, "host": state.host, "dry_run": state.dry_run}

    if name == "c64_read_input":
        s = state.ensure_session()
        timeout = max(0.05, min(30.0, float(a.get("timeout", 1.0))))
        interval = max(1, min(60, int(a.get("interval", 2))))
        keep_sub = bool(a.get("keep_subscribed", False))
        host_ip = str(a["host_ip"]) if a.get("host_ip") else None
        cb_ip = s.enable_input(host_ip=host_ip, port=state.source_port, interval=interval)
        if state.dry_run:
            if not keep_sub:
                s.disable_input()
            return {
                "input_received": False,
                "dry_run": True,
                "callback_ip": cb_ip,
                "interval": interval,
                "keep_subscribed": keep_sub,
            }
        st = None
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                st = s.poll_input()
                if st is not None:
                    break
                time.sleep(0.005)
        finally:
            if not keep_sub:
                s.disable_input()
        if st is None:
            return {"input_received": False, "callback_ip": cb_ip, "timeout": timeout, "keep_subscribed": keep_sub}
        return {
            "input_received": True,
            "seq": st.seq,
            "joy2": st.joy_directions(2),
            "joy1": st.joy_directions(1),
            "joy2_mask": st.joy2,
            "joy1_mask": st.joy1,
            "keys": st.pressed_keys(),
            "keys_hex": st.keys.hex(),
            "callback_ip": cb_ip,
            "keep_subscribed": keep_sub,
        }

    if name == "c64_exit_engine":
        s = state.ensure_session()
        mode = int(a.get("mode", 0)) & 0xFF
        s.exit_engine(mode)
        state.close_session(restore=False)
        return {"exited": True, "mode": mode, "host": state.host, "dry_run": state.dry_run}

    if name == "c64_disconnect":
        restore = bool(a.get("restore", True))
        was_open = state.close_session(restore=restore)
        return {"disconnected": was_open, "restored": was_open and restore}

    if name == "c64_canvas_init":
        mode = str(a.get("mode", "hires"))
        fg = int(a.get("fg", 1)) & 0x0F
        bg = int(a.get("bg", 6 if mode == "hires" else 0)) & 0x0F
        state.canvas = C64Canvas(mode=mode, fg=fg, bg=bg)
        state.canvas_presented = False
        present = bool(a.get("present", True))
        if present:
            s = state.ensure_session()
            state.canvas.present(s, bank_idx=0)
            state.canvas_presented = True
        return {"mode": mode, "width": state.canvas.width, "height": state.canvas.height, "fg": fg, "bg": bg, "presented": state.canvas_presented}

    if name == "c64_canvas_draw":
        ops = a.get("ops")
        if not isinstance(ops, list):
            raise ValueError("ops must be a list of drawing operation objects")
        cv = state.ensure_canvas()
        for op in ops:
            _apply_canvas_op(cv, op)
        pkts_sent = 0
        if bool(a.get("flush", True)):
            s = state.ensure_session()
            if not state.canvas_presented:
                cv.present(s, bank_idx=0)
                state.canvas_presented = True
                pkts_sent = -1  # full present
            else:
                pkts_sent = cv.flush(s, emit_flip=bool(a.get("emit_flip", False)))
        return {"ops_applied": len(ops), "mode": cv.mode, "flushed_packets": pkts_sent, "presented": state.canvas_presented}

    if name == "c64_canvas_present":
        cv = state.ensure_canvas()
        s = state.ensure_session()
        bank_idx = int(a.get("bank_idx", 0)) & 1
        cv.present(s, bank_idx=bank_idx)
        state.canvas_presented = True
        return {"presented": True, "mode": cv.mode, "bank_idx": bank_idx}

    if name == "c64_canvas_flush":
        cv = state.ensure_canvas()
        s = state.ensure_session()
        n = cv.flush(s, emit_flip=bool(a.get("emit_flip", False)))
        return {"flushed_packets": n}

    if name == "c64_write_text":
        text = str(a["text"])
        row = max(0, min(24, int(a.get("row", 10))))
        col = max(0, min(39, int(a.get("col", 0))))
        color = int(a.get("color", 1)) & 0x0F
        scr_addr = _parse_int(a.get("screen_addr", 0x0400), "screen_addr")
        offset = row * 40 + col
        codes = to_c64_screen_codes(text)[: max(0, 1000 - offset)]
        chunks = [chunk_mem_write(scr_addr + offset, codes)]
        if scr_addr == 0x0400:
            chunks.append(chunk_mem_write(COLOR_RAM_ADDR + offset, bytes([color]) * len(codes)))
        if bool(a.get("flip_to_text", True)) and scr_addr == 0x0400:
            chunks.append(chunk_flip(0, IDLE_D018, d016=IDLE_D016, d011=IDLE_D011))
            state.canvas_presented = False
        s = state.ensure_session()
        s.send_chunks(chunks)
        return {"written_chars": len(codes), "addr": f"0x{scr_addr + offset:04X}", "row": row, "col": col}

    if name == "c64_show_bitmap":
        s = state.ensure_session()
        if "path" in a and a["path"]:
            s.show_image(str(a["path"]), mode=str(a.get("mode", "koala")), dither=bool(a.get("dither", True)))
            state.canvas_presented = False
            return {"shown": str(a["path"]), "mode": str(a.get("mode", "koala"))}
        demo = str(a.get("demo", "palette"))
        frame = int(a.get("frame", 0))
        if demo == "palette":
            bmp = build_palette_demo()
        elif demo == "checker":
            bmp = build_checker_demo(frame)
        elif demo == "plasma":
            bmp = build_plasma_demo(frame)
        else:
            raise ValueError(f"Unknown demo: {demo!r}")
        s.show_bitmap(bmp, bank_idx=frame & 1)
        state.canvas_presented = False
        return {"shown_demo": demo, "frame": frame, "mode": bmp.mode}

    if name == "c64_set_copper_bars":
        s = state.ensure_session()
        bars = int(a.get("bar_count", 4))
        if bars == 0:
            s.clear_raster()
            return {"bars": 0, "cleared": True}
        s.set_copper_bars(
            bar_count=bars,
            frame=int(a.get("frame", 0)),
            border_only=bool(a.get("border_only", False)),
            stripes=str(a.get("stripes", "auto")),
        )
        return {"bars": bars, "border_only": bool(a.get("border_only", False)), "stripes": str(a.get("stripes", "auto"))}

    if name == "c64_set_sprites":
        s = state.ensure_session()
        if "sprites" in a and a["sprites"] is not None:
            entries = []
            for sp in a["sprites"]:
                x = int(sp["x"])
                y = int(sp["y"]) & 0xFF
                ptr = _parse_int(sp.get("ptr", SPRITE_ORB_PTR), "ptr") & 0xFF
                color = int(sp.get("color", 1)) & 0x0F
                flags = _parse_int(sp.get("flags", 0), "flags") & 0x1F
                if x >= 256:
                    flags |= 0x01
                entries.append((x & 0xFF, y, ptr, color, flags))
            entries.sort(key=lambda e: e[1])
            if bool(a.get("upload_orb", True)) and entries and not state.sprite_shape_uploaded:
                s.upload_sprite_shape(addr=SPRITE_SHAPE_ADDR)
                state.sprite_shape_uploaded = True
            s.set_sprites(entries)
            return {"sprites": len(entries)}
        count = int(a.get("count", 8))
        if count == 0:
            s.clear_sprites()
            return {"sprites": 0, "cleared": True}
        if not 1 <= count <= SPRITE_MAX_COUNT:
            raise ValueError(f"count must be 0..{SPRITE_MAX_COUNT}")
        if bool(a.get("upload_orb", True)) and not state.sprite_shape_uploaded:
            s.upload_sprite_shape(addr=SPRITE_SHAPE_ADDR)
            state.sprite_shape_uploaded = True
        entries = build_test_sprites(count, int(a.get("frame", 0)))
        s.set_sprites(entries)
        return {"sprites": len(entries)}

    if name == "c64_play_sid_note":
        s = state.ensure_session()
        if bool(a.get("mute", False)):
            s.mute_sid()
            return {"muted": True}
        if "regs_hex" in a and a["regs_hex"]:
            regs = _parse_hex(str(a["regs_hex"]), "regs_hex")
            if len(regs) != 25:
                raise ValueError(f"regs_hex must be exactly 25 bytes (got {len(regs)})")
            s.play_sid(regs)
            return {"sent_raw_sid": True}
        freq = float(a.get("freq_hz", 440.0))
        gate = bool(a.get("gate", True))
        pw = int(a.get("pulse_width", 0x0800))
        s.play_sid(build_sid_registers(freq, gate=gate, pulse_width=pw, ntsc=state.ntsc))
        return {"freq_hz": freq, "gate": gate, "ntsc": state.ntsc}

    if name == "c64_reu_movie":
        s = state.ensure_session()
        cmd = str(a["cmd"])
        if cmd == "play":
            s.play_reu_movie(loop=False)
        elif cmd == "loop":
            s.play_reu_movie(loop=True)
        elif cmd == "stop":
            s.stop_reu_movie()
        else:
            raise ValueError(f"Unknown REU command: {cmd!r}")
        return {"reu_cmd": cmd}

    if name == "c64_mem_write":
        addr = _parse_int(a["addr"], "addr") & 0xFFFF
        data = _parse_hex(str(a["data_hex"]), "data_hex")
        if len(data) > 1390:
            raise ValueError(f"data_hex too large ({len(data)} B > 1390 B max)")
        s = state.ensure_session()
        s.send_chunks([chunk_mem_write(addr, data)])
        return {"addr": f"0x{addr:04X}", "bytes_written": len(data)}

    if name == "c64_flip":
        vic_bank = int(a["vic_bank"]) & 0x03
        d018 = _parse_int(a["d018"], "d018") & 0xFF
        d016 = _parse_int(a.get("d016", IDLE_D016), "d016") & 0xFF
        d011 = _parse_int(a.get("d011", IDLE_D011), "d011") & 0xFF
        s = state.ensure_session()
        s.send_chunks([chunk_flip(vic_bank, d018, d016=d016, d011=d011)])
        return {"vic_bank": vic_bank, "d018": f"0x{d018:02X}", "d016": f"0x{d016:02X}", "d011": f"0x{d011:02X}"}

    if name == "c64_speak":
        text = str(a["text"]).strip()
        if not text:
            raise ValueError("text must not be empty")
        engine = str(a.get("engine", "flite"))
        voice = str(a.get("voice", "")).strip()
        rate_hz = max(1500, min(6000, int(a.get("rate_hz", 5500))))
        speed = max(80, min(260, int(a.get("speed", 120))))
        pitch = max(0, min(99, int(a.get("pitch", 42))))
        gain = max(0.2, min(4.0, float(a.get("gain", 1.8))))

        s = state.ensure_session()
        if state.dry_run:
            return {"spoken": text, "engine": engine, "rate_hz": rate_hz, "dry_run": True}

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            wav_path = tf.name
        try:
            if engine == "flite":
                flite_voice = voice or "slt"
                subprocess.run(["flite", "-voice", flite_voice, "-t", text, "-o", wav_path], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif engine == "espeak-ng":
                espeak_voice = voice or "en-us"
                subprocess.run(
                    ["espeak-ng", "-v", espeak_voice, "-s", str(speed), "-p", str(pitch), "-a", "200", "-w", wav_path, text],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                raise ValueError(f"Unknown TTS engine: {engine!r}")

            lp = min(2200, int(rate_hz * 0.42))
            res = subprocess.run(
                [
                    "ffmpeg", "-loglevel", "error", "-y", "-i", wav_path,
                    "-af", (
                        f"highpass=f=220,lowpass=f={lp},"
                        "agate=threshold=0.02:ratio=4:attack=3:release=80,"
                        "acompressor=threshold=0.14:ratio=4:attack=4:release=70:makeup=1.8,"
                        "alimiter=limit=0.92"
                    ),
                    "-ac", "1", "-ar", str(rate_hz), "-f", "u8", "-",
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        finally:
            with contextlib.suppress(OSError):
                os.remove(wav_path)

        pcm_u8 = res.stdout
        if len(pcm_u8) < 2:
            raise ValueError("TTS produced no audio")
        # Remove DC offset and peak-normalize cleanly (prevents 4-bit clipping noise)
        mean = sum(pcm_u8) / len(pcm_u8)
        peak = max((abs(b - mean) for b in pcm_u8), default=0.0)
        scale = min(4.0, (116.0 * (gain / 1.8)) / peak) if peak >= 1.0 else 0.0
        centered = bytes(max(0, min(255, int(round((b - mean) * scale + 128)))) for b in pcm_u8)
        packed = pack_u8_to_digi4(centered, gain=1.0)
        dur_s = len(packed) * 2 / rate_hz

        s.mute_sid()
        # CRITICAL: start DIGI_PCM FIRST so digi_publish_and_start doesn't overwrite $DD04/$DD05 back to $011E (3576 Hz)!
        pos = 0
        prime = packed[: min(180, len(packed))]
        s.send_chunks([chunk_digi_pcm(prime)])
        pos += len(prime)
        s.set_digi_rate(rate_hz)
        time.sleep(0.012)
        if pos < len(packed):
            p2 = packed[pos : pos + 180]
            s.send_chunks([chunk_digi_pcm(p2)])
            pos += len(p2)
            time.sleep(0.012)

        t0 = time.monotonic()
        sent_after_prime = 0
        step = 160
        while pos < len(packed):
            seg = packed[pos : pos + step]
            s.send_chunks([chunk_digi_pcm(seg)])
            pos += len(seg)
            sent_after_prime += len(seg)
            rem = (t0 + (sent_after_prime * 2) / rate_hz) - time.monotonic()
            if rem > 0:
                time.sleep(rem)

        time.sleep(0.45)
        s.stop_digi()
        return {"spoken": text, "engine": engine, "rate_hz": rate_hz, "packed_bytes": len(packed), "duration_s": round(dur_s, 2)}

    if name == "c64_deploy":
        from scripts.deploy_c64 import deploy

        target = str(a.get("host") or state.host)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            ok = deploy(target)
        return {"ok": ok, "host": target, "log": buf.getvalue().strip()}

    raise ValueError(f"Unknown tool: {name!r}")


def handle_message(state: C64McpState, msg: dict[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request/notification and return a response dict (or None)."""
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications have no id and must not receive a response.
    if msg_id is None:
        return None

    if method == "initialize":
        req_ver = str(params.get("protocolVersion", ""))
        ver = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": SERVER_INSTRUCTIONS,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tname = str(params.get("name", ""))
        targs = params.get("arguments") or {}
        try:
            result = call_tool(state, tname, targs)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            err_payload = {"error": str(exc), "tool": tname}
            if os.environ.get("C64_MCP_DEBUG"):
                err_payload["traceback"] = traceback.format_exc()
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(err_payload)}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> None:
    state = C64McpState()
    atexit.register(lambda: state.close_session(restore=False))

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        resp = handle_message(state, msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


def run_self_tests() -> None:
    print("[mcp-test] Testing MCP stdio JSON-RPC protocol & all C64 tools (dry-run)...")
    state = C64McpState()

    def rpc(method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
        resp = handle_message(state, {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})
        assert resp is not None and "result" in resp, f"bad response for {method}: {resp}"
        return resp["result"]

    def tool(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        res = rpc("tools/call", {"name": name, "arguments": args or {}})
        assert not res["isError"], f"tool {name} failed: {res}"
        return json.loads(res["content"][0]["text"])

    init = rpc("initialize", {"protocolVersion": "2025-11-25"})
    assert init["serverInfo"]["name"] == SERVER_NAME
    assert handle_message(state, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    listed = rpc("tools/list")
    names = {t["name"] for t in listed["tools"]}
    assert {"c64_ping", "c64_read_input", "c64_exit_engine", "c64_canvas_init", "c64_canvas_draw", "c64_write_text", "c64_set_copper_bars", "c64_set_sprites", "c64_play_sid_note", "c64_show_bitmap", "c64_reu_movie", "c64_speak", "c64_disconnect"} <= names
    assert len(listed["tools"]) == 21, f"expected 21 MCP tools, got {len(listed['tools'])}"

    # Ensure configure with dry_run does not open a UDP socket until first send
    st = tool("c64_configure", {"host": "127.0.0.1", "ntsc": True, "dry_run": True})
    assert not st["connected"] and st["dry_run"] is True

    ping_res = tool("c64_ping", {"token": 7, "wait_ack": True})
    assert ping_res["wait_ack"] is True and ping_res["ack_ok"] is True
    inp_res = tool("c64_read_input", {"timeout": 0.1, "interval": 2})
    assert inp_res["dry_run"] is True and inp_res["input_received"] is False
    tool("c64_canvas_init", {"mode": "hires", "fg": 1, "bg": 6, "present": True})
    draw_res = tool(
        "c64_canvas_draw",
        {
            "ops": [
                {"op": "rect", "x": 10, "y": 10, "w": 300, "h": 180, "color": 1},
                {"op": "line", "x0": 10, "y0": 10, "x1": 309, "y1": 189, "color": 1},
                {"op": "circle", "cx": 160, "cy": 100, "r": 40, "color": 1},
                {"op": "ellipse", "cx": 160, "cy": 100, "rx": 90, "ry": 35, "color": 1, "fill": False},
                {"op": "point", "x": 160, "y": 100, "color": 1},
            ],
            "flush": True,
        },
    )
    assert draw_res["ops_applied"] == 5 and draw_res["flushed_packets"] >= 1
    tool("c64_write_text", {"text": "HELLO FROM MCP", "row": 5, "col": 12, "color": 1})
    tool("c64_show_bitmap", {"demo": "palette"})
    tool("c64_set_copper_bars", {"bar_count": 4, "border_only": True})
    tool("c64_set_sprites", {"count": 12})
    tool("c64_play_sid_note", {"freq_hz": 523.25})
    tool("c64_play_sid_note", {"mute": True})
    tool("c64_reu_movie", {"cmd": "stop"})
    tool("c64_speak", {"text": "Hello C64", "rate_hz": 5500})
    tool("c64_mem_write", {"addr": "0xD020", "data_hex": "06"})
    tool("c64_flip", {"vic_bank": 0, "d018": "0x14"})

    # Verify unknown tool returns MCP isError=True instead of crashing
    bad = rpc("tools/call", {"name": "c64_nonexistent", "arguments": {}})
    assert bad["isError"] is True

    # Verify disconnect closes session cleanly
    disc = tool("c64_disconnect", {"restore": True})
    assert disc["disconnected"] is True and disc["restored"] is True
    assert not tool("c64_status")["connected"]

    # Verify c64_exit_engine sends EXIT (0x0F) and closes session without restoring
    ex = tool("c64_exit_engine", {"mode": 0})
    assert ex["exited"] is True and ex["mode"] == 0
    assert not tool("c64_status")["connected"]
    print(f"[mcp-test] Verified {len(listed['tools'])} MCP tools & stdio protocol: PASSED!")


if __name__ == "__main__":
    if "--test" in sys.argv:
        run_self_tests()
    else:
        serve_stdio()
