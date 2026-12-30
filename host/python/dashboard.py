#!/usr/bin/env python3
"""C64 Desk Companion — Live System, Network, Weather & Git Hardware Dashboard.

Renders a crisp, cell-aligned 320x200 hires status dashboard on the C64 (Bank 1
$4000/$6000) and updates ONLY changed 8-byte glyph cells once per second — zero
flicker, zero Color RAM streaks, minimal UDP traffic (< 250 B/s steady state)!

Panels:
  - Header : Clock (HH:MM:SS), Date, Hostname
  - CPU    : Live % (/proc/stat), bar meter, sparkline & GPU usage/temp (nvidia/amd/sysfs)
  - MEMORY : Used/Total GB (/proc/meminfo), bar meter & swap %
  - SYSTEM : Load avg, uptime, running Docker/Podman containers, CPU temp & disk bar
  - NET    : Live RX/TX KB/s (/proc/net/dev) & bandwidth sparkline
  - WEATHER: Live local weather (auto-detected or via --lat/--lon/--city; open-meteo.com, no API key)
  - GIT/CI : Current branch, clean/dirty state, HEAD commit & GitHub Actions status

Glanceable C64 Border ($D020 / RASTER_LIST):
  - Black        : quiet black border
  - Status       : green = OK, yellow = WARN / CI running, pulsing red = ALERT / CI failed
  - Copper       : smooth 50/60 Hz sine-wave copper bar

Spoken Alerts (DIGI_PCM 5.5 kHz via espeak-ng + ffmpeg, non-blocking):
  - Announces CI failure/recovery, high CPU/RAM/temp alert, or container stop (--no-voice to disable)

Optional C64 controls (via INPUT_STATE 0xB6):
  - B / Fire : cycle border mode (quiet black -> status color -> subtle copper)
  - R        : refresh weather + git immediately

Usage:
    python3 -m host.python.dashboard --host <C64_IP> --ntsc
    python3 -m host.python.dashboard --host <C64_IP> --ntsc --lat 40.71 --lon -74.01 --city "NYC"
    python3 -m host.python.dashboard --test
"""

import argparse
import contextlib
import datetime
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import deque
from dataclasses import dataclass

# Allow direct script execution (`python3 host/python/dashboard.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from host.python.bitmap import build_bitmap_packets
from host.python.client import C64Session
from host.python.palette import C64BitmapFrame
from host.python.protocol import (
    JOY_FIRE,
    MAX_UCI_PACKET_BYTES,
    chunk_digi_pcm,
    chunk_mem_write,
    chunk_raster_list,
    chunk_sid_frame,
    pack_u8_to_digi4,
)
from host.python.streamer import build_sid_registers

# Crisp 5x7 bitmap font (1 glyph = 8 bytes = 1 C64 hires 8x8 cell!)
FONT_8X8: dict[str, tuple[int, ...]] = {
    " ": (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    "0": (0x3C, 0x66, 0x6E, 0x76, 0x66, 0x66, 0x3C, 0x00),
    "1": (0x18, 0x38, 0x18, 0x18, 0x18, 0x18, 0x7E, 0x00),
    "2": (0x3C, 0x66, 0x06, 0x1C, 0x30, 0x60, 0x7E, 0x00),
    "3": (0x3C, 0x66, 0x06, 0x1C, 0x06, 0x66, 0x3C, 0x00),
    "4": (0x0C, 0x1C, 0x3C, 0x6C, 0x7E, 0x0C, 0x0C, 0x00),
    "5": (0x7E, 0x60, 0x7C, 0x06, 0x06, 0x66, 0x3C, 0x00),
    "6": (0x3C, 0x60, 0x7C, 0x66, 0x66, 0x66, 0x3C, 0x00),
    "7": (0x7E, 0x06, 0x0C, 0x18, 0x30, 0x30, 0x30, 0x00),
    "8": (0x3C, 0x66, 0x66, 0x3C, 0x66, 0x66, 0x3C, 0x00),
    "9": (0x3C, 0x66, 0x66, 0x3E, 0x06, 0x0C, 0x38, 0x00),
    "A": (0x18, 0x3C, 0x66, 0x7E, 0x66, 0x66, 0x66, 0x00),
    "B": (0x7C, 0x66, 0x66, 0x7C, 0x66, 0x66, 0x7C, 0x00),
    "C": (0x3C, 0x66, 0x60, 0x60, 0x60, 0x66, 0x3C, 0x00),
    "D": (0x78, 0x6C, 0x66, 0x66, 0x66, 0x6C, 0x78, 0x00),
    "E": (0x7E, 0x60, 0x60, 0x78, 0x60, 0x60, 0x7E, 0x00),
    "F": (0x7E, 0x60, 0x60, 0x78, 0x60, 0x60, 0x60, 0x00),
    "G": (0x3C, 0x66, 0x60, 0x6E, 0x66, 0x66, 0x3E, 0x00),
    "H": (0x66, 0x66, 0x66, 0x7E, 0x66, 0x66, 0x66, 0x00),
    "I": (0x3C, 0x18, 0x18, 0x18, 0x18, 0x18, 0x3C, 0x00),
    "J": (0x1E, 0x0C, 0x0C, 0x0C, 0x6C, 0x6C, 0x38, 0x00),
    "K": (0x66, 0x6C, 0x78, 0x70, 0x78, 0x6C, 0x66, 0x00),
    "L": (0x60, 0x60, 0x60, 0x60, 0x60, 0x60, 0x7E, 0x00),
    "M": (0x63, 0x77, 0x7F, 0x6B, 0x63, 0x63, 0x63, 0x00),
    "N": (0x66, 0x76, 0x7E, 0x7E, 0x6E, 0x66, 0x66, 0x00),
    "O": (0x3C, 0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0x00),
    "P": (0x7C, 0x66, 0x66, 0x7C, 0x60, 0x60, 0x60, 0x00),
    "Q": (0x3C, 0x66, 0x66, 0x66, 0x6E, 0x3C, 0x06, 0x00),
    "R": (0x7C, 0x66, 0x66, 0x7C, 0x6C, 0x66, 0x66, 0x00),
    "S": (0x3C, 0x66, 0x60, 0x3C, 0x06, 0x66, 0x3C, 0x00),
    "T": (0x7E, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x00),
    "U": (0x66, 0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0x00),
    "V": (0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0x18, 0x00),
    "W": (0x63, 0x63, 0x63, 0x6B, 0x7F, 0x77, 0x63, 0x00),
    "X": (0x66, 0x66, 0x3C, 0x18, 0x3C, 0x66, 0x66, 0x00),
    "Y": (0x66, 0x66, 0x66, 0x3C, 0x18, 0x18, 0x18, 0x00),
    "Z": (0x7E, 0x06, 0x0C, 0x18, 0x30, 0x60, 0x7E, 0x00),
    ":": (0x00, 0x18, 0x18, 0x00, 0x18, 0x18, 0x00, 0x00),
    ".": (0x00, 0x00, 0x00, 0x00, 0x00, 0x18, 0x18, 0x00),
    ",": (0x00, 0x00, 0x00, 0x00, 0x18, 0x18, 0x30, 0x00),
    "-": (0x00, 0x00, 0x00, 0x7E, 0x00, 0x00, 0x00, 0x00),
    "+": (0x00, 0x18, 0x18, 0x7E, 0x18, 0x18, 0x00, 0x00),
    "/": (0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x00, 0x00),
    "%": (0x62, 0x64, 0x08, 0x10, 0x26, 0x46, 0x00, 0x00),
    "*": (0x00, 0x24, 0x18, 0x7E, 0x18, 0x24, 0x00, 0x00),
    "_": (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x7E, 0x00),
    "|": (0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x00),
    "[": (0x3C, 0x30, 0x30, 0x30, 0x30, 0x30, 0x3C, 0x00),
    "]": (0x3C, 0x0C, 0x0C, 0x0C, 0x0C, 0x0C, 0x3C, 0x00),
    "!": (0x18, 0x18, 0x18, 0x18, 0x18, 0x00, 0x18, 0x00),
    "=": (0x00, 0x00, 0x7E, 0x00, 0x7E, 0x00, 0x00, 0x00),
    "^": (0x18, 0x3C, 0x66, 0x00, 0x00, 0x00, 0x00, 0x00),
    "#": (0xFE, 0xFE, 0xFE, 0xFE, 0xFE, 0xFE, 0x00, 0x00),
    "~": (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xFF, 0x00),  # thin dim rule
}

# Box-drawing / horizontal meter glyphs (8x8 hires cells)
G_BOX_TL = bytes((0x00, 0x00, 0x00, 0x0F, 0x18, 0x18, 0x18, 0x18))
G_BOX_TR = bytes((0x00, 0x00, 0x00, 0xF0, 0x18, 0x18, 0x18, 0x18))
G_BOX_BL = bytes((0x18, 0x18, 0x18, 0x18, 0x0F, 0x00, 0x00, 0x00))
G_BOX_BR = bytes((0x18, 0x18, 0x18, 0x18, 0xF0, 0x00, 0x00, 0x00))
G_BOX_H = bytes((0x00, 0x00, 0x00, 0xFF, 0x00, 0x00, 0x00, 0x00))
G_BOX_V = bytes((0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18))
G_EMPTY_BAR = bytes((0x00, 0xFF, 0x00, 0x00, 0x00, 0x00, 0xFF, 0x00))

WMO_LABELS = {
    0: "CLEAR", 1: "MOSTLY CLR", 2: "PT CLOUDY", 3: "OVERCAST",
    45: "FOG", 48: "FOG", 51: "DRIZZLE", 53: "DRIZZLE", 55: "DRIZZLE",
    61: "LT RAIN", 63: "RAIN", 65: "HVY RAIN", 66: "FRZ RAIN", 67: "FRZ RAIN",
    71: "LT SNOW", 73: "SNOW", 75: "HVY SNOW", 77: "SNOW",
    80: "SHOWERS", 81: "SHOWERS", 82: "HVY SHWR", 85: "SNOW SHWR", 86: "SNOW SHWR",
    95: "T-STORM", 96: "T-STORM", 99: "T-STORM",
}


def bar_glyphs(pct: float, width: int = 12) -> list[bytes]:
    """Build pixel-accurate horizontal fill bar spanning `width` 8x8 cells."""
    total_px = max(0, min(width * 8, int(round(pct * width * 8 / 100.0))))
    out: list[bytes] = []
    for i in range(width):
        fill = max(0, min(8, total_px - i * 8))
        if fill == 0:
            out.append(G_EMPTY_BAR)
        else:
            row = (0xFF << (8 - fill)) & 0xFF
            out.append(bytes((0x00, 0xFF, row, row, row, row, 0xFF, 0x00)))
    return out


def sparkline_glyphs(values: list[float], max_val: float, width: int = 18) -> list[bytes]:
    """Build a crisp 2-px-bar scrolling sparkline spanning `width` 8x8 cells."""
    m = max(1.0, max_val)
    # 4 bars per 8-px cell -> width * 4 samples
    need = width * 4
    padded = ([0.0] * max(0, need - len(values))) + list(values[-need:])
    out: list[bytes] = []
    for ci in range(width):
        cell = bytearray(8)
        for bi in range(4):
            v = padded[ci * 4 + bi]
            h = max(0, min(7, int(round((v / m) * 7.0))))
            for y in range(7 - h, 8):
                if h > 0:
                    cell[y] |= 0x80 >> (bi * 2)
        cell[7] |= 0xFF  # crisp baseline
        out.append(bytes(cell))
    return out


@dataclass
class WeatherInfo:
    temp_c: float | None = None
    wind_kmh: float | None = None
    cond: str = "LOADING..."
    updated: str = "--:--"


@dataclass
class GitInfo:
    branch: str = "?"
    state: str = "UNKNOWN"
    ahead: int = 0
    commit: str = "-------"
    repo: str = ""
    ci_status: str = "N/A"  # PASS, RUN, FAIL, NONE, N/A


@dataclass
class GpuInfo:
    util_pct: float | None = None
    temp_c: float | None = None


def parse_github_repo(remote_url: str) -> str:
    """Extract `owner/repo` from HTTPS or SSH GitHub remote URL."""
    m = re.search(r"github\.com[:/]([^/\s]+)/([^/\s.]+)(?:\.git)?$", remote_url.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else ""


def _speak_async(c64: C64Session, text: str, speak_lock: threading.Lock, rate_hz: int = 5500) -> None:
    """Synthesize and stream a short DIGI_PCM alert on a background thread (non-blocking)."""
    if c64.dry_run or not speak_lock.acquire(blocking=False):
        return

    def _run() -> None:
        wav_path = ""
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                wav_path = tf.name
            subprocess.run(
                ["espeak-ng", "-v", "en-us", "-s", "130", "-p", "42", "-a", "200", "-w", wav_path, text],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            lp = min(2600, int(rate_hz * 0.44))
            res = subprocess.run(
                [
                    "ffmpeg", "-loglevel", "error", "-y", "-i", wav_path,
                    "-af", f"highpass=f=200,lowpass=f={lp},acompressor=threshold=0.08:ratio=8:attack=2:release=50:makeup=3.5,dynaudnorm=f=75:g=5,alimiter=limit=0.95",
                    "-ac", "1", "-ar", str(rate_hz), "-f", "u8", "-",
                ],
                check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            pcm = res.stdout
            if len(pcm) < 2:
                return
            mean = sum(pcm) / len(pcm)
            centered = bytes(max(0, min(255, int(round((b - mean) * 1.8 + 128)))) for b in pcm)
            packed = pack_u8_to_digi4(centered, gain=1.0)
            # Start DIGI_PCM FIRST so engine.prg doesn't reset $DD04/$DD05 back to 3576 Hz!
            pos = 0
            c64.send_chunks([chunk_digi_pcm(packed[: min(180, len(packed))])])
            pos += min(180, len(packed))
            c64.set_digi_rate(rate_hz)
            time.sleep(0.012)
            t0 = time.monotonic()
            sent = 0
            while pos < len(packed):
                seg = packed[pos : pos + 160]
                c64.send_chunks([chunk_digi_pcm(seg)])
                pos += len(seg)
                sent += len(seg)
                rem = (t0 + (sent * 2) / rate_hz) - time.monotonic()
                if rem > 0:
                    time.sleep(rem)
            time.sleep(0.4)
            c64.stop_digi()
        except Exception:
            pass
        finally:
            if wav_path:
                with contextlib.suppress(OSError):
                    os.remove(wav_path)
            speak_lock.release()

    threading.Thread(target=_run, daemon=True).start()


class MetricsCollector:
    """Zero-dependency Linux /proc + GPU + Docker/Podman + open-meteo + Git/CI collector."""

    def __init__(self, lat: float | None = None, lon: float | None = None, city: str | None = None, repo: str | None = None):
        self.lat = lat
        self.lon = lon
        self.city = (city or "WEATHER").upper()[:12]
        self.repo_override = repo
        self.hostname = socket.gethostname().split(".")[0].upper()[:12]
        self.lan_ip = self._detect_ip()
        self.prev_cpu: tuple[int, int] | None = None
        self.prev_net: tuple[int, int, float] | None = None
        self.cpu_hist: deque[float] = deque([0.0] * 72, maxlen=72)
        self.net_hist: deque[float] = deque([0.0] * 72, maxlen=72)
        self.weather = WeatherInfo()
        self.git = GitInfo()
        self.gpu = GpuInfo()
        self.containers: int | None = None
        self.container_tool: str | None = shutil.which("docker") or shutil.which("podman")
        self.last_weather_ts = 0.0
        self.last_git_ts = 0.0
        self.last_ci_ts = 0.0
        self.last_ctr_ts = 0.0
        self.last_gpu_ts = 0.0

    def detect_location(self) -> None:
        """Auto-detect approximate city/lat/lon when --lat/--lon are omitted."""
        if self.lat is not None and self.lon is not None:
            return
        try:
            url = "http://ip-api.com/json/?fields=status,city,lat,lon"
            data = json.loads(urllib.request.urlopen(url, timeout=4).read().decode("utf-8"))
            if data.get("status") == "success":
                self.lat = float(data["lat"])
                self.lon = float(data["lon"])
                if self.city == "WEATHER" and data.get("city"):
                    self.city = str(data["city"]).upper()[:12]
        except Exception:
            pass

    @staticmethod
    def _detect_ip() -> str:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.0.0.1", 80))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"
        finally:
            s.close()

    def read_cpu_pct(self) -> float:
        try:
            with open("/proc/stat", "r", encoding="utf-8") as f:
                parts = f.readline().split()
            vals = [int(x) for x in parts[1:]]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            total = sum(vals)
        except Exception:
            return 0.0
        if self.prev_cpu is None:
            self.prev_cpu = (idle, total)
            return 0.0
        di = idle - self.prev_cpu[0]
        dt = total - self.prev_cpu[1]
        self.prev_cpu = (idle, total)
        pct = 0.0 if dt <= 0 else max(0.0, min(100.0, (dt - di) * 100.0 / dt))
        self.cpu_hist.append(pct)
        return pct

    @staticmethod
    def read_mem() -> tuple[float, float, float, float]:
        info: dict[str, int] = {}
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    info[k] = int(v.strip().split()[0])
        except Exception:
            return (0.0, 1.0, 0.0, 0.0)
        tot_gb = info.get("MemTotal", 1) / (1024 * 1024)
        avail_gb = info.get("MemAvailable", 0) / (1024 * 1024)
        used_gb = max(0.0, tot_gb - avail_gb)
        pct = used_gb * 100.0 / max(0.01, tot_gb)
        sw_tot = info.get("SwapTotal", 0)
        sw_pct = 0.0 if sw_tot == 0 else (sw_tot - info.get("SwapFree", 0)) * 100.0 / sw_tot
        return (used_gb, tot_gb, pct, sw_pct)

    @staticmethod
    def read_temp_c() -> float | None:
        base = "/sys/class/thermal"
        if not os.path.isdir(base):
            return None
        best = None
        for entry in sorted(os.listdir(base)):
            if not entry.startswith("thermal_zone"):
                continue
            try:
                with open(os.path.join(base, entry, "temp"), "r", encoding="utf-8") as f:
                    val = int(f.read().strip()) / 1000.0
                if 10.0 <= val <= 120.0:
                    best = val if best is None else max(best, val)
            except Exception:
                continue
        return best

    @staticmethod
    def read_uptime_str() -> str:
        try:
            with open("/proc/uptime", "r", encoding="utf-8") as f:
                secs = int(float(f.read().split()[0]))
        except Exception:
            return "--:--"
        days, rem = divmod(secs, 86400)
        hrs, rem = divmod(rem, 3600)
        mins = rem // 60
        return f"{days}D {hrs:02d}H" if days else f"{hrs:02d}H{mins:02d}M"

    def read_net_kbps(self) -> tuple[float, float]:
        rx = tx = 0
        now = time.monotonic()
        try:
            with open("/proc/net/dev", "r", encoding="utf-8") as f:
                for line in f.readlines()[2:]:
                    iface, data = line.split(":", 1)
                    if iface.strip() == "lo":
                        continue
                    cols = data.split()
                    rx += int(cols[0])
                    tx += int(cols[8])
        except Exception:
            return (0.0, 0.0)
        if self.prev_net is None:
            self.prev_net = (rx, tx, now)
            return (0.0, 0.0)
        dt = max(0.05, now - self.prev_net[2])
        rx_k = max(0.0, (rx - self.prev_net[0]) / 1024.0 / dt)
        tx_k = max(0.0, (tx - self.prev_net[1]) / 1024.0 / dt)
        self.prev_net = (rx, tx, now)
        self.net_hist.append(rx_k + tx_k)
        return (rx_k, tx_k)

    def refresh_weather(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and self.last_weather_ts and (now - self.last_weather_ts) < 900.0:
            return
        self.last_weather_ts = now
        if self.lat is None or self.lon is None:
            self.detect_location()
        if self.lat is None or self.lon is None:
            self.weather.cond = "SET --LAT/--LON"
            return
        try:
            url = (
                f"https://api.open-meteo.com/v1/forecast?latitude={self.lat}&longitude={self.lon}"
                "&current=temperature_2m,wind_speed_10m,weather_code&timezone=auto"
            )
            data = json.loads(urllib.request.urlopen(url, timeout=5).read().decode("utf-8"))
            cur = data.get("current", {})
            self.weather = WeatherInfo(
                temp_c=cur.get("temperature_2m"),
                wind_kmh=cur.get("wind_speed_10m"),
                cond=WMO_LABELS.get(int(cur.get("weather_code", -1)), "UNKNOWN"),
                updated=datetime.datetime.now().strftime("%H:%M"),
            )
        except Exception:
            if self.weather.temp_c is None:
                self.weather.cond = "OFFLINE"

    def refresh_git(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and self.last_git_ts and (now - self.last_git_ts) < 30.0:
            return
        self.last_git_ts = now
        try:
            st = subprocess.run(["git", "status", "-sb"], capture_output=True, text=True, timeout=3)
            lines = st.stdout.strip().splitlines()
            hdr = lines[0] if lines else ""
            branch = hdr.replace("## ", "").split("...")[0][:10]
            ahead = 0
            if "ahead " in hdr:
                ahead = int(hdr.split("ahead ")[1].split("]")[0].split(",")[0])
            dirty = len(lines) > 1
            sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=3).stdout.strip()[:7]
            repo = self.repo_override or parse_github_repo(
                subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True, timeout=3).stdout
            )
            self.git = GitInfo(
                branch=branch or "?",
                state="DIRTY" if dirty else "CLEAN",
                ahead=ahead,
                commit=sha or "-------",
                repo=repo,
                ci_status=self.git.ci_status,
            )
        except Exception:
            self.git = GitInfo(ci_status=self.git.ci_status)

    def refresh_gpu(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and self.last_gpu_ts and (now - self.last_gpu_ts) < 3.0:
            return
        self.last_gpu_ts = now
        if shutil.which("nvidia-smi"):
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=2,
                ).stdout.strip().splitlines()
                if out:
                    u, t = [p.strip() for p in out[0].split(",")[:2]]
                    self.gpu = GpuInfo(util_pct=float(u), temp_c=float(t))
                    return
            except Exception:
                pass
        # AMD/Intel sysfs fallback
        drm = "/sys/class/drm"
        if os.path.isdir(drm):
            for card in sorted(os.listdir(drm)):
                busy = os.path.join(drm, card, "device", "gpu_busy_percent")
                if os.path.isfile(busy):
                    try:
                        with open(busy, "r", encoding="utf-8") as f:
                            self.gpu = GpuInfo(util_pct=float(f.read().strip()), temp_c=None)
                        return
                    except Exception:
                        pass
        self.gpu = GpuInfo()

    def refresh_containers(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and self.last_ctr_ts and (now - self.last_ctr_ts) < 10.0:
            return
        self.last_ctr_ts = now
        if not self.container_tool:
            self.containers = None
            return
        try:
            out = subprocess.run([self.container_tool, "ps", "-q"], capture_output=True, text=True, timeout=3)
            if out.returncode == 0:
                self.containers = len([ln for ln in out.stdout.splitlines() if ln.strip()])
        except Exception:
            self.containers = None

    def refresh_ci(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and self.last_ci_ts and (now - self.last_ci_ts) < 60.0:
            return
        self.last_ci_ts = now
        repo = self.repo_override or self.git.repo
        if not repo:
            self.git.ci_status = "N/A"
            return
        # Prefer `gh` CLI when available (handles auth automatically)
        if shutil.which("gh"):
            try:
                res = subprocess.run(
                    ["gh", "run", "list", "--repo", repo, "--limit", "1", "--json", "status,conclusion"],
                    capture_output=True, text=True, timeout=5,
                )
                if res.returncode == 0:
                    runs = json.loads(res.stdout)
                    if not runs:
                        self.git.ci_status = "NONE"
                        return
                    st, conc = runs[0].get("status"), runs[0].get("conclusion")
                    self.git.ci_status = "RUN" if st != "completed" else ("PASS" if conc == "success" else "FAIL")
                    return
            except Exception:
                pass
        # Fallback: GitHub REST API (public repos, or private with GITHUB_TOKEN)
        try:
            req = urllib.request.Request(
                f"https://api.github.com/repos/{repo}/actions/runs?per_page=1",
                headers={"Accept": "application/vnd.github+json", "User-Agent": "c64-dashboard"},
            )
            tok = os.environ.get("GITHUB_TOKEN")
            if tok:
                req.add_header("Authorization", f"Bearer {tok}")
            data = json.loads(urllib.request.urlopen(req, timeout=5).read().decode("utf-8"))
            runs = data.get("workflow_runs", [])
            if not runs:
                self.git.ci_status = "NONE"
                return
            st, conc = runs[0].get("status"), runs[0].get("conclusion")
            self.git.ci_status = "RUN" if st != "completed" else ("PASS" if conc == "success" else "FAIL")
        except Exception:
            if self.git.ci_status == "N/A":
                self.git.ci_status = "OFF"


class DashboardCanvas:
    """40x25 cell-aligned hires framebuffer with minimal per-cell diff emission."""

    def __init__(self) -> None:
        self.cells: list[bytes] = [bytes(8)] * 1000
        self.screen = bytearray([0x10] * 1000)
        self.last_sent: list[bytes] = [bytes(8)] * 1000

    def set_color_rect(self, c0: int, r0: int, c1: int, r1: int, fg: int) -> None:
        attr = (fg & 0x0F) << 4
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                self.screen[r * 40 + c] = attr

    def put_glyph(self, col: int, row: int, glyph: bytes) -> None:
        if 0 <= col < 40 and 0 <= row < 25:
            self.cells[row * 40 + col] = glyph

    def put_text(self, col: int, row: int, text: str, max_w: int | None = None) -> None:
        s = text.upper()
        if max_w is not None:
            s = s.ljust(max_w)[:max_w]
        for i, ch in enumerate(s):
            self.put_glyph(col + i, row, bytes(FONT_8X8.get(ch, FONT_8X8[" "])))

    def put_glyphs(self, col: int, row: int, glyphs: list[bytes]) -> None:
        for i, g in enumerate(glyphs):
            self.put_glyph(col + i, row, g)

    def draw_box(self, c0: int, r0: int, c1: int, r1: int, title: str, fg: int) -> None:
        self.set_color_rect(c0, r0, c1, r1, fg)
        self.put_glyph(c0, r0, G_BOX_TL)
        self.put_glyph(c1, r0, G_BOX_TR)
        self.put_glyph(c0, r1, G_BOX_BL)
        self.put_glyph(c1, r1, G_BOX_BR)
        for c in range(c0 + 1, c1):
            self.put_glyph(c, r0, G_BOX_H)
            self.put_glyph(c, r1, G_BOX_H)
        for r in range(r0 + 1, r1):
            self.put_glyph(c0, r, G_BOX_V)
            self.put_glyph(c1, r, G_BOX_V)
        self.put_text(c0 + 2, r0, f" {title} ")

    def build_static_layout(self, hostname: str, city: str) -> None:
        # Row 0-1: Crisp header bar
        self.set_color_rect(0, 0, 39, 0, 0x3)  # cyan header
        self.set_color_rect(0, 1, 39, 1, 0xC)  # subtle gray rule
        self.put_text(1, 0, f"{hostname} OPS")
        self.put_text(0, 1, "~" * 40)

        # Row 2-8: CPU (left) & MEMORY (right)
        self.draw_box(0, 2, 19, 8, "CPU", 0x3)      # cyan
        self.draw_box(20, 2, 39, 8, "MEMORY", 0x7)  # yellow

        # Row 9-15: SYSTEM/DISK (left) & NETWORK (right)
        self.draw_box(0, 9, 19, 15, "SYSTEM", 0xD)  # lt-green
        self.draw_box(20, 9, 39, 15, "NETWORK", 0xE)  # lt-blue

        # Row 16-22: WEATHER (left) & GIT (right)
        self.draw_box(0, 16, 19, 22, city[:12], 0x8)  # orange
        self.draw_box(20, 16, 39, 22, "GIT", 0x4)     # purple

        # Row 23-24: Footer status strip
        self.set_color_rect(0, 23, 39, 23, 0xC)
        self.set_color_rect(0, 24, 39, 24, 0x5)
        self.put_text(0, 23, "~" * 40)
        self.put_text(1, 24, "C64 DESK MONITOR  [B/FIRE:BORDER]")

    def render_snapshot(self, m: MetricsCollector, status_label: str, border_mode: str) -> None:
        now = datetime.datetime.now()
        self.put_text(21, 0, now.strftime("%a %b %d %H:%M:%S"), max_w=19)

        # CPU panel
        cpu = m.read_cpu_pct()
        self.put_text(2, 3, f"LOAD {cpu:5.1f}%", max_w=16)
        self.put_glyphs(2, 4, bar_glyphs(cpu, width=16))
        self.put_text(2, 5, "HISTORY 72S", max_w=16)
        self.put_glyphs(2, 6, sparkline_glyphs(list(m.cpu_hist), max_val=100.0, width=16))
        gpu_s = (
            f"GPU {m.gpu.util_pct:3.0f}%"
            + (f" {m.gpu.temp_c:2.0f}C" if m.gpu.temp_c is not None else "")
            if m.gpu.util_pct is not None
            else "GPU N/A"
        )
        self.put_text(2, 7, f"PK {max(m.cpu_hist):3.0f}% {gpu_s}", max_w=16)

        # MEMORY panel
        used_g, tot_g, mem_p, sw_p = m.read_mem()
        self.put_text(22, 3, f"USED {mem_p:5.1f}%", max_w=16)
        self.put_glyphs(22, 4, bar_glyphs(mem_p, width=16))
        self.put_text(22, 5, f"{used_g:4.1f}/{tot_g:4.1f} GB", max_w=16)
        self.put_text(22, 6, f"SWAP {sw_p:5.1f}%", max_w=16)
        self.put_glyphs(22, 7, bar_glyphs(sw_p, width=16))

        # SYSTEM panel
        try:
            l1, l5, l15 = os.getloadavg()
            load_s = f"{l1:.2f} {l5:.2f} {l15:.2f}"
        except OSError:
            load_s = "N/A"
        temp = m.read_temp_c()
        du = shutil.disk_usage("/")
        disk_p = du.used * 100.0 / max(1, du.total)
        self.put_text(2, 10, f"AVG {load_s}", max_w=16)
        ctr_s = f"CT:{m.containers:02d}" if m.containers is not None else "CT:--"
        self.put_text(2, 11, f"UP {m.read_uptime_str():6s} {ctr_s}", max_w=16)
        self.put_text(2, 12, f"TMP {temp:4.1f}C" if temp is not None else "TMP N/A", max_w=16)
        self.put_text(2, 13, f"DSK {disk_p:4.1f}%", max_w=16)
        self.put_glyphs(2, 14, bar_glyphs(disk_p, width=16))

        # NETWORK panel
        rx_k, tx_k = m.read_net_kbps()
        self.put_text(22, 10, f"IP {m.lan_ip}", max_w=16)
        self.put_text(22, 11, f"RX {rx_k:6.1f} KB/S", max_w=16)
        self.put_text(22, 12, f"TX {tx_k:6.1f} KB/S", max_w=16)
        nmax = max(50.0, max(m.net_hist))
        self.put_glyphs(22, 13, sparkline_glyphs(list(m.net_hist), max_val=nmax, width=16))
        self.put_text(22, 14, f"PK {max(m.net_hist):6.0f} KB/S", max_w=16)

        # WEATHER panel
        w = m.weather
        t_str = f"{w.temp_c:4.1f} C" if w.temp_c is not None else "--.- C"
        wn_str = f"WND {w.wind_kmh:4.0f} KMH" if w.wind_kmh is not None else "WND --"
        self.put_text(2, 17, f"TEMP {t_str}", max_w=16)
        self.put_text(2, 18, w.cond, max_w=16)
        self.put_text(2, 19, wn_str, max_w=16)
        self.put_text(2, 20, f"UPD {w.updated}", max_w=16)
        coord_s = f"{m.lat:5.2f} {m.lon:6.2f}" if (m.lat is not None and m.lon is not None) else "AUTO-DETECT OFF"
        self.put_text(2, 21, coord_s, max_w=16)

        # GIT panel
        g = m.git
        ahead_s = f"+{g.ahead}" if g.ahead else "SYNC"
        self.put_text(22, 17, f"BR {g.branch}", max_w=16)
        self.put_text(22, 18, f"ST {g.state} {ahead_s}", max_w=16)
        self.put_text(22, 19, f"HD {g.commit}", max_w=16)
        self.put_text(22, 20, f"CI {g.ci_status:4s} {border_mode[:3]}", max_w=16)
        self.put_text(22, 21, f"HLTH {status_label}", max_w=16)

    def to_bitmap_frame(self) -> C64BitmapFrame:
        bmp = bytearray(8000)
        for i, cell in enumerate(self.cells):
            bmp[i * 8 : i * 8 + 8] = cell
        return C64BitmapFrame(mode="hires", bitmap=bytes(bmp), screen=bytes(self.screen), color_ram=None, bg_color=0)

    def mark_all_sent(self) -> None:
        self.last_sent = list(self.cells)

    def diff_chunks(self) -> list[bytes]:
        """Emit minimal 8-byte MEM_WRITE chunks for changed cells (coalescing adjacent cells)."""
        chunks: list[bytes] = []
        i = 0
        while i < 1000:
            if self.cells[i] != self.last_sent[i]:
                start = i
                buf = bytearray(self.cells[i])
                i += 1
                while i < 1000 and self.cells[i] != self.last_sent[i] and len(buf) < 200:
                    buf.extend(self.cells[i])
                    i += 1
                chunks.append(chunk_mem_write(0x6000 + start * 8, bytes(buf)))
            else:
                i += 1
        return chunks


def _compute_health(cpu: float, mem_p: float, temp: float | None, ci_status: str = "N/A") -> tuple[str, int]:
    if cpu >= 90.0 or mem_p >= 92.0 or (temp is not None and temp >= 85.0) or ci_status == "FAIL":
        return ("ALERT", 2)   # red (pulses in status mode)
    if cpu >= 75.0 or mem_p >= 85.0 or (temp is not None and temp >= 75.0) or ci_status == "RUN":
        return ("WARN", 7)    # amber / yellow
    return ("OK", 5)          # green


def run_self_tests() -> None:
    print("[dashboard-test] Verifying hires layout, bars, sparklines & cell diffing...")
    cv = DashboardCanvas()
    m = MetricsCollector(lat=40.71, lon=-74.01, city="LOCAL")
    m.weather = WeatherInfo(temp_c=-2.5, wind_kmh=14.0, cond="PT CLOUDY", updated="14:30")
    m.git = GitInfo(branch="master", state="CLEAN", ahead=0, commit="abc1234", repo="octo/demo", ci_status="PASS")
    m.gpu = GpuInfo(util_pct=37.0, temp_c=61.0)
    m.containers = 4
    assert parse_github_repo("git@github.com:octo/demo.git") == "octo/demo"
    assert parse_github_repo("https://github.com/octo/demo.git") == "octo/demo"
    assert _compute_health(10.0, 20.0, 45.0, "FAIL") == ("ALERT", 2)
    assert _compute_health(10.0, 20.0, 45.0, "RUN") == ("WARN", 7)
    assert _compute_health(10.0, 20.0, 45.0, "PASS") == ("OK", 5)
    cv.build_static_layout(m.hostname, m.city)
    cv.render_snapshot(m, "OK", "STATUS")
    bmp = cv.to_bitmap_frame()
    assert bmp.mode == "hires" and len(bmp.bitmap) == 8000 and len(bmp.screen) == 1000
    pkts, _ = build_bitmap_packets(bmp, bank_idx=0, start_seq=0, clear_overlays=True)
    assert pkts and all(len(p) <= MAX_UCI_PACKET_BYTES for p in pkts)
    cv.mark_all_sent()
    # Second tick should emit only tiny cell diffs (clock seconds, CPU, net)!
    m.cpu_hist.append(42.0)
    cv.render_snapshot(m, "OK", "STATUS")
    diffs = cv.diff_chunks()
    assert sum(len(c) for c in diffs) < 1200, f"unexpected huge diff: {sum(len(c) for c in diffs)}"
    print(f"[dashboard-test] Init={len(pkts)} pkts, incremental diff={sum(len(c) for c in diffs)} B ({len(diffs)} chunks): PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 Desk Companion — Live System/Weather/Git Dashboard")
    parser.add_argument("--host", default="192.168.1.64", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC timing")
    parser.add_argument("--lat", type=float, default=None, help="Weather latitude (optional; auto-detected if omitted)")
    parser.add_argument("--lon", type=float, default=None, help="Weather longitude (optional; auto-detected if omitted)")
    parser.add_argument("--city", default=None, help="Weather panel label (optional; auto-detected if omitted)")
    parser.add_argument("--no-weather", action="store_true", help="Disable open-meteo weather fetches")
    parser.add_argument("--no-ci", action="store_true", help="Disable GitHub Actions CI status checks")
    parser.add_argument("--repo", default=None, help="GitHub owner/repo for CI status (auto-detected from origin)")
    parser.add_argument("--no-alerts", action="store_true", help="Disable SID chime and spoken alerts on WARN/ALERT")
    parser.add_argument("--no-voice", action="store_true", help="Disable spoken DIGI_PCM alerts (keep SID chime)")
    parser.add_argument("--border", choices=["status", "black", "copper"], default="black", help="Initial border mode")
    parser.add_argument("--dry-run", action="store_true", help="Build packets without sending UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    metrics = MetricsCollector(lat=args.lat, lon=args.lon, city=args.city, repo=args.repo)
    metrics.read_cpu_pct()  # prime baseline
    metrics.read_net_kbps()
    metrics.refresh_git(force=True)
    metrics.refresh_gpu(force=True)
    metrics.refresh_containers(force=True)
    if not args.no_ci and not args.dry_run:
        metrics.refresh_ci(force=True)
    if not args.no_weather and not args.dry_run:
        metrics.refresh_weather(force=True)

    cv = DashboardCanvas()
    cv.build_static_layout(metrics.hostname, metrics.city)
    border_modes = ("black", "status", "copper")
    b_idx = border_modes.index(args.border)
    cv.render_snapshot(metrics, "OK", border_modes[b_idx].upper())

    pkts, seq = build_bitmap_packets(cv.to_bitmap_frame(), bank_idx=0, start_seq=0, clear_overlays=True)
    cv.mark_all_sent()

    with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=True) as c64:
        c64.enable_input(port=args.port, interval=4)
        if not args.dry_run:
            time.sleep(0.04)
        c64.send_chunks([chunk_mem_write(0xD020, b"\x00")])
        for idx, pkt in enumerate(pkts):
            is_last = idx == len(pkts) - 1
            for r in range(3 if (is_last and not args.dry_run) else 1):
                c64._emit(pkt)
                if not args.dry_run and r < 2:
                    time.sleep(0.03)
            if not is_last and not args.dry_run:
                time.sleep(max(0.015, len(pkt) * 0.00010))
        c64.seq = seq

        print(f"[dashboard] Live on {args.host}:{args.port} (1 Hz delta updates; B/Fire=border, R=refresh, Ctrl+C=quit)")
        prev_health = "OK"
        prev_ci = metrics.git.ci_status
        prev_ctr = metrics.containers
        prev_btn = False
        copper_frame = 0
        pulse_frame = 0
        h_label = "OK"
        h_col = 5
        speak_lock = threading.Lock()
        use_voice = (not args.no_alerts) and (not args.no_voice) and (shutil.which("espeak-ng") is not None)
        next_metrics = time.monotonic()
        hz = 60 if args.ntsc else 50
        copper_dt = 1.0 / hz
        try:
            while True:
                t_tick = time.monotonic()
                st = c64.poll_input()
                if st is not None:
                    btn = bool((st.joy2 & JOY_FIRE) or (st.joy1 & JOY_FIRE) or (st.keys[3] & 0x10))  # Fire or B
                    if btn and not prev_btn:
                        b_idx = (b_idx + 1) % len(border_modes)
                        bmode = border_modes[b_idx]
                        if bmode == "black":
                            c64.send_chunks([chunk_raster_list([]), chunk_mem_write(0xD020, b"\x00")])
                        elif bmode == "status":
                            c64.send_chunks([chunk_raster_list([])])
                        next_metrics = 0.0  # refresh MODE label immediately
                    prev_btn = btn
                    if st.keys[2] & 0x02:  # R key
                        metrics.refresh_git(force=True)
                        metrics.refresh_gpu(force=True)
                        metrics.refresh_containers(force=True)
                        if not args.no_ci:
                            metrics.refresh_ci(force=True)
                        if not args.no_weather:
                            metrics.refresh_weather(force=True)
                        next_metrics = 0.0

                bmode = border_modes[b_idx]

                # 1 Hz metrics & minimal cell-diff updates (keeps screen rock-steady)
                if t_tick >= next_metrics:
                    next_metrics = t_tick + 1.0
                    metrics.refresh_git()
                    metrics.refresh_gpu()
                    metrics.refresh_containers()
                    if not args.no_ci and not args.dry_run:
                        metrics.refresh_ci()
                    if not args.no_weather and not args.dry_run:
                        metrics.refresh_weather()

                    cpu = metrics.cpu_hist[-1] if metrics.cpu_hist else 0.0
                    _, _, mem_p, _ = metrics.read_mem()
                    temp = metrics.read_temp_c()
                    h_label, h_col = _compute_health(cpu, mem_p, temp, metrics.git.ci_status)

                    cv.render_snapshot(metrics, h_label, bmode.upper())
                    diffs = cv.diff_chunks()
                    cv.mark_all_sent()

                    batch: list[bytes] = []
                    bsize = 4
                    for ch in diffs:
                        if batch and bsize + len(ch) > 500:
                            c64.send_chunks(batch)
                            if not args.dry_run:
                                time.sleep(0.015)
                            batch = []
                            bsize = 4
                        batch.append(ch)
                        bsize += len(ch)
                    if batch:
                        c64.send_chunks(batch)

                    if bmode == "status" and h_label != "ALERT":
                        c64.send_chunks([chunk_raster_list([]), chunk_mem_write(0xD020, bytes([h_col]))])
                    elif bmode == "black":
                        c64.send_chunks([chunk_mem_write(0xD020, b"\x00")])

                    # Alerts: spoken DIGI_PCM (non-blocking) or gentle SID chime
                    ci_now = metrics.git.ci_status
                    spoken_msg = ""
                    if ci_now != prev_ci and prev_ci not in ("N/A", "OFF", "NONE"):
                        if ci_now == "FAIL":
                            spoken_msg = f"Build failed on {metrics.git.branch}."
                        elif ci_now == "PASS" and prev_ci in ("FAIL", "RUN"):
                            spoken_msg = f"Build passing on {metrics.git.branch}."
                    elif prev_ctr is not None and metrics.containers is not None and metrics.containers < prev_ctr:
                        spoken_msg = "Container stopped."
                    elif h_label == "ALERT" and prev_health != "ALERT":
                        spoken_msg = "System alert. High load."

                    if spoken_msg and not args.no_alerts:
                        if use_voice:
                            _speak_async(c64, spoken_msg, speak_lock)
                        else:
                            c64.send_chunks([chunk_sid_frame(build_sid_registers(880.0, gate=True, ntsc=args.ntsc))])
                            if not args.dry_run:
                                time.sleep(0.12)
                            c64.mute_sid()

                    prev_health = h_label
                    prev_ci = ci_now
                    prev_ctr = metrics.containers

                # Smooth 50/60 fps border effects (copper wave OR pulsing red alert!)
                if bmode == "copper":
                    y0 = int(134 + 78 * math.sin(copper_frame * 0.045))
                    pal = (6, 14, 3, 1, 3, 14, 6, 0)
                    splits = [(y0 + i * 4, 0x20, col) for i, col in enumerate(pal)]
                    c64.send_chunks([chunk_raster_list(splits)])
                    copper_frame += 1
                elif bmode == "status" and h_label == "ALERT":
                    # Smooth pulsing red alert border (black -> dark-red -> red -> lt-red!)
                    pulse_col = (0, 2, 10, 2)[(pulse_frame // 8) % 4]
                    c64.send_chunks([chunk_mem_write(0xD020, bytes([pulse_col]))])
                    pulse_frame += 1

                if args.dry_run:
                    break
                active_anim = (bmode == "copper") or (bmode == "status" and h_label == "ALERT")
                target_dt = copper_dt if active_anim else 0.05
                rem = target_dt - (time.monotonic() - t_tick)
                if rem > 0:
                    time.sleep(rem)
        except KeyboardInterrupt:
            print("\n[dashboard] Stopped.")
        finally:
            c64.disable_input()


if __name__ == "__main__":
    main()
