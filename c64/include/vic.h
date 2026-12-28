#ifndef VIC_H
#define VIC_H

#include <stdint.h>

#define VIC_SPR0_X    (*(volatile uint8_t *)0xD000)
#define VIC_SPR0_Y    (*(volatile uint8_t *)0xD001)
#define VIC_CTRL1     (*(volatile uint8_t *)0xD011)
#define VIC_RASTER    (*(volatile uint8_t *)0xD012)
#define VIC_CTRL2     (*(volatile uint8_t *)0xD016)
#define VIC_MEMORY    (*(volatile uint8_t *)0xD018)
#define VIC_IRQ_STAT  (*(volatile uint8_t *)0xD019)
#define VIC_IRQ_ENA   (*(volatile uint8_t *)0xD01A)
#define VIC_BORDER    (*(volatile uint8_t *)0xD020)
#define VIC_BG0       (*(volatile uint8_t *)0xD021)

#define CIA2_PORT_A   (*(volatile uint8_t *)0xDD00)

/* Colors */
#define COLOR_BLACK       0
#define COLOR_WHITE       1
#define COLOR_RED         2
#define COLOR_CYAN        3
#define COLOR_PURPLE      4
#define COLOR_GREEN       5
#define COLOR_BLUE        6
#define COLOR_YELLOW      7
#define COLOR_ORANGE      8
#define COLOR_BROWN       9
#define COLOR_LIGHTRED   10
#define COLOR_DARKGREY   11
#define COLOR_GREY       12
#define COLOR_LIGHTGREEN 13
#define COLOR_LIGHTBLUE  14
#define COLOR_LIGHTGREY  15

#endif /* VIC_H */
