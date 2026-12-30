#define _DEFAULT_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <unistd.h>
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

    printf("[C Test] Testing c64_packet_add_sprite_list...\n");
    c64_sprite_entry_t spr[2] = {
        { 100, 80, 0xE0, 0x07, C64_SPR_FLAG_X_MSB },
        { 200, 140, 0xE1, 0x03, C64_SPR_FLAG_DBL_X | C64_SPR_FLAG_DBL_Y },
    };
    len = c64_packet_init(buf, sizeof(buf), 4);
    assert(len == 4);
    len = c64_packet_add_sprite_list(buf, sizeof(buf), 2, spr);
    assert(len == 4 + 2 + 10);
    assert(buf[3] == 1);
    assert(memcmp(&buf[4], "\x06\x02\x64\x50\xe0\x07\x01\xc8\x8c\xe1\x03\x0c", 12) == 0);
    assert(c64_packet_add_sprite_list(buf, sizeof(buf), 49, spr) == -1);
    len = c64_packet_add_sprite_list(buf, sizeof(buf), 0, NULL);
    assert(len == 18 && buf[3] == 2 && buf[16] == C64_CHUNK_SPRITE_LIST && buf[17] == 0);

    printf("[C Test] Testing c64_packet_add_mem_rle...\n");
    const uint8_t rle_data[4] = { 0x83, 0xAA, 0x01, 0x11 }; /* 5x AA, then literal 2 bytes */
    len = c64_packet_init(buf, sizeof(buf), 5);
    assert(len == 4);
    len = c64_packet_add_mem_rle(buf, sizeof(buf), 0x6000, 4, rle_data);
    assert(len == 4 + 5 + 4);
    assert(buf[3] == 1);
    assert(memcmp(&buf[4], "\x07\x00\x60\x04\x00\x83\xaa\x01\x11", 9) == 0);
    len = c64_packet_add_mem_rle(buf, sizeof(buf), 0x6000, 0, NULL);
    assert(len == 18 && buf[3] == 2 && buf[13] == C64_CHUNK_MEM_RLE);

    printf("[C Test] Testing c64_packet_add_digi_pcm...\n");
    const uint8_t pcm_data[3] = { 0x8F, 0x07, 0x4C };
    len = c64_packet_init(buf, sizeof(buf), 6);
    assert(len == 4);
    len = c64_packet_add_digi_pcm(buf, sizeof(buf), 3, pcm_data);
    assert(len == 4 + 2 + 3 && buf[3] == 1);
    assert(memcmp(&buf[4], "\x08\x03\x8f\x07\x4c", 5) == 0);
    len = c64_packet_add_digi_pcm(buf, sizeof(buf), 0, NULL);
    assert(len == 11 && buf[3] == 2 && buf[9] == C64_CHUNK_DIGI_PCM && buf[10] == 0);

    printf("[C Test] Testing c64_packet_add_mem_sparse...\n");
    c64_sparse_entry_t sp[2] = { { 0x3005, 0x0A }, { 0xD810, 0x0D } };
    len = c64_packet_init(buf, sizeof(buf), 7);
    assert(len == 4);
    len = c64_packet_add_mem_sparse(buf, sizeof(buf), 2, sp);
    assert(len == 4 + 2 + 6 && buf[3] == 1);
    assert(memcmp(&buf[4], "\x09\x02\x05\x30\x0a\x10\xd8\x0d", 8) == 0);
    assert(c64_packet_add_mem_sparse(buf, sizeof(buf), 251, sp) == -1);

    printf("[C Test] Testing c64_packet_add_mem_nibble...\n");
    const uint8_t nib[3] = { 0x1A, 0x3C, 0x0F };
    len = c64_packet_init(buf, sizeof(buf), 8);
    assert(len == 4);
    len = c64_packet_add_mem_nibble(buf, sizeof(buf), 0x3000, 3, nib);
    assert(len == 4 + 4 + 3 && buf[3] == 1);
    assert(memcmp(&buf[4], "\x0a\x00\x30\x03\x1a\x3c\x0f", 7) == 0);

    printf("[C Test] Testing c64_packet_add_mem_xor_rle...\n");
    const uint8_t xrle[4] = { 0x83, 0x00, 0x00, 0xFF };
    len = c64_packet_init(buf, sizeof(buf), 9);
    assert(len == 4);
    len = c64_packet_add_mem_xor_rle(buf, sizeof(buf), 0x6000, 4, xrle);
    assert(len == 4 + 5 + 4 && buf[3] == 1);
    assert(memcmp(&buf[4], "\x0b\x00\x60\x04\x00\x83\x00\x00\xff", 9) == 0);

    printf("[C Test] Testing c64_packet_add_ack_req...\n");
    len = c64_packet_init(buf, sizeof(buf), 10);
    assert(len == 4);
    len = c64_packet_add_ack_req(buf, sizeof(buf), 0x42);
    assert(len == 6 && buf[3] == 1 && buf[4] == C64_CHUNK_ACK_REQ && buf[5] == 0x42);

    printf("[C Test] Testing c64_packet_add_reu_play...\n");
    len = c64_packet_add_reu_play(buf, sizeof(buf), 2);
    assert(len == 8 && buf[3] == 2 && buf[6] == C64_CHUNK_REU_PLAY && buf[7] == 2);

    printf("[C Test] Testing c64_rle_encode & c64_pack_u8_to_digi4...\n");
    const uint8_t rle_src[7] = { 0xAA, 0xAA, 0xAA, 0xAA, 0xAA, 0x11, 0x22 };
    uint8_t rle_out[16];
    len = c64_rle_encode(rle_src, sizeof(rle_src), rle_out, sizeof(rle_out));
    assert(len == 5 && memcmp(rle_out, "\x83\xaa\x01\x11\x22", 5) == 0);
    assert(c64_rle_encode(rle_src, sizeof(rle_src), rle_out, 2) == -1);

    const uint8_t pcm_src[4] = { 0, 255, 128, 128 };
    uint8_t digi_out[4];
    len = c64_pack_u8_to_digi4(pcm_src, sizeof(pcm_src), 1.0f, digi_out, sizeof(digi_out));
    assert(len == 2 && digi_out[0] == 0x0F && digi_out[1] == 0x88);

    printf("[C Test] Testing O(1) c64_packet_writer_t...\n");
    c64_packet_writer_t w;
    uint8_t wbuf[16];
    assert(c64_writer_init(&w, wbuf, sizeof(wbuf), 7) == 4);
    assert(c64_writer_add_ping(&w, 0x12) == 6);
    assert(c64_writer_add_ack_req(&w, 0x34) == 8);
    assert(c64_writer_add_reu_play(&w, 2) == 10);
    assert(w.len == 10 && wbuf[3] == 3);
    assert(c64_writer_add_sid_frame(&w, sid_regs) == -1 && w.len == 10); /* overflow leaves cursor untouched */
    assert(memcmp(wbuf, "\xc6\x01\x07\x03\x05\x12\x0c\x34\x0d\x02", 10) == 0);

    printf("[C Test] Testing c64_streamer_poll_replies over UDP loopback...\n");
    assert(c64_streamer_create("not-an-ip", 6400) == NULL);
    c64_streamer_t *st = c64_streamer_create("127.0.0.1", 6400);
    assert(st != NULL);
    int tx = socket(AF_INET, SOCK_DGRAM, 0);
    assert(tx >= 0);
    struct sockaddr_in dst;
    memset(&dst, 0, sizeof(dst));
    dst.sin_family = AF_INET;
    dst.sin_port = htons(6400);
    inet_pton(AF_INET, "127.0.0.1", &dst.sin_addr);
    const char *hello = "C64U-HELLO";
    const uint8_t ack_pkt[2] = { C64_ACK_MAGIC, 0x5A };
    assert(sendto(tx, hello, strlen(hello), 0, (struct sockaddr *)&dst, sizeof(dst)) == (ssize_t)strlen(hello));
    assert(sendto(tx, ack_pkt, 2, 0, (struct sockaddr *)&dst, sizeof(dst)) == 2);
    const uint8_t inp_pkt[13] = {
        C64_INPUT_MAGIC, 0x07, C64_JOY_UP | C64_JOY_FIRE, C64_JOY_LEFT,
        0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x00
    };
    assert(sendto(tx, inp_pkt, 13, 0, (struct sockaddr *)&dst, sizeof(dst)) == 13);
    usleep(5000);
    uint16_t hport = 0;
    uint8_t atok = 0;
    int flags = c64_streamer_poll_replies(st, &hport, &atok);
    assert(flags == (C64_REPLY_HELLO | C64_REPLY_ACK | C64_REPLY_INPUT));
    assert(hport != 0 && atok == 0x5A);
    c64_input_state_t ist;
    assert(c64_streamer_get_last_input(st, &ist) == 1);
    assert(ist.seq == 0x07 && ist.joy2 == (C64_JOY_UP | C64_JOY_FIRE) && ist.joy1 == C64_JOY_LEFT);
    assert(ist.keys[0] == 0x01 && ist.keys[7] == 0x80);
    assert(c64_streamer_get_last_input(st, &ist) == 0);
    assert(c64_streamer_poll_replies(st, &hport, &atok) == 0);

    /* Verify INPUT_SUB (0x0E) serialization */
    uint8_t ip4[4] = {10, 0, 0, 234};
    uint8_t sub_buf[32];
    int sub_len = c64_packet_init(sub_buf, sizeof(sub_buf), 0x13);
    assert(sub_len == 4);
    sub_len = c64_packet_add_input_sub(sub_buf, sizeof(sub_buf), ip4, 6400, 1);
    assert(sub_len == 12);
    assert(sub_buf[4] == C64_CHUNK_INPUT_SUB && sub_buf[5] == 10 && sub_buf[8] == 234);
    assert(sub_buf[9] == 0x00 && sub_buf[10] == 0x19 && sub_buf[11] == 1);

    /* Verify EXIT (0x0F) serialization */
    uint8_t ex_buf[16];
    int ex_len = c64_packet_init(ex_buf, sizeof(ex_buf), 0x14);
    assert(ex_len == 4);
    ex_len = c64_packet_add_exit(ex_buf, sizeof(ex_buf), 0);
    assert(ex_len == 6 && ex_buf[4] == C64_CHUNK_EXIT && ex_buf[5] == 0);
    close(tx);
    c64_streamer_destroy(st);

    printf("[C Test] All host C library serialization tests passed!\n");
    return 0;
}
