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

