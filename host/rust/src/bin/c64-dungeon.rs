//! Rust equivalent of `host/python/dungeon.py` — CRYPT OF ETHER 2-player 4x4 dungeon crawler.
//! P1 (Knight) runs on the real C64; P2 (Mage) runs in a zero-dep Web CRT client (`http://127.0.0.1:8080`).

use std::io::{Read, Write};
use std::net::TcpListener;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use c64_host::generators::to_c64_screen_codes;
use c64_host::hires::{font_8x8, pack_sprite};
use c64_host::{
    has_flag, parse_flag_value, C64Session, C64SpriteEntry, PacketWriter, C64_JOY_DOWN,
    C64_JOY_FIRE, C64_JOY_LEFT, C64_JOY_RIGHT, C64_JOY_UP, C64_SPR_FLAG_DBL_X, C64_SPR_FLAG_DBL_Y,
    SID_CLOCK_NTSC, SID_CLOCK_PAL,
};

const RW: usize = 40;
const RH: usize = 24;
const T_FLOOR: u8 = 0x20;
const T_WALL: u8 = 64;
const T_TORCH: u8 = 66;
const T_KEY: u8 = 67;
const T_DOOR: u8 = 70;

struct Hero { x: f64, y: f64, rx: usize, ry: usize, hp: i32, dirty: bool }
struct Room { tiles: Vec<u8>, enemies: Vec<(f64, f64, i32)>, border: u8 }
struct World { p1: Hero, p2: Hero, rooms: Vec<Room>, keys: u32, p2_in: (f64, f64, bool), frame: u32 }

fn build_charset() -> [u8; 1024] {
    let mut cs = [0u8; 1024];
    for ch in 0x20u8..0x40 {
        let g = font_8x8(ch as char);
        let code = ch as usize;
        cs[code * 8..code * 8 + 8].copy_from_slice(&g);
    }
    for (i, ch) in ('A'..='Z').enumerate() {
        let g = font_8x8(ch);
        let code = i + 1;
        cs[code * 8..code * 8 + 8].copy_from_slice(&g);
    }
    cs[T_WALL as usize * 8..T_WALL as usize * 8 + 8].copy_from_slice(&[0xFE, 0x82, 0x82, 0xFE, 0xEF, 0x10, 0x10, 0xFE]);
    cs[T_TORCH as usize * 8..T_TORCH as usize * 8 + 8].copy_from_slice(&[0x10, 0x38, 0x7C, 0x38, 0x10, 0x38, 0x10, 0x10]);
    cs[T_KEY as usize * 8..T_KEY as usize * 8 + 8].copy_from_slice(&[0x38, 0x44, 0x38, 0x10, 0x10, 0x18, 0x10, 0x18]);
    cs[T_DOOR as usize * 8..T_DOOR as usize * 8 + 8].copy_from_slice(&[0xFF, 0xAA, 0xFF, 0xAA, 0xFF, 0xAA, 0xFF, 0xAA]);
    cs
}

fn make_rooms() -> Vec<Room> {
    let mut out = Vec::with_capacity(16);
    for ry in 0..4usize {
        for rx in 0..4usize {
            let mut t = vec![T_FLOOR; RW * RH];
            for x in 0..RW { t[x] = T_WALL; t[(RH - 1) * RW + x] = T_WALL; }
            for y in 0..RH { t[y * RW] = T_WALL; t[y * RW + RW - 1] = T_WALL; }
            if ry > 0 { for x in 18..22 { t[x] = T_FLOOR; } }
            if ry < 3 { for x in 18..22 { t[(RH - 1) * RW + x] = T_FLOOR; } }
            if rx > 0 { for y in 10..14 { t[y * RW] = T_FLOOR; } }
            if rx < 3 { for y in 10..14 { t[y * RW + RW - 1] = T_FLOOR; } }
            for (tx, ty) in [(2, 1), (37, 1), (2, 22), (37, 22)] { t[ty * RW + tx] = T_TORCH; }
            if (rx, ry) == (3, 0) || (rx, ry) == (2, 3) { t[12 * RW + 20] = T_KEY; }
            if (rx, ry) == (2, 3) { for y in 10..14 { t[y * RW + RW - 1] = T_DOOR; } }
            if (rx, ry) == (3, 2) { for x in 18..22 { t[(RH - 1) * RW + x] = T_DOOR; } }
            let enemies = if (rx, ry) == (3, 3) { vec![(200.0, 100.0, 18)] }
                else if (rx, ry) == (0, 0) || (rx, ry) == (0, 3) { Vec::new() }
                else { vec![(110.0, 80.0, 3), (210.0, 130.0, 2)] };
            out.push(Room { tiles: t, enemies, border: if (rx, ry) == (3, 3) { 2 } else { 11 } });
        }
    }
    out
}

const WEB_HTML: &str = "<!doctype html><html><body style='background:#000;color:#ee7;font-family:monospace;text-align:center'><h3>CRYPT OF ETHER — P2 (MAGE)</h3><canvas id='c' width='640' height='400' style='border:6px solid #333'></canvas><p>WASD/Arrows + SPACE</p><script>const k={};onkeydown=e=>k[e.code]=1;onkeyup=e=>k[e.code]=0;setInterval(()=>{const x=(k.ArrowRight||k.KeyD?1:0)-(k.ArrowLeft||k.KeyA?1:0),y=(k.ArrowDown||k.KeyS?1:0)-(k.ArrowUp||k.KeyW?1:0),a=k.Space?1:0;fetch('/p2?'+x+','+y+','+a,{method:'POST'})},50);setInterval(async()=>{const s=await(await fetch('/s')).json(),g=c.getContext('2d');g.fillStyle='#000';g.fillRect(0,0,640,400);g.fillStyle='#fff';g.fillText(s.hud,8,14);for(let y=0;y<24;y++)for(let x=0;x<40;x++){const t=s.tiles[y*40+x];if(t!=32){g.fillStyle=t==67?'#ee7':t==66?'#f80':t==70?'#800':'#444';g.fillRect(x*16,(y+1)*16,16,16)}}for(const p of s.players){g.fillStyle=p[0]==1?'#fff':'#ee7';g.fillRect(p[1]*2-10,p[2]*2-10,20,20)}for(const e of s.enemies){g.fillStyle='#0c5';g.fillRect(e[0]*2-10,e[1]*2-10,20,20)}},60);</script></body></html>";

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let host = parse_flag_value(&args, "--host").unwrap_or_else(|| "192.168.1.64".into());
    let port: u16 = parse_flag_value(&args, "--port").and_then(|v| v.parse().ok()).unwrap_or(6400);
    let web_port: u16 = parse_flag_value(&args, "--web-port").and_then(|v| v.parse().ok()).unwrap_or(8080);
    let ntsc = has_flag(&args, "--ntsc");
    let dry_run = has_flag(&args, "--dry-run");
    let solo = has_flag(&args, "--solo");
    let clk = if ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };

    let world = Arc::new(Mutex::new(World {
        p1: Hero { x: 156.0, y: 104.0, rx: 0, ry: 0, hp: 6, dirty: true },
        p2: Hero { x: 156.0, y: 104.0, rx: 0, ry: if solo { 0 } else { 3 }, hp: 6, dirty: true },
        rooms: make_rooms(),
        keys: 0,
        p2_in: (0.0, 0.0, false),
        frame: 0,
    }));

    if !solo && !dry_run {
        let wref = Arc::clone(&world);
        if let Ok(listener) = TcpListener::bind(("127.0.0.1", web_port)) {
            println!("[c64-dungeon] Player 2 Web CRT client live at http://127.0.0.1:{web_port}");
            thread::spawn(move || {
                for mut stream in listener.incoming().flatten() {
                    let mut rbuf = [0u8; 512];
                    let n = stream.read(&mut rbuf).unwrap_or(0);
                    let req = String::from_utf8_lossy(&rbuf[..n]);
                    let first = req.lines().next().unwrap_or("");
                    if first.starts_with("POST /p2?") {
                        let q = first.split('?').nth(1).unwrap_or("").split(' ').next().unwrap_or("");
                        let p: Vec<&str> = q.split(',').collect();
                        if p.len() >= 3 {
                            let mut w = wref.lock().unwrap();
                            w.p2_in = (p[0].parse().unwrap_or(0.0), p[1].parse().unwrap_or(0.0), p[2] == "1");
                        }
                        let _ = stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok");
                    } else if first.starts_with("GET /s ") {
                        let w = wref.lock().unwrap();
                        let rm = &w.rooms[w.p2.ry * 4 + w.p2.rx];
                        let mut ps = Vec::new();
                        if (w.p1.rx, w.p1.ry) == (w.p2.rx, w.p2.ry) { ps.push(format!("[1,{:.0},{:.0}]", w.p1.x, w.p1.y)); }
                        ps.push(format!("[2,{:.0},{:.0}]", w.p2.x, w.p2.y));
                        let es: Vec<String> = rm.enemies.iter().map(|e| format!("[{:.0},{:.0}]", e.0, e.1)).collect();
                        let body = format!("{{\"hud\":\"P2({},{}) P1({},{}) K{}/2\",\"tiles\":{:?},\"players\":[{}],\"enemies\":[{}]}}", w.p2.rx, w.p2.ry, w.p1.rx, w.p1.ry, w.keys, rm.tiles, ps.join(","), es.join(","));
                        let resp = format!("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{body}", body.len());
                        let _ = stream.write_all(resp.as_bytes());
                    } else {
                        let resp = format!("HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: {}\r\n\r\n{WEB_HTML}", WEB_HTML.len());
                        let _ = stream.write_all(resp.as_bytes());
                    }
                }
            });
        }
    }

    let mut session = C64Session::connect(&host, port, 6400, dry_run, true).unwrap().with_ntsc(ntsc);
    session.enable_input(&host, port, 2);
    let cs = build_charset();
    let mut buf = [0u8; 1400];
    let seq = session.next_seq();
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    let _ = w.mem_auto(0x3800, &cs);
    let pkt = w.as_bytes().to_vec();
    let _ = session.send_raw(&pkt);
    for (i, sh) in [
        pack_sprite(&["..######..", ".########.", ".##.##.##.", ".########.", "##########", "..######..", ".###..###."]),
        pack_sprite(&["....##....", "...####...", "..######..", ".###..###.", "..######..", ".########."]),
        pack_sprite(&["..######..", ".##.##.##.", ".########.", "..##..##..", ".###..###."]),
        pack_sprite(&["...######...", ".####..####.", "###.####.###", "..########..", "..##.##.##.."]),
    ].iter().enumerate() {
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.mem_write(0x3C00 + (i * 64) as u16, sh);
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
    }
    let seq = session.next_seq();
    let mut w = PacketWriter::new(&mut buf, seq).unwrap();
    let _ = w.flip(0, 0xCE, 0x08, 0x1B);
    let pkt = w.as_bytes().to_vec();
    let _ = session.send_raw(&pkt);

    let mut p1_in = (0.0f64, 0.0f64, false);
    let t0 = Instant::now();
    println!("[c64-dungeon] CRYPT OF ETHER live! P1(KNIGHT)={host} | 16 rooms, 2 keys unlock Sanctum (3,3)");
    loop {
        if let Some(st) = session.poll_input() {
            let joy = st.joy2 | st.joy1;
            p1_in = (
                (if joy & C64_JOY_RIGHT != 0 || st.keys[2] & 0x04 != 0 { 1.0 } else { 0.0 }) - (if joy & C64_JOY_LEFT != 0 || st.keys[1] & 0x04 != 0 { 1.0 } else { 0.0 }),
                (if joy & C64_JOY_DOWN != 0 || st.keys[1] & 0x20 != 0 { 1.0 } else { 0.0 }) - (if joy & C64_JOY_UP != 0 || st.keys[1] & 0x02 != 0 { 1.0 } else { 0.0 }),
                joy & C64_JOY_FIRE != 0 || st.keys[7] & 0x10 != 0,
            );
        }
        let (dirty, room_tiles, room_border, hud, sprites, sid) = {
            let mut st = world.lock().unwrap();
            st.frame += 1;
            for (is_p1, (mx, my, _atk)) in [(true, p1_in), (false, st.p2_in)] {
                if !is_p1 && solo { continue; }
                let h = if is_p1 { &mut st.p1 } else { &mut st.p2 };
                h.x = (h.x + mx * 2.4).clamp(2.0, 316.0);
                h.y = (h.y + my * 2.4).clamp(8.0, 196.0);
                if h.x < 4.0 && h.rx > 0 { h.rx -= 1; h.x = 304.0; h.dirty = true; }
                else if h.x > 314.0 && h.rx < 3 { h.rx += 1; h.x = 14.0; h.dirty = true; }
                else if h.y < 10.0 && h.ry > 0 { h.ry -= 1; h.y = 186.0; h.dirty = true; }
                else if h.y > 194.0 && h.ry < 3 { h.ry += 1; h.y = 20.0; h.dirty = true; }
            }
            let ridx = st.p1.ry * 4 + st.p1.rx;
            let dirty = st.p1.dirty;
            st.p1.dirty = false;
            let tiles = st.rooms[ridx].tiles.clone();
            let border = st.rooms[ridx].border;
            let hud = format!("HP{} K{}/2 U({},{}) A({},{})", st.p1.hp, st.keys, st.p1.rx, st.p1.ry, st.p2.rx, st.p2.ry);
            let mut sp = vec![C64SpriteEntry { x_lo: (st.p1.x as i32 + 18) as u8, y: (st.p1.y as i32 + 44) as u8, ptr: 0xF0, color: 1, flags: if st.p1.x as i32 + 18 >= 256 { 1 } else { 0 } }];
            if !solo && (st.p1.rx, st.p1.ry) == (st.p2.rx, st.p2.ry) {
                sp.push(C64SpriteEntry { x_lo: (st.p2.x as i32 + 18) as u8, y: (st.p2.y as i32 + 44) as u8, ptr: 0xF1, color: 7, flags: if st.p2.x as i32 + 18 >= 256 { 1 } else { 0 } });
            }
            for e in st.rooms[ridx].enemies.iter().take(6) {
                let is_lich = (st.p1.rx, st.p1.ry) == (3, 3);
                sp.push(C64SpriteEntry { x_lo: (e.0 as i32 + 18) as u8, y: (e.1 as i32 + 44) as u8, ptr: if is_lich { 0xF3 } else { 0xF2 }, color: if is_lich { 4 } else { 15 }, flags: (if is_lich { C64_SPR_FLAG_DBL_X | C64_SPR_FLAG_DBL_Y } else { 0 }) | if e.0 as i32 + 18 >= 256 { 1 } else { 0 } });
            }
            sp.sort_by_key(|s| s.y);
            let mut sid = [0u8; 25];
            let ms = ([220.0, 261.63, 293.66, 329.63][(st.frame / 10) as usize % 4] * 16_777_216.0 / clk) as u16;
            sid[0] = ms as u8; sid[1] = (ms >> 8) as u8; sid[4] = if st.frame % 10 < 6 { 0x11 } else { 0x10 }; sid[5] = 0x05; sid[6] = 0x84; sid[24] = 0x0F;
            (dirty, tiles, border, hud, sp, sid)
        };
        if dirty {
            let mut hcodes = to_c64_screen_codes(&hud); hcodes.resize(40, 0x20);
            let cols: Vec<u8> = room_tiles.iter().map(|&t| match t { T_WALL => 11, T_TORCH | T_KEY => 7, T_DOOR => 2, _ => 1 }).collect();
            let seq = session.next_seq();
            let mut w = PacketWriter::new(&mut buf, seq).unwrap();
            let _ = w.mem_rle(0x3000, &hcodes).and_then(|w| w.mem_rle(0x3028, &room_tiles)).and_then(|w| w.mem_write(0xD020, &[room_border]));
            let pkt = w.as_bytes().to_vec();
            let _ = session.send_raw(&pkt);
            let seq = session.next_seq();
            let mut w = PacketWriter::new(&mut buf, seq).unwrap();
            let _ = w.mem_rle(0xD800, &[1u8; 40]).and_then(|w| w.mem_rle(0xD828, &cols));
            let pkt = w.as_bytes().to_vec();
            let _ = session.send_raw(&pkt);
        }
        let seq = session.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.sprite_list(&sprites).and_then(|w| w.sid_frame(&sid));
        let pkt = w.as_bytes().to_vec();
        let _ = session.send_raw(&pkt);
        if dry_run { break; }
        let elapsed_ms = (t0.elapsed().as_millis() % 33) as u64;
        std::thread::sleep(Duration::from_millis(33 - elapsed_ms));
    }
    session.disable_input();
}
