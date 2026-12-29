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

int c64_streamer_poll_hello(c64_streamer_t *streamer, uint16_t *port) {
    if (!streamer || !port) return 0;
    int found = 0;
    for (;;) {
        char data[64];
        struct sockaddr_in from;
#if defined(_WIN32)
        int fromlen = sizeof(from);
#else
        socklen_t fromlen = sizeof(from);
#endif
        int n = (int)recvfrom(streamer->sock, data, sizeof(data) - 1, 0,
                              (struct sockaddr *)&from, &fromlen);
        if (n <= 0) break;
        data[n] = '\0';
        if (strncmp(data, C64_HELLO_MAGIC, sizeof(C64_HELLO_MAGIC) - 1) == 0) {
            *port = ntohs(from.sin_port);
            found = 1;
        }
    }
    if (found) {
        streamer->target_addr.sin_port = htons(*port);
    }
    return found;
}

int c64_streamer_send_packet(c64_streamer_t *streamer, const uint8_t *buf, size_t len) {
    if (!streamer || !buf || len == 0) return -1;
    uint16_t learned_port = 0;
    (void)c64_streamer_poll_hello(streamer, &learned_port);
    ssize_t sent = sendto(streamer->sock, (const char *)buf, len, 0,
                          (struct sockaddr *)&streamer->target_addr, sizeof(streamer->target_addr));
    return (sent == (ssize_t)len) ? 0 : -1;
}
