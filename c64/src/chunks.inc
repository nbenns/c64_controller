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
        bne mem_dst_no_carry
        inc ZP_DST_HI
mem_dst_no_carry:
        lda ZP_RLE_LEN_LO
        bne mem_len_dec_lo
        dec ZP_RLE_LEN_HI
mem_len_dec_lo:
        dec ZP_RLE_LEN_LO
        lda ZP_PKT_END_LO
        bne mem_pkt_dec_lo
        dec ZP_PKT_END_HI
mem_pkt_dec_lo:
        dec ZP_PKT_END_LO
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
        ldx ZP_TMP              ; literal count (1..128)
        ldy #$00
rle_lit_inner:
        lda ZP_RLE_LEN_LO
        ora ZP_RLE_LEN_HI
        beq rle_abort
        lda ZP_RLE_LEN_LO
        bne rle_lit_dec_lo
        dec ZP_RLE_LEN_HI
rle_lit_dec_lo:
        dec ZP_RLE_LEN_LO
        lda ZP_PKT_END_LO
        bne rle_lit_ep_lo
        dec ZP_PKT_END_HI
rle_lit_ep_lo:
        dec ZP_PKT_END_LO
        lda UCI_CTRL
        bpl rle_lit_slow
        lda UCI_RESP
        jmp rle_lit_store
rle_lit_slow:
        jsr uci_raw_byte
        bcs rle_abort
rle_lit_store:
        sta (ZP_DST_LO),y
        iny
        bne rle_lit_nc
        inc ZP_DST_HI
rle_lit_nc:
        dex
        bne rle_lit_inner
        tya                     ; advance ZP_DST by Y once after literal block
        clc
        adc ZP_DST_LO
        sta ZP_DST_LO
        bcc rle_lit_adv_done
        inc ZP_DST_HI
rle_lit_adv_done:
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
        ldx ZP_TMP              ; repeat count in X (16 cyc/byte vs 22!)
        ldy #$00
rle_run_loop:
        sta (ZP_DST_LO),y
        iny
        bne rle_run_nc
        inc ZP_DST_HI
rle_run_nc:
        dex
        bne rle_run_loop
        tya                     ; advance ZP_DST by Y once after run
        clc
        adc ZP_DST_LO
        sta ZP_DST_LO
        bcc rle_run_adv_done
        inc ZP_DST_HI
rle_run_adv_done:
        jmp rle_loop
rle_done:
        dec ZP_CHUNKS
        jmp chunk_loop
rle_abort:
        jmp read_finish

rle_get_byte:
        lda ZP_RLE_LEN_LO
        bne rle_dec_len_lo
        dec ZP_RLE_LEN_HI
rle_dec_len_lo:
        dec ZP_RLE_LEN_LO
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
        bcc spr_count_ok
        jmp sprites_abort
spr_count_ok:
        sta ZP_TMP
        sta SPR_BACK
        tax                     ; refresh Z from count (CMP #$31 clobbered Z)
        bne spr_has_entries
        jmp sprites_done        ; count == 0 disables all sprites on next vblank
spr_has_entries:
        ldx #$01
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
        bne digi_has_data
        jmp digi_stop
digi_has_data:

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
        bne digi_head_nowrap
        lda #DIGI_RING_START
digi_head_nowrap:
        sta ZP_SRC_HI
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
        bne nmi_digi_nowrap     ; 3
        inc ZP_DIGI_TAIL_HI     ; 5
        lda ZP_DIGI_TAIL_HI     ; 3
        cmp #DIGI_RING_END      ; 2 - wrap $CD00 -> $C900
        bne nmi_digi_nowrap     ; 3
        lda #DIGI_RING_START    ; 2
        sta ZP_DIGI_TAIL_HI     ; 3
nmi_digi_nowrap:
        lda ZP_DIGI_CUR         ; 3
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
        ldy #$00                ; keep Y=0 outside hot loop (saves 2 cyc/entry)
sparse_loop:
        jsr pkt_read_byte       ; addr_lo
        sta ZP_DST_LO
        jsr pkt_read_byte       ; addr_hi
        sta ZP_DST_HI
        jsr pkt_read_byte       ; val
        sta (ZP_DST_LO),y
        dec ZP_TMP
        bne sparse_loop
sparse_done:
        dec ZP_CHUNKS
        jmp chunk_loop

; Unpack 4-bit nibble pairs (hi then lo) into pair_count * 2 bytes at addr (chunk_id = 0x0A).
; Optimized: subtracts pair_count from ZP_PKT_END once upfront, reads $DF1E inline,
; saves raw byte in X (instead of pha/pla), and advances via Y (~50 cyc/pair vs ~89!).
chunk_nibble:
        jsr pkt_read_byte       ; addr_lo
        sta ZP_DST_LO
        jsr pkt_read_byte       ; addr_hi
        sta ZP_DST_HI
        jsr pkt_read_byte       ; pair_count (0..250)
        sta ZP_TMP
        tax                     ; refresh Z from pair_count
        beq nibble_done
        ; Bounds-check & subtract pair_count from ZP_PKT_END once upfront
        lda ZP_PKT_END_LO
        sec
        sbc ZP_TMP
        sta ZP_PKT_END_LO
        lda ZP_PKT_END_HI
        sbc #$00
        bcc nibble_abort
        sta ZP_PKT_END_HI
        ldy #$00
nibble_loop:
        lda UCI_CTRL            ; 4
        bpl nibble_slow         ; 2 (Data More / EOF fallback)
        lda UCI_RESP            ; 4
nibble_unpack:
        tax                     ; 2 - save byte in X (faster than pha/pla)
        lsr                     ; 2
        lsr                     ; 2
        lsr                     ; 2
        lsr                     ; 2
        sta (ZP_DST_LO),y       ; 6 - hi nibble -> addr
        iny                     ; 2
        bne nib_hi_no_carry     ; 3
        inc ZP_DST_HI
nib_hi_no_carry:
        txa                     ; 2
        and #$0F                ; 2
        sta (ZP_DST_LO),y       ; 6 - lo nibble -> addr + 1
        iny                     ; 2
        bne nib_lo_no_carry     ; 3
        inc ZP_DST_HI
nib_lo_no_carry:
        dec ZP_TMP              ; 5
        bne nibble_loop         ; 3
nibble_done:
        dec ZP_CHUNKS
        jmp chunk_loop
nibble_slow:
        jsr uci_raw_byte
        bcc nibble_unpack
nibble_abort:
        lda #$00
        sta ZP_PKT_END_LO
        sta ZP_PKT_END_HI
        jmp read_finish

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
        bne xrle_not_done
        jmp xrle_done
xrle_not_done:
        jsr rle_get_byte
        cmp #$80
        bcs xrle_run
        clc
        adc #$01
        sta ZP_TMP              ; literal count (1..128)
xrle_lit_loop:
        ldx ZP_TMP              ; literal count (1..128)
        ldy #$00
xrle_lit_inner:
        lda ZP_RLE_LEN_LO
        ora ZP_RLE_LEN_HI
        bne xrle_lit_ok
        jmp xrle_abort
xrle_lit_ok:
        lda ZP_RLE_LEN_LO
        bne xrle_lit_dec_lo
        dec ZP_RLE_LEN_HI
xrle_lit_dec_lo:
        dec ZP_RLE_LEN_LO
        lda ZP_PKT_END_LO
        bne xrle_lit_ep_lo
        dec ZP_PKT_END_HI
xrle_lit_ep_lo:
        dec ZP_PKT_END_LO
        lda UCI_CTRL
        bpl xrle_lit_slow
        lda UCI_RESP
        jmp xrle_lit_check
xrle_lit_slow:
        jsr uci_raw_byte
        bcs xrle_abort
xrle_lit_check:
        cmp #$00                ; skip 0x00 writes without clobbering X counter
        beq xrle_lit_adv
        eor (ZP_DST_LO),y
        sta (ZP_DST_LO),y
xrle_lit_adv:
        iny
        bne xrle_lit_nc
        inc ZP_DST_HI
xrle_lit_nc:
        dex
        bne xrle_lit_inner
        tya                     ; advance ZP_DST by Y once after literal block
        clc
        adc ZP_DST_LO
        sta ZP_DST_LO
        bcc xrle_lit_adv_done
        inc ZP_DST_HI
xrle_lit_adv_done:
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
        ldx ZP_TMP              ; repeat count in X (saves 6 cyc/byte!)
        ldy #$00
xrle_run_loop:
        lda (ZP_DST_LO),y
        eor ZP_SRC_LO
        sta (ZP_DST_LO),y
        iny
        bne xrle_run_nc
        inc ZP_DST_HI
xrle_run_nc:
        dex
        bne xrle_run_loop
        tya                     ; advance ZP_DST by Y once after run
        clc
        adc ZP_DST_LO
        sta ZP_DST_LO
        bcc xrle_run_adv_done
        inc ZP_DST_HI
xrle_run_adv_done:
        jmp xrle_loop
xrle_skip_run:
        lda ZP_DST_LO
        clc
        adc ZP_TMP
        sta ZP_DST_LO
        bcc xrle_skip_nc
        inc ZP_DST_HI
xrle_skip_nc:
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
; Uses dedicated ZP_TX_SOCK when open (fixes fw 3.16+ OPEN_UDP_LOCAL replies).
send_ack:
        lda #$05
        sta ZP_CMD_LEN
        lda #$03
        sta CMD_BUF + 0
        lda #$11
        sta CMD_BUF + 1
        lda ZP_TX_SOCK
        cmp #$FF
        bne ack_use_tx
        lda ZP_SOCK
ack_use_tx:
        sta CMD_BUF + 2
        lda #$A6
        sta CMD_BUF + 3
        lda ZP_ACK_TOKEN
        sta CMD_BUF + 4
        jsr uci_transaction
        rts

