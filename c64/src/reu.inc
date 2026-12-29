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
        beq reu_hdr_ok
reu_bad_tramp:
        jmp reu_hdr_bad
reu_hdr_ok:
        ; Load movie metadata
        lda RESP_BUF + 5
        sta ZP_REU_MODE
        lda RESP_BUF + 6
        bne reu_vpf_ok
        lda #$02                ; default 30 fps if 0
reu_vpf_ok:
        sta ZP_REU_VPF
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
        beq reu_tick_check_vb
        rts
reu_tick_check_vb:
        lda ZP_VBLANK_CNT
        cmp ZP_REU_VPF
        bcs reu_tick_go
        rts
reu_tick_go:
        lda #$00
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
        bne reu_mode_hires
        lda #$18                ; Koala multicolor
        bne reu_store_d016
reu_mode_hires:
        lda #$08                ; Hires
reu_store_d016:
        sta ZP_FLIP_D016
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
        bne reu_cur_no_carry
        inc ZP_REU_CUR_H
reu_cur_no_carry:
        lda ZP_REU_FRAME_M
        clc
        adc #$28
        sta ZP_REU_FRAME_M
        bcc reu_frame_no_carry
        inc ZP_REU_FRAME_H
reu_frame_no_carry:
        lda ZP_REU_CUR_H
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
        bne reu_aud_go
        rts
reu_aud_go:
        lda ZP_REU_FRAME_L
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
        bne reu_aud_nowrap
        lda #DIGI_RING_START
reu_aud_nowrap:
        sta ZP_SRC_HI
        cmp ZP_DIGI_TAIL_HI
        bne reu_aud_has_room
        lda ZP_SRC_LO
        cmp ZP_DIGI_TAIL_LO
        beq reu_aud_publish
reu_aud_has_room:
        lda RESP_BUF,x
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
        bcs reu_slice_cont
        dec ZP_RLE_LEN_HI
reu_slice_cont:
        jmp reu_slice_loop
reu_slice_done:
        rts

