#include "c64_streamer.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
  #include <winsock2.h>
  #include <ws2tcpip.h>
  #pragma comment(lib, "ws2_32.lib")
#else
  #include <sys/types.h>
  #include <sys/socket.h>
  #include <netinet/in.h>
  #include <arpa/inet.h>
  #include <fcntl.h>
  #include <unistd.h>
#endif

#define C64_HELLO_MAGIC "C64U-HELLO"

struct c64_streamer {
    int sock;
    struct sockaddr_in target_addr;
};

static int packet_end_offset(const uint8_t *buf, size_t max_len, size_t *out_offset) {
    uint8_t chunk_count;
    size_t offset = 4;
    uint8_t i;

    if (!buf || max_len < 4) return -1;
    chunk_count = buf[3];

    for (i = 0; i < chunk_count; i++) {
        uint8_t cid;
        if (offset >= max_len) return -1;
        cid = buf[offset];
        if (cid == C64_CHUNK_MEM_WRITE) {
            uint16_t data_len;
            if (offset + 5 > max_len) return -1;
            data_len = (uint16_t)(buf[offset + 3] | ((uint16_t)buf[offset + 4] << 8));
            if (offset + 5 + data_len > max_len) return -1;
            offset += 5 + data_len;
        } else if (cid == C64_CHUNK_SID_FRAME) {
            if (offset + 26 > max_len) return -1;
            offset += 26;
        } else if (cid == C64_CHUNK_RASTER_LIST) {
            uint8_t count;
            if (offset + 2 > max_len) return -1;
            count = buf[offset + 1];
            if (offset + 2 + (size_t)count * 3 > max_len) return -1;
            offset += 2 + ((size_t)count * 3);
        } else if (cid == C64_CHUNK_FLIP) {
            if (offset + 5 > max_len) return -1;
            offset += 5;
        } else if (cid == C64_CHUNK_PING) {
            if (offset + 2 > max_len) return -1;
            offset += 2;
        } else if (cid == C64_CHUNK_SPRITE_LIST) {
            uint8_t count;
            if (offset + 2 > max_len) return -1;
            count = buf[offset + 1];
            if (offset + 2 + (size_t)count * 5 > max_len) return -1;
            offset += 2 + ((size_t)count * 5);
        } else if (cid == C64_CHUNK_MEM_RLE) {
            uint16_t enc_len;
            if (offset + 5 > max_len) return -1;
            enc_len = (uint16_t)(buf[offset + 3] | ((uint16_t)buf[offset + 4] << 8));
            if (offset + 5 + enc_len > max_len) return -1;
            offset += 5 + enc_len;
        } else if (cid == C64_CHUNK_DIGI_PCM) {
            uint8_t count;
            if (offset + 2 > max_len) return -1;
            count = buf[offset + 1];
            if (offset + 2 + (size_t)count > max_len) return -1;
            offset += 2 + (size_t)count;
        } else if (cid == C64_CHUNK_MEM_SPARSE) {
            uint8_t count;
            if (offset + 2 > max_len) return -1;
            count = buf[offset + 1];
            if (offset + 2 + (size_t)count * 3 > max_len) return -1;
            offset += 2 + ((size_t)count * 3);
        } else if (cid == C64_CHUNK_MEM_NIBBLE) {
            uint8_t pair_count;
            if (offset + 4 > max_len) return -1;
            pair_count = buf[offset + 3];
            if (offset + 4 + (size_t)pair_count > max_len) return -1;
            offset += 4 + (size_t)pair_count;
        } else if (cid == C64_CHUNK_MEM_XOR_RLE) {
            uint16_t enc_len;
            if (offset + 5 > max_len) return -1;
            enc_len = (uint16_t)(buf[offset + 3] | ((uint16_t)buf[offset + 4] << 8));
            if (offset + 5 + enc_len > max_len) return -1;
            offset += 5 + enc_len;
        } else if (cid == C64_CHUNK_ACK_REQ) {
            if (offset + 2 > max_len) return -1;
            offset += 2;
        } else if (cid == C64_CHUNK_REU_PLAY) {
            if (offset + 2 > max_len) return -1;
            offset += 2;
        } else {
            return -1; /* Unknown chunk */
        }
    }

    *out_offset = offset;
    return 0;
}

int c64_packet_init(uint8_t *buf, size_t max_len, uint8_t seq) {
    if (!buf || max_len < 4) {
        return -1;
    }
    buf[0] = C64_PROTO_MAGIC;   /* 0xC6 */
    buf[1] = C64_PROTO_VERSION; /* 0x01 */
    buf[2] = seq;
    buf[3] = 0;                 /* chunk_count initialized to 0 */
    return 4;
}

int c64_packet_add_ping(uint8_t *buf, size_t max_len, uint8_t token) {
    size_t offset;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    if (offset + 2 > max_len) return -1;

    buf[offset] = C64_CHUNK_PING;
    buf[offset + 1] = token;
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + 2);
}

int c64_packet_add_sid_frame(uint8_t *buf, size_t max_len, const uint8_t regs[25]) {
    size_t offset;
    if (!regs) return -1;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    if (offset + 26 > max_len) return -1;

    buf[offset] = C64_CHUNK_SID_FRAME;
    memcpy(&buf[offset + 1], regs, 25);
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + 26);
}

int c64_packet_add_mem_write(uint8_t *buf, size_t max_len, uint16_t addr, uint16_t len, const uint8_t *data) {
    size_t offset;
    if (!data && len > 0) return -1;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    if (offset + 5 + len > max_len) return -1;

    buf[offset] = C64_CHUNK_MEM_WRITE;
    buf[offset + 1] = (uint8_t)(addr & 0xFF);
    buf[offset + 2] = (uint8_t)((addr >> 8) & 0xFF);
    buf[offset + 3] = (uint8_t)(len & 0xFF);
    buf[offset + 4] = (uint8_t)((len >> 8) & 0xFF);
    if (len > 0) {
        memcpy(&buf[offset + 5], data, len);
    }
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + 5 + len);
}

int c64_packet_add_flip(uint8_t *buf, size_t max_len, uint8_t vic_bank, uint8_t d018, uint8_t d016, uint8_t d011) {
    size_t offset;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    if (offset + 5 > max_len) return -1;

    buf[offset] = C64_CHUNK_FLIP;
    buf[offset + 1] = vic_bank;
    buf[offset + 2] = d018;
    buf[offset + 3] = d016;
    buf[offset + 4] = d011;
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + 5);
}

int c64_packet_add_raster_list(uint8_t *buf, size_t max_len, uint8_t count, const c64_raster_entry_t *entries) {
    size_t offset;
    size_t required;
    uint8_t k;

    if (!entries && count > 0) return -1;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    required = 2 + ((size_t)count * 3);
    if (offset + required > max_len) return -1;

    buf[offset] = C64_CHUNK_RASTER_LIST;
    buf[offset + 1] = count;
    for (k = 0; k < count; k++) {
        buf[offset + 2 + ((size_t)k * 3)]     = entries[k].line;
        buf[offset + 2 + ((size_t)k * 3) + 1] = entries[k].reg_lo;
        buf[offset + 2 + ((size_t)k * 3) + 2] = entries[k].val;
    }
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + required);
}

int c64_packet_add_sprite_list(uint8_t *buf, size_t max_len, uint8_t count, const c64_sprite_entry_t *entries) {
    size_t offset;
    size_t required;
    uint8_t k;

    if (count > 48) return -1;
    if (!entries && count > 0) return -1;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    required = 2 + ((size_t)count * 5);
    if (offset + required > max_len) return -1;

    buf[offset] = C64_CHUNK_SPRITE_LIST;
    buf[offset + 1] = count;
    for (k = 0; k < count; k++) {
        size_t base = offset + 2 + ((size_t)k * 5);
        buf[base + 0] = entries[k].x_lo;
        buf[base + 1] = entries[k].y;
        buf[base + 2] = entries[k].ptr;
        buf[base + 3] = entries[k].color;
        buf[base + 4] = entries[k].flags;
    }
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + required);
}

int c64_packet_add_mem_rle(uint8_t *buf, size_t max_len, uint16_t addr, uint16_t enc_len, const uint8_t *data) {
    size_t offset;
    if (!data && enc_len > 0) return -1;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    if (offset + 5 + enc_len > max_len) return -1;

    buf[offset] = C64_CHUNK_MEM_RLE;
    buf[offset + 1] = (uint8_t)(addr & 0xFF);
    buf[offset + 2] = (uint8_t)((addr >> 8) & 0xFF);
    buf[offset + 3] = (uint8_t)(enc_len & 0xFF);
    buf[offset + 4] = (uint8_t)((enc_len >> 8) & 0xFF);
    if (enc_len > 0) {
        memcpy(&buf[offset + 5], data, enc_len);
    }
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + 5 + enc_len);
}

int c64_packet_add_digi_pcm(uint8_t *buf, size_t max_len, uint8_t count, const uint8_t *samples) {
    size_t offset;
    if (!samples && count > 0) return -1;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    if (offset + 2 + (size_t)count > max_len) return -1;

    buf[offset] = C64_CHUNK_DIGI_PCM;
    buf[offset + 1] = count;
    if (count > 0) {
        memcpy(&buf[offset + 2], samples, count);
    }
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + 2 + (size_t)count);
}

int c64_packet_add_mem_sparse(uint8_t *buf, size_t max_len, uint8_t count, const c64_sparse_entry_t *entries) {
    size_t offset;
    size_t required;
    uint8_t k;

    if (count > 250) return -1;
    if (!entries && count > 0) return -1;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    required = 2 + ((size_t)count * 3);
    if (offset + required > max_len) return -1;

    buf[offset] = C64_CHUNK_MEM_SPARSE;
    buf[offset + 1] = count;
    for (k = 0; k < count; k++) {
        size_t base = offset + 2 + ((size_t)k * 3);
        buf[base + 0] = (uint8_t)(entries[k].addr & 0xFF);
        buf[base + 1] = (uint8_t)((entries[k].addr >> 8) & 0xFF);
        buf[base + 2] = entries[k].val;
    }
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + required);
}

int c64_packet_add_mem_nibble(uint8_t *buf, size_t max_len, uint16_t addr, uint8_t pair_count, const uint8_t *pairs) {
    size_t offset;
    if (!pairs && pair_count > 0) return -1;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    if (offset + 4 + (size_t)pair_count > max_len) return -1;

    buf[offset] = C64_CHUNK_MEM_NIBBLE;
    buf[offset + 1] = (uint8_t)(addr & 0xFF);
    buf[offset + 2] = (uint8_t)((addr >> 8) & 0xFF);
    buf[offset + 3] = pair_count;
    if (pair_count > 0) {
        memcpy(&buf[offset + 4], pairs, pair_count);
    }
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + 4 + (size_t)pair_count);
}

int c64_packet_add_mem_xor_rle(uint8_t *buf, size_t max_len, uint16_t addr, uint16_t enc_len, const uint8_t *data) {
    size_t offset;
    if (!data && enc_len > 0) return -1;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    if (offset + 5 + enc_len > max_len) return -1;

    buf[offset] = C64_CHUNK_MEM_XOR_RLE;
    buf[offset + 1] = (uint8_t)(addr & 0xFF);
    buf[offset + 2] = (uint8_t)((addr >> 8) & 0xFF);
    buf[offset + 3] = (uint8_t)(enc_len & 0xFF);
    buf[offset + 4] = (uint8_t)((enc_len >> 8) & 0xFF);
    if (enc_len > 0) {
        memcpy(&buf[offset + 5], data, enc_len);
    }
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + 5 + enc_len);
}

int c64_packet_add_ack_req(uint8_t *buf, size_t max_len, uint8_t token) {
    size_t offset;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    if (offset + 2 > max_len) return -1;

    buf[offset] = C64_CHUNK_ACK_REQ;
    buf[offset + 1] = token;
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + 2);
}

int c64_packet_add_reu_play(uint8_t *buf, size_t max_len, uint8_t cmd) {
    size_t offset;
    if (packet_end_offset(buf, max_len, &offset) != 0) return -1;
    if (offset + 2 > max_len) return -1;

    buf[offset] = C64_CHUNK_REU_PLAY;
    buf[offset + 1] = cmd;
    buf[3] = (uint8_t)(buf[3] + 1);
    return (int)(offset + 2);
}

c64_streamer_t* c64_streamer_create(const char *host, uint16_t port) {
    c64_streamer_t *st = (c64_streamer_t *)calloc(1, sizeof(c64_streamer_t));
    if (!st) return NULL;

#if defined(_WIN32)
    WSADATA wsa;
    WSAStartup(MAKEWORD(2, 2), &wsa);
#endif

    st->sock = socket(AF_INET, SOCK_DGRAM, 0);
    if (st->sock < 0) {
        free(st);
        return NULL;
    }

    /* Ultimate II+ UCI UDP sockets filter by remote source port: send from 6400. */
    {
        int reuse = 1;
        struct sockaddr_in local_addr;
        setsockopt(st->sock, SOL_SOCKET, SO_REUSEADDR, (const char *)&reuse, sizeof(reuse));
        memset(&local_addr, 0, sizeof(local_addr));
        local_addr.sin_family = AF_INET;
        local_addr.sin_addr.s_addr = htonl(INADDR_ANY);
        local_addr.sin_port = htons(6400);
        (void)bind(st->sock, (struct sockaddr *)&local_addr, sizeof(local_addr));
    }

    st->target_addr.sin_family = AF_INET;
    st->target_addr.sin_port = htons(port);
    inet_pton(AF_INET, host, &st->target_addr.sin_addr);

#if defined(_WIN32)
    {
        u_long nonblock = 1;
        ioctlsocket(st->sock, FIONBIO, &nonblock);
    }
#else
    {
        int flags = fcntl(st->sock, F_GETFL, 0);
        if (flags >= 0) fcntl(st->sock, F_SETFL, flags | O_NONBLOCK);
    }
#endif

    return st;
}

void c64_streamer_destroy(c64_streamer_t *streamer) {
    if (!streamer) return;
    if (streamer->sock >= 0) {
#if defined(_WIN32)
        closesocket(streamer->sock);
        WSACleanup();
#else
        close(streamer->sock);
#endif
    }
    free(streamer);
}

int c64_rle_encode(const uint8_t *src, size_t src_len, uint8_t *dst, size_t dst_max) {
    size_t i = 0;
    size_t out = 0;

    if (!dst || (!src && src_len > 0)) return -1;

    while (i < src_len) {
        size_t run = 1;
        while (i + run < src_len && src[i + run] == src[i] && run < 129) {
            run++;
        }
        if (run >= 3 || (run == 2 && i + 2 == src_len)) {
            if (out + 2 > dst_max) return -1;
            dst[out++] = (uint8_t)(0x80 | (run - 2));
            dst[out++] = src[i];
            i += run;
            continue;
        }
        {
            size_t lit_start = i;
            size_t lit_len;
            i++;
            while (i < src_len && (i - lit_start) < 128) {
                if (i + 2 < src_len && src[i] == src[i + 1] && src[i] == src[i + 2]) {
                    break;
                }
                i++;
            }
            lit_len = i - lit_start;
            if (out + 1 + lit_len > dst_max) return -1;
            dst[out++] = (uint8_t)(lit_len - 1);
            memcpy(&dst[out], &src[lit_start], lit_len);
            out += lit_len;
        }
    }
    return (int)out;
}

int c64_pack_u8_to_digi4(const uint8_t *pcm_u8, size_t sample_count, float gain, uint8_t *dst, size_t dst_max) {
    size_t pairs = sample_count / 2;
    size_t i;
    float scale = (15.0f / 255.0f) * gain;

    if (!dst || (!pcm_u8 && pairs > 0)) return -1;
    if (pairs > dst_max) return -1;

    for (i = 0; i < pairs; i++) {
        float f0 = 7.5f + ((float)pcm_u8[i * 2] - 127.5f) * scale;
        float f1 = 7.5f + ((float)pcm_u8[i * 2 + 1] - 127.5f) * scale;
        int s0 = (int)(f0 >= 0.0f ? f0 + 0.5f : f0 - 0.5f);
        int s1 = (int)(f1 >= 0.0f ? f1 + 0.5f : f1 - 0.5f);
        if (s0 < 0) s0 = 0; else if (s0 > 15) s0 = 15;
        if (s1 < 0) s1 = 0; else if (s1 > 15) s1 = 15;
        dst[i] = (uint8_t)((s0 << 4) | s1);
    }
    return (int)pairs;
}

int c64_streamer_poll_replies(c64_streamer_t *streamer, uint16_t *hello_port, uint8_t *ack_token) {
    int flags = 0;
    uint16_t last_port = 0;
    if (!streamer) return 0;

    for (;;) {
        uint8_t data[64];
        struct sockaddr_in from;
#if defined(_WIN32)
        int fromlen = sizeof(from);
#else
        socklen_t fromlen = sizeof(from);
#endif
        int n = (int)recvfrom(streamer->sock, (char *)data, sizeof(data) - 1, 0,
                              (struct sockaddr *)&from, &fromlen);
        if (n <= 0) break;
        if (n >= (int)(sizeof(C64_HELLO_MAGIC) - 1) &&
            memcmp(data, C64_HELLO_MAGIC, sizeof(C64_HELLO_MAGIC) - 1) == 0) {
            last_port = ntohs(from.sin_port);
            if (hello_port) *hello_port = last_port;
            flags |= C64_REPLY_HELLO;
        } else if (n == 2 && data[0] == C64_ACK_MAGIC) {
            if (ack_token) *ack_token = data[1];
            flags |= C64_REPLY_ACK;
        }
    }
    if (flags & C64_REPLY_HELLO) {
        streamer->target_addr.sin_port = htons(last_port);
    }
    return flags;
}

int c64_streamer_poll_hello(c64_streamer_t *streamer, uint16_t *port) {
    if (!streamer || !port) return 0;
    return (c64_streamer_poll_replies(streamer, port, NULL) & C64_REPLY_HELLO) ? 1 : 0;
}

int c64_streamer_send_packet(c64_streamer_t *streamer, const uint8_t *buf, size_t len) {
    if (!streamer || !buf || len == 0) return -1;
    uint16_t learned_port = 0;
    (void)c64_streamer_poll_hello(streamer, &learned_port);
    ssize_t sent = sendto(streamer->sock, (const char *)buf, len, 0,
                          (struct sockaddr *)&streamer->target_addr, sizeof(streamer->target_addr));
    return (sent == (ssize_t)len) ? 0 : -1;
}
