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

