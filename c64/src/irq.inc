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
        bne irq_sid_pop         ; 2 (trampoline: unrolled loop > 127 B)
        jmp irq_sid_done        ; 3
irq_sid_pop:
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
        bcs irq_mux_init_ok
        lda #$00
irq_mux_init_ok:
        sta ZP_MUX_LINE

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
        bcs irq_r_mux_ok
        lda #$00
irq_r_mux_ok:
        cmp ZP_CUR_LINE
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
        bcs sched_split_ok
        lda #$00
sched_split_ok:
        cmp ZP_MUX_LINE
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

