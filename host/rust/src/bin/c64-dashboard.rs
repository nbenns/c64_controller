//! Rust equivalent of `host/python/dashboard.py` — live Desk Companion hardware dashboard.

use std::process::Command;
use std::time::{Duration, Instant};

use c64_host::hires::{bar_glyphs, sparkline_glyphs, FontCanvas};
use c64_host::{has_flag, parse_flag_value, C64RasterEntry, C64Session, PacketWriter, C64_JOY_FIRE};

fn read_cpu_sample() -> Option<(u64, u64)> {
    let s = std::fs::read_to_string("/proc/stat").ok()?;
    let nums: Vec<u64> = s.lines().next()?.split_whitespace().skip(1).filter_map(|v| v.parse().ok()).collect();
    if nums.len() < 4 { return None; }
    let idle = nums[3] + nums.get(4).copied().unwrap_or(0);
    Some((idle, nums.iter().sum()))
}

fn read_mem() -> (f64, f64, f64, f64) {
    let s = std::fs::read_to_string("/proc/meminfo").unwrap_or_default();
    let get = |k: &str| -> f64 {
        s.lines().find(|l| l.starts_with(k))
            .and_then(|l| l.split_whitespace().nth(1))
            .and_then(|v| v.parse::<f64>().ok()).unwrap_or(0.0)
    };
    let tot = (get("MemTotal:") / 1_048_576.0).max(0.1);
    let avail = get("MemAvailable:") / 1_048_576.0;
    let used = (tot - avail).max(0.0);
    let sw_tot = get("SwapTotal:");
    let sw_pct = if sw_tot > 0.0 { (sw_tot - get("SwapFree:")) * 100.0 / sw_tot } else { 0.0 };
    (used, tot, used * 100.0 / tot, sw_pct)
}

fn read_temp() -> Option<f64> {
    let mut best: Option<f64> = None;
    for e in std::fs::read_dir("/sys/class/thermal").ok()?.flatten() {
        let name = e.file_name().to_string_lossy().to_string();
        if !name.starts_with("thermal_zone") { continue; }
        if let Ok(raw) = std::fs::read_to_string(e.path().join("temp")) {
            if let Ok(v) = raw.trim().parse::<f64>() {
                let c = v / 1000.0;
                if (10.0..=120.0).contains(&c) { best = Some(best.map_or(c, |b| b.max(c))); }
            }
        }
    }
    best
}

fn read_uptime() -> String {
    let s = std::fs::read_to_string("/proc/uptime").unwrap_or_default();
    let secs = s.split_whitespace().next().and_then(|v| v.parse::<f64>().ok()).unwrap_or(0.0) as u64;
    let (d, rem) = (secs / 86400, secs % 86400);
    let (h, m) = (rem / 3600, (rem % 3600) / 60);
    if d > 0 { format!("{d}D {h:02}H") } else { format!("{h:02}H{m:02}M") }
}

fn read_net_bytes() -> (u64, u64) {
    let s = std::fs::read_to_string("/proc/net/dev").unwrap_or_default();
    let (mut rx, mut tx) = (0u64, 0u64);
    for line in s.lines().skip(2) {
        if let Some((iface, rest)) = line.split_once(':') {
            if iface.trim() == "lo" { continue; }
            let cols: Vec<u64> = rest.split_whitespace().filter_map(|v| v.parse().ok()).collect();
            if cols.len() >= 9 { rx += cols[0]; tx += cols[8]; }
        }
    }
    (rx, tx)
}

fn read_hostname() -> String {
    std::fs::read_to_string("/etc/hostname").unwrap_or_else(|_| "HOST".into()).trim().split('.').next().unwrap_or("HOST").to_uppercase()
}

fn read_git() -> (String, String, String, String) {
    let st = Command::new("git").args(["status", "-sb"]).output().map(|o| String::from_utf8_lossy(&o.stdout).to_string()).unwrap_or_default();
    let lines: Vec<&str> = st.lines().collect();
    let branch = lines.first().unwrap_or(&"").trim_start_matches("## ").split("...").next().unwrap_or("?").to_string();
    let state = if lines.len() > 1 { "DIRTY" } else { "CLEAN" }.to_string();
    let sha = Command::new("git").args(["rev-parse", "--short", "HEAD"]).output().map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_else(|_| "-------".into());
    let remote = Command::new("git").args(["remote", "get-url", "origin"]).output().map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default();
    (branch, state, sha, remote)
}

fn read_containers() -> Option<usize> {
    for tool in ["docker", "podman"] {
        if let Ok(o) = Command::new(tool).args(["ps", "-q"]).output() {
            if o.status.success() {
                let txt = String::from_utf8_lossy(&o.stdout);
                return Some(txt.lines().filter(|l| !l.trim().is_empty()).count());
            }
        }
    }
    None
}

fn read_gpu() -> Option<(f64, Option<f64>)> {
    if let Ok(o) = Command::new("nvidia-smi").args(["--query-gpu=utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"]).output() {
        if o.status.success() {
            let line = String::from_utf8_lossy(&o.stdout);
            let mut p = line.trim().split(',');
            if let (Some(u), Some(t)) = (p.next(), p.next()) {
                if let Ok(uv) = u.trim().parse::<f64>() {
                    return Some((uv, t.trim().parse::<f64>().ok()));
                }
            }
        }
    }
    if let Ok(rd) = std::fs::read_dir("/sys/class/drm") {
        for e in rd.flatten() {
            let p = e.path().join("device/gpu_busy_percent");
            if let Ok(raw) = std::fs::read_to_string(p) {
                if let Ok(v) = raw.trim().parse::<f64>() { return Some((v, None)); }
            }
        }
    }
    None
}

fn parse_github_repo(url: &str) -> String {
    let s = url.trim().trim_end_matches(".git");
    if let Some(pos) = s.find("github.com") {
        let tail = s[pos + "github.com".len()..].trim_start_matches(['/', ':']);
        let parts: Vec<&str> = tail.split('/').collect();
        if parts.len() >= 2 { return format!("{}/{}", parts[0], parts[1]); }
    }
    String::new()
}

fn fetch_ci_status(repo: &str) -> String {
    if repo.is_empty() { return "N/A".into(); }
    if let Ok(o) = Command::new("gh").args(["run", "list", "--repo", repo, "--limit", "1", "--json", "status,conclusion"]).output() {
        if o.status.success() {
            let txt = String::from_utf8_lossy(&o.stdout);
            if txt.contains("in_progress") || txt.contains("queued") { return "RUN".into(); }
            if txt.contains("\"success\"") { return "PASS".into(); }
            if txt.contains("\"failure\"") { return "FAIL".into(); }
            return "NONE".into();
        }
    }
    let url = format!("https://api.github.com/repos/{repo}/actions/runs?per_page=1");
    if let Ok(o) = Command::new("curl").args(["-fsSL", "--max-time", "4", "-H", "Accept: application/vnd.github+json", &url]).output() {
        if o.status.success() {
            let txt = String::from_utf8_lossy(&o.stdout);
            if txt.contains("\"workflow_runs\": []") { return "NONE".into(); }
            if txt.contains("\"status\": \"in_progress\"") || txt.contains("\"status\": \"queued\"") { return "RUN".into(); }
            if txt.contains("\"conclusion\": \"success\"") { return "PASS".into(); }
            if txt.contains("\"conclusion\": \"failure\"") { return "FAIL".into(); }
        }
    }
    "OFF".into()
}

fn health_state(cpu: f64, mem: f64, temp: Option<f64>, ci: &str) -> (&'static str, u8) {
    if cpu >= 90.0 || mem >= 92.0 || temp.unwrap_or(0.0) >= 85.0 || ci == "FAIL" {
        ("ALERT", 2)
    } else if cpu >= 75.0 || mem >= 85.0 || temp.unwrap_or(0.0) >= 75.0 || ci == "RUN" {
        ("WARN", 7)
    } else {
        ("OK", 5)
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "192.168.1.64".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let no_ci = has_flag(&args, "--no-ci");
    let no_alerts = has_flag(&args, "--no-alerts");
    let no_voice = has_flag(&args, "--no-voice");
    let repo_arg = parse_flag_value(&args, "--repo");
    let city = parse_flag_value(&args, "--city").unwrap_or_else(|| "WEATHER".into());
    let border_modes = ["black", "status", "copper"];
    let mut b_idx = border_modes.iter().position(|&m| Some(m) == parse_flag_value(&args, "--border").as_deref()).unwrap_or(0);
    let hz = if ntsc { 60 } else { 50 };

    let hostname = read_hostname();
    let lan_ip = C64Session::local_ip_for(&host, port);
    let mut cv = FontCanvas::new();
    cv.set_color_rect(0, 0, 39, 0, 0x3);
    cv.set_color_rect(0, 1, 39, 1, 0xC);
    cv.put_text(1, 0, &format!("{hostname} OPS"), None);
    cv.put_text(0, 1, &"~".repeat(40), None);
    cv.draw_box(0, 2, 19, 8, "CPU", 0x3);
    cv.draw_box(20, 2, 39, 8, "MEMORY", 0x7);
    cv.draw_box(0, 9, 19, 15, "SYSTEM", 0xD);
    cv.draw_box(20, 9, 39, 15, "NETWORK", 0xE);
    cv.draw_box(0, 16, 19, 22, &city.to_uppercase().chars().take(12).collect::<String>(), 0x8);
    cv.draw_box(20, 16, 39, 22, "GIT", 0x4);
    cv.set_color_rect(0, 23, 39, 23, 0xC);
    cv.set_color_rect(0, 24, 39, 24, 0x5);
    cv.put_text(0, 23, &"~".repeat(40), None);
    cv.put_text(1, 24, "C64 DESK MONITOR  [B/FIRE:BORDER]", None);

    let mut session = C64Session::connect(&host, port, 6400, dry_run, true).unwrap().with_ntsc(ntsc);
    session.enable_input(&host, port, 4);
    session.send_bitmap(&cv.to_frame(), 0, true, true);
    cv.mark_all_sent();

    let mut prev_cpu = read_cpu_sample();
    let mut prev_net = (read_net_bytes(), Instant::now());
    let mut cpu_hist = vec![0.0f64; 72];
    let mut net_hist = vec![0.0f64; 72];
    let mut buf = [0u8; 512];
    let mut prev_btn = false;
    let mut prev_health = "OK";
    let mut prev_ci = String::from("N/A");
    let mut ci_status = String::from("N/A");
    let mut next_metrics = Instant::now();
    let mut next_ci = Instant::now();
    let mut copper_f = 0usize;
    let mut pulse_f = 0usize;
    let mut h_label = "OK";
    let mut h_col;

    println!("[c64-dashboard] Live on {host}:{port} (1 Hz diffs, 50/60 Hz copper/alert; B/Fire=border)");
    loop {
        let tick = Instant::now();
        if let Some(st) = session.poll_input() {
            let btn = (st.joy2 | st.joy1) & C64_JOY_FIRE != 0 || st.keys[3] & 0x10 != 0;
            if btn && !prev_btn {
                b_idx = (b_idx + 1) % border_modes.len();
                session.clear_raster();
                next_metrics = Instant::now();
            }
            prev_btn = btn;
            if st.keys[2] & 0x02 != 0 {
                next_metrics = Instant::now();
                next_ci = Instant::now();
            }
        }
        let bmode = border_modes[b_idx];
        if tick >= next_metrics {
            next_metrics = tick + Duration::from_secs(1);
            let cpu = match (prev_cpu, read_cpu_sample()) {
                (Some((pi, pt)), Some((i, t))) if t > pt => { prev_cpu = Some((i, t)); ((t - pt).saturating_sub(i.saturating_sub(pi)) as f64 * 100.0 / (t - pt) as f64).clamp(0.0, 100.0) }
                (_, cur) => { prev_cpu = cur; 0.0 }
            };
            cpu_hist.push(cpu); if cpu_hist.len() > 72 { cpu_hist.remove(0); }
            let (rx_now, tx_now) = read_net_bytes();
            let dt = prev_net.1.elapsed().as_secs_f64().max(0.05);
            let rx_k = rx_now.saturating_sub(prev_net.0.0) as f64 / 1024.0 / dt;
            let tx_k = tx_now.saturating_sub(prev_net.0.1) as f64 / 1024.0 / dt;
            prev_net = ((rx_now, tx_now), Instant::now());
            net_hist.push(rx_k + tx_k); if net_hist.len() > 72 { net_hist.remove(0); }
            let (used_g, tot_g, mem_p, sw_p) = read_mem();
            let temp = read_temp();
            let gpu = read_gpu();
            let ctrs = read_containers();
            let (br, st_s, sha, remote) = read_git();
            if !no_ci && !dry_run && tick >= next_ci {
                next_ci = tick + Duration::from_secs(60);
                let repo = repo_arg.clone().unwrap_or_else(|| parse_github_repo(&remote));
                ci_status = fetch_ci_status(&repo);
            }
            (h_label, h_col) = health_state(cpu, mem_p, temp, &ci_status);
            let pk_cpu = cpu_hist.iter().cloned().fold(0.0f64, f64::max);
            let pk_net = net_hist.iter().cloned().fold(50.0f64, f64::max);

            let gpu_s = match gpu { Some((u, Some(t))) => format!("GPU {u:3.0}% {t:2.0}C"), Some((u, None)) => format!("GPU {u:3.0}%"), None => "GPU N/A".into() };
            cv.put_text(2, 3, &format!("LOAD {cpu:5.1}%"), Some(16));
            cv.put_glyphs(2, 4, &bar_glyphs(cpu, 16));
            cv.put_text(2, 5, "HISTORY 72S", Some(16));
            cv.put_glyphs(2, 6, &sparkline_glyphs(&cpu_hist, 100.0, 16));
            cv.put_text(2, 7, &format!("PK {pk_cpu:3.0}% {gpu_s}"), Some(16));
            cv.put_text(22, 3, &format!("USED {mem_p:5.1}%"), Some(16));
            cv.put_glyphs(22, 4, &bar_glyphs(mem_p, 16));
            cv.put_text(22, 5, &format!("{used_g:4.1}/{tot_g:4.1} GB"), Some(16));
            cv.put_text(22, 6, &format!("SWAP {sw_p:5.1}%"), Some(16));
            cv.put_glyphs(22, 7, &bar_glyphs(sw_p, 16));
            let ct_s = ctrs.map_or("--".into(), |n| format!("{n:02}"));
            cv.put_text(2, 11, &format!("UP {:6} CT:{ct_s}", read_uptime()), Some(16));
            cv.put_text(2, 12, &temp.map_or("TMP N/A".into(), |t| format!("TMP {t:4.1}C")), Some(16));
            cv.put_text(22, 10, &format!("IP {}.{}.{}.{}", lan_ip[0], lan_ip[1], lan_ip[2], lan_ip[3]), Some(16));
            cv.put_text(22, 11, &format!("RX {rx_k:6.1} KB/S"), Some(16));
            cv.put_text(22, 12, &format!("TX {tx_k:6.1} KB/S"), Some(16));
            cv.put_glyphs(22, 13, &sparkline_glyphs(&net_hist, pk_net, 16));
            cv.put_text(22, 14, &format!("PK {pk_net:6.0} KB/S"), Some(16));
            cv.put_text(22, 17, &format!("BR {br}"), Some(16));
            cv.put_text(22, 18, &format!("ST {st_s}"), Some(16));
            cv.put_text(22, 19, &format!("HD {sha}"), Some(16));
            cv.put_text(22, 20, &format!("CI {ci_status:4} {}", &bmode[..3].to_uppercase()), Some(16));
            cv.put_text(22, 21, &format!("HLTH {h_label}"), Some(16));

            for (addr, data) in cv.diff_spans() {
                let seq = session.next_seq();
                if let Ok(mut w) = PacketWriter::new(&mut buf, seq) {
                    if w.mem_write(addr, &data).is_ok() {
                        let pkt = w.as_bytes().to_vec();
                        let _ = session.send_raw(&pkt);
                    }
                }
            }
            cv.mark_all_sent();

            if bmode == "status" && h_label != "ALERT" {
                let seq = session.next_seq();
                let mut w = PacketWriter::new(&mut buf, seq).unwrap();
                let _ = w.raster_list(&[]).and_then(|w| w.mem_write(0xD020, &[h_col]));
                let pkt = w.as_bytes().to_vec();
                let _ = session.send_raw(&pkt);
            } else if bmode == "black" {
                let seq = session.next_seq();
                let mut w = PacketWriter::new(&mut buf, seq).unwrap();
                let _ = w.mem_write(0xD020, &[0]);
                let pkt = w.as_bytes().to_vec();
                let _ = session.send_raw(&pkt);
            }

            if !no_alerts && !dry_run && ((ci_status == "FAIL" && prev_ci != "FAIL") || (h_label == "ALERT" && prev_health != "ALERT")) {
                if !no_voice {
                    let msg = if ci_status == "FAIL" { format!("Build failed on {br}.") } else { "System alert. High load.".into() };
                    session.speak_tts(&msg, 5500, false, 130, 42, 1.8);
                }
            }
            prev_health = h_label;
            prev_ci = ci_status.clone();
        }
        if bmode == "copper" {
            let y0 = (134.0 + 78.0 * (copper_f as f64 * 0.045).sin()) as u8;
            let splits: Vec<C64RasterEntry> = [6u8, 14, 3, 1, 3, 14, 6, 0].iter().enumerate()
                .map(|(i, &c)| C64RasterEntry { line: y0 + (i * 4) as u8, reg_lo: 0x20, val: c }).collect();
            let seq = session.next_seq();
            let mut w = PacketWriter::new(&mut buf, seq).unwrap();
            let _ = w.raster_list(&splits);
            let pkt = w.as_bytes().to_vec();
            let _ = session.send_raw(&pkt);
            copper_f += 1;
        } else if bmode == "status" && h_label == "ALERT" {
            let col = [0u8, 2, 10, 2][(pulse_f / 8) % 4];
            let seq = session.next_seq();
            let mut w = PacketWriter::new(&mut buf, seq).unwrap();
            let _ = w.mem_write(0xD020, &[col]);
            let pkt = w.as_bytes().to_vec();
            let _ = session.send_raw(&pkt);
            pulse_f += 1;
        }
        if dry_run { break; }
        let tgt = if bmode == "copper" || (bmode == "status" && h_label == "ALERT") { Duration::from_secs_f64(1.0 / hz as f64) } else { Duration::from_millis(50) };
        if let Some(rem) = tgt.checked_sub(tick.elapsed()) { std::thread::sleep(rem); }
    }
    session.disable_input();
}
