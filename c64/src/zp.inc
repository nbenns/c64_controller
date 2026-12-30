; ----------------------------------------------------------------------------
; Zero Page Allocations ($02-$66, $F0-$F9; $FB-$FE kept free)
; ----------------------------------------------------------------------------
ZP_CMD_LEN      = $02
ZP_STAT_LO      = $04
ZP_TMP          = $05
ZP_SOCK         = $08
ZP_PKT_BCD      = $09
ZP_TO_LO        = $0A
ZP_TO_HI        = $0B
ZP_CHUNKS       = $0D   ; remaining chunk count
ZP_HELLO_TMR    = $0E   ; periodic HELLO countdown (only on $08 fallback)
ZP_TO_OUTER     = $0F   ; outer UCI response timeout (~7.6 s for 3.11 READ)
ZP_FRAME_READY  = $10
ZP_FLIP_BANK    = $11
ZP_FLIP_D018    = $12
ZP_FLIP_D016    = $13
ZP_FLIP_D011    = $14
ZP_SID_HEAD     = $15
ZP_SID_TAIL     = $16
ZP_SPLIT_COUNT  = $17
ZP_SPLIT_IDX    = $18
ZP_IRQ_TMP      = $19   ; IRQ-only temp (never shared with main loop)
ZP_RASTER_READY = $1A
ZP_SPR_READY    = $1B   ; 1 when $C700 back buffer holds a new sprite list
ZP_SPR_COUNT    = $1C   ; total sprites in $C800 front buffer (0..48)
ZP_SPR_NEXT     = $1D   ; next sprite index to multiplex (8..count-1)
ZP_SPR_OFF      = $1E   ; byte offset into $C800 for next sprite
ZP_MUX_LINE     = $1F   ; next sprite mux IRQ line ($FF = none)
ZP_SPLIT_LINE   = $20   ; next RASTER_LIST IRQ line ($FF = none)
ZP_SPR_SLOT     = $21   ; HW sprite slot index (0..7)
ZP_CUR_LINE     = $22   ; current unified irq_raster trigger line
ZP_SPR_EXT_ACT  = $23   ; non-zero if any sprite this frame uses flags bits 1-4
ZP_PKT_PTR_LO   = $24   ; 16-bit cursor into RESP_BUF ($C300-$C4FF)
ZP_PKT_PTR_HI   = $25
ZP_PKT_END_LO   = $26   ; 16-bit end address of current packet payload
ZP_PKT_END_HI   = $27
ZP_RLE_LEN_LO   = $28   ; 16-bit remaining length for MEM_WRITE / MEM_RLE
ZP_RLE_LEN_HI   = $29
ZP_BURST        = $2A   ; 1 while draining back-to-back 00,OK packets
ZP_DIGI_TAIL_LO = $2B   ; NMI-only read pointer in $C900-$CCFF
ZP_DIGI_TAIL_HI = $2C
ZP_DIGI_HEAD_LO = $2D   ; published write pointer in $C900-$CCFF (NMI-atomic)
ZP_DIGI_HEAD_HI = $2E
ZP_DIGI_NIB     = $2F   ; 0 = fetch byte & play hi nibble, 1 = play lo nibble
ZP_DIGI_CUR     = $30   ; current packed digi byte
ZP_DIGI_ON      = $31   ; 1 when CIA2 Timer A NMI digi playback is active
ZP_DIGI_TMP_LO  = $32   ; main-loop staging write pointer for chunk_digi
ZP_DIGI_TMP_HI  = $33
ZP_ACK_PEND     = $34   ; 1 when ACK_REQ arrived in current READ_SOCKET
ZP_ACK_TOKEN    = $35   ; token echoed in 2-byte [0xA6, token] UDP reply
ZP_REU_ON       = $36   ; 0=off, 1=play once, 2=loop
ZP_REU_MODE     = $37   ; 0=koala, 1=hires
ZP_REU_VPF      = $38   ; vblanks per frame (1=60fps, 2=30fps, 3=20fps, 4=15fps)
ZP_REU_AUD_LEN  = $39   ; packed 4-bit audio bytes per frame (0..220)
ZP_REU_FRAMES_L = $3A   ; total movie frames (u16 LE)
ZP_REU_FRAMES_H = $3B
ZP_REU_CUR_L    = $3C   ; current movie frame index (u16 LE)
ZP_REU_CUR_H    = $3D
ZP_REU_BANK     = $3E   ; active hidden bank index (0=Bank1, 1=Bank2)
ZP_REU_FRAME_L  = $3F   ; REU byte addr of current frame (u24 LE, step $002800)
ZP_REU_FRAME_M  = $40
ZP_REU_FRAME_H  = $41
ZP_VBLANK_CNT   = $42   ; incremented every irq_vblank (REU pacing)
ZP_TX_SOCK      = $43   ; dedicated OPEN_UDP TX socket ($FF = closed) for ACK/INPUT
ZP_INP_INT      = $44   ; INPUT_SUB min vblank interval (0 = disabled)
ZP_INP_LAST_VB  = $45   ; last vblank when input was polled
ZP_INP_SEQ      = $46   ; rolling upstream INPUT_STATE sequence byte
ZP_INP_HB       = $47   ; heartbeat countdown (vblank polls until keepalive TX)
ZP_INP_PEND     = $48   ; 1 when INPUT_SUB staged in ZP_INP_CFG awaiting idle apply
ZP_INP_TMP      = $49   ; temp index during dotted-quad formatting
ZP_INP_CFG      = $4A   ; 7 B staged INPUT_SUB ($4A-$50): ip0..3, port_lo/hi, interval
ZP_INP_CUR      = $51   ; 10 B current scan ($51-$5A): joy2, joy1, keys[0..7]
ZP_INP_PREV     = $5B   ; 10 B last sent scan ($5B-$64)
ZP_EXIT_PEND    = $65   ; 1 when EXIT (0x0F) staged awaiting idle socket close
ZP_STOP_HELD    = $66   ; 1 while RUN/STOP alone is held (edge debounce)

ZP_SRC_LO       = $F0
ZP_SRC_HI       = $F1
ZP_DST_LO       = $F2
ZP_DST_HI       = $F3
ZP_MAX          = $F4
ZP_SPR_PTR_LO   = $F8   ; current screen sprite ptr table ($07F8/$33F8/$37F8/...)
ZP_SPR_PTR_HI   = $F9

; ----------------------------------------------------------------------------
; Hardware Registers & Fixed Page-Aligned Buffers
; ----------------------------------------------------------------------------
REU_CMD         = $DF01 ; $91 = REU -> C64 immediate (FF00 disabled)
REU_C64_L       = $DF02
REU_C64_H       = $DF03
REU_ADR_L       = $DF04
REU_ADR_M       = $DF05
REU_ADR_H       = $DF06
REU_LEN_L       = $DF07
REU_LEN_H       = $DF08
REU_IRQ         = $DF09
REU_CTRL        = $DF0A

UCI_CTRL        = $DF1C
UCI_CMD         = $DF1D
UCI_ID          = $DF1D
UCI_RESP        = $DF1E
UCI_STAT        = $DF1F

SID_RING_BUF    = $C000 ; 256 B (10 x 25-byte SPSC frames)
RASTER_BACK     = $C100 ; 256 B (count + up to 80 [line, reg_lo, val])
RASTER_FRONT    = $C200 ; 256 B (swapped from $C100 on vblank)
RESP_BUF        = $C300 ; 512 B (startup control responses; READ_SOCKET is zero-copy)
STAT_BUF        = $C500 ; 32 B  (NUL-terminated ASCII status string)
UI_SAVE_BUF     = $C520 ; 40 B  (saved NET IDENT + UDP MODE/PORT header)
CMD_BUF         = $C600 ; 32 B  (UCI command construction buffer)
SPR_BACK        = $C700 ; 256 B (count + up to 48 [x_lo, y, ptr, color, flags])
SPR_FRONT       = $C800 ; 256 B (swapped from $C700 on vblank)
DIGI_RING_START = $C9   ; 1 KB ring buffer ($C900-$CCFF, 2048 4-bit samples)
DIGI_RING_END   = $CD

