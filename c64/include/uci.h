#ifndef UCI_H
#define UCI_H

#include <stdint.h>

/* Ultimate II+ Command Interface (UCI) registers ($DF1C-$DF1F) */
#define UCI_CTRL   (*(volatile uint8_t *)0xDF1C)
#define UCI_STATUS (*(volatile uint8_t *)0xDF1C)
#define UCI_CMD    (*(volatile uint8_t *)0xDF1D)
#define UCI_ID     (*(volatile uint8_t *)0xDF1D)
#define UCI_RESP   (*(volatile uint8_t *)0xDF1E)
#define UCI_STAT_D (*(volatile uint8_t *)0xDF1F)

#define UCI_ID_EXPECTED 0xC9

/* Control register bits (Write $DF1C) */
#define UCI_CTRL_PUSH_CMD 0x01
#define UCI_CTRL_DATA_ACC 0x02
#define UCI_CTRL_ABORT    0x04
#define UCI_CTRL_CLR_ERR  0x08

/* Status register bits (Read $DF1C) */
#define UCI_STAT_CMD_BUSY 0x01
#define UCI_STAT_DATA_ACC 0x02
#define UCI_STAT_ABORT_P  0x04
#define UCI_STAT_ERROR    0x08
#define UCI_STAT_STATE    0x30
#define UCI_STAT_STATE_IDLE      0x00
#define UCI_STAT_STATE_CMD_BUSY  0x10
#define UCI_STAT_STATE_DATA_LAST 0x20
#define UCI_STAT_STATE_DATA_MORE 0x30
#define UCI_STAT_STAT_AV  0x40
#define UCI_STAT_DATA_AV  0x80

/* UCI Network Target ($03) commands (official UCI Network Target spec) */
#define UCI_TARGET_NET          0x03
#define NET_CMD_IDENTIFY        0x01
#define NET_CMD_OPEN_UDP        0x08
#define NET_CMD_OPEN_UDP_LOCAL  0x0A
#define NET_CMD_READ_SOCKET     0x10
#define NET_CMD_WRITE_SOCKET    0x11
#define NET_CMD_CLOSE_SOCKET    0x09

static inline uint8_t uci_is_present(void) {
    return (UCI_ID == UCI_ID_EXPECTED) ? 1 : 0;
}

uint8_t uci_init(void);
int uci_open_udp_socket(uint16_t port);
uint16_t uci_poll_packet(uint8_t *buf, uint16_t max_len);

#endif /* UCI_H */
