#include "sid.h"
#include "memory_map.h"

static uint8_t sid_ring_head = 0; /* Push index (main loop) */
static uint8_t sid_ring_tail = 0; /* Pop index (raster IRQ) */

void sid_init(void) {
    uint8_t i;
    volatile uint8_t *sid = SID_BASE;

    /* Reset all SID registers */
    for (i = 0; i < 25; i++) {
        sid[i] = 0;
    }

    /* Set maximum volume (0x0F) */
    SID_MODE_VOL = 0x0F;

    sid_ring_head = 0;
    sid_ring_tail = 0;
}

uint8_t sid_ring_push(const uint8_t regs[25]) {
    uint8_t next_head = (uint8_t)(sid_ring_head + 25);
    volatile uint8_t *buf = SID_RING_BUFFER;
    uint8_t i;

    /* Check if ring buffer space is available */
    if (next_head == sid_ring_tail) {
        return 0; /* Buffer full, drop frame */
    }

    for (i = 0; i < 25; i++) {
        buf[(uint8_t)(sid_ring_head + i)] = regs[i];
    }

    sid_ring_head = next_head;
    return 1;
}

uint8_t sid_ring_pop_to_hardware(void) {
    volatile uint8_t *buf = SID_RING_BUFFER;
    volatile uint8_t *sid = SID_BASE;
    uint8_t i;

    /* Check if ring buffer has at least 25 bytes */
    if (sid_ring_head == sid_ring_tail) {
        return 0; /* Underrun: no audio frame ready */
    }

    /* Unrolled copy from ring buffer to SID registers $D400-$D418 */
    for (i = 0; i < 25; i++) {
        sid[i] = buf[(uint8_t)(sid_ring_tail + i)];
    }

    sid_ring_tail = (uint8_t)(sid_ring_tail + 25);
    return 1;
}
