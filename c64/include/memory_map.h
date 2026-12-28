#ifndef MEMORY_MAP_H
#define MEMORY_MAP_H

/* C64 Memory Map Plan (docs/MEMORY_MAP.md) */

/* Default Screen RAM (debug/banner) */
#define DEFAULT_SCREEN_RAM  ((volatile unsigned char *)0x0400)
#define DEFAULT_COLOR_RAM   ((volatile unsigned char *)0xD800)

/* VIC-II Bank 1 (Buffer A): $4000 - $7FFF */
#define VIC_BANK1_BASE      0x4000
#define VIC_BANK1_SCREEN    ((volatile unsigned char *)0x4000)

/* VIC-II Bank 2 (Buffer B): $8000 - $BFFF */
#define VIC_BANK2_BASE      0x8000
#define VIC_BANK2_SCREEN    ((volatile unsigned char *)0x8000)

/* Page-Aligned Buffers */
#define SID_RING_BUFFER     ((volatile unsigned char *)0xC000) /* 256 B */
#define RASTER_TABLE_BACK   ((volatile unsigned char *)0xC100) /* 256 B */
#define RASTER_TABLE_FRONT  ((volatile unsigned char *)0xC200) /* 256 B */
#define UDP_RX_BUFFER       ((volatile unsigned char *)0xC300) /* 512 B */

#define UDP_RX_BUFFER_SIZE  512

#endif /* MEMORY_MAP_H */
