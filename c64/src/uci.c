#include "uci.h"

/*
 * Official UCI Network Target ($03) driver.
 *
 * Every command must complete the UCI state machine:
 *   Idle -> PUSH_CMD -> Command Busy -> Data Last/More -> drain $DF1E and $DF1F
 *   -> DATA_ACC -> Idle.
 * Forgetting DATA_ACC leaves the interface in Data Last and every later PUSH_CMD
 * raises the ERROR bit ($DF1C bit 3).
 */

static uint8_t uci_detected_type = 0; /* 1 = Ultimate II+, 2 = VICE ACIA/Net */
static uint8_t uci_socket = 0;

/* Remote host IP for the OPEN_UDP fallback (older firmware without $0A).
 * Must match the host machine sending datagrams from source port 6400. */
static const char uci_host_ip[] = "10.0.0.234";

static void uci_wait_idle(void) {
    uint16_t timeout = 0xFFFF;
    while (timeout--) {
        uint8_t st = UCI_STATUS;
        if (st & UCI_STAT_ERROR) {
            UCI_CTRL = UCI_CTRL_CLR_ERR;
        }
        if ((st & UCI_STAT_STATE) != UCI_STAT_STATE_IDLE) {
            UCI_CTRL = UCI_CTRL_DATA_ACC;
            UCI_CTRL = UCI_CTRL_ABORT;
            continue;
        }
        if (!(st & UCI_STAT_CMD_BUSY)) {
            return;
        }
    }
}

/* Returns 0 on success, -1 on UCI timeout. Status string is NUL-terminated. */
static int uci_transaction(const uint8_t *cmd, uint8_t cmd_len,
                           uint8_t *resp, uint16_t resp_max, uint16_t *resp_len,
                           char *status, uint8_t status_max) {
    uint16_t timeout;
    uint8_t slen = 0;

    uci_wait_idle();
    if (resp_len) *resp_len = 0;
    if (status) status[0] = '\0';

    for (uint8_t i = 0; i < cmd_len; i++) {
        UCI_CMD = cmd[i];
    }
    UCI_CTRL = UCI_CTRL_PUSH_CMD;

    for (;;) {
        timeout = 0xFFFF;
        while ((UCI_STATUS & UCI_STAT_STATE) < UCI_STAT_STATE_DATA_LAST) {
            if (!--timeout) {
                UCI_CTRL = UCI_CTRL_ABORT;
                UCI_CTRL = UCI_CTRL_CLR_ERR;
                return -1;
            }
        }

        while (UCI_STATUS & UCI_STAT_DATA_AV) {
            if (resp && resp_len && *resp_len < resp_max) {
                resp[(*resp_len)++] = UCI_RESP;
            } else {
                (void)UCI_RESP;
            }
        }
        while (UCI_STATUS & UCI_STAT_STAT_AV) {
            char c = (char)UCI_STAT_D;
            if (status && slen + 1 < status_max) status[slen++] = c;
        }
        if (status) status[slen] = '\0';

        if ((UCI_STATUS & UCI_STAT_STATE) == UCI_STAT_STATE_DATA_MORE) {
            UCI_CTRL = UCI_CTRL_DATA_ACC;
            continue; /* More data blocks pending */
        }
        UCI_CTRL = UCI_CTRL_DATA_ACC; /* Return to Idle */
        return 0;
    }
}

static int status_ok(const char *status) {
    return status[0] == '0' && status[1] == '0';
}

uint8_t uci_init(void) {
    if (uci_is_present()) {
        uci_detected_type = 1;
        UCI_CTRL = UCI_CTRL_CLR_ERR;
        return 1;
    }

    /* VICE / RS232 / ACIA fallback at $DE00-$DE01 */
    volatile uint8_t *vice_acia_stat = (volatile uint8_t *)0xDE01;
    if (*vice_acia_stat != 0xFF) {
        uci_detected_type = 2;
        return 1;
    }

    uci_detected_type = 2;
    return 1;
}

int uci_open_udp_socket(uint16_t port) {
    uint8_t cmd[24];
    uint8_t resp[32];
    uint16_t resp_len;
    char status[24];

    if (uci_detected_type != 1) {
        return 0; /* VICE path has no UCI socket to open */
    }

    /* Identify the network target */
    cmd[0] = UCI_TARGET_NET;
    cmd[1] = NET_CMD_IDENTIFY;
    if (uci_transaction(cmd, 2, resp, sizeof(resp), &resp_len, status, sizeof(status)) != 0
        || !status_ok(status)) {
        return -1;
    }

    /* Probe for OPEN_UDP_LOCAL: remote port 0, host "0" -> "82" if supported,
     * "21,UNKNOWN COMMAND" on older firmware. */
    cmd[0] = UCI_TARGET_NET;
    cmd[1] = NET_CMD_OPEN_UDP_LOCAL;
    cmd[2] = 0; cmd[3] = 0; cmd[4] = 0; cmd[5] = 0;
    cmd[6] = '0'; cmd[7] = 0;
    if (uci_transaction(cmd, 8, resp, sizeof(resp), &resp_len, status, sizeof(status)) != 0) {
        return -1;
    }

    if (status[0] == '8' && status[1] == '2') {
        /* Firmware supports OPEN_UDP_LOCAL with remote host 0.0.0.0:
         * accepts datagrams from any sender whose source port == port. */
        uint8_t i = 6;
        cmd[i++] = UCI_TARGET_NET;
        cmd[i++] = NET_CMD_OPEN_UDP_LOCAL;
        cmd[i++] = (uint8_t)(port & 0xFF);
        cmd[i++] = (uint8_t)(port >> 8);
        cmd[i++] = (uint8_t)(port & 0xFF);
        cmd[i++] = (uint8_t)(port >> 8);
        cmd[i++] = '0'; cmd[i++] = '.'; cmd[i++] = '0'; cmd[i++] = '.';
        cmd[i++] = '0'; cmd[i++] = '.'; cmd[i++] = '0'; cmd[i++] = 0;
        if (uci_transaction(cmd, i, resp, sizeof(resp), &resp_len, status, sizeof(status)) != 0
            || !status_ok(status) || resp_len < 1) {
            return -2;
        }
        uci_socket = resp[0];
        return 0;
    }

    if (status[0] != '2' || status[1] != '1') {
        return -3;
    }

    /* Fallback: OPEN_UDP to a fixed remote host and port (filtered socket). */
    uint8_t i = 4;
    cmd[i++] = UCI_TARGET_NET;
    cmd[i++] = NET_CMD_OPEN_UDP;
    cmd[i++] = (uint8_t)(port & 0xFF);
    cmd[i++] = (uint8_t)(port >> 8);
    for (const char *p = uci_host_ip; *p && i < sizeof(cmd) - 1; p++) {
        cmd[i++] = (uint8_t)*p;
    }
    cmd[i++] = 0;
    if (uci_transaction(cmd, i, resp, sizeof(resp), &resp_len, status, sizeof(status)) != 0
        || !status_ok(status) || resp_len < 1) {
        return -4;
    }
    uci_socket = resp[0];
    return 0;
}

uint16_t uci_poll_packet(uint8_t *buf, uint16_t max_len) {
    uint8_t cmd[5];
    uint8_t resp[252];
    uint16_t resp_len;
    char status[24];
    uint16_t payload_len;

    if (uci_detected_type == 1) {
        /* READ_SOCKET: response = u16 actual bytes read (LSB first) + payload */
        cmd[0] = UCI_TARGET_NET;
        cmd[1] = NET_CMD_READ_SOCKET;
        cmd[2] = uci_socket;
        cmd[3] = (uint8_t)(max_len & 0xFF);
        cmd[4] = (uint8_t)(max_len >> 8);
        if (uci_transaction(cmd, 5, resp, sizeof(resp), &resp_len, status, sizeof(status)) != 0
            || !status_ok(status) || resp_len < 2) {
            return 0;
        }
        payload_len = (uint16_t)resp[0] | ((uint16_t)resp[1] << 8);
        if (payload_len > (uint16_t)(resp_len - 2)) payload_len = (uint16_t)(resp_len - 2);
        if (payload_len > max_len) payload_len = max_len;
        for (uint16_t i = 0; i < payload_len; i++) buf[i] = resp[2 + i];
        return payload_len;
    }

    /* VICE ACIA / Network Interface ($DE00 / $DE01) */
    volatile uint8_t *vice_data = (volatile uint8_t *)0xDE00;
    volatile uint8_t *vice_stat = (volatile uint8_t *)0xDE01;
    uint16_t bytes_read = 0;

    if (!(*vice_stat & 0x08)) return 0;
    while ((*vice_stat & 0x08) && (bytes_read < max_len)) {
        buf[bytes_read++] = *vice_data;
    }
    return bytes_read;
}
