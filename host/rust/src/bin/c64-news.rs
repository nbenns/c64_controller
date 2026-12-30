//! Rust equivalent of `host/python/news_feed.py` — live conflict & world news RSS terminal.
//! Uses `curl` (zero crates.io deps, full TLS) to poll BBC, UN, Al Jazeera, and NYT RSS feeds.

use std::process::Command;
use std::time::{Duration, Instant};

use c64_host::hires::FontCanvas;
use c64_host::{has_flag, parse_flag_value, C64Session, C64_JOY_FIRE, C64_JOY_LEFT, C64_JOY_RIGHT};

const FEEDS: [(&str, &str, u8); 4] = [
    ("BBC", "https://feeds.bbci.co.uk/news/world/rss.xml", 7),
    ("UN", "https://news.un.org/feed/subscribe/en/news/topic/peace-and-security/feed/rss.xml", 14),
    ("AJZ", "https://www.aljazeera.com/xml/rss/all.xml", 8),
    ("NYT", "https://rss.nytimes.com/services/xml/rss/nyt/World.xml", 3),
];

const WAR_KEYWORDS: [&str; 26] = [
    "war", "strike", "missile", "drone", "military", "truce", "ceasefire", "combat",
    "army", "troops", "attack", "conflict", "shelling", "nato", "defense", "defence",
    "hostage", "prisoner", "pow", "exchange", "frontline", "invasion", "bomb", "airstrike",
    "soldier", "security council",
];

#[derive(Clone)]
struct Item { source: String, color: u8, title: String }

fn clean(s: &str) -> String {
    s.replace("<![CDATA[", "").replace("]]>", "")
        .replace("&amp;", "&").replace("&quot;", "\"").replace("&#39;", "'")
        .replace("&apos;", "'").replace("&lt;", "<").replace("&gt;", ">")
        .replace(['\u{2018}', '\u{2019}'], "'").replace(['\u{201c}', '\u{201d}'], "\"")
        .split_whitespace().collect::<Vec<_>>().join(" ")
}

fn parse_rss(xml: &str, src: &str, color: u8) -> Vec<Item> {
    let mut out = Vec::new();
    for chunk in xml.split("<item").skip(1) {
        if let Some(ts) = chunk.find("<title>") {
            let after = &chunk[ts + 7..];
            if let Some(te) = after.find("</title>") {
                let t = clean(&after[..te]);
                if !t.is_empty() {
                    out.push(Item { source: src.into(), color, title: t });
                }
            }
        }
    }
    out
}

fn matches_kw(title: &str, kws: &[String]) -> bool {
    let low = title.to_lowercase();
    kws.iter().any(|k| {
        if k.len() <= 4 {
            low.split(|c: char| !c.is_ascii_alphanumeric()).any(|w| w == k)
        } else {
            low.contains(k.as_str())
        }
    })
}

fn fetch_all() -> Vec<Item> {
    let mut all = Vec::new();
    for (name, url, col) in FEEDS {
        if let Ok(o) = Command::new("curl").args(["-fsSL", "--max-time", "6", url]).output() {
            if o.status.success() {
                let xml = String::from_utf8_lossy(&o.stdout);
                all.extend(parse_rss(&xml, name, col));
            }
        }
    }
    all
}

fn wrap_39(s: &str) -> (String, String) {
    let mut l1 = String::new();
    let mut l2 = String::new();
    for w in s.split_whitespace() {
        if l1.is_empty() || l1.len() + 1 + w.len() <= 39 {
            if !l1.is_empty() { l1.push(' '); }
            l1.push_str(w);
        } else if l2.is_empty() || l2.len() + 1 + w.len() <= 39 {
            if !l2.is_empty() { l2.push(' '); }
            l2.push_str(w);
        } else {
            break;
        }
    }
    (l1, l2)
}

fn render_page(cv: &mut FontCanvas, items: &[Item], page: usize, filter_lbl: &str) -> usize {
    let total = (items.len().max(1) + 4) / 5;
    let pg = page % total;
    for r in 0..25 { cv.put_text(0, r, &" ".repeat(40), None); }
    cv.set_color_rect(0, 0, 39, 0, 0x3);
    cv.set_color_rect(0, 1, 39, 1, 0xC);
    cv.put_text(0, 0, &format!("CONFLICT FEED ({filter_lbl})"), Some(40));
    cv.put_text(0, 1, &"~".repeat(40), None);
    let start = pg * 5;
    let slice = &items[start.min(items.len())..(start + 5).min(items.len())];
    for (idx, it) in slice.iter().enumerate() {
        let r0 = 2 + idx * 4;
        cv.set_color_rect(0, r0, 39, r0, it.color);
        cv.put_text(0, r0, &format!("[{}]", it.source), Some(40));
        let (l1, l2) = wrap_39(&it.title);
        cv.set_color_rect(0, r0 + 1, 39, r0 + 2, 0x1);
        cv.put_text(1, r0 + 1, &l1, Some(39));
        cv.put_text(1, r0 + 2, &l2, Some(39));
        cv.set_color_rect(0, r0 + 3, 39, r0 + 3, 0xB);
        cv.put_text(0, r0 + 3, &"-".repeat(40), None);
    }
    cv.set_color_rect(0, 22, 39, 22, 0xC);
    cv.put_text(0, 22, &"~".repeat(40), None);
    cv.set_color_rect(0, 23, 39, 23, 0xD);
    cv.put_text(0, 23, &format!("PG {}/{}  {} ITEMS  MANUAL", pg + 1, total, items.len()), Some(40));
    cv.set_color_rect(0, 24, 39, 24, 0xC);
    cv.put_text(0, 24, "N/P:PAGE  F:FILTER  R:REFRESH  FIRE:NEXT", Some(40));
    total
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "192.168.1.64".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let page_sec: f64 = parse_flag_value(&args, "--page-seconds").and_then(|v| v.parse().ok()).unwrap_or(0.0);
    let filt = parse_flag_value(&args, "--filter").unwrap_or_else(|| "war".into());
    let mut war_mode = filt.to_lowercase() != "all";
    let custom: Vec<String> = if filt == "war" || filt == "all" { Vec::new() } else { filt.split(',').map(|s| s.trim().to_lowercase()).collect() };
    let war_kws: Vec<String> = WAR_KEYWORDS.iter().map(|s| s.to_string()).collect();

    let mut raw = if dry_run {
        vec![Item { source: "BBC".into(), color: 7, title: "Sample drone strike headline for dry-run".into() }]
    } else {
        fetch_all()
    };
    let get_shown = |all: &[Item], wm: bool| -> (Vec<Item>, &'static str) {
        if !custom.is_empty() { (all.iter().filter(|i| matches_kw(&i.title, &custom)).cloned().collect(), "CUSTOM") }
        else if wm { (all.iter().filter(|i| matches_kw(&i.title, &war_kws)).cloned().collect(), "WAR") }
        else { (all.to_vec(), "ALL") }
    };

    let mut cv = FontCanvas::new();
    let mut page = 0usize;
    let mut bank = 0usize;
    let (shown, lbl) = get_shown(&raw, war_mode);
    let mut total_pages = render_page(&mut cv, &shown, page, lbl);
    println!("[c64-news] Loaded {} items ({} matching {lbl}).", raw.len(), shown.len());

    let mut session = C64Session::connect(&host, port, 6400, dry_run, true).unwrap().with_ntsc(ntsc);
    session.enable_input(&host, port, 4);
    session.send_bitmap(&cv.to_frame(), bank, true, true);
    if dry_run { session.disable_input(); return; }

    let mut prev_joy = 0u8;
    let mut prev_keys = [0u8; 8];
    let mut last_pg = Instant::now();
    let mut last_rf = Instant::now();
    loop {
        let mut changed = false;
        if let Some(st) = session.poll_input() {
            let joy = st.joy2 | st.joy1;
            if ((joy & (C64_JOY_FIRE | C64_JOY_RIGHT)) != 0 && (prev_joy & (C64_JOY_FIRE | C64_JOY_RIGHT)) == 0)
                || (st.keys[4] & 0x80 != 0 && prev_keys[4] & 0x80 == 0)
            {
                page = (page + 1) % total_pages; changed = true;
            } else if (joy & C64_JOY_LEFT != 0 && prev_joy & C64_JOY_LEFT == 0)
                || (st.keys[5] & 0x02 != 0 && prev_keys[5] & 0x02 == 0)
            {
                page = (page + total_pages - 1) % total_pages; changed = true;
            } else if st.keys[2] & 0x20 != 0 && prev_keys[2] & 0x20 == 0 {
                war_mode = !war_mode; page = 0; changed = true;
            } else if st.keys[2] & 0x02 != 0 && prev_keys[2] & 0x02 == 0 {
                raw = fetch_all(); page = 0; last_rf = Instant::now(); changed = true;
            }
            prev_joy = joy;
            prev_keys = st.keys;
        }
        if last_rf.elapsed() >= Duration::from_secs(300) {
            raw = fetch_all(); last_rf = Instant::now(); changed = true;
        }
        if page_sec > 0.0 && last_pg.elapsed().as_secs_f64() >= page_sec {
            page = (page + 1) % total_pages; last_pg = Instant::now(); changed = true;
        }
        if changed {
            bank ^= 1;
            let (sh, lb) = get_shown(&raw, war_mode);
            total_pages = render_page(&mut cv, &sh, page, lb);
            session.send_bitmap(&cv.to_frame(), bank, false, true);
            last_pg = Instant::now();
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}
