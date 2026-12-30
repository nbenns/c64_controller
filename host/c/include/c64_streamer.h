#ifndef C64_STREAMER_H
#define C64_STREAMER_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Protocol Constants */
#define C64_PROTO_MAGIC   0xC6
#define C64_PROTO_VERSION 0x01

/* Chunk Identifiers */
#define C64_CHUNK_MEM_WRITE   0x01
#define C64_CHUNK_SID_FRAME   0x02
#define C64_CHUNK_RASTER_LIST 0x03
#define C64_CHUNK_FLIP        0x04
#define C64_CHUNK_PING        0x05
#define C64_CHUNK_SPRITE_LIST 0x06
#define C64_CHUNK_MEM_RLE     0x07
#define C64_CHUNK_DIGI_PCM    0x08
#define C64_CHUNK_MEM_SPARSE  0x09
#define C64_CHUNK_MEM_NIBBLE  0x0A
#define C64_CHUNK_MEM_XOR_RLE 0x0B
#define C64_CHUNK_ACK_REQ     0x0C
#define C64_CHUNK_REU_PLAY    0x0D
#define C64_CHUNK_INPUT_SUB   0x0E
#define C64_CHUNK_EXIT        0x0F

/* Upstream INPUT_STATE (0xB6) joystick bits (active-high, inverted from CIA1) */
#define C64_JOY_UP            0x01
#define C64_JOY_DOWN          0x02
#define C64_JOY_LEFT          0x04
#define C64_JOY_RIGHT         0x08
#define C64_JOY_FIRE          0x10

typedef struct {
    uint8_t seq;
    uint8_t joy2;
    uint8_t joy1;
    uint8_t keys[8];
    uint8_t flags;
} c64_input_state_t;

/* Struct for Sparse Single-Byte Memory Write (live delta updates) */
typedef struct {
    uint16_t addr;
    uint8_t val;
} c64_sparse_entry_t;

/* Sprite list flags */
#define C64_SPR_FLAG_X_MSB  0x01
#define C64_SPR_FLAG_MC     0x02
#define C64_SPR_FLAG_DBL_X  0x04
#define C64_SPR_FLAG_DBL_Y  0x08
#define C64_SPR_FLAG_PRIO   0x10

/* Struct for Raster Split Entry */
typedef struct {
    uint8_t line;
    uint8_t reg_lo;
    uint8_t val;
} c64_raster_entry_t;

/* Struct for Multiplexed Sprite Entry (host sorts by ascending y) */
typedef struct {
    uint8_t x_lo;
    uint8_t y;
    uint8_t ptr;
    uint8_t color;
    uint8_t flags;
} c64_sprite_entry_t;

/* Dynamic Context Handle (Opaque) */
typedef struct c64_streamer c64_streamer_t;

/* Zero-heap O(1) cursor-based packet writer (avoids rescanning on every append) */
typedef struct {
    uint8_t *buf;
    size_t max_len;
    size_t len;
} c64_packet_writer_t;

int c64_writer_init(c64_packet_writer_t *w, uint8_t *buf, size_t max_len, uint8_t seq);
int c64_writer_add_ping(c64_packet_writer_t *w, uint8_t token);
int c64_writer_add_sid_frame(c64_packet_writer_t *w, const uint8_t regs[25]);
int c64_writer_add_mem_write(c64_packet_writer_t *w, uint16_t addr, uint16_t len, const uint8_t *data);
int c64_writer_add_flip(c64_packet_writer_t *w, uint8_t vic_bank, uint8_t d018, uint8_t d016, uint8_t d011);
int c64_writer_add_raster_list(c64_packet_writer_t *w, uint8_t count, const c64_raster_entry_t *entries);
int c64_writer_add_sprite_list(c64_packet_writer_t *w, uint8_t count, const c64_sprite_entry_t *entries);
int c64_writer_add_mem_rle(c64_packet_writer_t *w, uint16_t addr, uint16_t enc_len, const uint8_t *data);
int c64_writer_add_digi_pcm(c64_packet_writer_t *w, uint8_t count, const uint8_t *samples);
int c64_writer_add_mem_sparse(c64_packet_writer_t *w, uint8_t count, const c64_sparse_entry_t *entries);
int c64_writer_add_mem_nibble(c64_packet_writer_t *w, uint16_t addr, uint8_t pair_count, const uint8_t *pairs);
int c64_writer_add_mem_xor_rle(c64_packet_writer_t *w, uint16_t addr, uint16_t enc_len, const uint8_t *data);
int c64_writer_add_ack_req(c64_packet_writer_t *w, uint8_t token);
int c64_writer_add_reu_play(c64_packet_writer_t *w, uint8_t cmd);
int c64_writer_add_input_sub(c64_packet_writer_t *w, const uint8_t ip[4], uint16_t port, uint8_t interval);
int c64_writer_add_exit(c64_packet_writer_t *w, uint8_t mode);

/* Buffer Builder API (Pure Data / FFI Friendly) */
int c64_packet_init(uint8_t *buf, size_t max_len, uint8_t seq);
int c64_packet_add_ping(uint8_t *buf, size_t max_len, uint8_t token);
int c64_packet_add_sid_frame(uint8_t *buf, size_t max_len, const uint8_t regs[25]);
int c64_packet_add_mem_write(uint8_t *buf, size_t max_len, uint16_t addr, uint16_t len, const uint8_t *data);
int c64_packet_add_flip(uint8_t *buf, size_t max_len, uint8_t vic_bank, uint8_t d018, uint8_t d016, uint8_t d011);
int c64_packet_add_raster_list(uint8_t *buf, size_t max_len, uint8_t count, const c64_raster_entry_t *entries);
int c64_packet_add_sprite_list(uint8_t *buf, size_t max_len, uint8_t count, const c64_sprite_entry_t *entries);
int c64_packet_add_mem_rle(uint8_t *buf, size_t max_len, uint16_t addr, uint16_t enc_len, const uint8_t *data);
int c64_packet_add_digi_pcm(uint8_t *buf, size_t max_len, uint8_t count, const uint8_t *samples);
int c64_packet_add_mem_sparse(uint8_t *buf, size_t max_len, uint8_t count, const c64_sparse_entry_t *entries);
int c64_packet_add_mem_nibble(uint8_t *buf, size_t max_len, uint16_t addr, uint8_t pair_count, const uint8_t *pairs);
int c64_packet_add_mem_xor_rle(uint8_t *buf, size_t max_len, uint16_t addr, uint16_t enc_len, const uint8_t *data);
int c64_packet_add_ack_req(uint8_t *buf, size_t max_len, uint8_t token);
int c64_packet_add_reu_play(uint8_t *buf, size_t max_len, uint8_t cmd);
int c64_packet_add_input_sub(uint8_t *buf, size_t max_len, const uint8_t ip[4], uint16_t port, uint8_t interval);
int c64_packet_add_exit(uint8_t *buf, size_t max_len, uint8_t mode);

#define C64_ACK_MAGIC     0xA6
#define C64_INPUT_MAGIC   0xB6
#define C64_REPLY_HELLO   0x01
#define C64_REPLY_ACK     0x02
#define C64_REPLY_INPUT   0x04

/* Codec helpers (PackBits RLE matching MEM_RLE/MEM_XOR_RLE, 4-bit digi PCM packing) */
int c64_rle_encode(const uint8_t *src, size_t src_len, uint8_t *dst, size_t dst_max);
int c64_pack_u8_to_digi4(const uint8_t *pcm_u8, size_t sample_count, float gain, uint8_t *dst, size_t dst_max);

/* Transport API */
c64_streamer_t* c64_streamer_create(const char *host, uint16_t port);
c64_streamer_t* c64_streamer_create_ex(const char *host, uint16_t port, uint16_t local_port);
void c64_streamer_destroy(c64_streamer_t *streamer);
int c64_streamer_send_packet(c64_streamer_t *streamer, const uint8_t *buf, size_t len);
/* Firmware < 3.16 fallback: read a queued C64U-HELLO and return its source port in *port.
   Returns 1 when a HELLO was received, 0 otherwise. */
int c64_streamer_poll_hello(c64_streamer_t *streamer, uint16_t *port);
/* Drain queued UDP replies without discarding either type.
   Returns bitmask: C64_REPLY_HELLO (0x01), C64_REPLY_ACK (0x02), and/or C64_REPLY_INPUT (0x04). */
int c64_streamer_poll_replies(c64_streamer_t *streamer, uint16_t *hello_port, uint8_t *ack_token);
/* Return 1 and copy latest decoded INPUT_STATE (0xB6) when one was received. */
int c64_streamer_get_last_input(c64_streamer_t *streamer, c64_input_state_t *out);

#ifdef __cplusplus
}
#endif

#endif /* C64_STREAMER_H */
