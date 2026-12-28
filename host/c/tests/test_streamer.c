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
    assert(memcmp(buf, "\xc6\x01\x01\x01\x05\x42", 6) == 0);

    printf("[C Test] All host C library serialization tests passed!\n");
    return 0;
}
