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

