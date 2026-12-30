//! Rust equivalent of `host/python/game.py` — GRAVITY SIEGE 60 fps N-body space arcade game.

use std::time::{Duration, Instant};

use c64_host::hires::{font_8x8, pack_sprite, HiresSurface, Rng};
use c64_host::{
    has_flag, parse_flag_value, C64RasterEntry, C64Session, C64SpriteEntry, PacketWriter,
    C64_JOY_DOWN, C64_JOY_FIRE, C64_JOY_LEFT, C64_JOY_RIGHT, C64_JOY_UP, C64_SPR_FLAG_DBL_X,
    C64_SPR_FLAG_DBL_Y, SID_CLOCK_NTSC, SID_CLOCK_PAL,
};

const WELL_X: f64 = 160.0;
const WELL_Y: f64 = 104.0;
const SPR_SHIP: u8 = 0x10;
const SPR_LASER: u8 = 0x11;
const SPR_SWARM: u8 = 0x12;
const SPR_MINE: u8 = 0x13;
const SPR_EBUL: u8 = 0x14;
const SPR_EXP: u8 = 0x15;
const SPR_WELL: u8 = 0x16;
const SPR_BOSS: u8 = 0x17;

#[derive(Clone, Copy)]
enum Kind { Laser, Swarmer, Mine, EBullet, Boss, Exp }

struct Ent { x: f64, y: f64, vx: f64, vy: f64, kind: Kind, hp: i32, age: u32 }

fn build_backdrop() -> c64_host::canvas::C64BitmapFrame {
    let mut rng = Rng::new(4096);
    let mut s = HiresSurface::new(0x06);
    for _ in 0..85 {
        let sx = rng.range_i32(4, 315);
        let sy = rng.range_i32(18, 190);
        s.pset(sx, sy, true);
        s.set_cell((sx / 8) as usize, (sy / 8) as usize, if rng.next_f64() < 0.55 { 1 } else { 14 });
    }
    s.fill_ellipse(252, 62, 24, 24, false);
    s.ellipse(252, 62, 24, 24, true);
    s.ellipse(252, 62, 40, 8, true);
    s.set_cells(208, 32, 295, 95, 0x3);
    for deg in (0..360).step_by(15) {
        let r = (deg as f64).to_radians();
        s.pset((WELL_X + 34.0 * r.cos()) as i32, (WELL_Y + 26.0 * r.sin()) as i32, true);
        s.pset((WELL_X + 64.0 * r.cos()) as i32, (WELL_Y + 48.0 * r.sin()) as i32, true);
    }
    s.line(0, 9, 319, 9, true);
    s.line(0, 195, 319, 195, true);
    for c in 0..40 {
        s.set_cell(c, 0, if c < 14 { 0x7 } else if c < 23 { 0x3 } else { 0x5 });
    }
    s.to_frame()
}

fn hud_diffs(new_s: &str, old_s: &str) -> Vec<(u16, [u8; 8])> {
    let n: Vec<char> = format!("{new_s:<40}").chars().take(40).collect();
    let o: Vec<char> = format!("{old_s:<40}").chars().take(40).collect();
    (0..40).filter(|&i| n[i] != o[i]).map(|i| (0x6000 + (i * 8) as u16, font_8x8(n[i]))).collect()
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "192.168.1.64".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let mut autopilot = has_flag(&args, "--autopilot");
    let no_sound = has_flag(&args, "--no-sound");
    let hz = if ntsc { 60 } else { 50 };
    let clk = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
    let f2s = |h: f64| (h * 16_777_216.0 / clk) as u16;

    let mut session = C64Session::connect(&host, port, 6400, dry_run, true).unwrap().with_ntsc(ntsc);
    session.enable_input(&host, port, 1);
    session.send_bitmap(&build_backdrop(), 0, true, true);
    let shapes = [
        pack_sprite(&["......#...", ".....###..", "....#####.", "...###.###", ".#####.###", "##########", "####.#####", "...###.###"]),
        pack_sprite(&["..##..", ".####.", ".####.", "..##.."]),
        pack_sprite(&["....####....", "..########..", ".##..##..##.", "############", "..##.##.##..", "...#....#..."]),
        pack_sprite(&["....##....", ".#..##..#.", "..######..", "####..####", "..######..", ".#..##..#.", "....##...."]),
        pack_sprite(&["..##..", ".####.", "##..##", ".####.", "..##.."]),
        pack_sprite(&["..#..#..", ".######.", "###..###", ".######.", "..#..#.."]),
        pack_sprite(&["...####...", ".##....##.", "#..####..#", "#..####..#", ".##....##.", "...####..."]),
        pack_sprite(&["....######....", "..##########..", ".###.####.###.", "##############", ".###.####.###.", "..###....###.."]),
    ];
    let mut buf = [0u8; 512];
    for (i, sh) in shapes.iter().enumerate() {
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.mem_write(0x4400 + (i * 64) as u16, sh);
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
    }

    let (mut px, mut py) = (58.0f64, WELL_Y);
    let (mut score, mut wave, mut shield, mut lives) = (0u32, 1u32, 5i32, 3i32);
    let mut ents: Vec<Ent> = Vec::new();
    let spawn_wave = |wv: u32, list: &mut Vec<Ent>| {
        let n = (3 + wv).min(6);
        for i in 0..n {
            let a = i as f64 * std::f64::consts::TAU / n as f64;
            list.push(Ent { x: WELL_X + a.cos() * 116.0, y: WELL_Y + a.sin() * 70.0, vx: 0.0, vy: 0.0, kind: Kind::Swarmer, hp: 1, age: 0 });
        }
        let nm = (1 + wv / 2).min(3);
        for i in 0..nm {
            let a = i as f64 * std::f64::consts::TAU / nm as f64;
            list.push(Ent { x: WELL_X + a.cos() * 66.0, y: WELL_Y + a.sin() * 48.0, vx: -a.sin() * 1.1, vy: a.cos() * 0.9, kind: Kind::Mine, hp: 2, age: 0 });
        }
        if wv % 3 == 0 {
            list.push(Ent { x: 268.0, y: WELL_Y, vx: 0.0, vy: 0.8, kind: Kind::Boss, hp: 10 + wv as i32, age: 0 });
        }
    };
    spawn_wave(wave, &mut ents);
    let (mut joy2, mut joy1, mut keys) = (0u8, 0u8, [0u8; 8]);
    let mut prev_hud = String::new();
    let mut frame = 0u32;
    let mut fire_cd = 0u32;
    let mut flash = 0u32;
    let t0 = Instant::now();

    println!("[c64-game] GRAVITY SIEGE live ({hz} Hz) — Joy 2/1 or WASD+SPACE");
    loop {
        if let Some(st) = session.poll_input() { joy2 = st.joy2; joy1 = st.joy1; keys = st.keys; }
        let joy = joy2 | joy1;
        let fire_in = joy & C64_JOY_FIRE != 0 || keys[7] & 0x10 != 0;
        let (dx, dy, fire) = if autopilot {
            let a = frame as f64 * 0.032;
            (((WELL_X + a.cos() * 100.0 - px) * 0.1).clamp(-1.0, 1.0), ((WELL_Y + (a * 1.3).sin() * 62.0 - py) * 0.1).clamp(-1.0, 1.0), frame % 11 == 0)
        } else {
            let x = (if joy & C64_JOY_RIGHT != 0 || keys[2] & 0x04 != 0 { 1.0 } else { 0.0 }) - (if joy & C64_JOY_LEFT != 0 || keys[1] & 0x04 != 0 { 1.0 } else { 0.0 });
            let y = (if joy & C64_JOY_DOWN != 0 || keys[1] & 0x20 != 0 { 1.0 } else { 0.0 }) - (if joy & C64_JOY_UP != 0 || keys[1] & 0x02 != 0 { 1.0 } else { 0.0 });
            (x, y, fire_in)
        };
        if fire_in && autopilot && !has_flag(&args, "--autopilot") { autopilot = false; }
        px = (px + dx * 2.9).clamp(12.0, 308.0);
        py = (py + dy * 2.9).clamp(16.0, 188.0);
        if fire_cd > 0 { fire_cd -= 1; }
        if flash > 0 { flash -= 1; }
        if fire && fire_cd == 0 {
            let (vx, vy) = ents.iter().filter(|e| matches!(e.kind, Kind::Swarmer | Kind::Mine | Kind::Boss))
                .min_by(|a, b| ((a.x - px).powi(2) + (a.y - py).powi(2)).partial_cmp(&((b.x - px).powi(2) + (b.y - py).powi(2))).unwrap())
                .map(|t| { let d = ((t.x - px).hypot(t.y - py)).max(1.0); ((t.x - px) / d * 4.8, (t.y - py) / d * 4.8) })
                .unwrap_or((4.8, 0.0));
            ents.push(Ent { x: px, y: py, vx, vy, kind: Kind::Laser, hp: 1, age: 0 });
            fire_cd = 10;
        }
        for e in &mut ents {
            e.age += 1;
            let (gx, gy) = (WELL_X - e.x, WELL_Y - e.y);
            let d2 = (gx * gx + gy * gy).max(140.0);
            match e.kind {
                Kind::Laser | Kind::EBullet => { let inv = 150.0 / (d2 * d2.sqrt()); e.vx += gx * inv; e.vy += gy * inv; e.x += e.vx; e.y += e.vy; }
                Kind::Swarmer => { let d = (px - e.x).hypot(py - e.y).max(1.0); e.vx = e.vx * 0.94 + (px - e.x) / d * 0.14; e.vy = e.vy * 0.94 + (py - e.y) / d * 0.14; e.x += e.vx; e.y += e.vy; }
                Kind::Mine => { let inv = 240.0 / (d2 * d2.sqrt()); e.vx += gx * inv; e.vy += gy * inv; e.x += e.vx; e.y += e.vy; }
                Kind::Boss => { e.y += e.vy; if !(38.0..=168.0).contains(&e.y) { e.vy = -e.vy; } }
                Kind::Exp => {}
            }
        }
        let mut dead = vec![false; ents.len()];
        let mut exps = Vec::new();
        // Boss / mines occasionally fire enemy plasma orbs!
        for e in &ents {
            if matches!(e.kind, Kind::Boss) && e.age % 32 == 0 {
                exps.push(Ent { x: e.x - 10.0, y: e.y, vx: -2.2, vy: 0.0, kind: Kind::EBullet, hp: 1, age: 0 });
            } else if matches!(e.kind, Kind::Mine) && e.age % 90 == 45 {
                let d = (px - e.x).hypot(py - e.y).max(1.0);
                exps.push(Ent { x: e.x, y: e.y, vx: (px - e.x) / d * 2.0, vy: (py - e.y) / d * 2.0, kind: Kind::EBullet, hp: 1, age: 0 });
            }
        }
        for i in 0..ents.len() {
            if !matches!(ents[i].kind, Kind::Laser) { continue; }
            for j in 0..ents.len() {
                if dead[j] || !matches!(ents[j].kind, Kind::Swarmer | Kind::Mine | Kind::Boss) { continue; }
                if (ents[i].x - ents[j].x).powi(2) + (ents[i].y - ents[j].y).powi(2) <= 144.0 {
                    dead[i] = true; ents[j].hp -= 1;
                    if ents[j].hp <= 0 {
                        dead[j] = true; score += 100; flash = 2;
                        exps.push(Ent { x: ents[j].x, y: ents[j].y, vx: 0.0, vy: 0.0, kind: Kind::Exp, hp: 1, age: 0 });
                    }
                }
            }
        }
        ents = ents.into_iter().enumerate().filter(|(i, e)| !dead[*i] && (2.0..=318.0).contains(&e.x) && (10.0..=194.0).contains(&e.y) && match e.kind { Kind::Exp => e.age < 10, Kind::Laser => e.age < 80, _ => true }).map(|(_, e)| e).collect();
        ents.extend(exps);
        if !ents.iter().any(|e| matches!(e.kind, Kind::Swarmer | Kind::Mine | Kind::Boss)) {
            wave += 1; spawn_wave(wave, &mut ents);
        }
        let mut sprites = vec![
            C64SpriteEntry { x_lo: ((WELL_X as i32 + 18) & 0xFF) as u8, y: (WELL_Y as i32 + 44) as u8, ptr: SPR_WELL, color: [4, 14, 3, 1][(frame / 5) as usize % 4], flags: 0 },
            C64SpriteEntry { x_lo: ((px as i32 + 18) & 0xFF) as u8, y: (py as i32 + 44).clamp(48, 232) as u8, ptr: SPR_SHIP, color: 1, flags: if px as i32 + 18 >= 256 { 1 } else { 0 } },
        ];
        for e in ents.iter().take(16) {
            let sx = (e.x as i32 + 18).clamp(0, 344);
            let sy = (e.y as i32 + 44).clamp(48, 232) as u8;
            let (ptr, col, fl) = match e.kind {
                Kind::Laser => (SPR_LASER, 3, 0), Kind::Swarmer => (SPR_SWARM, 10, 0),
                Kind::Mine => (SPR_MINE, 7, 0), Kind::EBullet => (SPR_EBUL, 2, 0),
                Kind::Boss => (SPR_BOSS, 2, C64_SPR_FLAG_DBL_X | C64_SPR_FLAG_DBL_Y), Kind::Exp => (SPR_EXP, 7, 0),
            };
            sprites.push(C64SpriteEntry { x_lo: sx as u8, y: sy, ptr, color: col, flags: fl | if sx >= 256 { 1 } else { 0 } });
        }
        sprites.sort_by_key(|s| s.y);
        let by = (146.0 + 44.0 * (frame as f64 * 0.035).sin()) as u8;
        let raster = if flash > 0 { vec![C64RasterEntry { line: 52, reg_lo: 0x20, val: 2 }, C64RasterEntry { line: 242, reg_lo: 0x20, val: 0 }] }
            else { vec![C64RasterEntry { line: by, reg_lo: 0x20, val: 6 }, C64RasterEntry { line: by + 8, reg_lo: 0x20, val: 3 }, C64RasterEntry { line: by + 16, reg_lo: 0x20, val: 0 }] };
        let mut sid = [0u8; 25];
        if !no_sound {
            let step = (frame / 7) as usize;
            let bs = f2s([82.41, 82.41, 65.41, 73.42][step % 4]);
            sid[0] = bs as u8; sid[1] = (bs >> 8) as u8; sid[4] = if frame % 7 < 5 { 0x21 } else { 0x20 }; sid[5] = 0x05; sid[6] = 0x94; sid[24] = 0x0F;
        }
        let hud = format!("SC:{score:06}  W{wave:02}  SHD[{}]  L{lives}", "#".repeat(shield.max(0) as usize));
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.sprite_list(&sprites).and_then(|w| w.raster_list(&raster));
        if !no_sound { let _ = w.sid_frame(&sid); }
        for (addr, g) in hud_diffs(&hud, &prev_hud).into_iter().take(6) { let _ = w.mem_write(addr, &g); }
        prev_hud = hud;
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        frame += 1;
        if dry_run && frame >= 8 { break; }
        if !dry_run {
            let target = Duration::from_secs_f64(frame as f64 / hz as f64);
            if let Some(rem) = target.checked_sub(t0.elapsed()) { std::thread::sleep(rem); }
        }
        let _ = (&mut shield, &mut lives);
    }
    session.disable_input();
}
