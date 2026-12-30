; ============================================================================
; Chunk 0x0E (INPUT_SUB) & Upstream INPUT_STATE (0xB6) Scanner (main loop only)
; ============================================================================
; Stages [ip0, ip1, ip2, ip3, port_lo, port_hi, interval] inside READ_SOCKET;
; input_apply_sub opens/closes ZP_TX_SOCK AFTER uci_drain_and_ack returns Idle.
chunk_input_sub:
        ldy #$00
inp_stage_loop:
        jsr pkt_read_byte
        sta ZP_INP_CFG,y
        iny
        cpy #$07
        bne inp_stage_loop
        lda #$01
        sta ZP_INP_PEND
        dec ZP_CHUNKS
        jmp chunk_loop

; Open or close dedicated UDP TX socket ZP_TX_SOCK ($03 $08 / $03 $09)
input_apply_sub:
        ; Close previous TX socket if open
        lda ZP_TX_SOCK
        cmp #$FF
        beq inp_no_close
        lda #$03
        sta ZP_CMD_LEN
        sta CMD_BUF + 0
        lda #$09                ; CLOSE_SOCKET
        sta CMD_BUF + 1
        lda ZP_TX_SOCK
        sta CMD_BUF + 2
        jsr uci_transaction
        lda #$FF
        sta ZP_TX_SOCK
inp_no_close:
        lda ZP_INP_CFG + 6      ; interval_frames
        sta ZP_INP_INT
        bne inp_open_tx
        rts

inp_open_tx:
        lda #$03
        sta CMD_BUF + 0
        lda #$08                ; OPEN_UDP (works on both fw 3.11 and 3.16+)
        sta CMD_BUF + 1
        lda ZP_INP_CFG + 4      ; port_lo
        sta CMD_BUF + 2
        lda ZP_INP_CFG + 5      ; port_hi
        sta CMD_BUF + 3

        ; Format ip0.ip1.ip2.ip3\0 into CMD_BUF + 4..
        ldx #$04
        ldy #$00
inp_ip_loop:
        lda ZP_INP_CFG,y
        sty ZP_INP_TMP
        jsr inp_u8_to_ascii
        ldy ZP_INP_TMP
        iny
        cpy #$04
        beq inp_ip_done
        lda #$2E                ; '.'
        sta CMD_BUF,x
        inx
        jmp inp_ip_loop
inp_ip_done:
        lda #$00                ; NUL terminator
        sta CMD_BUF,x
        inx
        stx ZP_CMD_LEN
        jsr uci_transaction
        jsr status_is_ok
        bne inp_open_fail
        lda RESP_BUF            ; socket handle
        sta ZP_TX_SOCK
        lda ZP_VBLANK_CNT
        sta ZP_INP_LAST_VB
        lda #$00
        sta ZP_INP_HB           ; send initial snapshot on next poll
        sta ZP_INP_SEQ
inp_open_fail:
        rts

; Write unsigned byte A as decimal ASCII into CMD_BUF,x (advances X; clobbers A)
inp_u8_to_ascii:
        sta ZP_TMP
        lda #$00
        sta ZP_STAT_LO          ; 100s digit (temp reused safely in main loop)
inp_sub_100:
        lda ZP_TMP
        cmp #100
        bcc inp_100_done
        sbc #100
        sta ZP_TMP
        inc ZP_STAT_LO
        jmp inp_sub_100
inp_100_done:
        lda ZP_STAT_LO
        beq inp_tens_init
        ora #$30
        sta CMD_BUF,x
        inx
inp_tens_init:
        lda #$00
        sta ZP_STAT_LO          ; reuse for tens digit
        lda ZP_TMP
        cmp #10
        bcs inp_do_tens
        ; Check if we wrote a hundreds digit (CMD_BUF,x-1 is '1' or '2'?)
        cpx #$04
        beq inp_ones
        lda CMD_BUF - 1,x
        cmp #$2E                ; '.' means first digit of this octet
        beq inp_ones
        lda #$30
        sta CMD_BUF,x
        inx
        jmp inp_ones
inp_do_tens:
        lda ZP_TMP
inp_sub_10:
        cmp #10
        bcc inp_10_done
        sbc #10
        sta ZP_TMP
        inc ZP_STAT_LO
        jmp inp_sub_10
inp_10_done:
        lda ZP_STAT_LO
        ora #$30
        sta CMD_BUF,x
        inx
inp_ones:
        lda ZP_TMP
        ora #$30
        sta CMD_BUF,x
        inx
        rts

; Scan Joy2 ($DC00), Joy1 ($DC01), and 8x8 keyboard matrix; transmit 13-byte
; [0xB6, seq, joy2, joy1, keys[0..7], 0x00] when changed or on 60-vblank heartbeat.
input_poll_and_send:
        lda ZP_INP_INT
        beq inp_poll_ret
        lda ZP_TX_SOCK
        cmp #$FF
        beq inp_poll_ret
        ; Respect minimum vblank spacing (unsigned wrap-safe delta)
        lda ZP_VBLANK_CNT
        sec
        sbc ZP_INP_LAST_VB
        cmp ZP_INP_INT
        bcc inp_poll_ret
        lda ZP_VBLANK_CNT
        sta ZP_INP_LAST_VB

        ; Atomic CIA1 scan in main loop (never inside raster IRQ)
        sei
        lda #$FF
        sta $DC02               ; Port A = output (row select)
        sta $DC00               ; Drive all rows high for clean joystick read
        lda #$00
        sta $DC03               ; Port B = input (columns / Joy1)
        lda $DC00
        eor #$FF
        and #$1F
        sta ZP_INP_CUR + 0      ; Joy2 (active-high: Up/Down/Left/Right/Fire)
        lda $DC01
        eor #$FF
        and #$1F
        sta ZP_INP_CUR + 1      ; Joy1 (active-high: Up/Down/Left/Right/Fire)
        ldy #$00
inp_kb_loop:
        lda inp_row_masks,y
        sta $DC00
        lda $DC01
        eor #$FF
        sta ZP_INP_CUR + 2,y
        iny
        cpy #$08
        bne inp_kb_loop
        lda #$FF
        sta $DC00
        cli

        ; Check if any of the 10 state bytes changed
        ldy #$00
inp_cmp_loop:
        lda ZP_INP_CUR,y
        cmp ZP_INP_PREV,y
        bne inp_changed
        iny
        cpy #$0A
        bne inp_cmp_loop

        ; No change: only send on heartbeat countdown hitting 0
        lda ZP_INP_HB
        beq inp_do_tx
        dec ZP_INP_HB
inp_poll_ret:
        rts

inp_changed:
        ldy #$00
inp_copy_loop:
        lda ZP_INP_CUR,y
        sta ZP_INP_PREV,y
        iny
        cpy #$0A
        bne inp_copy_loop

inp_do_tx:
        lda #$10                ; 3 header + 13 payload = 16 bytes
        sta ZP_CMD_LEN
        lda #$03
        sta CMD_BUF + 0
        lda #$11                ; WRITE_SOCKET
        sta CMD_BUF + 1
        lda ZP_TX_SOCK
        sta CMD_BUF + 2
        lda #$B6                ; INPUT_STATE magic
        sta CMD_BUF + 3
        lda ZP_INP_SEQ
        sta CMD_BUF + 4
        inc ZP_INP_SEQ
        ldy #$00
inp_pack_loop:
        lda ZP_INP_CUR,y
        sta CMD_BUF + 5,y
        iny
        cpy #$0A
        bne inp_pack_loop
        lda #$00                ; flags (reserved)
        sta CMD_BUF + 15
        jsr uci_transaction
        lda #60                 ; ~1s heartbeat at 60 Hz
        sta ZP_INP_HB
        rts

inp_row_masks:
        .byte $FE, $FD, $FB, $F7, $EF, $DF, $BF, $7F

; ============================================================================
; Chunk 0x0F (EXIT) & Graceful Ultimate II+ Shutdown (C= + RUN/STOP)
; ============================================================================
chunk_exit:
        jsr pkt_read_byte       ; arg byte (reserved; 0 = clean reset to READY.)
        lda #$01
        sta ZP_EXIT_PEND
        dec ZP_CHUNKS
        jmp chunk_loop

; Poll keyboard row 7 ($DC00=$7F):
;   C= + RUN/STOP (bits 5 & 7 low) -> close sockets & warm-reset to READY.
;   RUN/STOP alone (bit 7 low)     -> force return to main status screen (edge-triggered)
check_exit_keys:
        sei
        lda #$FF
        sta $DC02
        lda #$00
        sta $DC03
        lda #$7F                ; row 7 (C= = bit 5, RUN/STOP = bit 7)
        sta $DC00
        lda $DC01
        pha
        lda #$FF
        sta $DC00
        cli
        pla
        tax
        and #$80                ; RUN/STOP pressed? (active low)
        beq exit_stop_down
        lda #$00
        sta ZP_STOP_HELD        ; key released -> re-arm edge trigger
        rts
exit_stop_down:
        txa
        and #$20                ; C= also pressed? (active low)
        bne exit_stop_only
        jmp engine_clean_exit
exit_stop_only:
        lda ZP_STOP_HELD
        bne exit_keys_no
        lda #$01
        sta ZP_STOP_HELD
        jsr engine_restore_main
exit_keys_no:
        rts

; Force VIC/SID/CIA/buffers back to the main status screen while keeping UDP sockets open.
engine_restore_main:
        sei
        lda #$00
        sta $D01A               ; disable VIC raster IRQ during restore
        sta $D015               ; disable all sprites
        sta $D010               ; clear sprite X MSB / flags
        sta $D017
        sta $D01B
        sta $D01C
        sta $D01D
        sta $DD0E               ; stop CIA2 Timer A (DIGI_PCM)
        sta ZP_REU_ON
        sta ZP_DIGI_ON
        sta ZP_DIGI_NIB
        sta ZP_DIGI_HEAD_LO
        sta ZP_DIGI_TAIL_LO
        sta ZP_SID_HEAD
        sta ZP_SID_TAIL
        sta ZP_FRAME_READY
        sta ZP_RASTER_READY
        sta ZP_SPLIT_COUNT
        sta ZP_SPR_READY
        sta ZP_SPR_COUNT
        sta ZP_SPR_EXT_ACT
        sta RASTER_BACK
        sta RASTER_FRONT
        sta SPR_BACK
        sta SPR_FRONT
        lda #DIGI_RING_START
        sta ZP_DIGI_HEAD_HI
        sta ZP_DIGI_TAIL_HI
        lda #$FF
        sta ZP_SPLIT_LINE
        sta ZP_MUX_LINE
        sta $D019               ; ACK pending VIC IRQ flags
        lda #$7F
        sta $DD0D               ; mask CIA2 NMI
        lda $DD0D
        lda #<irq_rti           ; disarm nmi_digi vector
        sta $FFFA
        lda #>irq_rti
        sta $FFFB
        ldx #$18
rest_sid_clr:
        lda #$00
        sta $D400,x
        dex
        bpl rest_sid_clr

        ; Restore Bank 0 default text mode ($0400 screen, ROM charset, green border)
        lda $DD00
        ora #$03
        sta $DD00
        lda #$14
        sta $D018
        lda #$08
        sta $D016
        lda #$1B
        sta $D011
        lda #$05                ; green = socket still open & ready
        sta $D020
        lda #$00
        sta $D021

        jsr init_screen
        jsr ui_restore_header
        jsr display_status_row4

        ; Re-arm vblank raster IRQ on line 250
        lda #<irq_vblank
        sta $FFFE
        lda #>irq_vblank
        sta $FFFF
        lda #$FA
        sta $D012
        lda #$1B
        sta $D011
        lda #$01
        sta $D019
        sta $D01A
        cli
        rts

; Stop IRQs/NMI/SID/sprites, close BOTH UDP sockets via $03 $09, restore C64 ROMs & reset.
engine_clean_exit:
        sei
        lda #$00
        sta $D01A               ; disable VIC raster IRQ
        sta $D015               ; disable all sprites
        sta $DD0E               ; stop CIA2 Timer A (DIGI_PCM)
        sta ZP_REU_ON
        sta ZP_DIGI_ON
        sta ZP_INP_INT
        lda #$FF
        sta $D019               ; ACK pending VIC IRQ flags
        lda #$7F
        sta $DC0D               ; mask CIA1 IRQ
        sta $DD0D               ; mask CIA2 NMI
        lda $DC0D
        lda $DD0D
        ldx #$18
exit_sid_clr:
        lda #$00
        sta $D400,x
        dex
        bpl exit_sid_clr

        ; Close dedicated TX socket (if open)
        lda ZP_TX_SOCK
        cmp #$FF
        beq exit_no_tx_sock
        lda #$03
        sta ZP_CMD_LEN
        sta CMD_BUF + 0
        lda #$09                ; CLOSE_SOCKET
        sta CMD_BUF + 1
        lda ZP_TX_SOCK
        sta CMD_BUF + 2
        jsr uci_transaction
        lda #$FF
        sta ZP_TX_SOCK
exit_no_tx_sock:
        ; Close main RX UDP socket
        lda #$03
        sta ZP_CMD_LEN
        sta CMD_BUF + 0
        lda #$09                ; CLOSE_SOCKET
        sta CMD_BUF + 1
        lda ZP_SOCK
        sta CMD_BUF + 2
        jsr uci_transaction

        ; Restore Bank 0 default VIC/CIA state and bank BASIC/KERNAL ROMs back in
        lda $DD00
        ora #$03
        sta $DD00
        lda #$14
        sta $D018
        lda #$08
        sta $D016
        lda #$1B
        sta $D011
        lda #$37
        sta $01                 ; restore BASIC + KERNAL + I/O
        jmp $FCE2               ; clean C64 warm reset to READY.
