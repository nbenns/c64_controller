#!/usr/bin/env python3
"""C64 OpenCode AI Terminal — Interactive AI chat directly on a Commodore 64.

Connects the real C64 keyboard (via INPUT_STATE 0xB6) to OpenCode on the host computer
using `opencode run --format json`, streaming responses straight onto a crisp 40x25
native C64 text terminal ($3000 Screen RAM + $D800 Color RAM + ROM charset).

C64 Controls:
  Letters/Nums/Shift : Type prompt (supports SHIFTed punctuation: ? ! ( ) " ' , . etc.)
  RETURN             : Send prompt to OpenCode (multi-turn session preserved!)
  DEL                : Backspace
  HOME               : Clear current input line
  CRSR_D / SHIFT+U   : Scroll transcript down / up
  F1                 : Clear transcript
  F3                 : Start new OpenCode session (reset memory)
  F5                 : Toggle SID voice TTS (flite / espeak-ng + DIGI_PCM)
  F7                 : Toggle CHAT <-> THOUGHTS view (AI reasoning traces)
  RUN/STOP           : Force return to engine status screen (engine.prg)

Host Controls:
  You can also type prompts directly in the host terminal stdin (Ctrl+C to quit).

Usage:
    python3 -m host.python.ai_chat --host <C64_IP> --ntsc
    python3 -m host.python.ai_chat --host <C64_IP> --ntsc --voice
    python3 -m host.python.ai_chat --host <C64_IP> --ntsc --model google/gemini-2.5-flash
    python3 -m host.python.ai_chat --host <C64_IP> --ntsc --standalone
    python3 -m host.python.ai_chat --test
"""

import argparse
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from typing import Any

# Allow direct script execution (`python3 host/python/ai_chat.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from host.python.client import C64Session
from host.python.protocol import (
    MAX_UCI_PACKET_BYTES,
    SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
    chunk_digi_pcm,
    chunk_flip,
    chunk_mem_auto,
    chunk_mem_rle,
    chunk_mem_sparse,
    chunk_mem_write,
    chunk_raster_list,
    chunk_sid_frame,
    chunk_sprite_list,
    pack_u8_to_digi4,
)
from host.python.streamer import to_c64_screen_codes
from host.python.transport import C64InputState
from host.python.video_codec import COLOR_D018, COLOR_RAM_ADDR, COLOR_SCR_ADDR

# Screen layout (40x25 Bank 0 text RAM at $3000)
COLS = 40
ROWS = 25
HEADER_ROW = 0
TOP_DIV_ROW = 1
BODY_START = 2
BODY_END = 20        # inclusive -> 19 scrolling lines
BODY_HEIGHT = BODY_END - BODY_START + 1
BOT_DIV_ROW = 21
INPUT_ROW_0 = 22     # 2-line input box (rows 22..23, max 76 chars)
INPUT_ROW_1 = 23
KEYBAR_ROW = 24
MAX_INPUT_LEN = 76
MAX_TRANSCRIPT = 200

# C64 color constants
COL_BLACK = 0
COL_WHITE = 1
COL_RED = 2
COL_CYAN = 3
COL_PURPLE = 4
COL_GREEN = 5
COL_BLUE = 6
COL_YELLOW = 7
COL_LT_RED = 10
COL_DK_GRAY = 11
COL_GRAY = 12
COL_LT_GREEN = 13
COL_LT_BLUE = 14
COL_LT_GRAY = 15

# Default terminal colors
BG_COLOR = COL_BLACK
DIV_CHAR = 0x40      # crisp PETSCII horizontal bar

# Shift mapping matching physical C64 keycaps
SHIFT_MAP: dict[str, str] = {
    "1": "!",
    "2": '"',
    "3": "#",
    "4": "$",
    "5": "%",
    "6": "&",
    "7": "'",
    "8": "(",
    "9": ")",
    ":": "[",
    ";": "]",
    ",": "<",
    ".": ">",
    "/": "?",
}

PLAIN_SYMBOLS: dict[str, str] = {
    "SPACE": " ",
    "UP_ARROW": "^",
    "LEFT_ARROW": "_",
    "POUND": "#",
}

MODIFIER_KEYS = frozenset({"LSHIFT", "RSHIFT", "CTRL", "C="})
SPECIAL_KEYS = frozenset({"RETURN", "DEL", "HOME", "F1", "F3", "F5", "F7", "CRSR_D", "CRSR_R", "RUN_STOP"})
REPEAT_KEYS = frozenset({"DEL", "CRSR_D"})

DEFAULT_PROMPT_HINT = (
    "Reply concisely in plain ASCII (no markdown, no emojis, short lines) "
    "for display on a 40-column Commodore 64 CRT screen."
)


def decode_key_event(key: str, shifted: bool) -> tuple[str, str]:
    """Map a C64 matrix key name + shift state to ('char', ch) or ('cmd', cmd)."""
    if key in MODIFIER_KEYS:
        return ("mod", key)
    if key == "CRSR_D":
        return ("cmd", "SCROLL_UP" if shifted else "SCROLL_DOWN")
    if key == "CRSR_R":
        return ("cmd", "NOOP")
    if key in SPECIAL_KEYS:
        return ("cmd", key)
    if key in PLAIN_SYMBOLS:
        return ("char", PLAIN_SYMBOLS[key])
    if shifted and key in SHIFT_MAP:
        return ("char", SHIFT_MAP[key])
    if len(key) == 1:
        return ("char", key)
    return ("cmd", "NOOP")


class KeyEventDecoder:
    """Edge-triggered C64 keyboard matrix decoder with repeat for DEL/CRSR_D."""

    def __init__(self, repeat_delay: float = 0.35, repeat_rate: float = 0.08) -> None:
        self.prev_keys: set[str] = set()
        self.repeat_delay = repeat_delay
        self.repeat_rate = repeat_rate
        self._repeat_key: str | None = None
        self._next_repeat: float = 0.0

    def update(self, state: C64InputState, now: float | None = None) -> list[tuple[str, str]]:
        t = time.monotonic() if now is None else now
        held = set(state.pressed_keys())
        shifted = ("LSHIFT" in held) or ("RSHIFT" in held)
        events: list[tuple[str, str]] = []

        # Newly pressed keys
        for key in sorted(held - self.prev_keys):
            ev = decode_key_event(key, shifted)
            if ev[0] != "mod" and ev != ("cmd", "NOOP"):
                events.append(ev)
                if key in REPEAT_KEYS:
                    self._repeat_key = key
                    self._next_repeat = t + self.repeat_delay

        # Key repeat for DEL / CRSR_D
        if self._repeat_key is not None:
            if self._repeat_key in held and t >= self._next_repeat:
                events.append(decode_key_event(self._repeat_key, shifted))
                self._next_repeat = t + self.repeat_rate
            elif self._repeat_key not in held:
                self._repeat_key = None

        self.prev_keys = held
        return events


def sanitize_ascii(text: str) -> str:
    """Normalize text to clean uppercase-friendly ASCII for C64 ROM charset."""
    repls = {
        "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
        "\u2013": "-", "\u2014": "-", "\u2026": "...", "\t": "  ",
        "`": "'", "~": "-", "\\": "/", "\r": "",
    }
    for src, dst in repls.items():
        text = text.replace(src, dst)
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch == "\n" or 32 <= code <= 126:
            out.append(ch)
    return "".join(out)


def wrap_lines(text: str, width: int = COLS, first_prefix: str = "", cont_prefix: str = "") -> list[str]:
    """Word-wrap multi-paragraph text to exact C64 screen width."""
    clean = sanitize_ascii(text)
    if not clean:
        return [first_prefix] if first_prefix else []
    result: list[str] = []
    paragraphs = clean.split("\n")
    for p_idx, para in enumerate(paragraphs):
        init = first_prefix if p_idx == 0 else cont_prefix
        if not para.strip():
            result.append(init.rstrip())
            continue
        wrapped = textwrap.wrap(
            para,
            width=width,
            initial_indent=init,
            subsequent_indent=cont_prefix,
            break_long_words=True,
            break_on_hyphens=True,
        )
        result.extend(wrapped if wrapped else [init.rstrip()])
    return result


class C64TerminalUI:
    """40x25 C64 text terminal buffer with minimal sparse/auto delta flushing."""

    def __init__(self) -> None:
        self.scr = bytearray([0x20] * (COLS * ROWS))
        self.col = bytearray([COL_LT_GREEN] * (COLS * ROWS))
        self.prev_scr: bytes | None = None
        self.prev_col: bytes | None = None
        self.lines: list[tuple[str, int]] = []  # (text, color)
        self.thought_lines: list[tuple[str, int]] = []  # AI reasoning traces (F7 view)
        self.scroll_back = 0
        self.thought_scroll_back = 0
        self.view_mode = "chat"  # "chat" or "thoughts"
        self.has_new_thoughts = False
        self.input_buf = ""
        self.status = "READY"
        self.status_col = COL_LT_GREEN
        self.voice_on = False
        self.session_tag = "NEW"
        self.cursor_on = True
        self._stream_msg_idx: int | None = None
        self._stream_raw = ""
        self._thought_msg_idx: int | None = None
        self._thought_raw = ""
        self.add_system("OPENCODE AI READY. TYPE & HIT RETURN.")
        self._add_thought_line("NO AI THOUGHTS YET.", COL_LT_BLUE)

    def add_line(self, text: str, color: int) -> None:
        self.lines.append((text[:COLS], color & 0x0F))
        if len(self.lines) > MAX_TRANSCRIPT:
            del self.lines[: len(self.lines) - MAX_TRANSCRIPT]

    def add_system(self, msg: str, color: int = COL_LT_BLUE) -> None:
        for ln in wrap_lines(msg, width=COLS):
            self.add_line(ln, color)
        self.scroll_back = 0

    def add_user_msg(self, msg: str) -> None:
        for ln in wrap_lines(msg, width=COLS, first_prefix="> ", cont_prefix="  "):
            self.add_line(ln, COL_YELLOW)
        self.scroll_back = 0
        self._stream_msg_idx = None
        self._stream_raw = ""

    def begin_ai_msg(self) -> None:
        self._stream_msg_idx = len(self.lines)
        self._stream_raw = ""
        self.add_line("AI: ...", COL_LT_GREEN)
        self.scroll_back = 0

    def append_ai_text(self, delta: str) -> None:
        if self._stream_msg_idx is None:
            self.begin_ai_msg()
        assert self._stream_msg_idx is not None
        self._stream_raw += delta
        wrapped = wrap_lines(self._stream_raw, width=COLS, first_prefix="AI: ", cont_prefix="    ")
        if not wrapped:
            return
        # Replace streamed tail safely
        start = self._stream_msg_idx
        self.lines[start:] = [(ln[:COLS], COL_LT_GREEN) for ln in wrapped]
        if len(self.lines) > MAX_TRANSCRIPT:
            trim = len(self.lines) - MAX_TRANSCRIPT
            del self.lines[:trim]
            self._stream_msg_idx = max(0, self._stream_msg_idx - trim)
        self.scroll_back = 0

    def _add_thought_line(self, text: str, color: int) -> None:
        self.thought_lines.append((text[:COLS], color & 0x0F))
        if len(self.thought_lines) > MAX_TRANSCRIPT:
            del self.thought_lines[: len(self.thought_lines) - MAX_TRANSCRIPT]

    def begin_thought_msg(self, prompt: str) -> None:
        if len(self.thought_lines) == 1 and self.thought_lines[0][0] == "NO AI THOUGHTS YET.":
            self.thought_lines.clear()
        for ln in wrap_lines(prompt, width=COLS, first_prefix="Q: ", cont_prefix="   "):
            self._add_thought_line(ln, COL_YELLOW)
        self._thought_msg_idx = len(self.thought_lines)
        self._thought_raw = ""
        self._add_thought_line("...", COL_LT_BLUE)
        self.thought_scroll_back = 0

    def append_thought_text(self, delta: str) -> None:
        if self._thought_msg_idx is None:
            self.begin_thought_msg("...")
        assert self._thought_msg_idx is not None
        self._thought_raw += delta.replace("**", "")
        wrapped = wrap_lines(self._thought_raw, width=COLS)
        if not wrapped:
            return
        start = self._thought_msg_idx
        self.thought_lines[start:] = [(ln[:COLS], COL_CYAN) for ln in wrapped]
        if len(self.thought_lines) > MAX_TRANSCRIPT:
            trim = len(self.thought_lines) - MAX_TRANSCRIPT
            del self.thought_lines[:trim]
            self._thought_msg_idx = max(0, self._thought_msg_idx - trim)
        self.thought_scroll_back = 0
        if self.view_mode != "thoughts":
            self.has_new_thoughts = True

    def toggle_view(self) -> None:
        if self.view_mode == "chat":
            self.view_mode = "thoughts"
            self.has_new_thoughts = False
        else:
            self.view_mode = "chat"

    def clear_transcript(self) -> None:
        if self.view_mode == "thoughts":
            self.thought_lines.clear()
            self.thought_scroll_back = 0
            self._thought_msg_idx = None
            self._thought_raw = ""
            self.has_new_thoughts = False
            self._add_thought_line("THOUGHTS CLEARED.", COL_LT_BLUE)
            return
        self.lines.clear()
        self.scroll_back = 0
        self._stream_msg_idx = None
        self._stream_raw = ""
        self.add_system("SCREEN CLEARED.")

    def clear_all(self) -> None:
        self.lines.clear()
        self.thought_lines.clear()
        self.scroll_back = 0
        self.thought_scroll_back = 0
        self._stream_msg_idx = None
        self._stream_raw = ""
        self._thought_msg_idx = None
        self._thought_raw = ""
        self.has_new_thoughts = False
        self.view_mode = "chat"
        self.add_system("SCREEN CLEARED.")
        self._add_thought_line("NO AI THOUGHTS YET.", COL_LT_BLUE)

    def scroll(self, delta: int) -> None:
        if self.view_mode == "thoughts":
            max_back = max(0, len(self.thought_lines) - BODY_HEIGHT)
            self.thought_scroll_back = max(0, min(max_back, self.thought_scroll_back + delta))
            return
        max_back = max(0, len(self.lines) - BODY_HEIGHT)
        self.scroll_back = max(0, min(max_back, self.scroll_back + delta))

    def _put_row(self, row: int, text: str, color: int, reverse: bool = False) -> None:
        padded = text.upper()[:COLS].ljust(COLS)
        codes = to_c64_screen_codes(padded)
        if reverse:
            codes = bytes(b ^ 0x80 for b in codes)
        off = row * COLS
        self.scr[off : off + COLS] = codes
        self.col[off : off + COLS] = bytes([color & 0x0F]) * COLS

    def _put_div(self, row: int, color: int = COL_DK_GRAY) -> None:
        off = row * COLS
        self.scr[off : off + COLS] = bytes([DIV_CHAR]) * COLS
        self.col[off : off + COLS] = bytes([color & 0x0F]) * COLS

    def compose(self) -> None:
        in_thk = self.view_mode == "thoughts"
        # Row 0: Header bar with live status, session tag & THK badge
        badges = []
        if self.voice_on:
            badges.append("VOX")
        if self.has_new_thoughts and not in_thk:
            badges.append("THK")
        badge_str = " ".join(badges)
        title = f"AI THOUGHTS [{self.session_tag}]" if in_thk else f"OPENCODE AI [{self.session_tag}]"
        right = f"{badge_str} {self.status}".strip()
        gap = max(1, COLS - len(title) - len(right))
        hdr = (title + " " * gap + right)[:COLS]
        self._put_row(HEADER_ROW, hdr, COL_PURPLE if in_thk else COL_CYAN, reverse=True)
        # Highlight status badge color on the right
        st_start = HEADER_ROW * COLS + max(0, COLS - len(self.status))
        for i in range(st_start, (HEADER_ROW + 1) * COLS):
            self.col[i] = self.status_col & 0x0F

        self._put_div(TOP_DIV_ROW, COL_DK_GRAY)

        # Rows 2..20: scrolling chat transcript OR AI reasoning trace
        buf = self.thought_lines if in_thk else self.lines
        sb = self.thought_scroll_back if in_thk else self.scroll_back
        total = len(buf)
        end = max(0, total - sb)
        start = max(0, end - BODY_HEIGHT)
        visible = buf[start:end]
        for i in range(BODY_HEIGHT):
            row = BODY_START + i
            if i < len(visible):
                txt, col = visible[i]
                self._put_row(row, txt, col)
            else:
                self._put_row(row, "", COL_BLACK)

        self._put_div(BOT_DIV_ROW, COL_DK_GRAY)

        # Rows 22..23: text entry OR thoughts-view hint
        if in_thk:
            self._put_row(INPUT_ROW_0, "[THOUGHTS VIEW - CRSR TO SCROLL]", COL_PURPLE)
            self._put_row(INPUT_ROW_1, "PRESS F7 TO RETURN TO TEXT ENTRY", COL_LT_BLUE)
        else:
            line0 = "> " + self.input_buf[: COLS - 2]
            line1 = "  " + self.input_buf[COLS - 2 : MAX_INPUT_LEN]
            self._put_row(INPUT_ROW_0, line0, COL_WHITE)
            self._put_row(INPUT_ROW_1, line1, COL_WHITE)
            if self.cursor_on:
                cur_pos = len(self.input_buf)
                if cur_pos < COLS - 2:
                    cr, cc = INPUT_ROW_0, 2 + cur_pos
                else:
                    cr, cc = INPUT_ROW_1, min(COLS - 1, 2 + (cur_pos - (COLS - 2)))
                self.scr[cr * COLS + cc] = 0xA0  # reverse space block cursor

        # Row 24: compact key legend
        self._put_row(KEYBAR_ROW, "RET:ASK F1:CLR F3:NEW F5:VOX F7:THK", COL_GRAY)

    def build_init_chunks(self) -> list[bytes]:
        self.compose()
        self.prev_scr = bytes(self.scr)
        self.prev_col = bytes(self.col)
        return [
            chunk_raster_list([]),
            chunk_sprite_list([]),
            chunk_mem_rle(COLOR_SCR_ADDR, self.prev_scr),
            chunk_mem_rle(COLOR_RAM_ADDR, self.prev_col),
            chunk_mem_write(0xD021, bytes([BG_COLOR])),
            chunk_mem_write(0xD020, bytes([COL_BLUE])),
            chunk_flip(0, COLOR_D018, d016=0x08, d011=0x1B),
        ]

    def build_diff_chunks(self) -> list[bytes]:
        self.compose()
        if self.prev_scr is None or self.prev_col is None:
            return self.build_init_chunks()
        chunks: list[bytes] = []
        s_diffs = [(COLOR_SCR_ADDR + i, self.scr[i]) for i in range(COLS * ROWS) if self.scr[i] != self.prev_scr[i]]
        c_diffs = [(COLOR_RAM_ADDR + i, self.col[i]) for i in range(COLS * ROWS) if self.col[i] != self.prev_col[i]]
        if s_diffs:
            if len(s_diffs) <= 120:
                chunks.append(chunk_mem_sparse(s_diffs))
            else:
                chunks.append(chunk_mem_auto(COLOR_SCR_ADDR, bytes(self.scr)))
        if c_diffs:
            if len(c_diffs) <= 120:
                chunks.append(chunk_mem_sparse(c_diffs))
            else:
                chunks.append(chunk_mem_auto(COLOR_RAM_ADDR, bytes(self.col)))
        self.prev_scr = bytes(self.scr)
        self.prev_col = bytes(self.col)
        return chunks


def parse_opencode_event(line: str) -> tuple[str | None, str, str | None]:
    """Parse one line from `opencode run --thinking --format json`.

    Returns (session_id, kind, text) where kind is 'text', 'thought', 'warn', or 'none'.
    """
    raw = line.strip()
    if not raw:
        return None, "none", None
    if not raw.startswith("{"):
        return None, "text", line
    try:
        ev: dict[str, Any] = json.loads(raw)
    except json.JSONDecodeError:
        return None, "text", line

    sid = ev.get("sessionID") or ev.get("sessionId") or ev.get("session_id")
    if isinstance(ev.get("session"), dict):
        sid = sid or ev["session"].get("id")
    if not isinstance(sid, str):
        sid = None

    etype = str(ev.get("type", ""))
    part = ev.get("part") if isinstance(ev.get("part"), dict) else {}
    if not sid and isinstance(part.get("sessionID"), str):
        sid = part["sessionID"]

    if etype == "reasoning" or part.get("type") == "reasoning":
        txt = part.get("text") or ev.get("text") or ev.get("delta")
        return sid, ("thought" if isinstance(txt, str) and txt else "none"), (txt if isinstance(txt, str) else None)

    if etype in ("step_start", "step_finish", "tool", "tool_use"):
        return sid, "none", None

    if etype == "text":
        txt = part.get("text") or ev.get("text") or ev.get("delta")
        return sid, ("text" if isinstance(txt, str) else "none"), (txt if isinstance(txt, str) else None)

    if etype in ("message.part.delta", "part.delta", "delta"):
        delta = ev.get("delta") or part.get("delta")
        dtext = delta if isinstance(delta, str) else (delta.get("text") if isinstance(delta, dict) and isinstance(delta.get("text"), str) else None)
        if dtext:
            is_thk = (part.get("type") == "reasoning") or (ev.get("field") == "reasoning")
            return sid, ("thought" if is_thk else "text"), dtext
        return sid, "none", None

    if isinstance(ev.get("error"), str):
        return sid, "warn", ev["error"]
    if isinstance(ev.get("error"), dict):
        msg = ev["error"].get("message") or ev["error"].get("name") or str(ev["error"])
        return sid, "warn", msg
    if isinstance(part.get("text"), str) and part.get("type") == "text":
        return sid, "text", part["text"]
    return sid, "none", None


def parse_opencode_json_line(line: str) -> tuple[str | None, str | None]:
    """Backward-compatible wrapper returning (session_id, text_or_warn_tag)."""
    sid, kind, txt = parse_opencode_event(line)
    if kind == "warn" and txt:
        return sid, f"__OPENCODE_WARN__:{txt}"
    if kind == "text":
        return sid, txt
    return sid, None


def build_opencode_cmd(
    prompt: str,
    session_id: str | None = None,
    model: str | None = None,
    agent: str | None = None,
    server: str | None = None,
    standalone: bool = False,
    system_hint: str | None = DEFAULT_PROMPT_HINT,
) -> list[str]:
    cmd = ["opencode", "run", "--format", "json", "--thinking"]
    if standalone:
        cmd.append("--standalone")
    if server:
        cmd.extend(["--server", server])
    if session_id:
        cmd.extend(["--session", session_id])
    else:
        cmd.extend(["--title", "C64 AI Terminal"])
    if model:
        cmd.extend(["--model", model])
    if agent:
        cmd.extend(["--agent", agent])
    full_prompt = f"[{system_hint}]\n\n{prompt}" if (system_hint and not session_id) else prompt
    cmd.append(full_prompt)
    return cmd


def _sid_click(freq_hz: float, ntsc: bool) -> bytes:
    clk = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL
    val = max(1, min(0xFFFF, int(round(freq_hz * 16777216.0 / clk))))
    r = bytearray(25)
    r[0], r[1] = val & 0xFF, val >> 8
    r[4] = 0x11  # triangle + gate
    r[5] = 0x01  # snappy attack/decay
    r[6] = 0x00
    r[24] = 0x09
    return chunk_sid_frame(bytes(r))


def _pick_tts_engine(preferred: str = "auto") -> str | None:
    if preferred == "flite":
        return "flite" if shutil.which("flite") else None
    if preferred == "espeak-ng":
        return "espeak-ng" if shutil.which("espeak-ng") else None
    if shutil.which("flite"):
        return "flite"
    if shutil.which("espeak-ng"):
        return "espeak-ng"
    return None


def _peak_normalize_u8(pcm_u8: bytes, target_amp: float = 116.0) -> bytes:
    """Remove DC offset and peak-normalize to target_amp around 128 (zero hard clipping)."""
    mean = sum(pcm_u8) / len(pcm_u8)
    peak = max((abs(b - mean) for b in pcm_u8), default=0.0)
    if peak < 1.0:
        return bytes([128] * len(pcm_u8))
    scale = min(4.0, target_amp / peak)
    return bytes(max(0, min(255, int(round((b - mean) * scale + 128.0)))) for b in pcm_u8)


def _speak_async(
    text: str,
    c64: C64Session,
    rate_hz: int = 4800,
    engine: str = "auto",
    voice: str = "",
) -> None:
    """Synthesize warm, low-jitter C64 SID DIGI_PCM speech (no truncation, no hoarseness)."""
    chosen = _pick_tts_engine(engine)
    ffmpeg = shutil.which("ffmpeg")
    if not chosen or not ffmpeg:
        return
    rate_hz = max(1500, min(6000, int(rate_hz)))
    # Keep full replies (cap at 1500 chars so multi-paragraph stories speak to the very end)
    clean = sanitize_ascii(text).replace("\n", " ").strip()[:1500]
    if not clean:
        return
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            wav_path = tmp.name
        try:
            if chosen == "flite":
                flite_voice = voice or "slt"
                subprocess.run(
                    ["flite", "-voice", flite_voice, "-t", clean, "-o", wav_path],
                    check=True,
                    timeout=15,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                espeak_voice = voice or "en-us"
                subprocess.run(
                    ["espeak-ng", "-v", espeak_voice, "-s", "130", "-p", "42", "-a", "200", "-w", wav_path, clean],
                    check=True,
                    timeout=15,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            # Gentle gate suppresses silent-pause hiss; soft comp + limiter avoids 4-bit clipping
            lp = min(2200, int(rate_hz * 0.42))
            pcm_u8 = subprocess.check_output(
                [
                    ffmpeg, "-loglevel", "error", "-y", "-i", wav_path,
                    "-af", (
                        f"highpass=f=220,lowpass=f={lp},"
                        "agate=threshold=0.02:ratio=4:attack=3:release=80,"
                        "acompressor=threshold=0.14:ratio=4:attack=4:release=70:makeup=1.8,"
                        "alimiter=limit=0.92"
                    ),
                    "-f", "u8", "-ac", "1", "-ar", str(rate_hz), "-",
                ],
                timeout=15,
                stderr=subprocess.DEVNULL,
            )
        finally:
            if os.path.exists(wav_path):
                os.unlink(wav_path)
        if len(pcm_u8) < 2:
            return
        centered = _peak_normalize_u8(pcm_u8, target_amp=116.0)
        packed = pack_u8_to_digi4(centered, gain=1.0)
        if not packed:
            return
        # CRITICAL: start DIGI_PCM FIRST so engine.prg doesn't reset $DD04/$DD05 back to 3576 Hz!
        pos = 0
        prime = packed[: min(180, len(packed))]
        c64.send_chunks([chunk_digi_pcm(prime)])
        pos += len(prime)
        c64.set_digi_rate(rate_hz)
        time.sleep(0.012)
        if pos < len(packed):
            p2 = packed[pos : pos + 180]
            c64.send_chunks([chunk_digi_pcm(p2)])
            pos += len(p2)
            time.sleep(0.012)
        # Exact wall-clock pacing (160 B chunks) prevents ring-buffer overflow & underrun pops
        t0 = time.monotonic()
        sent = 0
        step = 160
        while pos < len(packed):
            seg = packed[pos : pos + step]
            c64.send_chunks([chunk_digi_pcm(seg)])
            pos += len(seg)
            sent += len(seg)
            rem = (t0 + (sent * 2) / rate_hz) - time.monotonic()
            if rem > 0:
                time.sleep(rem)
        # Wait for primed ring buffer to drain fully before stopping NMI so last word isn't clipped
        time.sleep(min(0.65, (360 * 2) / rate_hz + 0.15))
        c64.stop_digi()
    except Exception:
        pass


def _flush_chunks(c64: C64Session, chunks: list[bytes], dry_run: bool) -> None:
    if not chunks:
        return
    cur: list[bytes] = []
    cur_len = 4
    for ch in chunks:
        if cur and cur_len + len(ch) > MAX_UCI_PACKET_BYTES:
            c64.send_chunks(cur, wait_ack=not dry_run, timeout=0.25)
            cur = []
            cur_len = 4
        cur.append(ch)
        cur_len += len(ch)
    if cur:
        c64.send_chunks(cur, wait_ack=not dry_run, timeout=0.25)


def run_self_tests() -> None:
    print("[ai-chat-test] Verifying C64 key decoder, 40-col UI diffs & OpenCode JSON parser...")
    # 1. Key decoder
    dec = KeyEventDecoder()
    assert decode_key_event("A", False) == ("char", "A")
    assert decode_key_event("/", True) == ("char", "?")
    assert decode_key_event("8", True) == ("char", "(")
    assert decode_key_event("RETURN", False) == ("cmd", "RETURN")
    assert decode_key_event("DEL", False) == ("cmd", "DEL")
    assert decode_key_event("CRSR_D", True) == ("cmd", "SCROLL_UP")
    assert decode_key_event("CRSR_D", False) == ("cmd", "SCROLL_DOWN")
    # Press SHIFT+A then release
    k1 = bytearray(8)
    k1[1] = 0x80 | 0x04  # LSHIFT + A
    evs = dec.update(C64InputState(seq=1, joy2=0, joy1=0, keys=bytes(k1)), now=1.0)
    assert evs == [("char", "A")], f"unexpected key events: {evs}"
    assert dec.update(C64InputState(seq=2, joy2=0, joy1=0, keys=bytes(k1)), now=1.05) == []
    assert dec.update(C64InputState(seq=3, joy2=0, joy1=0, keys=bytes(8)), now=1.10) == []

    # 2. Word wrap & terminal UI diffing
    ui = C64TerminalUI()
    init_chunks = ui.build_init_chunks()
    assert len(init_chunks) == 7
    ui.add_user_msg("WHAT IS 2+2?")
    ui.begin_ai_msg()
    ui.append_ai_text("2+2 EQUALS 4. ")
    ui.append_ai_text("CLASSIC COMMODORE MATH!")
    diff_chunks = ui.build_diff_chunks()
    assert diff_chunks and all(len(c) <= MAX_UCI_PACKET_BYTES for c in diff_chunks)
    ui.input_buf = "HELLO"
    key_diff = ui.build_diff_chunks()
    assert key_diff and len(key_diff[0]) < 120, f"single keystroke diff too big: {len(key_diff[0])}B"
    ui.scroll(2)
    assert ui.scroll_back >= 0
    ui.clear_transcript()
    assert len(ui.lines) == 1

    # 3. OpenCode NDJSON parser
    sid, txt = parse_opencode_json_line('{"type":"text","sessionID":"ses_abc123","part":{"type":"text","text":"HELLO WORLD"}}')
    assert sid == "ses_abc123" and txt == "HELLO WORLD"
    sid2, txt2 = parse_opencode_json_line('{"type":"message.part.delta","sessionID":"ses_abc123","delta":"!"}')
    assert sid2 == "ses_abc123" and txt2 == "!"
    sid3, txt3 = parse_opencode_json_line('{"type":"reasoning","sessionID":"ses_abc123","part":{"text":"secret"}}')
    assert sid3 == "ses_abc123" and txt3 is None
    tsid, tkind, ttxt = parse_opencode_event('{"type":"reasoning","sessionID":"ses_abc123","part":{"type":"reasoning","text":"**Thinking** step"}}')
    assert tsid == "ses_abc123" and tkind == "thought" and "Thinking" in (ttxt or "")
    ui.begin_thought_msg("17*23?")
    ui.append_thought_text("**Calculating** 340+51=391")
    assert ui.has_new_thoughts is True
    ui.toggle_view()
    assert ui.view_mode == "thoughts" and ui.has_new_thoughts is False
    thk_diff = ui.build_diff_chunks()
    assert thk_diff
    ui.toggle_view()
    assert ui.view_mode == "chat"
    _, warn_txt = parse_opencode_json_line('{"type":"error","error":{"message":"overloaded"}}')
    assert warn_txt == "__OPENCODE_WARN__:overloaded"
    assert parse_opencode_json_line("PLAIN FALLBACK") == (None, "PLAIN FALLBACK")

    # 4. Command builder & peak normalization (no clipping)
    norm = _peak_normalize_u8(bytes([100, 128, 200, 128]), target_amp=116.0)
    assert max(norm) <= 244 and min(norm) >= 12
    cmd = build_opencode_cmd("hi", session_id="ses_1", model="google/gemini-2.5-flash", standalone=True)
    assert cmd[:4] == ["opencode", "run", "--format", "json"] and "--standalone" in cmd and "--session" in cmd
    print("[ai-chat-test] Key decoder, 40x25 UI diffs, NDJSON parser & cmd builder: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 OpenCode AI Terminal")
    parser.add_argument("--host", default="192.168.1.64", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--source-port", type=int, default=6400, help="Local UDP source port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC timing (default: PAL)")
    parser.add_argument("--model", help="Optional OpenCode model (provider/model[#variant])")
    parser.add_argument("--agent", help="Optional OpenCode agent name")
    parser.add_argument("--session", help="Resume an existing OpenCode session ID")
    parser.add_argument("--server", help="Connect to an existing OpenCode server URL")
    parser.add_argument("--standalone", action="store_true", help="Use a private standalone OpenCode server")
    parser.add_argument("--no-hint", action="store_true", help="Send prompts verbatim without the 40-col ASCII hint")
    parser.add_argument("--voice", action="store_true", help="Speak AI replies aloud via C64 SID DIGI_PCM (toggle F5)")
    parser.add_argument("--voice-engine", choices=["auto", "flite", "espeak-ng"], default="auto",
                        help="TTS engine (default: auto -> prefers flite over robotic espeak-ng)")
    parser.add_argument("--tts-voice", default="",
                        help="Voice name (flite: slt, rms, awb, kal16; espeak-ng: en-us, en-gb, etc.)")
    parser.add_argument("--voice-rate", type=int, default=4800,
                        help="DIGI_PCM sample rate in Hz (1500..6000, default: 4800)")
    parser.add_argument("--no-sound", action="store_true", help="Disable keyboard click & chime SFX")
    parser.add_argument("--dry-run", action="store_true", help="Do not transmit UDP packets")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    if not shutil.which("opencode"):
        print("[ai-chat] ERROR: `opencode` CLI not found in PATH.", file=sys.stderr)
        sys.exit(1)

    ui = C64TerminalUI()
    ui.voice_on = args.voice
    session_id: str | None = args.session
    if session_id:
        ui.session_tag = session_id[-4:].upper()

    decoder = KeyEventDecoder()
    prompt_q: queue.Queue[str] = queue.Queue()
    ai_q: queue.Queue[tuple[str, Any]] = queue.Queue()
    thinking = False
    stop_evt = threading.Event()

    # Optional host stdin reader so you can also paste/type from your PC
    def stdin_reader() -> None:
        while not stop_evt.is_set():
            try:
                line = sys.stdin.readline()
            except Exception:
                return
            if not line:
                return
            txt = line.strip()
            if txt:
                prompt_q.put(txt)

    if sys.stdin.isatty():
        threading.Thread(target=stdin_reader, daemon=True).start()

    def ask_worker(prompt: str, cur_sid: str | None) -> None:
        hint = None if args.no_hint else DEFAULT_PROMPT_HINT
        cmd = build_opencode_cmd(
            prompt,
            session_id=cur_sid,
            model=args.model,
            agent=args.agent,
            server=args.server,
            standalone=args.standalone,
            system_hint=hint,
        )
        full_reply: list[str] = []
        last_warn: str | None = None
        found_sid = cur_sid
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                new_sid, kind, delta = parse_opencode_event(raw_line)
                if new_sid and not found_sid:
                    found_sid = new_sid
                    ai_q.put(("sid", new_sid))
                if kind == "warn" and delta:
                    last_warn = delta.strip()
                    ai_q.put(("warn", last_warn))
                elif kind == "thought" and delta:
                    ai_q.put(("thought", delta))
                elif kind == "text" and delta:
                    full_reply.append(delta)
                    ai_q.put(("delta", delta))
            rc = proc.wait()
            if rc != 0 and not full_reply:
                ai_q.put(("error", last_warn or f"OPENCODE EXIT {rc}"))
            elif not full_reply and last_warn:
                ai_q.put(("error", last_warn))
            else:
                ai_q.put(("done", "".join(full_reply)))
        except Exception as exc:
            ai_q.put(("error", str(exc)[:60]))

    with C64Session(args.host, port=args.port, source_port=args.source_port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True) as c64:
        c64.enable_input(port=args.port, interval=1)
        if not args.dry_run:
            time.sleep(0.05)
        _flush_chunks(c64, ui.build_init_chunks(), args.dry_run)
        print(f"[ai-chat] C64 OpenCode AI Terminal LIVE on {args.host}:{args.port}")
        print("[ai-chat] Type on the C64 keyboard (or here) and press RETURN. Ctrl+C to quit.")

        last_blink = time.monotonic()
        dirty = False
        click_frames = 0
        try:
            while True:
                now = time.monotonic()

                # Poll C64 keyboard matrix
                st = c64.poll_input()
                if st is not None:
                    for kind, val in decoder.update(st, now):
                        if kind == "char":
                            if ui.view_mode == "chat" and len(ui.input_buf) < MAX_INPUT_LEN:
                                ui.input_buf += val
                                dirty = True
                                if not args.no_sound:
                                    c64.send_chunks([_sid_click(1100.0, args.ntsc)])
                                    click_frames = 2
                        elif val == "DEL":
                            if ui.view_mode == "chat" and ui.input_buf:
                                ui.input_buf = ui.input_buf[:-1]
                                dirty = True
                        elif val == "HOME":
                            if ui.view_mode == "chat":
                                ui.input_buf = ""
                                dirty = True
                        elif val == "RETURN":
                            text = ui.input_buf.strip()
                            if ui.view_mode == "chat" and text and not thinking:
                                ui.input_buf = ""
                                prompt_q.put(text)
                                dirty = True
                        elif val == "F1":
                            ui.clear_transcript()
                            dirty = True
                        elif val == "F3":
                            session_id = None
                            ui.session_tag = "NEW"
                            ui.clear_all()
                            ui.add_system("NEW OPENCODE SESSION STARTED.")
                            dirty = True
                        elif val == "F5":
                            ui.voice_on = not ui.voice_on
                            ui.add_system(f"VOICE TTS: {'ON' if ui.voice_on else 'OFF'}")
                            dirty = True
                        elif val == "F7":
                            ui.toggle_view()
                            dirty = True
                        elif val == "SCROLL_UP":
                            ui.scroll(4)
                            dirty = True
                        elif val == "SCROLL_DOWN":
                            ui.scroll(-4)
                            dirty = True

                # Start next queued prompt if idle
                if not thinking and not prompt_q.empty():
                    prompt = prompt_q.get_nowait()
                    print(f"[you] {prompt}")
                    ui.add_user_msg(prompt)
                    ui.begin_thought_msg(prompt)
                    ui.begin_ai_msg()
                    ui.status = "THINK"
                    ui.status_col = COL_YELLOW
                    thinking = True
                    dirty = True
                    c64.send_chunks([chunk_mem_write(0xD020, bytes([COL_LT_BLUE]))])
                    threading.Thread(target=ask_worker, args=(prompt, session_id), daemon=True).start()

                # Drain streaming OpenCode reply events
                while True:
                    try:
                        etype, payload = ai_q.get_nowait()
                    except queue.Empty:
                        break
                    if etype == "sid":
                        session_id = str(payload)
                        ui.session_tag = session_id[-4:].upper()
                        dirty = True
                    elif etype == "warn":
                        print(f"[retry] {payload}")
                        ui.status = "RETRY"
                        ui.status_col = COL_YELLOW
                        dirty = True
                    elif etype == "thought":
                        ui.append_thought_text(str(payload))
                        dirty = True
                    elif etype == "delta":
                        ui.append_ai_text(str(payload))
                        dirty = True
                    elif etype == "error":
                        ui.add_system(f"ERR: {payload}", color=COL_LT_RED)
                        ui.status = "ERROR"
                        ui.status_col = COL_LT_RED
                        thinking = False
                        dirty = True
                        c64.send_chunks([chunk_mem_write(0xD020, bytes([COL_RED]))])
                    elif etype == "done":
                        reply = str(payload)
                        print(f"[ai ] {reply.strip()}")
                        ui.status = "READY"
                        ui.status_col = COL_LT_GREEN
                        thinking = False
                        dirty = True
                        c64.send_chunks([chunk_mem_write(0xD020, bytes([COL_GREEN]))])
                        if not args.no_sound:
                            c64.send_chunks([_sid_click(880.0, args.ntsc)])
                            click_frames = 3
                        if ui.voice_on and reply.strip() and not args.dry_run:
                            c64.mute_sid()
                            click_frames = 0
                            ui.status = "SPEAK"
                            ui.status_col = COL_CYAN
                            _flush_chunks(c64, ui.build_diff_chunks(), args.dry_run)
                            _speak_async(
                                reply,
                                c64,
                                rate_hz=args.voice_rate,
                                engine=args.voice_engine,
                                voice=args.tts_voice,
                            )
                            ui.status = "READY"
                            ui.status_col = COL_LT_GREEN
                        c64.send_chunks([chunk_mem_write(0xD020, bytes([COL_BLUE]))])

                # Stop short keyclick tone
                if click_frames > 0:
                    click_frames -= 1
                    if click_frames == 0:
                        c64.mute_sid()

                # Blink cursor every 0.45 s
                if now - last_blink >= 0.45:
                    ui.cursor_on = not ui.cursor_on
                    last_blink = now
                    dirty = True

                if dirty:
                    _flush_chunks(c64, ui.build_diff_chunks(), args.dry_run)
                    dirty = False

                time.sleep(0.015)
        except KeyboardInterrupt:
            print("\n[ai-chat] Exiting...")
        finally:
            stop_evt.set()
            c64.disable_input()


if __name__ == "__main__":
    main()
