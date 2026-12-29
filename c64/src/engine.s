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
; Zero Page Allocations ($02-$1A, $F0-$F4; $FB-$FE kept free)
; ----------------------------------------------------------------------------
ZP_CMD_LEN      = $02
ZP_RESP_LO      = $03
ZP_STAT_LO      = $04
ZP_TMP          = $05
ZP_SOCK         = $08
ZP_PKT_BCD      = $09
ZP_TO_LO        = $0A
ZP_TO_HI        = $0B
ZP_PKT_END      = $0C   ; response buffer end offset = read_len + 2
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

ZP_SRC_LO       = $F0
ZP_SRC_HI       = $F1
ZP_DST_LO       = $F2
ZP_DST_HI       = $F3
ZP_MAX          = $F4

; ----------------------------------------------------------------------------
; Hardware Registers & Fixed Page-Aligned Buffers
; ----------------------------------------------------------------------------
UCI_CTRL        = $DF1C
UCI_CMD         = $DF1D
UCI_ID          = $DF1D
UCI_RESP        = $DF1E
UCI_STAT        = $DF1F

SID_RING_BUF    = $C000 ; 256 B (10 x 25-byte SPSC frames)
RASTER_BACK     = $C100 ; 256 B (count + up to 80 [line, reg_lo, val])
RASTER_FRONT    = $C200 ; 256 B (swapped from $C100 on vblank)
RESP_BUF        = $C300 ; 256 B (READ_SOCKET max 250 B)
STAT_BUF        = $C500 ; 32 B  (NUL-terminated ASCII status string)
CMD_BUF         = $C600 ; 32 B  (UCI command construction buffer)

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

        ; Silence SID registers $D400-$D418 and reset SID/FLIP/RASTER state
        lda #$00
        sta ZP_SID_HEAD
        sta ZP_SID_TAIL
        sta ZP_FRAME_READY
        sta ZP_RASTER_READY
        sta ZP_SPLIT_COUNT
        sta RASTER_BACK
        sta RASTER_FRONT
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
; Main Loop: Poll READ_SOCKET ($03 $10 <handle> $FA $00)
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
        ; Throttle READ_SOCKET (~1.3 ms) so Ultimate services Ethernet RX IRQs
        ldx #$00
poll_delay:
        inx
        bne poll_delay
        lda #$05
        sta ZP_CMD_LEN
        lda #$03
        sta CMD_BUF + 0
        lda #$10
        sta CMD_BUF + 1
        lda ZP_SOCK
        sta CMD_BUF + 2
        lda #$FA                ; LEN_LSB = 250
        sta CMD_BUF + 3
        lda #$00                ; LEN_MSB = 0
        sta CMD_BUF + 4
        jsr uci_transaction
        jsr display_status_row4
        jsr status_is_ok
        bne main_loop

        ; Response: u16 payload_len at $C300, packet at $C302
        lda RESP_BUF
        cmp #$06                ; 4-byte header + min 2-byte chunk
        bcc main_loop
        clc
        adc #$02
        sta ZP_PKT_END
        lda RESP_BUF + 2
        cmp #$C6                ; PROTO_MAGIC
        bne main_loop
        lda RESP_BUF + 3
        cmp #$01                ; PROTO_VERSION
        bne main_loop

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

        ; Chunk dispatch loop (first chunk at $C306, X=6)
        lda RESP_BUF + 5
        sta ZP_CHUNKS
        ldx #$06
chunk_loop:
        lda ZP_CHUNKS
        beq main_loop
        txa
        cmp ZP_PKT_END
        bcc :+
        jmp main_loop
:       lda RESP_BUF,x
        cmp #$05
        beq chunk_ping
        cmp #$02
        beq chunk_sid
        cmp #$01
        beq chunk_mem
        cmp #$04
        bne :+
        jmp chunk_flip
:       cmp #$03
        bne :+
        jmp chunk_raster
:       jmp main_loop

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
        inx
        lda RESP_BUF,x
        and #$0F
        sta $D020               ; border = PING token
        inx
        dec ZP_CHUNKS
        jmp chunk_loop

; Push 25 SID bytes into lock-free 256-byte ring buffer at $C000
chunk_sid:
        inx
        txa
        pha
        lda ZP_SID_TAIL         ; room exists if tail == head OR (tail - head) >= 26
        sec
        sbc ZP_SID_HEAD
        beq sid_has_room
        cmp #$1A
        bcc sid_skip_push
sid_has_room:
        ldy ZP_SID_HEAD
        lda #$19
        sta ZP_TMP
sid_ring_copy:
        lda RESP_BUF,x
        sta SID_RING_BUF,y
        inx
        iny
        dec ZP_TMP
        bne sid_ring_copy
        sty ZP_SID_HEAD         ; publish after all 25 bytes are written
sid_skip_push:
        pla
        clc
        adc #$19
        tax
        dec ZP_CHUNKS
        jmp chunk_loop

; Copy len bytes to addr (little-endian u16)
chunk_mem:
        inx
        lda RESP_BUF,x
        sta ZP_SRC_LO
        inx
        lda RESP_BUF,x
        sta ZP_SRC_HI
        inx
        lda RESP_BUF,x
        sta ZP_DST_LO
        inx
        lda RESP_BUF,x
        sta ZP_DST_HI
        inx
        ldy #$00
mem_copy:
        lda ZP_DST_LO
        ora ZP_DST_HI
        beq mem_done
        lda RESP_BUF,x
        sta (ZP_SRC_LO),y
        inx
        iny
        dec ZP_DST_LO
        bne mem_copy
        lda ZP_DST_HI
        beq mem_done
        dec ZP_DST_HI
        jmp mem_copy
mem_done:
        dec ZP_CHUNKS
        jmp chunk_loop

; Stage FLIP registers; applied atomically in irq_vblank
chunk_flip:
        inx
        lda RESP_BUF,x
        sta ZP_FLIP_BANK
        inx
        lda RESP_BUF,x
        sta ZP_FLIP_D018
        inx
        lda RESP_BUF,x
        sta ZP_FLIP_D016
        inx
        lda RESP_BUF,x
        sta ZP_FLIP_D011
        inx                     ; advance past d011 to next chunk ID
        lda #$01
        sta ZP_FRAME_READY      ; publish after all 4 bytes are staged
        dec ZP_CHUNKS
        jmp chunk_loop

; Stage RASTER_LIST into back buffer $C100 (max 80 entries); swapped in irq_vblank
chunk_raster:
        inx                     ; -> count
        lda RESP_BUF,x
        cmp #$51                ; max 80 entries (1 + 80*3 = 241 <= 256)
        bcs raster_abort
        sta ZP_TMP
        sta RASTER_BACK
        beq raster_done         ; count == 0 clears active table on next vblank
        ldy #$01
raster_copy:
        inx
        lda RESP_BUF,x          ; line
        sta RASTER_BACK,y
        iny
        inx
        lda RESP_BUF,x          ; reg_lo
        sta RASTER_BACK,y
        iny
        inx
        lda RESP_BUF,x          ; val
        sta RASTER_BACK,y
        iny
        dec ZP_TMP
        bne raster_copy
raster_done:
        lda #$01
        sta ZP_RASTER_READY     ; publish after entire table is staged
        inx
        dec ZP_CHUNKS
        jmp chunk_loop
raster_abort:
        jmp main_loop

; ============================================================================
; UCI Transaction Driver (main loop only)
; ============================================================================
uci_transaction:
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

        ; Clear status string buffer so short statuses leave no stale bytes
        lda #$00
        ldx #$1F
uci_clr_stat:
        sta STAT_BUF,x
        dex
        bne uci_clr_stat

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

        lda #$00
        sta ZP_RESP_LO
        sta ZP_TO_LO
        sta ZP_TO_HI
        lda #$04                ; ~7.6 s timeout at 1 MHz (tolerates 3.11 slow READ)
        sta ZP_TO_OUTER

uci_wait_resp:
        lda UCI_CTRL
        and #$30
        cmp #$20                ; Data Last (10) or Data More (11)
        bcs uci_resp_ready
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

uci_resp_ready:
        lda UCI_CTRL
        and #$80                ; DATA_AV
        beq uci_data_done
        lda ZP_RESP_LO
        cmp #$FC
        bcs uci_data_done
        tax
        lda UCI_RESP
        sta RESP_BUF,x
        inc ZP_RESP_LO
        jmp uci_resp_ready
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
        lda #$00
        sta ZP_TO_LO
        sta ZP_TO_HI
        lda #$04
        sta ZP_TO_OUTER
        jmp uci_wait_resp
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
;   - Idle (no SID, FLIP, RASTER): ~58 cycles incl. 7-cycle entry
;   - Pop 25 SID bytes (unrolled): +~254 cycles
;   - Atomic FLIP:                 +~55 cycles
; ============================================================================
irq_vblank:
        pha                     ; 3
        tya                     ; 2
        pha                     ; 3
        lda #$01                ; 2
        sta $D019               ; 4 - ACK VIC raster IRQ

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

        ; 4. Arm first mid-screen raster split if $C200 is non-empty
        lda RASTER_FRONT
        beq irq_no_splits
        sta ZP_SPLIT_COUNT
        lda #$01
        sta ZP_SPLIT_IDX
        lda RASTER_FRONT + 1    ; first split line
        sta $D012
        lda $D011
        and #$7F
        sta $D011
        lda #<irq_split
        sta $FFFE
        lda #>irq_split
        sta $FFFF
irq_no_splits:
        pla                     ; 4
        tay                     ; 2
        pla                     ; 4
        rti                     ; 6

; ============================================================================
; Mid-Screen Raster Split Dispatcher (~83 cycles/split, coalesces same line)
; ============================================================================
irq_split:
        pha
        txa
        pha
        tya
        pha
        lda #$01
        sta $D019               ; ACK VIC raster IRQ
        ldx ZP_SPLIT_IDX
        lda RASTER_FRONT,x      ; current split line
        sta ZP_IRQ_TMP
irq_split_same_line:
        inx                     ; -> reg_lo
        ldy RASTER_FRONT,x
        inx                     ; -> val
        lda RASTER_FRONT,x
        cpy #$2F                ; clamp writes to VIC-II ($D000-$D02E)
        bcs irq_split_skip
        sta $D000,y
irq_split_skip:
        inx                     ; -> next entry's line
        dec ZP_SPLIT_COUNT
        beq irq_splits_done
        lda RASTER_FRONT,x
        cmp ZP_IRQ_TMP
        beq irq_split_same_line
        sta $D012
        stx ZP_SPLIT_IDX
        jmp irq_split_exit
irq_splits_done:
        lda #<irq_vblank
        sta $FFFE
        lda #>irq_vblank
        sta $FFFF
        lda #$FA                ; re-arm vblank at line 250
        sta $D012
        lda $D011
        and #$7F
        sta $D011
irq_split_exit:
        pla
        tay
        pla
        tax
        pla
        rti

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
        clc
        adc #$37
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
