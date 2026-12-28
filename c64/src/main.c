#include <stdint.h>
#include "memory_map.h"
#include "protocol.h"
#include "vic.h"
#include "sid.h"
#include "uci.h"

static void print_status(const char *msg) {
    volatile unsigned char *screen = DEFAULT_SCREEN_RAM;
    volatile unsigned char *color = DEFAULT_COLOR_RAM;
    unsigned int i = 0;

    while (msg[i] != '\0' && i < 40) {
        unsigned char c = msg[i];
        if (c >= 'A' && c <= 'Z') c = c - 'A' + 1;
        else if (c >= 'a' && c <= 'z') c = c - 'a' + 1;
        else if (c >= '0' && c <= '9') c = c - '0' + 48;
        
        screen[i] = c;
        color[i] = COLOR_WHITE;
        i++;
    }
}

int main(void) {
    packet_header_t *hdr;
    uint8_t *rx_buf = (uint8_t *)UDP_RX_BUFFER;
    uint16_t len;
    uint16_t offset;
    uint8_t i;
    uint16_t k;

    /* Set border & background to black */
    VIC_BORDER = COLOR_BLACK;
    VIC_BG0 = COLOR_BLACK;

    /* Initialize SID sound chip & ring buffer */
    sid_init();

    print_status("C64 ULTIMATE II+ DEMO ENGINE SKEL");

    /* Step 1: Detect Ultimate II+ Command Interface */
    if (!uci_init()) {
        VIC_BORDER = COLOR_RED;
        print_status("ERROR: UCI NOT DETECTED!");
        while (1); /* Halt */
    }

    /* Step 2: Open UDP socket on port 6400 */
    if (uci_open_udp_socket(6400) != 0) {
        VIC_BORDER = COLOR_ORANGE;
        print_status("ERROR: UDP BIND FAILED!");
        while (1); /* Halt */
    }

    VIC_BORDER = COLOR_GREEN;
    print_status("UCI UDP READY PORT 6400");

    /* Step 3: Main non-blocking receive loop */
    while (1) {
        /* Pop 25 bytes to SID chip on VBLANK frame transition */
        sid_ring_pop_to_hardware();

        len = uci_poll_packet(rx_buf, UDP_RX_BUFFER_SIZE);
        if (len < sizeof(packet_header_t)) {
            continue;
        }

        hdr = (packet_header_t *)rx_buf;
        if (hdr->magic != PROTO_MAGIC || hdr->version != PROTO_VERSION) {
            continue;
        }

        /* Parse chunks */
        offset = sizeof(packet_header_t);
        for (i = 0; i < hdr->chunk_count && offset < len; i++) {
            uint8_t chunk_id = rx_buf[offset];

            if (chunk_id == CHUNK_PING) {
                chunk_ping_t *ping = (chunk_ping_t *)&rx_buf[offset];
                if (offset + sizeof(chunk_ping_t) <= len) {
                    /* Flash border color with token value */
                    VIC_BORDER = ping->token & 0x0F;
                }
                offset += sizeof(chunk_ping_t);
            } else if (chunk_id == CHUNK_SID_FRAME) {
                chunk_sid_frame_t *sid_chunk = (chunk_sid_frame_t *)&rx_buf[offset];
                if (offset + sizeof(chunk_sid_frame_t) <= len) {
                    /* Push 25 bytes into SID ring buffer */
                    sid_ring_push(sid_chunk->regs);
                }
                offset += sizeof(chunk_sid_frame_t);
            } else if (chunk_id == CHUNK_MEM_WRITE) {
                if (offset + 5 <= len) {
                    uint16_t dest_addr = rx_buf[offset + 1] | ((uint16_t)rx_buf[offset + 2] << 8);
                    uint16_t payload_len = rx_buf[offset + 3] | ((uint16_t)rx_buf[offset + 4] << 8);
                    
                    if (offset + 5 + payload_len <= len) {
                        volatile uint8_t *dest = (volatile uint8_t *)dest_addr;
                        uint8_t *src = &rx_buf[offset + 5];
                        for (k = 0; k < payload_len; k++) {
                            dest[k] = src[k];
                        }
                    }
                    offset += 5 + payload_len;
                } else {
                    break;
                }
            } else if (chunk_id == CHUNK_FLIP) {
                chunk_flip_t *flip = (chunk_flip_t *)&rx_buf[offset];
                if (offset + sizeof(chunk_flip_t) <= len) {
                    /* Set VIC Bank (CIA2 Port A $DD00) and registers */
                    CIA2_PORT_A = (CIA2_PORT_A & 0xFC) | ((3 - flip->vic_bank) & 0x03);
                    VIC_MEMORY = flip->d018;
                    VIC_CTRL2 = flip->d016;
                    VIC_CTRL1 = flip->d011;
                }
                offset += sizeof(chunk_flip_t);
            } else {
                /* Unknown chunk ID, abort chunk loop */
                break;
            }
        }
    }

    return 0;
}
