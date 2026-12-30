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

.include "zp.inc"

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
        sta ZP_INP_INT
        sta ZP_INP_PEND
        sta ZP_INP_SEQ
        sta ZP_INP_HB
        sta ZP_INP_LAST_VB
        sta ZP_EXIT_PEND
        sta ZP_STOP_HELD
        lda #$FF
        sta ZP_TX_SOCK          ; no dedicated TX socket open yet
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
        beq cmd_is_2
        jmp init_failed
cmd_is_2:
        lda STAT_BUF + 1
        cmp #$31                ; '1'
        beq cmd_is_21
        jmp init_failed
cmd_is_21:
        jmp use_open_udp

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
        jsr ui_save_header      ; snapshot NET IDENT + UDP MODE/PORT for RUN/STOP restore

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
; Main Loop: Poll READ_SOCKET ($03 $10 <handle> $78 $05 — max 1400 B, zero-copy)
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
        bcs pkt_rem_ok
        dec ZP_PKT_END_HI
pkt_rem_ok:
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
        bne not_chunk_ping
        jmp chunk_ping
not_chunk_ping:
        cmp #$02
        bne not_chunk_sid
        jmp chunk_sid
not_chunk_sid:
        cmp #$01
        bne not_chunk_mem
        jmp chunk_mem
not_chunk_mem:
        cmp #$04
        bne not_chunk_flip
        jmp chunk_flip
not_chunk_flip:
        cmp #$03
        bne not_chunk_raster
        jmp chunk_raster
not_chunk_raster:
        cmp #$06
        bne not_chunk_sprites
        jmp chunk_sprites
not_chunk_sprites:
        cmp #$07
        bne not_chunk_rle
        jmp chunk_rle
not_chunk_rle:
        cmp #$08
        bne not_chunk_digi
        jmp chunk_digi
not_chunk_digi:
        cmp #$09
        bne not_chunk_sparse
        jmp chunk_sparse
not_chunk_sparse:
        cmp #$0A
        bne not_chunk_nibble
        jmp chunk_nibble
not_chunk_nibble:
        cmp #$0B
        bne not_chunk_xor_rle
        jmp chunk_xor_rle
not_chunk_xor_rle:
        cmp #$0C
        bne not_chunk_ack
        jmp chunk_ack
not_chunk_ack:
        cmp #$0D
        bne not_chunk_reu
        jmp chunk_reu_play
not_chunk_reu:
        cmp #$0E
        bne not_chunk_input_sub
        jmp chunk_input_sub
not_chunk_input_sub:
        cmp #$0F
        bne not_chunk_exit
        jmp chunk_exit
not_chunk_exit:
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
        lda ZP_INP_PEND
        beq read_no_inp_sub
        lda #$00
        sta ZP_INP_PEND
        jsr input_apply_sub
read_no_inp_sub:
        lda ZP_ACK_PEND
        beq read_no_ack
        lda #$00
        sta ZP_ACK_PEND
        jsr send_ack
read_no_ack:
        lda ZP_EXIT_PEND
        beq read_no_exit
        jmp engine_clean_exit
read_no_exit:
        jsr check_exit_keys
        jsr input_poll_and_send
        jmp main_loop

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
        bne pkt_dec_end_lo
        dec ZP_PKT_END_HI
pkt_dec_end_lo:
        dec ZP_PKT_END_LO
        lda UCI_CTRL
        bpl pkt_read_slow
        lda UCI_RESP
        rts
pkt_read_slow:
        jsr uci_raw_byte
        bcc pkt_read_ok
        lda #$00
        sta ZP_PKT_END_LO
        sta ZP_PKT_END_HI
pkt_read_ok:
        rts

.include "chunks.inc"
.include "input.inc"
.include "reu.inc"
.include "uci.inc"
.include "diag.inc"
.include "irq.inc"
.include "ui.inc"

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
        ; "UDP MODE : " + "H:" label before socket handle hex ($0472)
        .byte $15, $04, $10, $20, $0D, $0F, $04, $05, $20, $3A, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20
        .byte $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $20, $08, $3A, $20, $20, $20, $20, $20, $20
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

ui_row9:        .byte "WAITING FOR HOST STREAM (UDP PORT 6400)", 0
ui_row11:       .byte "ENGINE CAPABILITIES:", 0
ui_row12:       .byte " * SID + 4-BIT DIGI PCM AUDIO", 0
ui_row13:       .byte " * DOUBLE-BUFFERED HIRES / KOALA", 0
ui_row14:       .byte " * RASTER SPLITS + 48 SPRITES", 0
ui_row15:       .byte " * REU MOVIES + JOY/KEY INPUT", 0
ui_row19:       .byte "BORDER: GRN=OK  RED=NO UCI  PUR=ERROR", 0
ui_row21:       .byte "RUN/STOP     : RETURN TO MAIN SCREEN", 0
ui_row22:       .byte "C= + RUN/STOP: CLOSE & RESET TO READY.", 0
ui_row24:       .byte "DOCS: README.MD  (PROTO V1 / 01-0F)", 0

bit_mask_tbl:   .byte $01, $02, $04, $08, $10, $20, $40, $80
inv_mask_tbl:   .byte $FE, $FD, $FB, $F7, $EF, $DF, $BF, $7F
