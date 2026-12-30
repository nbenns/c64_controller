//! Safe, idiomatic Rust library over `libc64streamer.so` for driving a C64 + Ultimate II+.

pub mod canvas;
pub mod ffi;
pub mod generators;
pub mod hires;
pub mod movie;

use std::ffi::CString;
use std::ptr;
use std::time::Duration;

pub use ffi::{
    C64InputState, C64RasterEntry, C64SparseEntry, C64SpriteEntry, C64_ACK_MAGIC,
    C64_CHUNK_ACK_REQ, C64_CHUNK_DIGI_PCM, C64_CHUNK_EXIT, C64_CHUNK_FLIP, C64_CHUNK_INPUT_SUB,
    C64_CHUNK_MEM_NIBBLE, C64_CHUNK_MEM_RLE, C64_CHUNK_MEM_SPARSE, C64_CHUNK_MEM_WRITE,
    C64_CHUNK_MEM_XOR_RLE, C64_CHUNK_PING, C64_CHUNK_RASTER_LIST, C64_CHUNK_REU_PLAY,
    C64_CHUNK_SID_FRAME, C64_CHUNK_SPRITE_LIST, C64_INPUT_MAGIC, C64_JOY_DOWN, C64_JOY_FIRE,
    C64_JOY_LEFT, C64_JOY_RIGHT, C64_JOY_UP, C64_PROTO_MAGIC, C64_PROTO_VERSION, C64_REPLY_ACK,
    C64_REPLY_HELLO, C64_REPLY_INPUT, C64_SPR_FLAG_DBL_X, C64_SPR_FLAG_DBL_Y, C64_SPR_FLAG_MC,
    C64_SPR_FLAG_PRIO, C64_SPR_FLAG_X_MSB,
};

pub const SID_CLOCK_PAL: f64 = 985_248.0;
pub const SID_CLOCK_NTSC: f64 = 1_022_727.0;
pub const MAX_UCI_PACKET_BYTES: usize = 1400;
pub const SPRITE_SHAPE_ADDR: u16 = 0x3800;
pub const SPRITE_ORB_PTR: u8 = (SPRITE_SHAPE_ADDR / 64) as u8;
pub const SPRITE_MAX_COUNT: usize = 48;
pub const COLOR_RAM_ADDR: u16 = 0xD800;
pub const BG0_REG_ADDR: u16 = 0xD021;
pub const IDLE_D018: u8 = 0x14;
pub const IDLE_D016: u8 = 0x08;
pub const IDLE_D011: u8 = 0x1B;

/// Safe O(1) cursor-based packet builder backed by `c64_packet_writer_t`.
pub struct PacketWriter<'a> {
    buf: &'a mut [u8],
    raw: ffi::C64PacketWriter,
}

impl<'a> PacketWriter<'a> {
    pub fn new(buf: &'a mut [u8], seq: u8) -> Result<Self, &'static str> {
        let mut raw = ffi::C64PacketWriter {
            buf: ptr::null_mut(),
            max_len: 0,
            len: 0,
        };
        let rc = unsafe { ffi::c64_writer_init(&mut raw, buf.as_mut_ptr(), buf.len(), seq) };
        if rc < 0 {
            return Err("c64_writer_init failed (buffer < 4 bytes)");
        }
        Ok(Self { buf, raw })
    }

    pub fn len(&self) -> usize {
        self.raw.len
    }

    pub fn is_empty(&self) -> bool {
        self.raw.len == 0
    }

    pub fn as_bytes(&self) -> &[u8] {
        &self.buf[..self.raw.len]
    }

    pub fn ping(&mut self, token: u8) -> Result<&mut Self, &'static str> {
        check(unsafe { ffi::c64_writer_add_ping(&mut self.raw, token) })?;
        Ok(self)
    }

    pub fn sid_frame(&mut self, regs: &[u8; 25]) -> Result<&mut Self, &'static str> {
        check(unsafe { ffi::c64_writer_add_sid_frame(&mut self.raw, regs.as_ptr()) })?;
        Ok(self)
    }

    pub fn mem_write(&mut self, addr: u16, data: &[u8]) -> Result<&mut Self, &'static str> {
        let p = if data.is_empty() { ptr::null() } else { data.as_ptr() };
        check(unsafe { ffi::c64_writer_add_mem_write(&mut self.raw, addr, data.len() as u16, p) })?;
        Ok(self)
    }

    pub fn mem_rle(&mut self, addr: u16, raw_data: &[u8]) -> Result<&mut Self, &'static str> {
        let enc = rle_encode(raw_data)?;
        let p = if enc.is_empty() { ptr::null() } else { enc.as_ptr() };
        check(unsafe { ffi::c64_writer_add_mem_rle(&mut self.raw, addr, enc.len() as u16, p) })?;
        Ok(self)
    }

    pub fn mem_rle_preencoded(&mut self, addr: u16, enc: &[u8]) -> Result<&mut Self, &'static str> {
        let p = if enc.is_empty() { ptr::null() } else { enc.as_ptr() };
        check(unsafe { ffi::c64_writer_add_mem_rle(&mut self.raw, addr, enc.len() as u16, p) })?;
        Ok(self)
    }

    pub fn mem_xor_rle_preencoded(&mut self, addr: u16, enc: &[u8]) -> Result<&mut Self, &'static str> {
        let p = if enc.is_empty() { ptr::null() } else { enc.as_ptr() };
        check(unsafe { ffi::c64_writer_add_mem_xor_rle(&mut self.raw, addr, enc.len() as u16, p) })?;
        Ok(self)
    }

    pub fn mem_auto(&mut self, addr: u16, data: &[u8]) -> Result<&mut Self, &'static str> {
        let enc = rle_encode(data)?;
        if enc.len() < data.len() {
            self.mem_rle_preencoded(addr, &enc)
        } else {
            self.mem_write(addr, data)
        }
    }

    pub fn mem_sparse(&mut self, entries: &[C64SparseEntry]) -> Result<&mut Self, &'static str> {
        if entries.len() > 250 {
            return Err("MEM_SPARSE max 250 entries");
        }
        let p = if entries.is_empty() { ptr::null() } else { entries.as_ptr() };
        check(unsafe { ffi::c64_writer_add_mem_sparse(&mut self.raw, entries.len() as u8, p) })?;
        Ok(self)
    }

    pub fn mem_nibble(&mut self, addr: u16, values: &[u8]) -> Result<&mut Self, &'static str> {
        if values.len() % 2 != 0 || values.len() / 2 > 250 {
            return Err("MEM_NIBBLE requires even count <= 500");
        }
        let pairs: Vec<u8> = values.chunks_exact(2).map(|c| ((c[0] & 0x0F) << 4) | (c[1] & 0x0F)).collect();
        let p = if pairs.is_empty() { ptr::null() } else { pairs.as_ptr() };
        check(unsafe { ffi::c64_writer_add_mem_nibble(&mut self.raw, addr, pairs.len() as u8, p) })?;
        Ok(self)
    }

    pub fn flip(&mut self, vic_bank: u8, d018: u8, d016: u8, d011: u8) -> Result<&mut Self, &'static str> {
        check(unsafe { ffi::c64_writer_add_flip(&mut self.raw, vic_bank, d018, d016, d011) })?;
        Ok(self)
    }

    pub fn raster_list(&mut self, entries: &[C64RasterEntry]) -> Result<&mut Self, &'static str> {
        if entries.len() > 80 {
            return Err("RASTER_LIST max 80 entries");
        }
        let p = if entries.is_empty() { ptr::null() } else { entries.as_ptr() };
        check(unsafe { ffi::c64_writer_add_raster_list(&mut self.raw, entries.len() as u8, p) })?;
        Ok(self)
    }

    pub fn sprite_list(&mut self, entries: &[C64SpriteEntry]) -> Result<&mut Self, &'static str> {
        if entries.len() > SPRITE_MAX_COUNT {
            return Err("SPRITE_LIST max 48 entries");
        }
        let p = if entries.is_empty() { ptr::null() } else { entries.as_ptr() };
        check(unsafe { ffi::c64_writer_add_sprite_list(&mut self.raw, entries.len() as u8, p) })?;
        Ok(self)
    }

    pub fn digi_pcm(&mut self, samples_packed: &[u8]) -> Result<&mut Self, &'static str> {
        if samples_packed.len() > 250 {
            return Err("DIGI_PCM max 250 bytes");
        }
        let p = if samples_packed.is_empty() { ptr::null() } else { samples_packed.as_ptr() };
        check(unsafe { ffi::c64_writer_add_digi_pcm(&mut self.raw, samples_packed.len() as u8, p) })?;
        Ok(self)
    }

    pub fn ack_req(&mut self, token: u8) -> Result<&mut Self, &'static str> {
        check(unsafe { ffi::c64_writer_add_ack_req(&mut self.raw, token) })?;
        Ok(self)
    }

    pub fn reu_play(&mut self, cmd: u8) -> Result<&mut Self, &'static str> {
        check(unsafe { ffi::c64_writer_add_reu_play(&mut self.raw, cmd) })?;
        Ok(self)
    }

    pub fn input_sub(&mut self, ip: [u8; 4], port: u16, interval: u8) -> Result<&mut Self, &'static str> {
        check(unsafe { ffi::c64_writer_add_input_sub(&mut self.raw, ip.as_ptr(), port, interval) })?;
        Ok(self)
    }

    pub fn exit_cmd(&mut self, mode: u8) -> Result<&mut Self, &'static str> {
        check(unsafe { ffi::c64_writer_add_exit(&mut self.raw, mode) })?;
        Ok(self)
    }
}

fn check(rc: i32) -> Result<usize, &'static str> {
    if rc < 0 {
        Err("libc64streamer buffer overflow or invalid argument")
    } else {
        Ok(rc as usize)
    }
}

pub fn rle_encode(src: &[u8]) -> Result<Vec<u8>, &'static str> {
    if src.is_empty() {
        return Ok(Vec::new());
    }
    let max_out = src.len() + (src.len() / 128) + 4;
    let mut dst = vec![0u8; max_out];
    let n = check(unsafe { ffi::c64_rle_encode(src.as_ptr(), src.len(), dst.as_mut_ptr(), max_out) })?;
    dst.truncate(n);
    Ok(dst)
}

pub fn pack_u8_to_digi4(pcm_u8: &[u8], gain: f32) -> Result<Vec<u8>, &'static str> {
    let pairs = pcm_u8.len() / 2;
    if pairs == 0 {
        return Ok(Vec::new());
    }
    let mut dst = vec![0u8; pairs];
    let n = check(unsafe {
        ffi::c64_pack_u8_to_digi4(pcm_u8.as_ptr(), pcm_u8.len(), gain, dst.as_mut_ptr(), pairs)
    })?;
    dst.truncate(n);
    Ok(dst)
}

/// Safe RAII wrapper over `c64_streamer_t` with optional auto-restore on Drop.
pub struct C64Session {
    handle: *mut ffi::C64Streamer,
    pub seq: u8,
    pub dry_run: bool,
    pub auto_restore: bool,
    pub ntsc: bool,
    ack_tok: u8,
}

impl C64Session {
    pub fn connect(host: &str, port: u16, source_port: u16, dry_run: bool, auto_restore: bool) -> Result<Self, String> {
        let handle = if dry_run {
            ptr::null_mut()
        } else {
            let c_host = CString::new(host).map_err(|_| "invalid host string".to_string())?;
            let h = unsafe { ffi::c64_streamer_create_ex(c_host.as_ptr(), port, source_port) };
            if h.is_null() {
                return Err(format!("c64_streamer_create_ex({host}:{port}, local={source_port}) failed"));
            }
            h
        };
        Ok(Self {
            handle,
            seq: 0,
            dry_run,
            auto_restore,
            ntsc: true,
            ack_tok: 1,
        })
    }

    pub fn with_ntsc(mut self, ntsc: bool) -> Self {
        self.ntsc = ntsc;
        self
    }

    pub fn local_ip_for(host: &str, port: u16) -> [u8; 4] {
        if let Ok(sock) = std::net::UdpSocket::bind("0.0.0.0:0") {
            if sock.connect((host, port)).is_ok() {
                if let Ok(std::net::SocketAddr::V4(v4)) = sock.local_addr() {
                    return v4.ip().octets();
                }
            }
        }
        [127, 0, 0, 1]
    }

    pub fn next_ack_tok(&mut self) -> u8 {
        let t = self.ack_tok;
        self.ack_tok = self.ack_tok.wrapping_add(1).max(1);
        t
    }

    pub fn wait_ack(&mut self, token: u8, timeout: Duration) -> bool {
        if self.dry_run || self.handle.is_null() {
            return true;
        }
        let start = std::time::Instant::now();
        while start.elapsed() < timeout {
            let (_, got) = self.poll_replies();
            if got == Some(token) {
                return true;
            }
            std::thread::sleep(Duration::from_millis(3));
        }
        false
    }

    pub fn enable_input(&mut self, host: &str, port: u16, interval: u8) -> [u8; 4] {
        let ip = if self.dry_run { [127, 0, 0, 1] } else { Self::local_ip_for(host, port) };
        let mut buf = [0u8; 32];
        let seq = self.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.input_sub(ip, port, interval.max(1));
        let pkt = w.as_bytes().to_vec();
        let _ = self.send_raw(&pkt);
        ip
    }

    pub fn disable_input(&mut self) {
        let mut buf = [0u8; 32];
        let seq = self.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.input_sub([0, 0, 0, 0], 0, 0);
        let pkt = w.as_bytes().to_vec();
        let _ = self.send_raw(&pkt);
    }

    pub fn mute_sid(&mut self) {
        let mut buf = [0u8; 64];
        let seq = self.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.sid_frame(&[0u8; 25]);
        let pkt = w.as_bytes().to_vec();
        let _ = self.send_raw(&pkt);
    }

    pub fn clear_raster(&mut self) {
        let mut buf = [0u8; 16];
        let seq = self.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.raster_list(&[]);
        let pkt = w.as_bytes().to_vec();
        let _ = self.send_raw(&pkt);
    }

    pub fn clear_sprites(&mut self) {
        let mut buf = [0u8; 16];
        let seq = self.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.sprite_list(&[]);
        let pkt = w.as_bytes().to_vec();
        let _ = self.send_raw(&pkt);
    }

    pub fn set_digi_rate(&mut self, rate_hz: u32) {
        let clk = if self.ntsc { SID_CLOCK_NTSC } else { SID_CLOCK_PAL };
        let latch = (clk / rate_hz.clamp(1500, 6000) as f64).round().clamp(170.0, 65535.0) as u16;
        let mut buf = [0u8; 32];
        let seq = self.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.mem_write(0xDD04, &latch.to_le_bytes());
        let pkt = w.as_bytes().to_vec();
        let _ = self.send_raw(&pkt);
    }

    pub fn stop_digi(&mut self) {
        let mut buf = [0u8; 16];
        let seq = self.next_seq();
        let mut w = PacketWriter::new(&mut buf, seq).unwrap();
        let _ = w.digi_pcm(&[]);
        let pkt = w.as_bytes().to_vec();
        let _ = self.send_raw(&pkt);
    }

    /// Stream synthesized speech (`espeak-ng` + `ffmpeg`) out of the C64 SID via 4-bit DIGI_PCM.
    /// Starts DIGI_PCM BEFORE writing $DD04/$DD05 so engine.prg preserves the target sample rate.
    pub fn speak_tts(&mut self, text: &str, rate_hz: u32, whisper: bool, speed: u32, pitch: u32, gain: f32) {
        if self.dry_run {
            return;
        }
        let voice = if whisper { "en-us+whisper" } else { "en-us" };
        let wav = format!("/tmp/c64_tts_{}.wav", std::process::id());
        let ok = std::process::Command::new("espeak-ng")
            .args(["-v", voice, "-s", &speed.to_string(), "-p", &pitch.to_string(), "-a", "200", "-w", &wav, text])
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .status()
            .map(|s| s.success())
            .unwrap_or(false);
        if !ok {
            let _ = std::process::Command::new("espeak-ng")
                .args(["-v", "en-us", "-s", &speed.to_string(), "-p", &pitch.to_string(), "-a", "200", "-w", &wav, text])
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .status();
        }
        let lp = ((rate_hz as f32 * 0.44) as u32).min(2600);
        let af = format!("highpass=f=180,lowpass=f={lp},acompressor=threshold=0.07:ratio=8:attack=2:release=45:makeup=3.5,dynaudnorm=f=70:g=5,alimiter=limit=0.95");
        let pcm = std::process::Command::new("ffmpeg")
            .args(["-loglevel", "error", "-y", "-i", &wav, "-af", &af, "-ac", "1", "-ar", &rate_hz.to_string(), "-f", "u8", "-"])
            .output()
            .map(|o| o.stdout)
            .unwrap_or_default();
        let _ = std::fs::remove_file(&wav);
        if pcm.len() < 2 {
            return;
        }
        let mean: f32 = pcm.iter().map(|&b| b as f32).sum::<f32>() / pcm.len() as f32;
        let centered: Vec<u8> = pcm.iter().map(|&b| ((b as f32 - mean) * gain + 128.0).clamp(0.0, 255.0) as u8).collect();
        let packed = match pack_u8_to_digi4(&centered, 1.0) {
            Ok(p) => p,
            Err(_) => return,
        };
        let mut buf = [0u8; 256];
        let mut pos = 0;
        let p0 = packed.len().min(180);
        let seq = self.next_seq();
        if let Ok(mut w) = PacketWriter::new(&mut buf, seq) {
            let _ = w.digi_pcm(&packed[..p0]);
            let pkt = w.as_bytes().to_vec();
            let _ = self.send_raw(&pkt);
        }
        pos += p0;
        self.set_digi_rate(rate_hz);
        std::thread::sleep(Duration::from_millis(12));
        if pos < packed.len() {
            let p1 = (packed.len() - pos).min(180);
            let seq = self.next_seq();
            if let Ok(mut w) = PacketWriter::new(&mut buf, seq) {
                let _ = w.digi_pcm(&packed[pos..pos + p1]);
                let pkt = w.as_bytes().to_vec();
                let _ = self.send_raw(&pkt);
            }
            pos += p1;
            std::thread::sleep(Duration::from_millis(12));
        }
        let t0 = std::time::Instant::now();
        let mut sent = 0usize;
        while pos < packed.len() {
            let seg = (packed.len() - pos).min(160);
            let seq = self.next_seq();
            if let Ok(mut w) = PacketWriter::new(&mut buf, seq) {
                let _ = w.digi_pcm(&packed[pos..pos + seg]);
                let pkt = w.as_bytes().to_vec();
                let _ = self.send_raw(&pkt);
            }
            pos += seg;
            sent += seg;
            let target = Duration::from_secs_f64((sent * 2) as f64 / rate_hz as f64);
            if let Some(rem) = target.checked_sub(t0.elapsed()) {
                std::thread::sleep(rem);
            }
        }
        std::thread::sleep(Duration::from_millis(450));
        self.stop_digi();
    }

    pub fn send_bitmap(&mut self, bmp: &canvas::C64BitmapFrame, bank_idx: usize, clear_overlays: bool, include_flip: bool) {
        let mut pkts = canvas::build_bitmap_packets(bmp, bank_idx, self.seq, clear_overlays);
        if !include_flip && !pkts.is_empty() {
            pkts.pop();
        }
        self.seq = self.seq.wrapping_add(pkts.len() as u8);
        for (i, pkt) in pkts.iter().enumerate() {
            let last = include_flip && i + 1 == pkts.len();
            let repeats = if last && !self.dry_run { 3 } else { 1 };
            for r in 0..repeats {
                let _ = self.send_raw(pkt);
                if r + 1 < repeats {
                    std::thread::sleep(Duration::from_millis(30));
                }
            }
            if !last && !self.dry_run {
                let ms = (pkt.len() as u64 / 10).max(15);
                std::thread::sleep(Duration::from_millis(ms));
            }
        }
    }

    pub fn send_frame_packets(&mut self, pkt: &[u8]) {
        let _ = self.send_raw(pkt);
    }

    pub fn next_seq(&mut self) -> u8 {
        let s = self.seq;
        self.seq = self.seq.wrapping_add(1);
        s
    }

    pub fn send_raw(&mut self, pkt: &[u8]) -> Result<(), &'static str> {
        if self.dry_run || self.handle.is_null() {
            return Ok(());
        }
        let rc = unsafe { ffi::c64_streamer_send_packet(self.handle, pkt.as_ptr(), pkt.len()) };
        if rc == 0 { Ok(()) } else { Err("sendto failed") }
    }

    pub fn poll_replies(&mut self) -> (Option<u16>, Option<u8>) {
        if self.dry_run || self.handle.is_null() {
            return (None, None);
        }
        let mut hport = 0u16;
        let mut tok = 0u8;
        let flags = unsafe { ffi::c64_streamer_poll_replies(self.handle, &mut hport, &mut tok) };
        let hello = if flags & C64_REPLY_HELLO != 0 { Some(hport) } else { None };
        let ack = if flags & C64_REPLY_ACK != 0 { Some(tok) } else { None };
        (hello, ack)
    }

    pub fn poll_input(&mut self) -> Option<C64InputState> {
        if self.dry_run || self.handle.is_null() {
            return None;
        }
        self.poll_replies();
        let mut st = C64InputState::default();
        let ok = unsafe { ffi::c64_streamer_get_last_input(self.handle, &mut st) };
        if ok == 1 { Some(st) } else { None }
    }

    pub fn sleep_polling(&mut self, dur: Duration) {
        let start = std::time::Instant::now();
        while start.elapsed() < dur {
            self.poll_replies();
            let rem = dur.saturating_sub(start.elapsed());
            std::thread::sleep(rem.min(Duration::from_millis(20)));
        }
    }

    pub fn restore_status_screen(&mut self) {
        let mut buf = [0u8; 128];
        let seq = self.next_seq();
        let white = [0x01u8; 1000];
        if let Ok(mut w) = PacketWriter::new(&mut buf, seq) {
            let _ = w
                .reu_play(0)
                .and_then(|w| w.digi_pcm(&[]))
                .and_then(|w| w.sid_frame(&[0u8; 25]))
                .and_then(|w| w.raster_list(&[]))
                .and_then(|w| w.sprite_list(&[]))
                .and_then(|w| w.mem_rle(COLOR_RAM_ADDR, &white))
                .and_then(|w| w.mem_write(BG0_REG_ADDR, &[0]))
                .and_then(|w| w.flip(0, IDLE_D018, IDLE_D016, IDLE_D011))
                .and_then(|w| w.ping(5));
            let pkt = w.as_bytes().to_vec();
            let _ = self.send_raw(&pkt);
        }
    }
}

impl Drop for C64Session {
    fn drop(&mut self) {
        if self.auto_restore && !self.dry_run {
            self.restore_status_screen();
            std::thread::sleep(Duration::from_millis(60));
            self.restore_status_screen();
        }
        if !self.handle.is_null() {
            unsafe { ffi::c64_streamer_destroy(self.handle) };
            self.handle = ptr::null_mut();
        }
    }
}

/// Simple CLI arg helper so all 6 binaries stay zero-dependency.
pub fn parse_flag_value(args: &[String], flag: &str) -> Option<String> {
    args.windows(2).find(|w| w[0] == flag).map(|w| w[1].clone())
}

pub fn has_flag(args: &[String], flag: &str) -> bool {
    args.iter().any(|a| a == flag)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_packet_writer_all_chunks() {
        let mut buf = [0u8; 256];
        let mut w = PacketWriter::new(&mut buf, 1).unwrap();
        w.ping(0x42).unwrap();
        assert_eq!(w.as_bytes(), &[0xC6, 0x01, 0x01, 0x01, 0x05, 0x42]);

        let mut buf2 = [0u8; 64];
        let mut w2 = PacketWriter::new(&mut buf2, 2).unwrap();
        w2.ack_req(0x5A).unwrap().reu_play(2).unwrap();
        assert_eq!(w2.as_bytes(), &[0xC6, 0x01, 0x02, 0x02, 0x0C, 0x5A, 0x0D, 0x02]);
    }

    #[test]
    fn test_rle_and_digi_ffi() {
        let enc = rle_encode(&[0xAA, 0xAA, 0xAA, 0xAA, 0xAA, 0x11, 0x22]).unwrap();
        assert_eq!(enc, vec![0x83, 0xAA, 0x01, 0x11, 0x22]);
        let digi = pack_u8_to_digi4(&[0, 255, 128, 128], 1.0).unwrap();
        assert_eq!(digi, vec![0x0F, 0x88]);
    }
}
