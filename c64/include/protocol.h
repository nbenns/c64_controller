#ifndef PROTOCOL_H
#define PROTOCOL_H

#include <stdint.h>

#define PROTO_MAGIC   0xC6
#define PROTO_VERSION 0x01

#define CHUNK_MEM_WRITE   0x01
#define CHUNK_SID_FRAME   0x02
#define CHUNK_RASTER_LIST 0x03
#define CHUNK_FLIP        0x04
#define CHUNK_PING        0x05

#pragma pack(push, 1)

typedef struct {
    uint8_t magic;       /* Always 0xC6 */
    uint8_t version;     /* Always 0x01 */
    uint8_t seq;         /* Rolling sequence number */
    uint8_t chunk_count; /* Number of chunks packed */
} packet_header_t;

typedef struct {
    uint8_t chunk_id;    /* CHUNK_PING (0x05) */
    uint8_t token;       /* Echo / border color value */
} chunk_ping_t;

typedef struct {
    uint8_t chunk_id;    /* CHUNK_SID_FRAME (0x02) */
    uint8_t regs[25];    /* 25 SID registers $D400-$D418 */
} chunk_sid_frame_t;

typedef struct {
    uint8_t chunk_id;    /* CHUNK_FLIP (0x04) */
    uint8_t vic_bank;    /* Target CIA2 bank (0-3) */
    uint8_t d018;        /* Target VIC $D018 setup */
    uint8_t d016;        /* Target VIC $D016 setup */
    uint8_t d011;        /* Target VIC $D011 setup */
} chunk_flip_t;

typedef struct {
    uint8_t line;        /* Raster line number */
    uint8_t reg_lo;      /* Register offset ($D000 + reg_lo) */
    uint8_t val;         /* Register value */
} raster_entry_t;

#pragma pack(pop)

#endif /* PROTOCOL_H */
