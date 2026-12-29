#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>
#include "c64_streamer.h"

int main(void) {
    uint8_t buf[512];
    int len;

    printf("[C Test] Testing c64_packet_init & c64_packet_add_ping...\n");
    len = c64_packet_init(buf, sizeof(buf), 1);
    assert(len == 4);
    assert(buf[0] == 0xC6);
    assert(buf[1] == 0x01);
    assert(buf[2] == 0x01);
    assert(buf[3] == 0x00);

    len = c64_packet_add_ping(buf, sizeof(buf), 0x42);
    assert(len == 6);
    assert(buf[3] == 1);
    assert(buf[4] == 0x05);
    assert(buf[5] == 0x42);

    c64_raster_entry_t r_entries[2] = {
        {150, 0x20, 0x02},
        {200, 0x20, 0x00}
    };
    len = c64_packet_add_raster_list(buf, sizeof(buf), 2, r_entries);
    assert(len == 14);
    assert(buf[3] == 2);
    assert(buf[6] == 0x03);
    assert(buf[7] == 2);
    assert(buf[8] == 150);
    assert(buf[9] == 0x20);
    assert(buf[10] == 0x02);
    assert(buf[11] == 200);

    printf("[C Test] Hex: ");
    for (int i = 0; i < len; i++) {
        printf("%02x", buf[i]);
    }
    printf("\n");
    assert(memcmp(buf, "\xc6\x01\x01\x02\x05\x42\x03\x02\x96\x20\x02\xc8\x20\x00", 14) == 0);

    printf("[C Test] Testing c64_packet_add_sid_frame...\n");
    uint8_t sid_regs[25];
    for (int i = 0; i < 25; i++) sid_regs[i] = (uint8_t)(i + 1);
    len = c64_packet_init(buf, sizeof(buf), 2);
    assert(len == 4);
    len = c64_packet_add_sid_frame(buf, sizeof(buf), sid_regs);
    assert(len == 4 + 1 + 25);
    assert(buf[3] == 1);
    assert(buf[4] == C64_CHUNK_SID_FRAME);
    assert(memcmp(&buf[5], sid_regs, 25) == 0);

    printf("[C Test] Testing c64_packet_add_mem_write & c64_packet_add_flip...\n");
    const uint8_t mem_data[] = { 'H', 'I', '!' };
    len = c64_packet_init(buf, sizeof(buf), 3);
    assert(len == 4);
    len = c64_packet_add_mem_write(buf, sizeof(buf), 0x4000, sizeof(mem_data), mem_data);
    assert(len == 4 + 5 + 3);
    assert(buf[3] == 1);
    assert(memcmp(&buf[4], "\x01\x00\x40\x03\x00HI!", 8) == 0);

    len = c64_packet_add_flip(buf, sizeof(buf), 1, 0xC4, 0x08, 0x1B);
    assert(len == 4 + 8 + 5);
    assert(buf[3] == 2);
    assert(memcmp(&buf[12], "\x04\x01\xc4\x08\x1b", 5) == 0);

    len = c64_packet_add_raster_list(buf, sizeof(buf), 0, NULL);
    assert(len == 19);
    assert(buf[3] == 3);
    assert(buf[17] == C64_CHUNK_RASTER_LIST);
    assert(buf[18] == 0);

    printf("[C Test] All host C library serialization tests passed!\n");
    return 0;
}
