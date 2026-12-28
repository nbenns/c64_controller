#ifndef SID_H
#define SID_H

#include <stdint.h>

/* SID Hardware Registers ($D400-$D418) */
#define SID_BASE ((volatile uint8_t *)0xD400)

/* Voice 1 Registers */
#define SID_V1_FREQ_LO   (*(volatile uint8_t *)0xD400)
#define SID_V1_FREQ_HI   (*(volatile uint8_t *)0xD401)
#define SID_V1_PW_LO     (*(volatile uint8_t *)0xD402)
#define SID_V1_PW_HI     (*(volatile uint8_t *)0xD403)
#define SID_V1_CTRL      (*(volatile uint8_t *)0xD404)
#define SID_V1_ATT_DEC   (*(volatile uint8_t *)0xD405)
#define SID_V1_SUS_REL   (*(volatile uint8_t *)0xD406)

/* Voice 2 Registers */
#define SID_V2_FREQ_LO   (*(volatile uint8_t *)0xD407)
#define SID_V2_FREQ_HI   (*(volatile uint8_t *)0xD408)
#define SID_V2_PW_LO     (*(volatile uint8_t *)0xD409)
#define SID_V2_PW_HI     (*(volatile uint8_t *)0xD40A)
#define SID_V2_CTRL      (*(volatile uint8_t *)0xD40B)
#define SID_V2_ATT_DEC   (*(volatile uint8_t *)0xD40C)
#define SID_V2_SUS_REL   (*(volatile uint8_t *)0xD40D)

/* Voice 3 Registers */
#define SID_V3_FREQ_LO   (*(volatile uint8_t *)0xD40E)
#define SID_V3_FREQ_HI   (*(volatile uint8_t *)0xD40F)
#define SID_V3_PW_LO     (*(volatile uint8_t *)0xD410)
#define SID_V3_PW_HI     (*(volatile uint8_t *)0xD411)
#define SID_V3_CTRL      (*(volatile uint8_t *)0xD412)
#define SID_V3_ATT_DEC   (*(volatile uint8_t *)0xD413)
#define SID_V3_SUS_REL   (*(volatile uint8_t *)0xD414)

/* Filter & Master Volume Registers */
#define SID_CUTOFF_LO    (*(volatile uint8_t *)0xD415)
#define SID_CUTOFF_HI    (*(volatile uint8_t *)0xD416)
#define SID_RESON_FILT   (*(volatile uint8_t *)0xD417)
#define SID_MODE_VOL     (*(volatile uint8_t *)0xD418)

/* SID Ring Buffer API */
void sid_init(void);
uint8_t sid_ring_push(const uint8_t regs[25]);
uint8_t sid_ring_pop_to_hardware(void);

#endif /* SID_H */
