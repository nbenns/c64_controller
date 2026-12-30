#!/usr/bin/env python3
"""C64 Live Conflict & World News Feed Terminal (zero extra deps, public RSS).

Polls public RSS feeds from BBC World, UN Peace & Security, Al Jazeera, and NYT World,
filters for conflict/war-related headlines (toggleable to ALL world news), and renders
crisp 5-item paginated cards on the C64 in 320x200 hires using minimal cell diffs.

Controls on C64 (via INPUT_STATE 0xB6):
  N / Joy Right / Fire : next page
  P / Joy Left         : previous page
  F                    : toggle WAR vs ALL world news filter
  R                    : force-refresh RSS feeds

Usage:
    python3 -m host.python.news_feed --host <C64_IP> --ntsc
    python3 -m host.python.news_feed --host <C64_IP> --ntsc --filter all
    python3 -m host.python.news_feed --test
"""

import argparse
import datetime
import email.utils
import html
import os
import re
import sys
import textwrap
import time
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

# Allow direct script execution (`python3 host/python/news_feed.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from host.python.bitmap import build_bitmap_packets
from host.python.client import C64Session
from host.python.dashboard import DashboardCanvas
from host.python.protocol import JOY_FIRE, JOY_LEFT, JOY_RIGHT, MAX_UCI_PACKET_BYTES, chunk_mem_write

FEEDS: tuple[tuple[str, str, int], ...] = (
    ("BBC", "https://feeds.bbci.co.uk/news/world/rss.xml", 7),                                         # yellow
    ("UN", "https://news.un.org/feed/subscribe/en/news/topic/peace-and-security/feed/rss.xml", 14),    # lt-blue
    ("AJZ", "https://www.aljazeera.com/xml/rss/all.xml", 8),                                           # orange
    ("NYT", "https://rss.nytimes.com/services/xml/rss/nyt/World.xml", 3),                              # cyan
)

DEFAULT_KEYWORDS: tuple[str, ...] = (
    "war", "strike", "strikes", "missile", "missiles", "drone", "drones",
    "military", "truce", "ceasefire", "combat", "army", "troops", "attack",
    "conflict", "shelling", "nato", "defense", "defence", "hostage",
    "prisoner", "pow", "exchange", "frontline", "invasion", "weapon", "bomb",
    "airstrike", "fighter", "navy", "artillery", "rebel", "militia", "coup",
    "security council", "peacekeep", "sanction", "escalat", "soldier",
)

ITEMS_PER_PAGE = 5


@dataclass(frozen=True)
class NewsItem:
    source: str
    color: int
    title: str
    pub_ts: float


def _clean_text(raw: str) -> str:
    txt = html.unescape(raw or "")
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = (
        txt.replace("\u2018", "'").replace("\u2019", "'")
        .replace("\u201c", '"').replace("\u201d", '"')
        .replace("\u2013", "-").replace("\u2014", "-")
    )
    return " ".join(txt.split())


def parse_rss_xml(xml_bytes: bytes, source: str, color: int) -> list[NewsItem]:
    """Parse standard RSS 2.0 XML bytes into sorted NewsItem objects."""
    root = ET.fromstring(xml_bytes)
    items: list[NewsItem] = []
    for elem in root.iter("item"):
        title = _clean_text(elem.findtext("title") or "")
        if not title:
            continue
        pub_raw = elem.findtext("pubDate") or ""
        try:
            pub_ts = email.utils.parsedate_to_datetime(pub_raw).timestamp()
        except Exception:
            pub_ts = 0.0
        items.append(NewsItem(source=source, color=color, title=title, pub_ts=pub_ts))
    return items


def filter_items(items: list[NewsItem], keywords: tuple[str, ...] | None) -> list[NewsItem]:
    if not keywords:
        return items
    kws = tuple(k.lower() for k in keywords if k.strip())
    if not kws:
        return items
    out: list[NewsItem] = []
    for it in items:
        low = it.title.lower()
        # Use word-boundary match for short tokens like "war" or "pow" so "award" doesn't match!
        matched = any(
            (re.search(rf"\b{re.escape(k)}\b", low) is not None) if len(k) <= 4 else (k in low)
            for k in kws
        )
        if matched:
            out.append(it)
    return out


def fetch_all_feeds(timeout: float = 6.0) -> list[NewsItem]:
    all_items: list[NewsItem] = []
    seen: set[str] = set()
    for source, url, color in FEEDS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "c64-news-feed/1.0"})
            xml_bytes = urllib.request.urlopen(req, timeout=timeout).read()
            for it in parse_rss_xml(xml_bytes, source, color):
                key = it.title.lower()[:60]
                if key not in seen:
                    seen.add(key)
                    all_items.append(it)
        except Exception:
            continue
    all_items.sort(key=lambda x: x.pub_ts, reverse=True)
    return all_items


def _age_label(pub_ts: float, now_ts: float) -> str:
    if pub_ts <= 0:
        return "   "
    mins = max(0, int((now_ts - pub_ts) // 60))
    if mins < 60:
        return f"{mins:2d}M"
    hrs = mins // 60
    if hrs < 48:
        return f"{hrs:2d}H"
    return f"{hrs // 24:2d}D"


def render_page(cv: DashboardCanvas, items: list[NewsItem], page: int, filter_label: str, updated_utc: str) -> int:
    """Render one 5-headline page onto the 40x25 hires DashboardCanvas. Returns total pages."""
    total_pages = max(1, (len(items) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = page % total_pages
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ts = now_utc.timestamp()

    # Clear text area
    for r in range(25):
        cv.put_text(0, r, " " * 40)

    cv.set_color_rect(0, 0, 39, 0, 0x3)  # cyan header
    cv.set_color_rect(0, 1, 39, 1, 0xC)
    cv.put_text(0, 0, f"CONFLICT FEED ({filter_label})", max_w=29)
    cv.put_text(30, 0, now_utc.strftime("%H:%M UTC"), max_w=10)
    cv.put_text(0, 1, "~" * 40)

    slice_items = items[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]
    if not slice_items:
        cv.set_color_rect(0, 10, 39, 11, 0x7)
        cv.put_text(4, 10, "NO MATCHING ITEMS", max_w=32)
        cv.put_text(4, 11, "PRESS F FOR ALL NEWS", max_w=32)
    else:
        for idx, it in enumerate(slice_items):
            r0 = 2 + idx * 4
            # Source tag + age badge (color-coded by publisher)
            cv.set_color_rect(0, r0, 39, r0, it.color)
            age = _age_label(it.pub_ts, now_ts)
            cv.put_text(0, r0, f"[{it.source}] {age}", max_w=40)
            # Crisp 2-line white headline wrap
            wrapped = textwrap.wrap(it.title, width=39)[:2]
            cv.set_color_rect(0, r0 + 1, 39, r0 + 2, 0x1)
            cv.put_text(1, r0 + 1, wrapped[0] if len(wrapped) > 0 else "", max_w=39)
            cv.put_text(1, r0 + 2, wrapped[1] if len(wrapped) > 1 else "", max_w=39)
            # Thin divider row
            cv.set_color_rect(0, r0 + 3, 39, r0 + 3, 0xB)
            cv.put_text(0, r0 + 3, "-" * 40)

    cv.set_color_rect(0, 22, 39, 22, 0xC)
    cv.put_text(0, 22, "~" * 40)
    cv.set_color_rect(0, 23, 39, 23, 0xD)
    cv.put_text(0, 23, f"PG {page + 1}/{total_pages}  {len(items):3d} ITEMS  UPD {updated_utc}", max_w=40)
    cv.set_color_rect(0, 24, 39, 24, 0xC)
    cv.put_text(0, 24, "N/P:PAGE  F:FILTER  R:REFRESH  FIRE:NEXT", max_w=40)
    return total_pages


def run_self_tests() -> None:
    print("[news-test] Verifying RSS parsing, keyword filter, pagination & hires diffs...")
    sample = b"""<?xml version="1.0"?><rss><channel>
      <item><title>Major drone strike reported near border; award ceremony postponed</title><pubDate>Tue, 29 Dec 2026 12:00:00 GMT</pubDate></item>
      <item><title>Local team wins annual award for science fair</title><pubDate>Tue, 29 Dec 2026 11:00:00 GMT</pubDate></item>
      <item><title>UN Security Council convenes on ceasefire talks</title><pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate></item>
    </channel></rss>"""
    parsed = parse_rss_xml(sample, "BBC", 7)
    assert len(parsed) == 3
    war_only = filter_items(parsed, DEFAULT_KEYWORDS)
    assert len(war_only) == 2, f"expected 2 conflict items (not 'award'), got {len(war_only)}"
    cv = DashboardCanvas()
    tp = render_page(cv, war_only, 0, "WAR", "12:00Z")
    assert tp == 1
    bmp = cv.to_bitmap_frame()
    assert bmp.mode == "hires" and len(bmp.bitmap) == 8000 and len(bmp.screen) == 1000
    pkts, _ = build_bitmap_packets(bmp, bank_idx=0, start_seq=0, clear_overlays=True)
    assert pkts and all(len(p) <= MAX_UCI_PACKET_BYTES for p in pkts)
    print(f"[news-test] Parsed 3 -> filtered 2 war items, {len(pkts)} packets: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 Live Conflict & World News Feed Terminal")
    parser.add_argument("--host", default="192.168.1.64", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC timing")
    parser.add_argument("--filter", default="war", help="'war' (default), 'all', or comma-separated keywords")
    parser.add_argument("--page-seconds", type=float, default=0.0, help="Auto-advance interval per page (0 = manual only)")
    parser.add_argument("--refresh-seconds", type=float, default=300.0, help="RSS refresh interval")
    parser.add_argument("--dry-run", action="store_true", help="Render offline sample without UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    war_mode = args.filter.strip().lower() != "all"
    custom_kws = None if args.filter.strip().lower() in ("war", "all") else tuple(k.strip() for k in args.filter.split(",") if k.strip())

    def current_items(raw: list[NewsItem]) -> tuple[list[NewsItem], str]:
        if custom_kws:
            return filter_items(raw, custom_kws), "CUSTOM"
        if war_mode:
            return filter_items(raw, DEFAULT_KEYWORDS), "WAR"
        return raw, "ALL"

    if args.dry_run:
        raw_items = [NewsItem("BBC", 7, "Sample headline for offline dry-run verification", time.time())]
    else:
        print("[news] Fetching public RSS feeds (BBC, UN, Al Jazeera, NYT)...")
        raw_items = fetch_all_feeds()
    updated_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%MZ")
    shown, label = current_items(raw_items)
    print(f"[news] Loaded {len(raw_items)} total items ({len(shown)} matching {label}).")

    cv = DashboardCanvas()
    page = 0
    total_pages = render_page(cv, shown, page, label, updated_utc)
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

        print(f"[news] Live on {args.host}:{args.port} (N/P/Fire=page, F=filter, R=refresh, Ctrl+C=quit)")
        last_page_ts = time.monotonic()
        last_refresh_ts = time.monotonic()
        prev_keys = b"\x00" * 8
        prev_joy = 0

        cur_bank = 0

        def push_page() -> None:
            nonlocal total_pages, cur_bank
            cur_bank ^= 1
            s, lbl = current_items(raw_items)
            total_pages = render_page(cv, s, page, lbl, updated_utc)
            p_list, nseq = build_bitmap_packets(cv.to_bitmap_frame(), bank_idx=cur_bank, start_seq=c64.seq, clear_overlays=False)
            for idx2, p2 in enumerate(p_list):
                is_l = idx2 == len(p_list) - 1
                for r2 in range(2 if (is_l and not args.dry_run) else 1):
                    c64._emit(p2)
                    if not args.dry_run and r2 < 1:
                        time.sleep(0.025)
                if not is_l and not args.dry_run:
                    time.sleep(max(0.015, len(p2) * 0.00010))
            c64.seq = nseq
            cv.mark_all_sent()

        try:
            while True:
                if args.dry_run:
                    break
                now = time.monotonic()
                st = c64.poll_input()
                changed = False
                if st is not None:
                    joy = st.joy2 | st.joy1
                    if ((joy & (JOY_FIRE | JOY_RIGHT)) and not (prev_joy & (JOY_FIRE | JOY_RIGHT))) or (
                        (st.keys[4] & 0x80) and not (prev_keys[4] & 0x80)  # N
                    ):
                        page = (page + 1) % total_pages
                        changed = True
                    elif ((joy & JOY_LEFT) and not (prev_joy & JOY_LEFT)) or (
                        (st.keys[5] & 0x02) and not (prev_keys[5] & 0x02)  # P
                    ):
                        page = (page - 1) % total_pages
                        changed = True
                    elif (st.keys[2] & 0x20) and not (prev_keys[2] & 0x20):  # F
                        war_mode = not war_mode
                        page = 0
                        changed = True
                    elif (st.keys[2] & 0x02) and not (prev_keys[2] & 0x02):  # R
                        raw_items = fetch_all_feeds()
                        updated_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%MZ")
                        page = 0
                        changed = True
                        last_refresh_ts = now
                    prev_joy = joy
                    prev_keys = st.keys

                if now - last_refresh_ts >= args.refresh_seconds:
                    raw_items = fetch_all_feeds()
                    updated_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%MZ")
                    last_refresh_ts = now
                    changed = True

                if args.page_seconds > 0 and now - last_page_ts >= args.page_seconds:
                    page = (page + 1) % total_pages
                    last_page_ts = now
                    changed = True

                if changed:
                    push_page()
                    last_page_ts = now

                time.sleep(0.05)
        except KeyboardInterrupt:
            print("\n[news] Stopped.")
        finally:
            c64.disable_input()


if __name__ == "__main__":
    main()
