//! Raw C ABI bindings to `host/c/include/c64_streamer.h` (`libc64streamer.so`).

use std::ffi::c_char;

pub const C64_PROTO_MAGIC: u8 = 0xC6;
pub const C64_PROTO_VERSION: u8 = 0x01;

pub const C64_CHUNK_MEM_WRITE: u8 = 0x01;
pub const C64_CHUNK_SID_FRAME: u8 = 0x02;
pub const C64_CHUNK_RASTER_LIST: u8 = 0x03;
pub const C64_CHUNK_FLIP: u8 = 0x04;
pub const C64_CHUNK_PING: u8 = 0x05;
pub const C64_CHUNK_SPRITE_LIST: u8 = 0x06;
pub const C64_CHUNK_MEM_RLE: u8 = 0x07;
pub const C64_CHUNK_DIGI_PCM: u8 = 0x08;
pub const C64_CHUNK_MEM_SPARSE: u8 = 0x09;
pub const C64_CHUNK_MEM_NIBBLE: u8 = 0x0A;
pub const C64_CHUNK_MEM_XOR_RLE: u8 = 0x0B;
pub const C64_CHUNK_ACK_REQ: u8 = 0x0C;
pub const C64_CHUNK_REU_PLAY: u8 = 0x0D;
pub const C64_CHUNK_INPUT_SUB: u8 = 0x0E;
pub const C64_CHUNK_EXIT: u8 = 0x0F;

pub const C64_JOY_UP: u8 = 0x01;
pub const C64_JOY_DOWN: u8 = 0x02;
pub const C64_JOY_LEFT: u8 = 0x04;
pub const C64_JOY_RIGHT: u8 = 0x08;
pub const C64_JOY_FIRE: u8 = 0x10;

pub const C64_SPR_FLAG_X_MSB: u8 = 0x01;
pub const C64_SPR_FLAG_MC: u8 = 0x02;
pub const C64_SPR_FLAG_DBL_X: u8 = 0x04;
pub const C64_SPR_FLAG_DBL_Y: u8 = 0x08;
pub const C64_SPR_FLAG_PRIO: u8 = 0x10;

pub const C64_ACK_MAGIC: u8 = 0xA6;
pub const C64_INPUT_MAGIC: u8 = 0xB6;
pub const C64_REPLY_HELLO: i32 = 0x01;
pub const C64_REPLY_ACK: i32 = 0x02;
pub const C64_REPLY_INPUT: i32 = 0x04;

#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct C64InputState {
    pub seq: u8,
    pub joy2: u8,
    pub joy1: u8,
    pub keys: [u8; 8],
    pub flags: u8,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct C64RasterEntry {
    pub line: u8,
    pub reg_lo: u8,
    pub val: u8,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct C64SpriteEntry {
    pub x_lo: u8,
    pub y: u8,
    pub ptr: u8,
    pub color: u8,
    pub flags: u8,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct C64SparseEntry {
    pub addr: u16,
    pub val: u8,
}

#[repr(C)]
pub struct C64PacketWriter {
    pub buf: *mut u8,
    pub max_len: usize,
    pub len: usize,
}

#[repr(C)]
pub struct C64Streamer {
    _private: [u8; 0],
}

extern "C" {
    pub fn c64_writer_init(w: *mut C64PacketWriter, buf: *mut u8, max_len: usize, seq: u8) -> i32;
    pub fn c64_writer_add_ping(w: *mut C64PacketWriter, token: u8) -> i32;
    pub fn c64_writer_add_sid_frame(w: *mut C64PacketWriter, regs: *const u8) -> i32;
    pub fn c64_writer_add_mem_write(w: *mut C64PacketWriter, addr: u16, len: u16, data: *const u8) -> i32;
    pub fn c64_writer_add_flip(w: *mut C64PacketWriter, vic_bank: u8, d018: u8, d016: u8, d011: u8) -> i32;
    pub fn c64_writer_add_raster_list(w: *mut C64PacketWriter, count: u8, entries: *const C64RasterEntry) -> i32;
    pub fn c64_writer_add_sprite_list(w: *mut C64PacketWriter, count: u8, entries: *const C64SpriteEntry) -> i32;
    pub fn c64_writer_add_mem_rle(w: *mut C64PacketWriter, addr: u16, enc_len: u16, data: *const u8) -> i32;
    pub fn c64_writer_add_digi_pcm(w: *mut C64PacketWriter, count: u8, samples: *const u8) -> i32;
    pub fn c64_writer_add_mem_sparse(w: *mut C64PacketWriter, count: u8, entries: *const C64SparseEntry) -> i32;
    pub fn c64_writer_add_mem_nibble(w: *mut C64PacketWriter, addr: u16, pair_count: u8, pairs: *const u8) -> i32;
    pub fn c64_writer_add_mem_xor_rle(w: *mut C64PacketWriter, addr: u16, enc_len: u16, data: *const u8) -> i32;
    pub fn c64_writer_add_ack_req(w: *mut C64PacketWriter, token: u8) -> i32;
    pub fn c64_writer_add_reu_play(w: *mut C64PacketWriter, cmd: u8) -> i32;
    pub fn c64_writer_add_input_sub(w: *mut C64PacketWriter, ip: *const u8, port: u16, interval: u8) -> i32;
    pub fn c64_writer_add_exit(w: *mut C64PacketWriter, mode: u8) -> i32;

    pub fn c64_rle_encode(src: *const u8, src_len: usize, dst: *mut u8, dst_max: usize) -> i32;
    pub fn c64_pack_u8_to_digi4(
        pcm_u8: *const u8,
        sample_count: usize,
        gain: f32,
        dst: *mut u8,
        dst_max: usize,
    ) -> i32;

    pub fn c64_streamer_create_ex(host: *const c_char, port: u16, local_port: u16) -> *mut C64Streamer;
    pub fn c64_streamer_destroy(streamer: *mut C64Streamer);
    pub fn c64_streamer_send_packet(streamer: *mut C64Streamer, buf: *const u8, len: usize) -> i32;
    pub fn c64_streamer_poll_replies(
        streamer: *mut C64Streamer,
        hello_port: *mut u16,
        ack_token: *mut u8,
    ) -> i32;
    pub fn c64_streamer_get_last_input(streamer: *mut C64Streamer, out: *mut C64InputState) -> i32;
}
