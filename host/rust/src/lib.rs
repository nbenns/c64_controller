//! Safe, idiomatic Rust library over `libc64streamer.so` for driving a C64 + Ultimate II+.

pub mod canvas;
pub mod ffi;
pub mod generators;
pub mod movie;

use std::ffi::CString;
use std::ptr;
use std::time::Duration;

pub use ffi::{
    C64InputState, C64RasterEntry, C64SparseEntry, C64SpriteEntry, C64_ACK_MAGIC,
    C64_CHUNK_ACK_REQ, C64_CHUNK_DIGI_PCM, C64_CHUNK_FLIP, C64_CHUNK_INPUT_SUB,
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
        })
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
