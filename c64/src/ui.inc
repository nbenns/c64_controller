; ============================================================================
; Screen / Status / Utility Helpers
; ============================================================================
init_screen:
        ; Clear full 40x25 screen RAM ($0400-$07E7) so no stale BASIC text remains
        lda #$20
        ldx #$00
clr_scr_loop:
        sta $0400,x
        sta $0500,x
        sta $0600,x
        sta $06E8,x
        inx
        bne clr_scr_loop
        jsr copy_screen_template
        lda #$00
        sta $D021
        ; Apply clean per-row color hierarchy across $D800-$DBE7
        lda #$01                ; default white for body/diagnostics
        ldx #$00
color_loop:
        sta $D800,x
        sta $D900,x
        sta $DA00,x
        sta $DB00,x
        inx
        bne color_loop
        ; Color top status header rows and footer cleanly
        ldx #39
hdr_color_loop:
        lda #$03                ; row 0: cyan title bar
        sta $D800,x
        lda #$0E                ; row 1: lt-blue NET IDENT
        sta $D828,x
        lda #$07                ; row 2: yellow UDP MODE / PORT / H:
        sta $D850,x
        lda #$0D                ; row 4: lt-green UCI STAT
        sta $D8A0,x
        lda #$0A                ; row 5: lt-red/amber fault/hint row
        sta $D8C8,x
        lda #$0C                ; row 6: gray hex dump row
        sta $D8F0,x
        lda #$0B                ; row 7 & row 18: dk-gray horizontal dividers
        sta $D918,x
        sta $DAD0,x
        lda #$03                ; row 11: cyan section header
        sta $D9B8,x
        lda #$0D                ; rows 12..15: lt-green capability bullets
        sta $D9E0,x
        sta $DA08,x
        sta $DA30,x
        sta $DA58,x
        lda #$07                ; row 19: yellow border legend
        sta $DAF8,x
        lda #$01                ; rows 21..22: bright white key shortcuts
        sta $DB48,x
        sta $DB70,x
        lda #$0C                ; row 24: subtle gray footer
        sta $DBC0,x
        dex
        bpl hdr_color_loop
        ; Draw solid PETSCII horizontal rule ($40) on rows 7 & 18
        lda #$40
        ldx #39
div_loop:
        sta $0518,x             ; row 7 ($0400 + 7*40)
        sta $06D0,x             ; row 18 ($0400 + 18*40)
        dex
        bpl div_loop
        ; Print concise, readable status & shortcut guide in rows 9..24
        lda #<ui_row9
        sta ZP_SRC_LO
        lda #>ui_row9
        sta ZP_SRC_HI
        lda #$68                ; row 9 ($0568)
        sta ZP_DST_LO
        lda #$05
        sta ZP_DST_HI
        jsr ui_print_row
        lda #<ui_row11
        sta ZP_SRC_LO
        lda #>ui_row11
        sta ZP_SRC_HI
        lda #$B8                ; row 11 ($05B8)
        sta ZP_DST_LO
        lda #$05
        sta ZP_DST_HI
        jsr ui_print_row
        lda #<ui_row12
        sta ZP_SRC_LO
        lda #>ui_row12
        sta ZP_SRC_HI
        lda #$E0                ; row 12 ($05E0)
        sta ZP_DST_LO
        lda #$05
        sta ZP_DST_HI
        jsr ui_print_row
        lda #<ui_row13
        sta ZP_SRC_LO
        lda #>ui_row13
        sta ZP_SRC_HI
        lda #$08                ; row 13 ($0608)
        sta ZP_DST_LO
        lda #$06
        sta ZP_DST_HI
        jsr ui_print_row
        lda #<ui_row14
        sta ZP_SRC_LO
        lda #>ui_row14
        sta ZP_SRC_HI
        lda #$30                ; row 14 ($0630)
        sta ZP_DST_LO
        lda #$06
        sta ZP_DST_HI
        jsr ui_print_row
        lda #<ui_row15
        sta ZP_SRC_LO
        lda #>ui_row15
        sta ZP_SRC_HI
        lda #$58                ; row 15 ($0658)
        sta ZP_DST_LO
        lda #$06
        sta ZP_DST_HI
        jsr ui_print_row
        lda #<ui_row19
        sta ZP_SRC_LO
        lda #>ui_row19
        sta ZP_SRC_HI
        lda #$F8                ; row 19 ($06F8)
        sta ZP_DST_LO
        lda #$06
        sta ZP_DST_HI
        jsr ui_print_row
        lda #<ui_row21
        sta ZP_SRC_LO
        lda #>ui_row21
        sta ZP_SRC_HI
        lda #$48                ; row 21 ($0748)
        sta ZP_DST_LO
        lda #$07
        sta ZP_DST_HI
        jsr ui_print_row
        lda #<ui_row22
        sta ZP_SRC_LO
        lda #>ui_row22
        sta ZP_SRC_HI
        lda #$70                ; row 22 ($0770)
        sta ZP_DST_LO
        lda #$07
        sta ZP_DST_HI
        jsr ui_print_row
        lda #<ui_row24
        sta ZP_SRC_LO
        lda #>ui_row24
        sta ZP_SRC_HI
        lda #$C0                ; row 24 ($07C0)
        sta ZP_DST_LO
        lda #$07
        sta ZP_DST_HI
        jsr ui_print_row
        rts

ui_print_row:
        lda #40
        sta ZP_MAX
        jmp copy_ascii

; Snapshot row 1 NET IDENT ($0433, 20 B) + row 2 UDP MODE/PORT ($045C, 17 B)
ui_save_header:
        ldx #19
ui_save_id_loop:
        lda $0433,x
        sta UI_SAVE_BUF,x
        dex
        bpl ui_save_id_loop
        ldx #16
ui_save_udp_loop:
        lda $045C,x
        sta UI_SAVE_BUF + 20,x
        dex
        bpl ui_save_udp_loop
        rts

; Restore snapshot + socket handle hex + PKT RX BCD counter after RUN/STOP
ui_restore_header:
        ldx #19
ui_rest_id_loop:
        lda UI_SAVE_BUF,x
        sta $0433,x
        dex
        bpl ui_rest_id_loop
        ldx #16
ui_rest_udp_loop:
        lda UI_SAVE_BUF + 20,x
        sta $045C,x
        dex
        bpl ui_rest_udp_loop
        lda ZP_SOCK
        jsr show_hex_a
        lda ZP_PKT_BCD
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

