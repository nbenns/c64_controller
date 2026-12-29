; ============================================================================
; C64 Ultimate II+ Remote Demo Engine — Pure 6502/ca65 Receiver
;
; Assemble with:
;   ca65 -t none -o c64/src/engine.o c64/src/engine.s
;   ld65 -C c64/c64-asm.cfg -o c64/engine.prg c64/src/engine.o
;
; Implements the official UCI Network Target ($03) protocol:
;   - $03 $01 IDENTIFY
;   - $03 $0A OPEN_UDP_LOCAL (probed first; fixed local port 6400 on fw 3.16+)
;   - $03 $08 OPEN_UDP (fallback for older firmware + C64U-HELLO discovery)
;   - $03 $10 READ_SOCKET (polled in main loop; u16 length + payload)
;   - $03 $11 WRITE_SOCKET (sends C64U-HELLO on $08 fallback path)
;
; Core rules (AGENTS.md):
;   - Never touch UCI ($DF1C-$DF1F) inside any raster IRQ.
;   - Direct $FFFA-$FFFF vectors with $01=$35 (BASIC/KERNAL banked out, I/O on).
;   - 256-byte lock-free SID ring buffer at $C000, unrolled pop in irq_vblank.
;   - Double-buffered RASTER_LIST ($C100 back / $C200 front) + atomic FLIP.
; ============================================================================

; ----------------------------------------------------------------------------
; Zero Page Allocations ($02-$2A, $F0-$F9; $FB-$FE kept free)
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
RESP_BUF        = $C300 ; 512 B (READ_SOCKET max 508 B + 2 B length prefix)
STAT_BUF        = $C500 ; 32 B  (NUL-terminated ASCII status string)
CMD_BUF         = $C600 ; 32 B  (UCI command construction buffer)
SPR_BACK        = $C700 ; 256 B (count + up to 48 [x_lo, y, ptr, color, flags])
SPR_FRONT       = $C800 ; 256 B (swapped from $C700 on vblank)
DIGI_RING_START = $C9   ; 1 KB ring buffer ($C900-$CCFF, 2048 4-bit samples)
DIGI_RING_END   = $CD

; ============================================================================
; PRG Load Address ($0801) & BASIC Stub: 10 SYS 2061 ($080D)
; ============================================================================
.segment "LOADADDR"
        .word $0801

.segment "STARTUP"
        .byte $0B, $08, $0A, $00, $9E
        .byte "2061"
        .byte $00, $00, $00

; ============================================================================
; Program Code ($080D)
; ============================================================================
.segment "CODE"

start:
        sei
        lda #$00
        sta $D020
        sta $D021

        ; Disable CIA IRQs and install a safe RTI in the KERNAL vector
        lda #$7F
        sta $DC0D
        sta $DD0D
        lda $DC0D
        lda $DD0D
        lda #$01
        sta $D019
        lda #<irq_rti
        sta $0314
        lda #>irq_rti
        sta $0315

        ; Silence SID registers $D400-$D418 and reset SID/FLIP/RASTER/SPRITE state
        lda #$00
        sta ZP_SID_HEAD
        sta ZP_SID_TAIL
        sta ZP_FRAME_READY
        sta ZP_RASTER_READY
        sta ZP_SPLIT_COUNT
        sta ZP_SPR_READY
        sta ZP_SPR_COUNT
        sta ZP_SPR_NEXT
        sta ZP_BURST
        sta ZP_DIGI_ON
        sta ZP_DIGI_NIB
        sta ZP_DIGI_CUR
        sta ZP_DIGI_TAIL_LO
        sta ZP_DIGI_HEAD_LO
        sta ZP_ACK_PEND
        sta ZP_REU_ON
        sta ZP_VBLANK_CNT
        lda #DIGI_RING_START
        sta ZP_DIGI_TAIL_HI
        sta ZP_DIGI_HEAD_HI
        lda #$00
        sta RASTER_BACK
        sta RASTER_FRONT
        sta SPR_BACK
        sta SPR_FRONT
        sta $D015               ; all hardware sprites off at startup
        lda #$FF
        sta ZP_MUX_LINE
        sta ZP_SPLIT_LINE
        ldx #$00
sid_clear:
        lda #$00
        sta $D400,x
        inx
        cpx #$19
        bne sid_clear

        ; Initialize default screen & color RAM
        jsr init_screen

        ; Detect Ultimate II+ Command Interface ($DF1D = $C9, or $49 on IRQ).
        ; Retry for ~1 s in case the Ultimate enables UCI shortly after reset.
        lda #$00
        sta ZP_TO_LO
        sta ZP_TO_HI
uci_id_retry:
        lda UCI_ID
        sta ZP_TMP
        and #$7F                ; bit 7 = active-low irq_n on firmware 3.15+
        cmp #$49
        beq uci_present
        inc ZP_TO_LO
        bne uci_id_retry
        inc ZP_TO_HI
        bne uci_id_retry

        ; UCI absent: red border, raw $DF1D hex, hint, halt
        lda ZP_TMP
        jsr show_hex_a
        lda #$02
        sta $D020
        lda #<txt_enable_uci
        sta ZP_SRC_LO
        lda #>txt_enable_uci
        sta ZP_SRC_HI
        jsr show_diag_row5
        lda #<msg_no_uci
        sta ZP_SRC_LO
        lda #>msg_no_uci
        sta ZP_SRC_HI
        lda #$28
        sta ZP_DST_LO
        lda #$04
        sta ZP_DST_HI
        lda #$14
        sta ZP_MAX
        ldy #$00
        jsr copy_ascii
halt_no_uci:
        jmp halt_no_uci

; ----------------------------------------------------------------------------
; UCI present: IDENTIFY ($03 $01)
; ----------------------------------------------------------------------------
uci_present:
        lda #$02
        sta ZP_CMD_LEN
        lda #$03
        sta CMD_BUF
        lda #$01
        sta CMD_BUF + 1
        jsr uci_transaction
        jsr display_status_row4
        jsr status_is_ok
        beq ident_ok
        jmp init_failed

        ; Show identify string on row 1, col 11
ident_ok:
        lda #$00
        sta ZP_SRC_LO
        lda #$C3
        sta ZP_SRC_HI
        lda #$33
        sta ZP_DST_LO
        lda #$04
        sta ZP_DST_HI
        lda #$14
        sta ZP_MAX
        ldy #$00
        jsr copy_ascii

; ----------------------------------------------------------------------------
; Probe OPEN_UDP_LOCAL ($03 $0A) with remote port 0, host "0"
;   Supported firmware (3.16+): "82,PARAMETER(S) OUT OF RANGE"
;   Older firmware (e.g. 3.11): "21,UNKNOWN COMMAND"
; ----------------------------------------------------------------------------
        lda #$08
        sta ZP_CMD_LEN
        lda #$03
        sta CMD_BUF + 0
        lda #$0A
        sta CMD_BUF + 1
        lda #$00
        sta CMD_BUF + 2
        lda #$00
        sta CMD_BUF + 3
        lda #$00
        sta CMD_BUF + 4
        lda #$00
        sta CMD_BUF + 5
        lda #$30                ; '0'
        sta CMD_BUF + 6
        lda #$00
        sta CMD_BUF + 7
        jsr uci_transaction
        jsr display_status_row4

        ; If status == "82" -> OPEN_UDP_LOCAL supported
        lda STAT_BUF
        cmp #$38                ; '8'
        bne check_unknown_cmd
        lda STAT_BUF + 1
        cmp #$32                ; '2'
        bne check_unknown_cmd
        jmp open_udp_local

        ; If status == "21" -> fall back to OPEN_UDP ($03 $08)
check_unknown_cmd:
        lda STAT_BUF
        cmp #$32                ; '2'
        beq :+
        jmp init_failed
:       lda STAT_BUF + 1
        cmp #$31                ; '1'
        beq :+
        jmp init_failed
:       jmp use_open_udp

; ----------------------------------------------------------------------------
; OPEN_UDP_LOCAL: $03 $0A <RPORT_LO/HI> <LPORT_LO/HI> "0.0.0.0\0"
; Accepts datagrams from any sender whose source port == 6400.
; ----------------------------------------------------------------------------
open_udp_local:
        lda #$0E
        sta ZP_CMD_LEN
        lda #$03
        sta CMD_BUF + 0
        lda #$0A
        sta CMD_BUF + 1
        lda #$00
        sta CMD_BUF + 2         ; RPORT_LO (6400 = $1900)
        lda #$19
        sta CMD_BUF + 3         ; RPORT_HI
        lda #$00
        sta CMD_BUF + 4         ; LPORT_LO
        lda #$19
        sta CMD_BUF + 5         ; LPORT_HI
        lda #$30                ; "0.0.0.0\0"
        sta CMD_BUF + 6
        lda #$2E
        sta CMD_BUF + 7
        lda #$30
        sta CMD_BUF + 8
        lda #$2E
        sta CMD_BUF + 9
        lda #$30
        sta CMD_BUF + 10
        lda #$2E
        sta CMD_BUF + 11
        lda #$30
        sta CMD_BUF + 12
        lda #$00
        sta CMD_BUF + 13
        jsr uci_transaction
        jsr display_status_row4
        jsr status_is_ok
        beq local_opened
        jmp init_failed

local_opened:
        lda #$5C                ; row 2, col 12 = "LOCAL" ($045C)
        sta ZP_DST_LO
        lda #$04
        sta ZP_DST_HI
        lda #$14
        sta ZP_MAX
        ldy #$00
        lda #<txt_local
        sta ZP_SRC_LO
        lda #>txt_local
        sta ZP_SRC_HI
        jsr copy_ascii
        lda RESP_BUF            ; socket handle
        sta ZP_SOCK
        jsr show_bound_port     ; response bytes 1-2 = local port
        lda #$00                ; no HELLO needed on fixed-port $0A socket
        sta ZP_HELLO_TMR
        jmp socket_ready

; ----------------------------------------------------------------------------
; OPEN_UDP fallback (firmware < 3.16): $03 $08 <RPORT_LO/HI> "<HOST_IP>\0"
; ----------------------------------------------------------------------------
use_open_udp:
        lda #$0F
        sta ZP_CMD_LEN
        lda #$03
        sta CMD_BUF + 0
        lda #$08
        sta CMD_BUF + 1
        lda #$00
        sta CMD_BUF + 2         ; RPORT_LO (6400 = $1900)
        lda #$19
        sta CMD_BUF + 3         ; RPORT_HI
        lda #$31                ; "10.0.0.234\0"
        sta CMD_BUF + 4
        lda #$30
        sta CMD_BUF + 5
        lda #$2E
        sta CMD_BUF + 6
        lda #$30
        sta CMD_BUF + 7
        lda #$2E
        sta CMD_BUF + 8
        lda #$30
        sta CMD_BUF + 9
        lda #$2E
        sta CMD_BUF + 10
        lda #$32
        sta CMD_BUF + 11
        lda #$33
        sta CMD_BUF + 12
        lda #$34
        sta CMD_BUF + 13
        lda #$00
        sta CMD_BUF + 14
        jsr uci_transaction
        jsr display_status_row4
        jsr status_is_ok
        beq remote_opened
        jmp init_failed

remote_opened:
        lda #$5C                ; row 2, col 12 = "REMOTE" ($045C)
        sta ZP_DST_LO
        lda #$04
        sta ZP_DST_HI
        lda #$14
        sta ZP_MAX
        ldy #$00
        lda #<txt_remote
        sta ZP_SRC_LO
        lda #>txt_remote
        sta ZP_SRC_HI
        jsr copy_ascii
        lda RESP_BUF
        sta ZP_SOCK
        lda #$3F                ; '????' (ephemeral local port unknown to C64)
        sta $0469
        sta $046A
        sta $046B
        sta $046C
        lda #$01                ; send HELLO on first main-loop pass
        sta ZP_HELLO_TMR

; ----------------------------------------------------------------------------
; Socket ready: green border, handle hex on row 2 col 34, arm vblank IRQ
; ----------------------------------------------------------------------------
socket_ready:
        lda #$05
        sta $D020
        lda ZP_SOCK
        jsr show_hex_a

        ; Keep CIA1/CIA2 IRQs disabled; bank out BASIC/KERNAL ($01=$35) with I/O on
        lda #$7F
        sta $DC0D
        sta $DD0D
        lda $DC0D
        lda $DD0D
        lda #$35
        sta $01
        lda #<irq_vblank
        sta $FFFE
        lda #>irq_vblank
        sta $FFFF
        lda #<irq_rti
        sta $FFFA
        lda #>irq_rti
        sta $FFFB
        lda #$FA                ; raster line 250 (safe on both PAL & NTSC)
        sta $D012
        lda $D011
        and #$7F                ; clear RST8 (bit 8 of raster compare)
        sta $D011
        lda #$01
        sta $D019               ; clear pending VIC raster IRQ
        sta $D01A               ; enable VIC raster IRQ
        cli

; ============================================================================
; Main Loop: Poll READ_SOCKET ($03 $10 <handle> $FC $01 — max 508 B)
;   - Burst-drain mode skips idle delay & redundant status redraw on 00,OK.
;   - Full 16-bit cursor parses datagrams across $C300-$C4FF.
; ============================================================================
main_loop:
        lda ZP_HELLO_TMR
        beq main_no_hello
        dec ZP_HELLO_TMR
        bne main_no_hello
        jsr send_hello
        lda #$80                ; resend HELLO ~0.17 s later
        sta ZP_HELLO_TMR
main_no_hello:
        lda ZP_REU_ON
        beq main_no_reu
        jsr reu_play_tick
main_no_reu:
        lda ZP_BURST            ; skip idle throttle while packets arrive back-to-back
        bne main_poll_now
        ; Throttle idle READ_SOCKET (~1.3 ms) so Ultimate services Ethernet RX IRQs
        ldx #$00
poll_delay:
        inx
        bne poll_delay
main_poll_now:
        lda #$05
        sta ZP_CMD_LEN
        lda #$03
        sta CMD_BUF + 0
        lda #$10
        sta CMD_BUF + 1
        lda ZP_SOCK
        sta CMD_BUF + 2
        lda #$78                ; LEN_LSB = 1400 ($0578, below Ethernet MTU)
        sta CMD_BUF + 3
        lda #$05                ; LEN_MSB = 5
        sta CMD_BUF + 4
        ; Zero-copy READ_SOCKET: stream header & chunks straight from UCI $DF1E
        jsr uci_send_and_wait

        ; Read u16 payload_len directly from $DF1E
        jsr uci_raw_byte
        bcs hdr_finish
        sta ZP_PKT_END_LO
        jsr uci_raw_byte
        bcs hdr_finish
        sta ZP_PKT_END_HI
        ; Require payload_len >= 6 (4-byte header + min 2-byte chunk)
        bne pkt_len_ok
        lda ZP_PKT_END_LO
        cmp #$06
        bcc hdr_finish
pkt_len_ok:
        jsr uci_raw_byte        ; magic
        bcs hdr_finish
        cmp #$C6                ; PROTO_MAGIC
        bne hdr_finish
        jsr uci_raw_byte        ; version
        bcs hdr_finish
        cmp #$01                ; PROTO_VERSION
        bne hdr_finish
        jsr uci_raw_byte        ; seq (unused)
        bcs hdr_finish
        jsr uci_raw_byte        ; chunk_count
        bcs hdr_finish
        sta ZP_CHUNKS
        jmp hdr_ok
hdr_finish:
        jmp read_finish
hdr_ok:

        ; ZP_PKT_END = remaining payload bytes (payload_len - 4)
        lda ZP_PKT_END_LO
        sec
        sbc #$04
        sta ZP_PKT_END_LO
        bcs :+
        dec ZP_PKT_END_HI
:
        ; Increment 2-digit BCD packet counter on row 3, col 8 ($0480)
        sed
        lda ZP_PKT_BCD
        clc
        adc #$01
        sta ZP_PKT_BCD
        cld
        lsr
        lsr
        lsr
        lsr
        clc
        adc #$30
        sta $0480
        lda ZP_PKT_BCD
        and #$0F
        clc
        adc #$30
        sta $0481

chunk_loop:
        lda ZP_CHUNKS
        beq hdr_finish
        lda ZP_PKT_END_LO
        ora ZP_PKT_END_HI
        beq hdr_finish
        jsr pkt_read_byte
        cmp #$05
        bne :+
        jmp chunk_ping
:       cmp #$02
        bne :+
        jmp chunk_sid
:       cmp #$01
        bne :+
        jmp chunk_mem
:       cmp #$04
        bne :+
        jmp chunk_flip
:       cmp #$03
        bne :+
        jmp chunk_raster
:       cmp #$06
        bne :+
        jmp chunk_sprites
:       cmp #$07
        bne :+
        jmp chunk_rle
:       cmp #$08
        bne :+
        jmp chunk_digi
:       cmp #$09
        bne :+
        jmp chunk_sparse
:       cmp #$0A
        bne :+
        jmp chunk_nibble
:       cmp #$0B
        bne :+
        jmp chunk_xor_rle
:       cmp #$0C
        bne :+
        jmp chunk_ack
:       cmp #$0D
        bne :+
        jmp chunk_reu_play
:
read_finish:
        jsr uci_drain_and_ack
        jsr status_is_ok
        beq main_got_ok
        lda #$00
        sta ZP_BURST
        jsr display_status_row4
        jmp read_check_ack
main_got_ok:
        lda ZP_BURST            ; draw "00,OK" once on idle->burst transition
        bne read_check_ack
        lda #$01
        sta ZP_BURST
        jsr display_status_row4
read_check_ack:
        lda ZP_ACK_PEND
        beq :+
        lda #$00
        sta ZP_ACK_PEND
        jsr send_ack
:       jmp main_loop

; Read next byte straight from UCI $DF1E (handles Data More blocks).
; Returns byte in A with C=0, or C=1 if stream ended. Clobbers nothing else.
uci_raw_byte:
        lda UCI_CTRL
        bpl uci_raw_nodata
        lda UCI_RESP
        clc
        rts
uci_raw_nodata:
        and #$30
        cmp #$30                ; Data More?
        bne uci_raw_eof
        ; Drain block status strictly while STAT_AV is set, preserving X/Y
        txa
        pha
        jsr uci_drain_stat_only
        lda #$02                ; DATA_ACC -> next block
        sta UCI_CTRL
        jsr uci_wait_block
        pla
        tax
        lda UCI_CTRL
        bpl uci_raw_eof
        lda UCI_RESP
        clc
        rts
uci_raw_eof:
        sec
        rts

; Read next payload byte straight from UCI $DF1E and decrement ZP_PKT_END.
; Note: DEC clobbers N/Z flags; callers testing A must use CMP or TAX/TAY.
pkt_read_byte:
        lda ZP_PKT_END_LO
        bne :+
        dec ZP_PKT_END_HI
:       dec ZP_PKT_END_LO
        lda UCI_CTRL
        bpl pkt_read_slow
        lda UCI_RESP
        rts
pkt_read_slow:
        jsr uci_raw_byte
        bcc :+
        lda #$00
        sta ZP_PKT_END_LO
        sta ZP_PKT_END_HI
:       rts

; ============================================================================
; Chunk Handlers
; ============================================================================
chunk_ping:
        lda #$10                ; 'PING' on row 3, col 25 ($0491)
        sta $0491
        lda #$09
        sta $0492
        lda #$0E
        sta $0493
        lda #$07
        sta $0494
        jsr pkt_read_byte
        and #$0F
        sta $D020               ; border = PING token
        dec ZP_CHUNKS
        jmp chunk_loop

; Push 25 SID bytes into lock-free 256-byte ring buffer at $C000
chunk_sid:
        lda ZP_SID_TAIL         ; room exists if tail == head OR (tail - head) >= 26
        sec
        sbc ZP_SID_HEAD
        beq sid_has_room
        cmp #$1A
        bcc sid_skip_push
sid_has_room:
        ldx ZP_SID_HEAD
        lda #$19
        sta ZP_TMP
sid_ring_copy:
        jsr pkt_read_byte
        sta SID_RING_BUF,x
        inx
        dec ZP_TMP
        bne sid_ring_copy
        stx ZP_SID_HEAD         ; publish after all 25 bytes are written
        dec ZP_CHUNKS
        jmp chunk_loop
sid_skip_push:
        lda #$19                ; discard 25 bytes straight from $DF1E
        sta ZP_TMP
sid_skip_loop:
        jsr pkt_read_byte
        dec ZP_TMP
        bne sid_skip_loop
        dec ZP_CHUNKS
        jmp chunk_loop

; Copy 16-bit len bytes directly from UCI $DF1E to 16-bit addr (zero-copy!)
chunk_mem:
        jsr pkt_read_byte
        sta ZP_DST_LO
        jsr pkt_read_byte
        sta ZP_DST_HI
        jsr pkt_read_byte
        sta ZP_RLE_LEN_LO
        jsr pkt_read_byte
        sta ZP_RLE_LEN_HI
        ldy #$00
mem_copy:
        lda ZP_RLE_LEN_LO
        ora ZP_RLE_LEN_HI
        beq mem_done
        lda UCI_CTRL
        bpl mem_slow
        lda UCI_RESP
mem_store:
        sta (ZP_DST_LO),y
        inc ZP_DST_LO
        bne :+
        inc ZP_DST_HI
:       lda ZP_RLE_LEN_LO
        bne :+
        dec ZP_RLE_LEN_HI
:       dec ZP_RLE_LEN_LO
        lda ZP_PKT_END_LO
        bne :+
        dec ZP_PKT_END_HI
:       dec ZP_PKT_END_LO
        jmp mem_copy
mem_slow:
        jsr uci_raw_byte
        bcc mem_store
mem_done:
        dec ZP_CHUNKS
        jmp chunk_loop

; PackBits-style RLE decompress into 16-bit addr (chunk_id = 0x07)
;   ctrl & $80: run of (ctrl & $7F) + 2 copies of next byte (2..129)
;   ctrl < $80: literal copy of ctrl + 1 bytes (1..128)
chunk_rle:
        jsr pkt_read_byte
        sta ZP_DST_LO
        jsr pkt_read_byte
        sta ZP_DST_HI
        jsr pkt_read_byte
        sta ZP_RLE_LEN_LO
        jsr pkt_read_byte
        sta ZP_RLE_LEN_HI
rle_loop:
        lda ZP_RLE_LEN_LO
        ora ZP_RLE_LEN_HI
        beq rle_done
        jsr rle_get_byte
        cmp #$80                ; explicit compare (pkt_read_byte clobbers N/Z)
        bcs rle_run
        clc
        adc #$01
        sta ZP_TMP              ; literal count (1..128)
rle_lit_loop:
        lda ZP_RLE_LEN_LO
        ora ZP_RLE_LEN_HI
        beq rle_abort
        jsr rle_get_byte
        ldy #$00
        sta (ZP_DST_LO),y
        inc ZP_DST_LO
        bne :+
        inc ZP_DST_HI
:       dec ZP_TMP
        bne rle_lit_loop
        jmp rle_loop
rle_run:
        and #$7F
        clc
        adc #$02
        sta ZP_TMP              ; repeat count (2..129)
        lda ZP_RLE_LEN_LO
        ora ZP_RLE_LEN_HI
        beq rle_abort
        jsr rle_get_byte
        ldy #$00
rle_run_loop:
        sta (ZP_DST_LO),y
        inc ZP_DST_LO
        bne :+
        inc ZP_DST_HI
:       dec ZP_TMP
        bne rle_run_loop
        jmp rle_loop
rle_done:
        dec ZP_CHUNKS
        jmp chunk_loop
rle_abort:
        jmp read_finish

rle_get_byte:
        lda ZP_RLE_LEN_LO
        bne :+
        dec ZP_RLE_LEN_HI
:       dec ZP_RLE_LEN_LO
        jmp pkt_read_byte

; Stage FLIP registers; applied atomically in irq_vblank
chunk_flip:
        jsr pkt_read_byte
        sta ZP_FLIP_BANK
        jsr pkt_read_byte
        sta ZP_FLIP_D018
        jsr pkt_read_byte
        sta ZP_FLIP_D016
        jsr pkt_read_byte
        sta ZP_FLIP_D011
        lda #$01
        sta ZP_FRAME_READY      ; publish after all 4 bytes are staged
        dec ZP_CHUNKS
        jmp chunk_loop

; Fast inline read straight from UCI $DF1E into dst,x (falls back on Data More)
.macro FAST_READ_TO dst
        .local @slow, @dec_lo, @done
        lda UCI_CTRL
        bpl @slow
        lda UCI_RESP
        sta dst,x
        inx
        lda ZP_PKT_END_LO
        bne @dec_lo
        dec ZP_PKT_END_HI
@dec_lo:
        dec ZP_PKT_END_LO
        jmp @done
@slow:
        jsr pkt_read_byte
        sta dst,x
        inx
@done:
.endmacro

; Stage RASTER_LIST into back buffer $C100 (max 80 entries); swapped in irq_vblank
; Fast path reads straight from $DF1E when DATA_AV=1 (saves ~1,500 cycles/frame on demo.py!)
chunk_raster:
        jsr pkt_read_byte       ; count
        cmp #$51                ; max 80 entries (1 + 80*3 = 241 <= 256)
        bcs raster_abort
        sta ZP_TMP
        sta RASTER_BACK
        tax                     ; refresh Z from count (CMP #$51 clobbered Z)
        beq raster_done         ; count == 0 clears active table on next vblank
        ldx #$01
raster_copy:
        FAST_READ_TO RASTER_BACK
        FAST_READ_TO RASTER_BACK
        FAST_READ_TO RASTER_BACK
        dec ZP_TMP
        bne raster_copy
raster_done:
        lda #$01
        sta ZP_RASTER_READY     ; publish after entire table is staged
        dec ZP_CHUNKS
        jmp chunk_loop
raster_abort:
        jmp read_finish

; Stage SPRITE_LIST into back buffer $C700 (max 48 sprites); swapped in irq_vblank
; Format: count:u8, [x_lo:u8, y:u8, ptr:u8, color:u8, flags:u8] * count
chunk_sprites:
        jsr pkt_read_byte       ; count
        cmp #$31                ; max 48 entries (1 + 48*5 = 241 <= 256)
        bcc :+
        jmp sprites_abort
:       sta ZP_TMP
        sta SPR_BACK
        tax                     ; refresh Z from count (CMP #$31 clobbered Z)
        bne :+
        jmp sprites_done        ; count == 0 disables all sprites on next vblank
:       ldx #$01
sprites_copy:
        FAST_READ_TO SPR_BACK
        FAST_READ_TO SPR_BACK
        FAST_READ_TO SPR_BACK
        FAST_READ_TO SPR_BACK
        FAST_READ_TO SPR_BACK
        dec ZP_TMP
        beq sprites_done
        jmp sprites_copy
sprites_done:
        lda #$01
        sta ZP_SPR_READY        ; publish after entire table is staged
        dec ZP_CHUNKS
        jmp chunk_loop
sprites_abort:
        jmp read_finish

; Push packed 4-bit PCM nibble pairs into 1 KB ring buffer ($C900-$CCFF).
; count == 0 stops CIA2 Timer A NMI and silences $D418.
; Main loop stages bytes using ZP_DIGI_TMP and masks CIA2 NMI only during the
; 2-byte HEAD publish (8 cycles, zero lost timer ticks).
chunk_digi:
        jsr pkt_read_byte       ; count (0..250)
        sta ZP_TMP
        tax                     ; refresh Z from count
        bne :+
        jmp digi_stop
:

        ; Initialize staging pointer from current HEAD
        lda ZP_DIGI_HEAD_LO
        sta ZP_DIGI_TMP_LO
        lda ZP_DIGI_HEAD_HI
        sta ZP_DIGI_TMP_HI
digi_copy_loop:
        jsr pkt_read_byte       ; always consume byte from packet even if ring full
        pha
        ; Compute next = (tmp + 1) wrapped to [$C900, $CD00)
        lda ZP_DIGI_TMP_LO
        clc
        adc #$01
        sta ZP_SRC_LO
        lda ZP_DIGI_TMP_HI
        adc #$00
        cmp #DIGI_RING_END
        bne :+
        lda #DIGI_RING_START
:       sta ZP_SRC_HI
        ; Drop byte if ring is full (next == TAIL)
        cmp ZP_DIGI_TAIL_HI
        bne digi_has_room
        lda ZP_SRC_LO
        cmp ZP_DIGI_TAIL_LO
        beq digi_drop_byte
digi_has_room:
        pla
        ldy #$00
        sta (ZP_DIGI_TMP_LO),y
        lda ZP_SRC_LO
        sta ZP_DIGI_TMP_LO
        lda ZP_SRC_HI
        sta ZP_DIGI_TMP_HI
        jmp digi_next_sample
digi_drop_byte:
        pla
digi_next_sample:
        dec ZP_TMP
        bne digi_copy_loop

        ; Atomically publish HEAD (mask CIA2 NMI briefly if already running)
        lda ZP_DIGI_ON
        beq digi_publish_and_start
        lda #$7F
        sta $DD0D               ; mask CIA2 NMI (Timer A keeps counting)
        lda ZP_DIGI_TMP_LO
        sta ZP_DIGI_HEAD_LO
        lda ZP_DIGI_TMP_HI
        sta ZP_DIGI_HEAD_HI
        lda #$81
        sta $DD0D               ; re-enable CIA2 Timer A NMI
        dec ZP_CHUNKS
        jmp chunk_loop

digi_publish_and_start:
        lda ZP_DIGI_TMP_LO
        sta ZP_DIGI_HEAD_LO
        lda ZP_DIGI_TMP_HI
        sta ZP_DIGI_HEAD_HI
        ; Configure 8580/6581 digi-boost (Voice 3 steady DC high via PW=$0000 + TEST=1)
        lda #$00
        sta $D40E               ; Voice 3 freq lo = 0
        sta $D40F               ; Voice 3 freq hi = 0
        sta $D410               ; Voice 3 PW lo = 0 ($0000 -> osc 0 >= 0 -> DC high!)
        sta $D411               ; Voice 3 PW hi = 0
        sta $D413               ; A=0, D=0
        sta $D417               ; filter routing off
        sta ZP_DIGI_NIB
        lda #$F0
        sta $D414               ; S=15, R=0
        lda #$49
        sta $D412               ; Pulse + Test + Gate (steady high DC on 8580/6581)
        ; Install CIA2 Timer A NMI handler at $FFFA/$FFFB (reload $011E = 286 cycles)
        lda #<nmi_digi
        sta $FFFA
        lda #>nmi_digi
        sta $FFFB
        lda #$1E
        sta $DD04               ; Timer A lo = 286 -> 3576 Hz NTSC / 3445 Hz PAL
        lda #$01
        sta $DD05               ; Timer A hi
        lda #$11
        sta $DD0E               ; Start Timer A, continuous reload
        lda #$01
        sta ZP_DIGI_ON
        lda $DD0D               ; clear pending CIA2 flags
        lda #$81
        sta $DD0D               ; Enable CIA2 Timer A NMI
        dec ZP_CHUNKS
        jmp chunk_loop

digi_stop:
        lda #$7F
        sta $DD0D               ; disable CIA2 NMIs
        lda $DD0D               ; clear pending flags
        lda #$00
        sta $DD0E               ; stop Timer A
        sta $D418               ; silence master volume
        sta $D412               ; release Voice 3 digi-boost
        sta ZP_DIGI_ON
        sta ZP_DIGI_NIB
        sta ZP_DIGI_TAIL_LO
        sta ZP_DIGI_HEAD_LO
        lda #DIGI_RING_START
        sta ZP_DIGI_TAIL_HI
        sta ZP_DIGI_HEAD_HI
        lda #<irq_rti
        sta $FFFA
        lda #>irq_rti
        sta $FFFB
        dec ZP_CHUNKS
        jmp chunk_loop

; ============================================================================
; CIA2 Timer A NMI: 4-bit $D418 Digi PCM Player (~57-89 cycles, never touches UCI)
; ============================================================================
nmi_digi:
        pha                     ; 3
        tya                     ; 2
        pha                     ; 3
        lda $DD0D               ; 4 - ACK CIA2 Timer A NMI
        lda ZP_DIGI_NIB         ; 3 - 0 = fetch new byte (hi nibble), 1 = lo nibble
        beq nmi_digi_fetch      ; 2 (3 taken)
        lda ZP_DIGI_CUR         ; 3
        and #$0F                ; 2
        sta $D418               ; 4
        lda #$00                ; 2
        sta ZP_DIGI_NIB         ; 3
        jmp nmi_digi_exit       ; 3
nmi_digi_fetch:
        lda ZP_DIGI_TAIL_LO     ; 3
        cmp ZP_DIGI_HEAD_LO     ; 3
        bne nmi_digi_have       ; 2 (3 taken)
        lda ZP_DIGI_TAIL_HI     ; 3
        cmp ZP_DIGI_HEAD_HI     ; 3
        beq nmi_digi_exit       ; 2 (underrun: hold last sample silently)
nmi_digi_have:
        ldy #$00                ; 2
        lda (ZP_DIGI_TAIL_LO),y ; 5
        sta ZP_DIGI_CUR         ; 3
        inc ZP_DIGI_TAIL_LO     ; 5
        bne :+                  ; 3
        inc ZP_DIGI_TAIL_HI     ; 5
        lda ZP_DIGI_TAIL_HI     ; 3
        cmp #DIGI_RING_END      ; 2 - wrap $CD00 -> $C900
        bne :+                  ; 3
        lda #DIGI_RING_START    ; 2
        sta ZP_DIGI_TAIL_HI     ; 3
:       lda ZP_DIGI_CUR         ; 3
        lsr                     ; 2
        lsr                     ; 2
        lsr                     ; 2
        lsr                     ; 2
        sta $D418               ; 4
        lda #$01                ; 2
        sta ZP_DIGI_NIB         ; 3
nmi_digi_exit:
        pla                     ; 4
        tay                     ; 2
        pla                     ; 4
        rti                     ; 6

; Write scattered single-byte updates directly to 16-bit addresses (chunk_id = 0x09)
; Format: count:u8 (0..167), [addr_lo:u8, addr_hi:u8, val:u8] * count
chunk_sparse:
        jsr pkt_read_byte       ; count
        sta ZP_TMP
        tax                     ; refresh Z from count
        beq sparse_done
sparse_loop:
        jsr pkt_read_byte       ; addr_lo
        sta ZP_DST_LO
        jsr pkt_read_byte       ; addr_hi
        sta ZP_DST_HI
        jsr pkt_read_byte       ; val
        ldy #$00
        sta (ZP_DST_LO),y
        dec ZP_TMP
        bne sparse_loop
sparse_done:
        dec ZP_CHUNKS
        jmp chunk_loop

; Unpack 4-bit nibble pairs (hi then lo) into pair_count * 2 bytes at addr (chunk_id = 0x0A)
; Cuts full 80x50 quarter-block and 40x25 Color RAM frames strictly in half (500 B).
chunk_nibble:
        jsr pkt_read_byte       ; addr_lo
        sta ZP_DST_LO
        jsr pkt_read_byte       ; addr_hi
        sta ZP_DST_HI
        jsr pkt_read_byte       ; pair_count (0..250)
        sta ZP_TMP
        tax                     ; refresh Z from pair_count
        beq nibble_done
nibble_loop:
        jsr pkt_read_byte
        pha
        lsr
        lsr
        lsr
        lsr
        ldy #$00
        sta (ZP_DST_LO),y       ; hi nibble -> addr
        inc ZP_DST_LO
        bne :+
        inc ZP_DST_HI
:       pla
        and #$0F
        sta (ZP_DST_LO),y       ; lo nibble -> addr + 1
        inc ZP_DST_LO
        bne :+
        inc ZP_DST_HI
:       dec ZP_TMP
        bne nibble_loop
nibble_done:
        dec ZP_CHUNKS
        jmp chunk_loop

; PackBits-style RLE XORed in place into RAM at addr (chunk_id = 0x0B).
; Zero runs advance ZP_DST in O(1) without touching RAM (~10 cycles for up to 129 B!).
chunk_xor_rle:
        jsr pkt_read_byte
        sta ZP_DST_LO
        jsr pkt_read_byte
        sta ZP_DST_HI
        jsr pkt_read_byte
        sta ZP_RLE_LEN_LO
        jsr pkt_read_byte
        sta ZP_RLE_LEN_HI
xrle_loop:
        lda ZP_RLE_LEN_LO
        ora ZP_RLE_LEN_HI
        beq xrle_done
        jsr rle_get_byte
        cmp #$80
        bcs xrle_run
        clc
        adc #$01
        sta ZP_TMP              ; literal count (1..128)
xrle_lit_loop:
        lda ZP_RLE_LEN_LO
        ora ZP_RLE_LEN_HI
        beq xrle_abort
        jsr rle_get_byte
        tax                     ; refresh Z from A (skip 0x00 writes)
        beq xrle_lit_adv
        ldy #$00
        eor (ZP_DST_LO),y
        sta (ZP_DST_LO),y
xrle_lit_adv:
        inc ZP_DST_LO
        bne :+
        inc ZP_DST_HI
:       dec ZP_TMP
        bne xrle_lit_loop
        jmp xrle_loop
xrle_run:
        and #$7F
        clc
        adc #$02
        sta ZP_TMP              ; repeat count (2..129)
        lda ZP_RLE_LEN_LO
        ora ZP_RLE_LEN_HI
        beq xrle_abort
        jsr rle_get_byte
        tax                     ; refresh Z from val
        beq xrle_skip_run       ; val == 0: advance DST by ZP_TMP in O(1)!
        sta ZP_SRC_LO           ; stash non-zero XOR mask
        ldy #$00
xrle_run_loop:
        lda (ZP_DST_LO),y
        eor ZP_SRC_LO
        sta (ZP_DST_LO),y
        inc ZP_DST_LO
        bne :+
        inc ZP_DST_HI
:       dec ZP_TMP
        bne xrle_run_loop
        jmp xrle_loop
xrle_skip_run:
        lda ZP_DST_LO
        clc
        adc ZP_TMP
        sta ZP_DST_LO
        bcc xrle_loop
        inc ZP_DST_HI
        jmp xrle_loop
xrle_done:
        dec ZP_CHUNKS
        jmp chunk_loop
xrle_abort:
        jmp read_finish

; Queue 2-byte UDP ACK reply [0xA6, token] (sent after READ_SOCKET returns to Idle)
chunk_ack:
        jsr pkt_read_byte
        sta ZP_ACK_TOKEN
        lda #$01
        sta ZP_ACK_PEND
        dec ZP_CHUNKS
        jmp chunk_loop

; Send 2-byte [0xA6, token] via WRITE_SOCKET ($03 $11 <handle> $A6 <token>)
send_ack:
        lda #$05
        sta ZP_CMD_LEN
        lda #$03
        sta CMD_BUF + 0
        lda #$11
        sta CMD_BUF + 1
        lda ZP_SOCK
        sta CMD_BUF + 2
        lda #$A6
        sta CMD_BUF + 3
        lda ZP_ACK_TOKEN
        sta CMD_BUF + 4
        jsr uci_transaction
        rts

; ============================================================================
; REU Movie Player ("C64M" image at REU $000000, 10240 B / $2800 frames)
;   cmd = 0: stop & restore status screen
;   cmd = 1: play once (auto-stop at end)
;   cmd = 2: loop continuously
; ============================================================================
chunk_reu_play:
        jsr pkt_read_byte       ; cmd
        tax                     ; refresh Z
        bne reu_cmd_start
        jsr reu_stop_restore
        dec ZP_CHUNKS
        jmp chunk_loop
reu_cmd_start:
        sta ZP_TMP              ; save mode (1=once, 2=loop)
        ; DMA 16-byte header from REU $000000 into RESP_BUF ($C300)
        lda #$00
        sta REU_C64_L
        lda #$C3
        sta REU_C64_H
        lda #$00
        sta REU_ADR_L
        sta REU_ADR_M
        sta REU_ADR_H
        sta REU_IRQ
        sta REU_CTRL
        lda #$10
        sta REU_LEN_L
        lda #$00
        sta REU_LEN_H
        lda #$91                ; REU -> C64 immediate
        sta REU_CMD
        ; Validate "C64M" magic ($43, $36, $34, $4D) & version 1
        lda RESP_BUF + 0
        cmp #$43
        bne reu_bad_tramp
        lda RESP_BUF + 1
        cmp #$36
        bne reu_bad_tramp
        lda RESP_BUF + 2
        cmp #$34
        bne reu_bad_tramp
        lda RESP_BUF + 3
        cmp #$4D
        bne reu_bad_tramp
        lda RESP_BUF + 4
        cmp #$01
        beq :+
reu_bad_tramp:
        jmp reu_hdr_bad
:       ; Load movie metadata
        lda RESP_BUF + 5
        sta ZP_REU_MODE
        lda RESP_BUF + 6
        bne :+
        lda #$02                ; default 30 fps if 0
:       sta ZP_REU_VPF
        lda RESP_BUF + 7
        sta ZP_REU_AUD_LEN
        lda RESP_BUF + 8
        sta ZP_REU_FRAMES_L
        lda RESP_BUF + 9
        sta ZP_REU_FRAMES_H
        ora ZP_REU_FRAMES_L
        beq reu_hdr_bad
        ; Reset playback cursor to frame 0 (REU $000100)
        lda #$00
        sta ZP_REU_CUR_L
        sta ZP_REU_CUR_H
        sta ZP_REU_BANK
        sta ZP_REU_FRAME_L
        sta ZP_REU_FRAME_H
        sta ZP_SPLIT_COUNT
        sta RASTER_BACK
        sta RASTER_FRONT
        sta $D015               ; hide any active sprites
        lda #$01
        sta ZP_REU_FRAME_M
        lda ZP_REU_VPF
        sta ZP_VBLANK_CNT       ; trigger frame 0 immediately
        ; Start CIA2 Timer A digi audio if movie has audio
        lda ZP_REU_AUD_LEN
        beq reu_no_audio_init
        lda #$00
        sta ZP_DIGI_NIB
        sta ZP_DIGI_TAIL_LO
        sta ZP_DIGI_HEAD_LO
        lda #DIGI_RING_START
        sta ZP_DIGI_TAIL_HI
        sta ZP_DIGI_HEAD_HI
        lda #$00
        sta $D40E
        sta $D40F
        sta $D410               ; PW=$0000 (steady DC high on 8580/6581)
        sta $D411
        sta $D413
        sta $D417
        lda #$F0
        sta $D414
        lda #$49
        sta $D412
        lda #<nmi_digi
        sta $FFFA
        lda #>nmi_digi
        sta $FFFB
        lda RESP_BUF + 10       ; timer reload lo
        sta $DD04
        lda RESP_BUF + 11       ; timer reload hi
        sta $DD05
        lda #$11
        sta $DD0E
        lda #$01
        sta ZP_DIGI_ON
        lda $DD0D
        lda #$81
        sta $DD0D
reu_no_audio_init:
        lda ZP_TMP
        sta ZP_REU_ON
reu_hdr_bad:
        dec ZP_CHUNKS
        jmp chunk_loop

; Stop REU movie + digi NMI, restore Bank 0 status screen & white Color RAM
reu_stop_restore:
        lda #$00
        sta ZP_REU_ON
        lda #$7F
        sta $DD0D
        lda $DD0D
        lda #$00
        sta $DD0E
        sta $D418
        sta $D412
        sta ZP_DIGI_ON
        sta ZP_DIGI_NIB
        sta ZP_DIGI_TAIL_LO
        sta ZP_DIGI_HEAD_LO
        lda #DIGI_RING_START
        sta ZP_DIGI_TAIL_HI
        sta ZP_DIGI_HEAD_HI
        lda #<irq_rti
        sta $FFFA
        lda #>irq_rti
        sta $FFFB
        ; Restore white Color RAM ($D800-$DBE7)
        ldx #$00
        lda #$01
reu_clr_col:
        sta $D800,x
        sta $D900,x
        sta $DA00,x
        sta $DB00,x
        inx
        bne reu_clr_col
        lda #$00
        sta $D021
        sta ZP_FLIP_BANK
        lda #$05
        sta $D020
        lda #$14
        sta ZP_FLIP_D018
        lda #$08
        sta ZP_FLIP_D016
        lda #$1B
        sta ZP_FLIP_D011
        lda #$01
        sta ZP_FRAME_READY
        rts

; Called from main_loop while ZP_REU_ON != 0.
; Transfers 250 B chunks via REU DMA so nmi_digi fires buzz-free between chunks!
reu_play_tick:
        lda ZP_FRAME_READY      ; never overwrite hidden bank while flip is pending
        beq :+
        rts
:       lda ZP_VBLANK_CNT
        cmp ZP_REU_VPF
        bcs :+
        rts
:       lda #$00
        sta ZP_VBLANK_CNT

        ; 0. Push frame audio FIRST (before video DMA) so digi ring stays full
        jsr reu_push_audio

        ; Select hidden VIC bank: Bank 1 ($4000/$6000) or Bank 2 ($8000/$A000)
        lda ZP_REU_BANK
        bne reu_use_bank2
        lda #$40
        sta ZP_SRC_HI           ; screen hi = $40
        lda #$60
        sta ZP_DST_HI           ; bitmap hi = $60
        jmp reu_do_dma
reu_use_bank2:
        lda #$80
        sta ZP_SRC_HI           ; screen hi = $80
        lda #$A0
        sta ZP_DST_HI           ; bitmap hi = $A0
reu_do_dma:
        ; 1. Bitmap: 8000 B ($1F40) from REU frame + $0000 -> ZP_DST_HI:00
        lda #$00
        sta REU_C64_L
        lda ZP_DST_HI
        sta REU_C64_H
        lda ZP_REU_FRAME_L
        sta REU_ADR_L
        lda ZP_REU_FRAME_M
        sta REU_ADR_M
        lda ZP_REU_FRAME_H
        sta REU_ADR_H
        lda #$40
        sta ZP_RLE_LEN_LO
        lda #$1F
        sta ZP_RLE_LEN_HI
        jsr reu_dma_sliced

        ; 2. Screen RAM: 1000 B ($03E8) from REU frame + $1F40 -> ZP_SRC_HI:00
        lda ZP_REU_FRAME_L
        clc
        adc #$40
        sta REU_ADR_L
        lda ZP_REU_FRAME_M
        adc #$1F
        sta REU_ADR_M
        lda ZP_REU_FRAME_H
        adc #$00
        sta REU_ADR_H
        lda #$00
        sta REU_C64_L
        lda ZP_SRC_HI
        sta REU_C64_H
        lda #$E8
        sta ZP_RLE_LEN_LO
        lda #$03
        sta ZP_RLE_LEN_HI
        jsr reu_dma_sliced

        ; 3. Koala Color RAM ($D800, 1000 B) + bg color ($D021)
        lda ZP_REU_MODE
        bne reu_skip_koala
        lda ZP_REU_FRAME_L
        clc
        adc #$28
        sta REU_ADR_L
        lda ZP_REU_FRAME_M
        adc #$23
        sta REU_ADR_M
        lda ZP_REU_FRAME_H
        adc #$00
        sta REU_ADR_H
        lda #$00
        sta REU_C64_L
        lda #$D8
        sta REU_C64_H
        lda #$E8
        sta ZP_RLE_LEN_LO
        lda #$03
        sta ZP_RLE_LEN_HI
        jsr reu_dma_sliced
        ; Read 1-byte bg color (+$2710) straight into $D021
        lda ZP_REU_FRAME_L
        clc
        adc #$10
        sta REU_ADR_L
        lda ZP_REU_FRAME_M
        adc #$27
        sta REU_ADR_M
        lda ZP_REU_FRAME_H
        adc #$00
        sta REU_ADR_H
        lda #$21
        sta REU_C64_L
        lda #$D0
        sta REU_C64_H
        lda #$01
        sta REU_LEN_L
        lda #$00
        sta REU_LEN_H
        lda #$91
        sta REU_CMD
reu_skip_koala:

        ; 4. Stage atomic vblank FLIP to the freshly loaded bank
        lda ZP_REU_BANK
        clc
        adc #$01                ; bank 1 or 2
        sta ZP_FLIP_BANK
        lda #$08
        sta ZP_FLIP_D018
        lda ZP_REU_MODE
        bne :+
        lda #$18                ; Koala multicolor
        bne :++
:       lda #$08                ; Hires
:       sta ZP_FLIP_D016
        lda #$3B                ; bitmap mode on, RST8=0
        sta ZP_FLIP_D011
        lda #$01
        sta ZP_FRAME_READY
        ; Toggle hidden bank for next frame
        lda ZP_REU_BANK
        eor #$01
        sta ZP_REU_BANK

        ; 5. Advance frame counter & REU pointer (+$2800 = 10240 B)
        inc ZP_REU_CUR_L
        bne :+
        inc ZP_REU_CUR_H
:       lda ZP_REU_FRAME_M
        clc
        adc #$28
        sta ZP_REU_FRAME_M
        bcc :+
        inc ZP_REU_FRAME_H
:       lda ZP_REU_CUR_H
        cmp ZP_REU_FRAMES_H
        bne reu_tick_done
        lda ZP_REU_CUR_L
        cmp ZP_REU_FRAMES_L
        bne reu_tick_done
        ; End of movie
        lda ZP_REU_ON
        cmp #$02                ; loop?
        beq reu_loop_reset
        jsr reu_stop_restore
        rts
reu_loop_reset:
        lda #$00
        sta ZP_REU_CUR_L
        sta ZP_REU_CUR_H
        sta ZP_REU_FRAME_L
        sta ZP_REU_FRAME_H
        lda #$01
        sta ZP_REU_FRAME_M
reu_tick_done:
        rts

; Push current frame's synchronized audio payload (+$2713, ZP_REU_AUD_LEN bytes)
; into the $C900-$CCFF ring buffer. Called BEFORE video DMA so digi never underruns.
reu_push_audio:
        lda ZP_REU_AUD_LEN
        bne :+
        rts
:       lda ZP_REU_FRAME_L
        clc
        adc #$13
        sta REU_ADR_L
        lda ZP_REU_FRAME_M
        adc #$27
        sta REU_ADR_M
        lda ZP_REU_FRAME_H
        adc #$00
        sta REU_ADR_H
        lda #$00
        sta REU_IRQ
        sta REU_CTRL
        sta REU_C64_L
        lda #$C3
        sta REU_C64_H
        lda ZP_REU_AUD_LEN
        sta REU_LEN_L
        lda #$00
        sta REU_LEN_H
        lda #$91
        sta REU_CMD
        lda ZP_REU_AUD_LEN
        sta ZP_TMP
        ldx #$00
        lda ZP_DIGI_HEAD_LO
        sta ZP_DIGI_TMP_LO
        lda ZP_DIGI_HEAD_HI
        sta ZP_DIGI_TMP_HI
reu_aud_copy:
        lda ZP_DIGI_TMP_LO
        clc
        adc #$01
        sta ZP_SRC_LO
        lda ZP_DIGI_TMP_HI
        adc #$00
        cmp #DIGI_RING_END
        bne :+
        lda #DIGI_RING_START
:       sta ZP_SRC_HI
        cmp ZP_DIGI_TAIL_HI
        bne :+
        lda ZP_SRC_LO
        cmp ZP_DIGI_TAIL_LO
        beq reu_aud_publish
:       lda RESP_BUF,x
        ldy #$00
        sta (ZP_DIGI_TMP_LO),y
        lda ZP_SRC_LO
        sta ZP_DIGI_TMP_LO
        lda ZP_SRC_HI
        sta ZP_DIGI_TMP_HI
        inx
        dec ZP_TMP
        bne reu_aud_copy
reu_aud_publish:
        lda #$7F
        sta $DD0D
        lda ZP_DIGI_TMP_LO
        sta ZP_DIGI_HEAD_LO
        lda ZP_DIGI_TMP_HI
        sta ZP_DIGI_HEAD_HI
        lda #$81
        sta $DD0D
        rts

; Slice ZP_RLE_LEN bytes from current REU_ADR -> current REU_C64 in 128 B DMA chunks
; (128 cycles < 284-cycle digi sample period) so nmi_digi fires with zero buzz!
reu_dma_sliced:
        lda #$00
        sta REU_IRQ
        sta REU_CTRL
reu_slice_loop:
        lda ZP_RLE_LEN_HI
        bne reu_slice_128
        lda ZP_RLE_LEN_LO
        beq reu_slice_done
        cmp #$80
        bcs reu_slice_128
        sta REU_LEN_L
        lda #$00
        sta REU_LEN_H
        sta ZP_RLE_LEN_LO
        lda #$91
        sta REU_CMD
        rts
reu_slice_128:
        lda #$80
        sta REU_LEN_L
        lda #$00
        sta REU_LEN_H
        lda #$91
        sta REU_CMD
        ; Subtract 128 ($0080) from remaining length
        lda ZP_RLE_LEN_LO
        sec
        sbc #$80
        sta ZP_RLE_LEN_LO
        bcs :+
        dec ZP_RLE_LEN_HI
:       jmp reu_slice_loop
reu_slice_done:
        rts

; ============================================================================
; UCI Transaction Driver (main loop only)
; ============================================================================
uci_send_and_wait:
uci_wait_idle:
        lda UCI_CTRL
        and #$08                ; ERROR
        beq uci_idle_noerr
        lda #$08                ; CLR_ERR
        sta UCI_CTRL
uci_idle_noerr:
        lda UCI_CTRL
        and #$30                ; STATE
        beq uci_is_idle
        lda #$02                ; DATA_ACC
        sta UCI_CTRL
        lda #$04                ; ABORT
        sta UCI_CTRL
        jmp uci_wait_idle
uci_is_idle:
        lda UCI_CTRL
        and #$01                ; CMD_BUSY
        bne uci_wait_idle

        ; Clear status string buffer (including byte 0!) so short statuses leave no stale bytes
        lda #$00
        ldx #$1F
uci_clr_stat:
        sta STAT_BUF,x
        dex
        bpl uci_clr_stat

        ; Push command bytes (bit 5 = 0 -> UCI never asserts /IRQ)
        ldx #$00
uci_send:
        txa
        cmp ZP_CMD_LEN
        bcs uci_send_done
        lda CMD_BUF,x
        sta UCI_CMD
        inx
        jmp uci_send
uci_send_done:
        lda #$01                ; PUSH_CMD
        sta UCI_CTRL

uci_wait_block:
        lda #$00
        sta ZP_TO_LO
        sta ZP_TO_HI
        lda #$04                ; ~7.6 s timeout at 1 MHz (tolerates 3.11 slow READ)
        sta ZP_TO_OUTER
uci_wait_resp:
        lda UCI_CTRL
        and #$30
        cmp #$20                ; Data Last (10) or Data More (11)
        bcs uci_block_ready
        dec ZP_TO_LO
        bne uci_wait_resp
        dec ZP_TO_HI
        bne uci_wait_resp
        dec ZP_TO_OUTER
        bne uci_wait_reset
        jmp uci_timeout
uci_wait_reset:
        lda #$00
        sta ZP_TO_LO
        sta ZP_TO_HI
        jmp uci_wait_resp
uci_block_ready:
        rts

; Drain any remaining DATA_AV bytes, read STAT_AV into STAT_BUF, handle Data More, ACK Idle
uci_drain_and_ack:
uci_discard_data:
        lda UCI_CTRL
        bpl uci_discard_done
        lda UCI_RESP
        jmp uci_discard_data
uci_discard_done:
        jsr uci_drain_stat_only
        lda UCI_CTRL
        and #$30
        cmp #$30                ; Data More?
        bne uci_drain_final
        lda #$02                ; DATA_ACC
        sta UCI_CTRL
        jsr uci_wait_block
        jmp uci_discard_data
uci_drain_final:
        lda #$02                ; DATA_ACC -> Idle
        sta UCI_CTRL
        rts

uci_drain_stat_only:
        lda #$00
        sta ZP_STAT_LO
uci_drain_stat:
        lda UCI_CTRL
        and #$40                ; STAT_AV
        beq uci_drain_stat_done
        lda ZP_STAT_LO
        cmp #$1E
        bcs uci_drain_stat_done
        tax
        lda UCI_STAT
        sta STAT_BUF,x
        inc ZP_STAT_LO
        jmp uci_drain_stat
uci_drain_stat_done:
        rts

; Buffered UCI transaction (used for startup IDENTIFY, OPEN_UDP*, and send_hello)
uci_transaction:
        jsr uci_send_and_wait
        lda #$00
        sta ZP_PKT_PTR_LO
        lda #$C3                ; write response starting at $C300 (max 512 B)
        sta ZP_PKT_PTR_HI
uci_buf_loop:
uci_resp_ready:
        ; Fast direct-indexed drain into $C300 / $C400 (~18 cycles/byte vs ~34 indirect)
        lda ZP_PKT_PTR_HI
        cmp #$C5                ; cap at $C500 (512 bytes: $C300-$C4FF)
        bcs uci_data_done
        ldx ZP_PKT_PTR_LO
        cmp #$C4
        beq uci_drain_c4
uci_drain_c3:
        lda UCI_CTRL
        and #$80                ; DATA_AV
        beq uci_drain_c3_done
        lda UCI_RESP
        sta RESP_BUF,x
        inx
        bne uci_drain_c3
        stx ZP_PKT_PTR_LO       ; wrapped $C3FF -> $C400
        lda #$C4
        sta ZP_PKT_PTR_HI
        jmp uci_drain_c4
uci_drain_c3_done:
        stx ZP_PKT_PTR_LO
        jmp uci_data_done
uci_drain_c4:
        lda UCI_CTRL
        and #$80                ; DATA_AV
        beq uci_drain_c4_done
        lda UCI_RESP
        sta RESP_BUF + $100,x
        inx
        bne uci_drain_c4
        stx ZP_PKT_PTR_LO       ; hit $C500 cap (512 B)
        lda #$C5
        sta ZP_PKT_PTR_HI
        jmp uci_data_done
uci_drain_c4_done:
        stx ZP_PKT_PTR_LO
uci_data_done:

        ; Drain status queue strictly while STAT_AV is set (fw 3.16 rule)
        lda #$00
        sta ZP_STAT_LO
uci_status_loop:
        lda UCI_CTRL
        and #$40                ; STAT_AV
        beq uci_status_done
        lda ZP_STAT_LO
        cmp #$1E
        bcs uci_status_done
        tax
        lda UCI_STAT
        sta STAT_BUF,x
        inc ZP_STAT_LO
        jmp uci_status_loop
uci_status_done:

        ; If Data More, ACK and wait for next block; else ACK to return to Idle
        lda UCI_CTRL
        and #$30
        cmp #$30
        bne uci_ack_final
        lda #$02                ; DATA_ACC
        sta UCI_CTRL
        jsr uci_wait_block
        jmp uci_resp_ready
uci_ack_final:
        lda #$02                ; DATA_ACC -> Idle
        sta UCI_CTRL
        rts

; ============================================================================
; Fault Handlers (purple border + diagnostics on rows 2, 5, 6)
; ============================================================================
uci_timeout:
        lda #$04
        sta $D020
        lda #<txt_timeout
        sta ZP_SRC_LO
        lda #>txt_timeout
        sta ZP_SRC_HI
        jsr show_diag_row5
        jsr show_stat_hex_row6
halt_timeout:
        jmp halt_timeout

init_failed:
        lda #$04
        sta $D020
        lda #<txt_cmd_failed
        sta ZP_SRC_LO
        lda #>txt_cmd_failed
        sta ZP_SRC_HI
        jsr show_diag_row5
        jsr show_stat_hex_row6
        jsr show_cmd_hex_row2
halt_init:
        jmp halt_init

; ============================================================================
; Diagnostic Display Helpers
; ============================================================================
show_cmd_hex_row2:
        lda CMD_BUF
        pha
        lsr
        lsr
        lsr
        lsr
        jsr hex_nibble
        sta $0474
        pla
        and #$0F
        jsr hex_nibble
        sta $0475
        lda CMD_BUF + 1
        pha
        lsr
        lsr
        lsr
        lsr
        jsr hex_nibble
        sta $0476
        pla
        and #$0F
        jsr hex_nibble
        sta $0477
        rts

show_stat_hex_row6:
        lda #$20
        ldx #$27
clr_hex_row:
        sta $04F0,x
        dex
        bne clr_hex_row
        lda #$F0
        sta ZP_DST_LO
        lda #$04
        sta ZP_DST_HI
        ldx #$00
hex_row_loop:
        txa
        cmp #$0C
        bcs hex_row_done
        lda STAT_BUF,x
        pha
        lsr
        lsr
        lsr
        lsr
        jsr hex_nibble
        ldy #$00
        sta (ZP_DST_LO),y
        inc ZP_DST_LO
        pla
        and #$0F
        jsr hex_nibble
        ldy #$00
        sta (ZP_DST_LO),y
        inc ZP_DST_LO
        lda #$20
        ldy #$00
        sta (ZP_DST_LO),y
        inc ZP_DST_LO
        inx
        jmp hex_row_loop
hex_row_done:
        rts

show_diag_row5:
        lda #$20
        ldx #$27
clr_diag_row:
        sta $04C8,x
        dex
        bne clr_diag_row
        lda #$C8
        sta ZP_DST_LO
        lda #$04
        sta ZP_DST_HI
        lda #$28
        sta ZP_MAX
        jsr copy_ascii
        rts

; ============================================================================
; Vblank Raster IRQ (line 250) — Never touches UCI ($DF1C-$DF1F)
;   1. Pop 25 SID bytes (unrolled)
;   2. Apply atomic FLIP ($DD00/$D018/$D016/$D011)
;   3. Swap RASTER_BACK -> RASTER_FRONT
;   4. Swap SPR_BACK -> SPR_FRONT, update ptr base, load initial 8 sprites
;   5. Schedule earliest of RASTER_LIST / SPRITE_LIST via irq_raster
; ============================================================================
.macro UPDATE_SPR_FLAG reg, mask
        .local @clear, @done
        lda ZP_IRQ_TMP
        and #mask
        beq @clear
        lda reg
        ora bit_mask_tbl,y
        sta reg
        bne @done
@clear:
        lda reg
        and inv_mask_tbl,y
        sta reg
@done:
.endmacro

irq_vblank:
        pha                     ; 3
        txa                     ; 2
        pha                     ; 3
        tya                     ; 2
        pha                     ; 3
        lda #$01                ; 2
        sta $D019               ; 4 - ACK VIC raster IRQ
        inc ZP_VBLANK_CNT       ; 5 - REU movie frame pacer

        ; 1. Pop 25 bytes from $C000 ring buffer to SID $D400-$D418
        ldy ZP_SID_TAIL         ; 3
        cpy ZP_SID_HEAD         ; 3
        bne :+                  ; 2 (trampoline: unrolled loop > 127 B)
        jmp irq_sid_done        ; 3
:
        .repeat 25, r
        lda SID_RING_BUF,y      ; 4 (page-aligned, never crosses)
        sta $D400 + r           ; 4
        iny                     ; 2
        .endrepeat
        sty ZP_SID_TAIL         ; 3
irq_sid_done:

        ; 2. Apply staged VIC bank/screen flip atomically
        lda ZP_FRAME_READY      ; 3
        beq irq_flip_done       ; 2 (3 taken)
        lda ZP_FLIP_BANK        ; 3
        eor #$03                ; 2
        and #$03                ; 2
        sta ZP_IRQ_TMP          ; 3
        lda $DD00               ; 4 - preserve upper 6 bits (IEC bus)
        and #$FC                ; 2
        ora ZP_IRQ_TMP          ; 3
        sta $DD00               ; 4
        lda ZP_FLIP_D018        ; 3
        sta $D018               ; 4
        lda ZP_FLIP_D016        ; 3
        sta $D016               ; 4
        lda ZP_FLIP_D011        ; 3
        and #$7F                ; 2 - keep RST8=0 so line 250 IRQ stays armed
        sta $D011               ; 4
        lda #$00                ; 2
        sta ZP_FRAME_READY      ; 3
irq_flip_done:

        ; 3. Swap double-buffered RASTER_LIST ($C100 -> $C200)
        lda ZP_RASTER_READY
        beq irq_raster_copy_done
        lda RASTER_BACK
        sta RASTER_FRONT
        beq irq_raster_pub_done
        sta ZP_IRQ_TMP
        ldy #$01
irq_raster_copy_loop:
        lda RASTER_BACK,y
        sta RASTER_FRONT,y
        iny
        lda RASTER_BACK,y
        sta RASTER_FRONT,y
        iny
        lda RASTER_BACK,y
        sta RASTER_FRONT,y
        iny
        dec ZP_IRQ_TMP
        bne irq_raster_copy_loop
irq_raster_pub_done:
        lda #$00
        sta ZP_RASTER_READY
irq_raster_copy_done:

        ; 4. Swap double-buffered SPRITE_LIST ($C700 -> $C800)
        lda ZP_SPR_READY
        beq irq_spr_copy_done
        lda SPR_BACK
        sta SPR_FRONT
        beq irq_spr_pub_done
        sta ZP_IRQ_TMP
        ldy #$01
irq_spr_copy_loop:
        .repeat 5
        lda SPR_BACK,y
        sta SPR_FRONT,y
        iny
        .endrepeat
        dec ZP_IRQ_TMP
        bne irq_spr_copy_loop
irq_spr_pub_done:
        lda #$00
        sta ZP_SPR_READY
irq_spr_copy_done:

        ; 5. Load initial up to 8 sprites from SPR_FRONT ($C800)
        lda SPR_FRONT
        sta ZP_SPR_COUNT
        bne irq_init_sprites
        sta $D015               ; count == 0 -> all hardware sprites off
        sta ZP_SPR_NEXT
        lda #$FF
        sta ZP_MUX_LINE
        jmp irq_arm_raster_state

irq_init_sprites:
        ; Derive sprite pointer table ($F8/$F9) from current $DD00 + $D018
        lda $DD00
        eor #$03
        and #$03
        asl
        asl
        asl
        asl
        asl
        asl                     ; bank_hi ($00, $40, $80, $C0)
        sta ZP_IRQ_TMP
        lda $D018
        and #$F0
        lsr
        lsr                     ; screen offset hi ($00..$3C)
        ora ZP_IRQ_TMP
        clc
        adc #$03                ; +$03F8 high byte
        sta ZP_SPR_PTR_HI
        lda #$F8
        sta ZP_SPR_PTR_LO

        lda #$00
        sta ZP_SPR_SLOT
        sta ZP_SPR_EXT_ACT
        sta $D015               ; build enable mask in $D015 as slots populate
        sta $D01C               ; reset ext flags once/frame so plain sprites skip RMW
        sta $D01D
        sta $D017
        sta $D01B
        lda #$01
        sta ZP_SPR_OFF
irq_spr_init_loop:
        jsr apply_sprite_slot
        ldy ZP_SPR_SLOT
        lda $D015
        ora bit_mask_tbl,y
        sta $D015
        inc ZP_SPR_SLOT
        lda ZP_SPR_SLOT
        cmp #$08
        bcs irq_spr_init_done
        cmp ZP_SPR_COUNT
        bcc irq_spr_init_loop
irq_spr_init_done:
        lda ZP_SPR_SLOT
        sta ZP_SPR_NEXT
        cmp ZP_SPR_COUNT
        bcc irq_spr_has_mux
        lda #$FF
        sta ZP_MUX_LINE
        jmp irq_arm_raster_state
irq_spr_has_mux:
        ldx ZP_SPR_OFF
        lda SPR_FRONT + 1,x     ; sprite[8].y
        sec
        sbc #$03                ; wake 3 scanlines early (badline headroom)
        bcs :+
        lda #$00
:       sta ZP_MUX_LINE

        ; 6. Prime RASTER_LIST state and schedule earliest event
irq_arm_raster_state:
        lda RASTER_FRONT
        beq irq_no_splits_init
        sta ZP_SPLIT_COUNT
        lda #$01
        sta ZP_SPLIT_IDX
        lda RASTER_FRONT + 1
        sta ZP_SPLIT_LINE
        jmp irq_finish_schedule
irq_no_splits_init:
        lda #$00
        sta ZP_SPLIT_COUNT
        lda #$FF
        sta ZP_SPLIT_LINE
irq_finish_schedule:
        jsr schedule_next_irq
        pla
        tay
        pla
        tax
        pla
        rti

; ============================================================================
; Unified Mid-Screen Raster Dispatcher (RASTER_LIST + SPRITE_LIST Multiplexer)
; Never touches UCI ($DF1C-$DF1F) — see AGENTS.md Rule #1.
; ============================================================================
irq_raster:
        pha
        txa
        pha
        tya
        pha
        lda #$01
        sta $D019               ; ACK VIC raster IRQ

        ; Phase 1: fire all RASTER_LIST entries with line <= ZP_CUR_LINE
        ; Fast path: consecutive ($D020, v) + ($D021, v) on the same line execute
        ; back-to-back (8 cycles total) so border & background flip together in hblank!
irq_r_split_loop:
        lda ZP_SPLIT_COUNT
        beq irq_r_split_done
        ldx ZP_SPLIT_IDX
        lda RASTER_FRONT,x      ; entry line
        cmp ZP_CUR_LINE
        beq irq_r_do_split
        bcs irq_r_split_store   ; entry line > current line
irq_r_do_split:
        ldy RASTER_FRONT + 1,x  ; reg_lo
        lda RASTER_FRONT + 2,x  ; val
        cpy #$20
        bne irq_r_single_split
        ; Check if next entry is ($D021) on the same line
        pha
        lda ZP_SPLIT_COUNT
        cmp #$02
        bcc irq_r_no_pair
        lda RASTER_FRONT + 3,x  ; next line
        cmp ZP_CUR_LINE
        bne irq_r_no_pair
        lda RASTER_FRONT + 4,x  ; next reg_lo
        cmp #$21
        bne irq_r_no_pair
        ; Back-to-back copper write: $D020 then $D021 within 8 cycles!
        pla
        ldy RASTER_FRONT + 5,x  ; bg0 val
        sta $D020
        sty $D021
        txa
        clc
        adc #$06
        sta ZP_SPLIT_IDX
        dec ZP_SPLIT_COUNT
        dec ZP_SPLIT_COUNT
        jmp irq_r_split_loop
irq_r_no_pair:
        pla
        sta $D020
        inx
        inx
        inx
        stx ZP_SPLIT_IDX
        dec ZP_SPLIT_COUNT
        jmp irq_r_split_loop
irq_r_single_split:
        cpy #$2F                ; clamp writes to VIC-II ($D000-$D02E)
        bcs irq_r_split_skip
        sta $D000,y
irq_r_split_skip:
        inx                     ; -> next entry's line
        inx
        inx
        stx ZP_SPLIT_IDX
        dec ZP_SPLIT_COUNT
        jmp irq_r_split_loop
irq_r_split_done:
        lda #$FF
irq_r_split_store:
        sta ZP_SPLIT_LINE

        ; Phase 2: fire all SPRITE_LIST mux updates with (y - 3) <= ZP_CUR_LINE
irq_r_mux_loop:
        lda ZP_SPR_NEXT
        cmp ZP_SPR_COUNT
        bcs irq_r_mux_done
        ldx ZP_SPR_OFF
        lda SPR_FRONT + 1,x     ; sprite.y
        sec
        sbc #$03
        bcs :+
        lda #$00
:       cmp ZP_CUR_LINE
        beq irq_r_do_mux
        bcs irq_r_mux_store     ; wake line > current line
irq_r_do_mux:
        lda ZP_SPR_NEXT
        and #$07                ; round-robin HW sprite slot 0..7
        sta ZP_SPR_SLOT
        jsr apply_sprite_slot
        inc ZP_SPR_NEXT
        jmp irq_r_mux_loop
irq_r_mux_done:
        lda #$FF
irq_r_mux_store:
        sta ZP_MUX_LINE

        jsr schedule_next_irq
        ; Catch-up guard: if we finished at or past the newly scheduled line
        ; (< $FA, RST8=0), run it immediately instead of missing an entire frame.
        lda ZP_CUR_LINE
        cmp #$FA
        bcs irq_r_exit
        lda $D011
        bmi irq_r_exit          ; wrapped into raster 256+ -> wait for next frame
        lda $D012
        cmp ZP_CUR_LINE
        bcc irq_r_exit          ; still ahead of target line -> wait for IRQ
        cmp #$FA
        bcs irq_r_exit          ; already entering vblank -> let line 250 fire
        sta ZP_CUR_LINE         ; advance to live raster and dispatch immediately
        lda #$01
        sta $D019               ; clear latch in case compare matched during check
        jmp irq_r_split_loop
irq_r_exit:
        pla
        tay
        pla
        tax
        pla
        rti

; Schedule earliest of (ZP_SPLIT_LINE - 1) and ZP_MUX_LINE (< $FA), else vblank ($FA).
; RASTER_LIST splits arm $D012 one scanline early (line - 1) so sta $D000,y lands
; inside horizontal blanking right before the target scanline (eliminates right-edge bend).
schedule_next_irq:
        lda ZP_SPLIT_LINE
        cmp #$FA
        bcs sched_check_mux
        sec
        sbc #$01
        bcs :+
        lda #$00
:       cmp ZP_MUX_LINE
        bcc sched_use_split
        beq sched_use_split
sched_check_mux:
        lda ZP_MUX_LINE
        sta ZP_CUR_LINE
        cmp #$FA                ; >= 250 (incl. $FF) -> re-arm vblank
        bcs sched_vblank
        jmp sched_arm_raster
sched_use_split:
        tax                     ; X = armed $D012 (ZP_SPLIT_LINE - 1)
        lda ZP_SPLIT_LINE
        sta ZP_CUR_LINE
        txa
sched_arm_raster:
        sta $D012
        lda $D011
        and #$7F
        sta $D011
        lda #<irq_raster
        sta $FFFE
        lda #>irq_raster
        sta $FFFF
        rts
sched_vblank:
        lda #$FA
        sta ZP_CUR_LINE
        lda #<irq_vblank
        sta $FFFE
        lda #>irq_vblank
        sta $FFFF
        lda #$FA
        sta $D012
        lda $D011
        and #$7F
        sta $D011
        rts

; Apply sprite entry at SPR_FRONT + ZP_SPR_OFF into HW slot ZP_SPR_SLOT (0..7).
; Advances ZP_SPR_OFF by 5. Clobbers A, X, Y, ZP_IRQ_TMP.
; Fast path: skips $D01C/$D01D/$D017/$D01B RMW (~73 cycles saved/sprite) when
; neither this sprite nor any earlier sprite this frame uses flags bits 1-4.
apply_sprite_slot:
        lda ZP_SPR_SLOT
        asl
        tay                     ; Y = hw * 2
        ldx ZP_SPR_OFF
        lda SPR_FRONT + 0,x     ; x_lo
        sta $D000,y
        lda SPR_FRONT + 1,x     ; y
        sta $D001,y
        ldy ZP_SPR_SLOT         ; Y = hw (0..7)
        lda SPR_FRONT + 2,x     ; ptr
        sta (ZP_SPR_PTR_LO),y
        lda SPR_FRONT + 3,x     ; color
        and #$0F
        sta $D027,y
        lda SPR_FRONT + 4,x     ; flags
        sta ZP_IRQ_TMP
        UPDATE_SPR_FLAG $D010, $01
        lda ZP_IRQ_TMP
        and #$1E                ; MC | DBL_X | DBL_Y | PRIO
        ora ZP_SPR_EXT_ACT
        beq apply_spr_flags_done
        sta ZP_SPR_EXT_ACT
        UPDATE_SPR_FLAG $D01C, $02
        UPDATE_SPR_FLAG $D01D, $04
        UPDATE_SPR_FLAG $D017, $08
        UPDATE_SPR_FLAG $D01B, $10
apply_spr_flags_done:
        txa
        clc
        adc #$05
        sta ZP_SPR_OFF
        rts

; ============================================================================
; Screen / Status / Utility Helpers
; ============================================================================
init_screen:
        jsr copy_screen_template
        lda #$00
        sta $D021
        ldx #$00
color_loop:
        lda #$01                ; white
        sta $D800,x
        sta $D900,x
        sta $DA00,x
        sta $DB00,x
        inx
        bne color_loop
        rts

copy_screen_template:
        ldx #$00
copy_screen_loop:
        lda screen_template,x
        sta $0400,x
        inx
        cpx #$C8                ; 5 rows x 40 cols = 200 bytes
        bne copy_screen_loop
        rts

copy_ascii:
        ldy #$00
copy_ascii_loop:
        lda ZP_MAX
        beq copy_ascii_done
        dec ZP_MAX
        lda (ZP_SRC_LO),y
        beq copy_ascii_done
        cmp #$41
        bcc copy_raw
        cmp #$5B
        bcs copy_raw
        and #$1F                ; 'A'-'Z' -> screen codes 1-26
        jmp copy_store
copy_raw:
        cmp #$61
        bcc copy_store
        cmp #$7B
        bcs copy_store
        and #$1F                ; 'a'-'z' -> screen codes 1-26
copy_store:
        sta (ZP_DST_LO),y
        iny
        jmp copy_ascii_loop
copy_ascii_done:
        rts

display_status_row4:
        ; Skip redrawing $04AA while a demo/bitmap/video screen is active (~1,500 cycles saved/poll!)
        lda $D018
        beq status_draw
        cmp #$14
        bne status_skip
status_draw:
        lda #$20                ; clear 30 cols ($04AA..$04C7) without spilling into row 5
        ldx #$1E
clr_status_row:
        sta $04A9,x
        dex
        bne clr_status_row
        lda #$00
        sta ZP_SRC_LO
        lda #$C5
        sta ZP_SRC_HI
        lda #$AA
        sta ZP_DST_LO
        lda #$04
        sta ZP_DST_HI
        lda #$1E
        sta ZP_MAX
        ldy #$00
        jsr copy_ascii
status_skip:
        rts

status_is_ok:
        lda STAT_BUF
        cmp #$30                ; '0'
        bne status_not_ok
        lda STAT_BUF + 1
        cmp #$30                ; '0'
        bne status_not_ok
        lda #$00
        rts
status_not_ok:
        lda #$01
        rts

show_hex_a:
        pha
        lsr
        lsr
        lsr
        lsr
        jsr hex_nibble
        sta $0472
        pla
        and #$0F
        jsr hex_nibble
        sta $0473
        rts

hex_nibble:
        cmp #$0A
        bcc hex_digit
        sec
        sbc #$09                ; C64 screen codes 1..6 = 'A'..'F' (not PETSCII graphics!)
        rts
hex_digit:
        clc
        adc #$30
        rts

; Send "C64U-HELLO" via WRITE_SOCKET ($03 $11 <handle> <data>) on $08 fallback
send_hello:
        lda #$0D
        sta ZP_CMD_LEN
        lda #$03
        sta CMD_BUF + 0
        lda #$11
        sta CMD_BUF + 1
        lda #$00
        sta CMD_BUF + 2
        lda #$43                ; 'C'
        sta CMD_BUF + 3
        lda #$36                ; '6'
        sta CMD_BUF + 4
        lda #$34                ; '4'
        sta CMD_BUF + 5
        lda #$55                ; 'U'
        sta CMD_BUF + 6
        lda #$2D                ; '-'
        sta CMD_BUF + 7
        lda #$48                ; 'H'
        sta CMD_BUF + 8
        lda #$45                ; 'E'
        sta CMD_BUF + 9
        lda #$4C                ; 'L'
        sta CMD_BUF + 10
        lda #$4C                ; 'L'
        sta CMD_BUF + 11
        lda #$4F                ; 'O'
        sta CMD_BUF + 12
        lda ZP_SOCK
        sta CMD_BUF + 2
        jsr uci_transaction
        rts

; Display bound local port ($C301/$C302, LE) as "PORT=XXXX" at row 2 col 20
show_bound_port:
        lda #<txt_port
        sta ZP_SRC_LO
        lda #>txt_port
        sta ZP_SRC_HI
        lda #$64
        sta ZP_DST_LO
        lda #$04
        sta ZP_DST_HI
        lda #$05
        sta ZP_MAX
        ldy #$00
        jsr copy_ascii
        lda RESP_BUF + 2        ; port hi
        pha
        lsr
        lsr
        lsr
        lsr
        jsr hex_nibble
        sta $0469
        pla
        and #$0F
        jsr hex_nibble
        sta $046A
        lda RESP_BUF + 1        ; port lo
        pha
        lsr
        lsr
        lsr
        lsr
        jsr hex_nibble
        sta $046B
        pla
        and #$0F
        jsr hex_nibble
        sta $046C
        rts

; ============================================================================
; Read-Only Screen Template & ASCII Strings
; ============================================================================
.segment "RODATA"

screen_template:
        ; "C64 ULTIMATE II+ DEMO ENGINE"
        .byte $03, $36, $34, $20, $15, $0C, $14, $09, $0D, $01, $14, $05, $20, $09, $09, $2B, $20, $04, $05, $0D
        .byte $0F, $20, $05, $0E, $07, $09, $0E, $05, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20
        ; "NET IDENT: "
        .byte $0E, $05, $14, $20, $09, $04, $05, $0E, $14, $3A, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20
        .byte $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20
        ; "UDP MODE : "
        .byte $15, $04, $10, $20, $0D, $0F, $04, $05, $20, $3A, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20
        .byte $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20
        ; "PKT RX: 00   LAST CHUNK: NONE"
        .byte $10, $0B, $14, $20, $12, $18, $3A, $20, $30, $30, $20, $20, $20, $0C, $01, $13, $14, $20, $03, $08
        .byte $15, $0E, $0B, $3A, $20, $0E, $0F, $0E, $05, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20
        ; "UCI STAT: "
        .byte $15, $03, $09, $20, $13, $14, $01, $14, $3A, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20
        .byte $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20

irq_rti:
        rti

txt_port:       .byte "PORT=", 0
txt_local:      .byte "LOCAL", 0
txt_remote:     .byte "REMOTE", 0
txt_timeout:    .byte "UCI TIMEOUT", 0
txt_cmd_failed: .byte "UCI COMMAND FAILED", 0
txt_enable_uci: .byte "ENABLE UCI IN F2 MENU", 0
msg_no_uci:     .byte "UCI NOT DETECTED", 0

bit_mask_tbl:   .byte $01, $02, $04, $08, $10, $20, $40, $80
inv_mask_tbl:   .byte $FE, $FD, $FB, $F7, $EF, $DF, $BF, $7F
