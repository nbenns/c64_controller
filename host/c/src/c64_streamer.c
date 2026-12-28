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
    size_t current_len;
    uint8_t chunk_count;

    if (!buf || max_len < 4) return -1;

    chunk_count = buf[3];
    /* Calculate current packet size */
    /* Header (4) + scan existing chunks, or track length if passed */
    /* For direct appending, we read header length + existing chunk data size */
    /* Simple approach: read chunk count and append at end of buffer */
    current_len = 4;
    /* Basic length calculation: if buffer contains header */
    if (max_len < current_len + 2) {
        return -1;
    }

    /* Seek end of current datagram payload */
    /* Note: caller maintains or passes populated buffer */
    /* Find offset from chunk count parsing */
    size_t offset = 4;
    for (uint8_t i = 0; i < chunk_count; i++) {
        if (offset >= max_len) return -1;
        uint8_t cid = buf[offset];
        if (cid == C64_CHUNK_MEM_WRITE) {
            if (offset + 5 > max_len) return -1;
            uint16_t data_len = buf[offset + 3] | (buf[offset + 4] << 8);
            offset += 5 + data_len;
        } else if (cid == C64_CHUNK_SID_FRAME) {
            offset += 1 + 25;
        } else if (cid == C64_CHUNK_RASTER_LIST) {
            if (offset + 2 > max_len) return -1;
            uint8_t count = buf[offset + 1];
            offset += 2 + (count * 3);
        } else if (cid == C64_CHUNK_FLIP) {
            offset += 1 + 4;
        } else if (cid == C64_CHUNK_PING) {
            offset += 1 + 1;
        } else {
            return -1; /* Unknown chunk */
        }
    }

    if (offset + 2 > max_len) {
        return -1;
    }

    buf[offset] = C64_CHUNK_PING;
    buf[offset + 1] = token;
    buf[3] = chunk_count + 1;

    return (int)(offset + 2);
}

int c64_packet_add_sid_frame(uint8_t *buf, size_t max_len, const uint8_t regs[25]) {
    if (!buf || !regs || max_len < 4) return -1;

    uint8_t chunk_count = buf[3];
    size_t offset = 4;
    for (uint8_t i = 0; i < chunk_count; i++) {
        if (offset >= max_len) return -1;
        uint8_t cid = buf[offset];
        if (cid == C64_CHUNK_MEM_WRITE) {
            if (offset + 5 > max_len) return -1;
            uint16_t data_len = buf[offset + 3] | (buf[offset + 4] << 8);
            offset += 5 + data_len;
        } else if (cid == C64_CHUNK_SID_FRAME) {
            offset += 1 + 25;
        } else if (cid == C64_CHUNK_RASTER_LIST) {
            if (offset + 2 > max_len) return -1;
            uint8_t count = buf[offset + 1];
            offset += 2 + (count * 3);
        } else if (cid == C64_CHUNK_FLIP) {
            offset += 1 + 4;
        } else if (cid == C64_CHUNK_PING) {
            offset += 1 + 1;
        } else {
            return -1;
        }
    }

    if (offset + 1 + 25 > max_len) {
        return -1;
    }

    buf[offset] = C64_CHUNK_SID_FRAME;
    memcpy(&buf[offset + 1], regs, 25);
    buf[3] = chunk_count + 1;

    return (int)(offset + 1 + 25);
}

int c64_packet_add_mem_write(uint8_t *buf, size_t max_len, uint16_t addr, uint16_t len, const uint8_t *data) {
    if (!buf || (!data && len > 0) || max_len < 4) return -1;

    uint8_t chunk_count = buf[3];
    size_t offset = 4;
    for (uint8_t i = 0; i < chunk_count; i++) {
        if (offset >= max_len) return -1;
        uint8_t cid = buf[offset];
        if (cid == C64_CHUNK_MEM_WRITE) {
            if (offset + 5 > max_len) return -1;
            uint16_t data_len = buf[offset + 3] | (buf[offset + 4] << 8);
            offset += 5 + data_len;
        } else if (cid == C64_CHUNK_SID_FRAME) {
            offset += 1 + 25;
        } else if (cid == C64_CHUNK_RASTER_LIST) {
            if (offset + 2 > max_len) return -1;
            uint8_t count = buf[offset + 1];
            offset += 2 + (count * 3);
        } else if (cid == C64_CHUNK_FLIP) {
            offset += 1 + 4;
        } else if (cid == C64_CHUNK_PING) {
            offset += 1 + 1;
        } else {
            return -1;
        }
    }

    if (offset + 5 + len > max_len) {
        return -1;
    }

    buf[offset] = C64_CHUNK_MEM_WRITE;
    buf[offset + 1] = (uint8_t)(addr & 0xFF);
    buf[offset + 2] = (uint8_t)((addr >> 8) & 0xFF);
    buf[offset + 3] = (uint8_t)(len & 0xFF);
    buf[offset + 4] = (uint8_t)((len >> 8) & 0xFF);
    if (len > 0) {
        memcpy(&buf[offset + 5], data, len);
    }
    buf[3] = chunk_count + 1;

    return (int)(offset + 5 + len);
}

int c64_packet_add_flip(uint8_t *buf, size_t max_len, uint8_t vic_bank, uint8_t d018, uint8_t d016, uint8_t d011) {
    if (!buf || max_len < 4) return -1;

    uint8_t chunk_count = buf[3];
    size_t offset = 4;
    for (uint8_t i = 0; i < chunk_count; i++) {
        if (offset >= max_len) return -1;
        uint8_t cid = buf[offset];
        if (cid == C64_CHUNK_MEM_WRITE) {
            if (offset + 5 > max_len) return -1;
            uint16_t data_len = buf[offset + 3] | (buf[offset + 4] << 8);
            offset += 5 + data_len;
        } else if (cid == C64_CHUNK_SID_FRAME) {
            offset += 1 + 25;
        } else if (cid == C64_CHUNK_RASTER_LIST) {
            if (offset + 2 > max_len) return -1;
            uint8_t count = buf[offset + 1];
            offset += 2 + (count * 3);
        } else if (cid == C64_CHUNK_FLIP) {
            offset += 1 + 4;
        } else if (cid == C64_CHUNK_PING) {
            offset += 1 + 1;
        } else {
            return -1;
        }
    }

    if (offset + 5 > max_len) {
        return -1;
    }

    buf[offset] = C64_CHUNK_FLIP;
    buf[offset + 1] = vic_bank;
    buf[offset + 2] = d018;
    buf[offset + 3] = d016;
    buf[offset + 4] = d011;
    buf[3] = chunk_count + 1;

    return (int)(offset + 5);
}

int c64_packet_add_raster_list(uint8_t *buf, size_t max_len, uint8_t count, const c64_raster_entry_t *entries) {
    if (!buf || (!entries && count > 0) || max_len < 4) return -1;

    uint8_t chunk_count = buf[3];
    size_t offset = 4;
    for (uint8_t i = 0; i < chunk_count; i++) {
        if (offset >= max_len) return -1;
        uint8_t cid = buf[offset];
        if (cid == C64_CHUNK_MEM_WRITE) {
            if (offset + 5 > max_len) return -1;
            uint16_t data_len = buf[offset + 3] | (buf[offset + 4] << 8);
            offset += 5 + data_len;
        } else if (cid == C64_CHUNK_SID_FRAME) {
            offset += 1 + 25;
        } else if (cid == C64_CHUNK_RASTER_LIST) {
            if (offset + 2 > max_len) return -1;
            uint8_t count_ex = buf[offset + 1];
            offset += 2 + (count_ex * 3);
        } else if (cid == C64_CHUNK_FLIP) {
            offset += 1 + 4;
        } else if (cid == C64_CHUNK_PING) {
            offset += 1 + 1;
        } else {
            return -1;
        }
    }

    size_t required = 2 + (count * 3);
    if (offset + required > max_len) {
        return -1;
    }

    buf[offset] = C64_CHUNK_RASTER_LIST;
    buf[offset + 1] = count;
    for (uint8_t k = 0; k < count; k++) {
        buf[offset + 2 + (k * 3)]     = entries[k].line;
        buf[offset + 2 + (k * 3) + 1] = entries[k].reg_lo;
        buf[offset + 2 + (k * 3) + 2] = entries[k].val;
    }
    buf[3] = chunk_count + 1;

    return (int)(offset + required);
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
