#!/usr/bin/env python3
"""Two-pass mini-assembler for the C64 Ultimate II+ Remote Demo Engine receiver.

Implements the official UCI Network Target ($03) protocol:
  - $03 $01 IDENTIFY
  - $03 $0A OPEN_UDP_LOCAL (probed first; remote host 0.0.0.0 = receive filter by source port)
  - $03 $08 OPEN_UDP (fallback for older firmware: remote host + port)
  - $03 $10 READ_SOCKET (polled in the main loop; response = u16 length + data)
Every command completes the full UCI state machine, including draining $DF1E/$DF1F
and writing DATA_ACC ($DF1C bit 1) to return to Idle.
"""

import os
import re

LOAD_ADDR = 0x0801
CODE_ADDR = 0x080D

OPCODES = {
    "LDA": {"imm": 0xA9, "zp": 0xA5, "abs": 0xAD, "abs,x": 0xBD, "abs,y": 0xB9, "(zp),y": 0xB1},
    "STA": {"zp": 0x85, "abs": 0x8D, "abs,x": 0x9D, "abs,y": 0x99, "(zp),y": 0x91},
    "LDX": {"imm": 0xA2, "zp": 0xA6, "abs": 0xAE, "abs,y": 0xBE},
    "LDY": {"imm": 0xA0, "zp": 0xA4, "abs": 0xAC, "abs,x": 0xBC},
    "STX": {"zp": 0x86},
    "STY": {"zp": 0x84},
    "ADC": {"imm": 0x69},
    "SBC": {"imm": 0xE9, "zp": 0xE5},
    "CMP": {"imm": 0xC9, "zp": 0xC5, "abs": 0xCD, "abs,x": 0xDD},
    "CPX": {"imm": 0xE0},
    "CPY": {"imm": 0xC0, "zp": 0xC4},
    "AND": {"imm": 0x29, "zp": 0x25},
    "ORA": {"imm": 0x09, "zp": 0x05},
    "EOR": {"imm": 0x49},
    "INC": {"zp": 0xE6, "abs": 0xEE},
    "DEC": {"zp": 0xC6},
    "BEQ": {"rel": 0xF0},
    "BNE": {"rel": 0xD0},
    "BCC": {"rel": 0x90},
    "BCS": {"rel": 0xB0},
    "JMP": {"abs": 0x4C},
    "JSR": {"abs": 0x20},
}

IMPLIED = {
    "SEI": 0x78, "CLI": 0x58, "CLC": 0x18, "SEC": 0x38, "SED": 0xF8, "CLD": 0xD8,
    "INX": 0xE8, "INY": 0xC8, "DEX": 0xCA, "DEY": 0x88,
    "TAX": 0xAA, "TAY": 0xA8, "TXA": 0x8A, "TYA": 0x98, "PHA": 0x48, "PLA": 0x68,
    "LSR": 0x4A, "ASL": 0x0A, "RTS": 0x60, "RTI": 0x40, "NOP": 0xEA,
}


def screen_code(ch: str) -> int:
    """Convert ASCII to C64 screen code (uppercase only)."""
    c = ord(ch)
    if 0x41 <= c <= 0x5A:
        return c - 0x40
    if 0x61 <= c <= 0x7A:
        return c - 0x60
    if c == 0x20 or 0x30 <= c <= 0x39 or c in (0x2C, 0x2D, 0x2E, 0x3A, 0x2B, 0x3D, 0x28, 0x29, 0x24):
        return c
    return 0x20


class Asm:
    def __init__(self) -> None:
        self.labels: dict[str, int] = {}  # label name -> orig_id of next emitted item
        self.items: list[tuple[int, str, tuple]] = []  # (orig_id, kind, data)
        self.next_orig = 0

    def _emit(self, kind: str, data: tuple) -> None:
        self.items.append((self.next_orig, kind, data))
        self.next_orig += 1

    def label(self, name: str) -> None:
        if name in self.labels:
            raise ValueError(f"duplicate label: {name}")
        self.labels[name] = self.next_orig

    def byte(self, *values: int) -> None:
        for value in values:
            self._emit("byte", (value & 0xFF,))

    def word(self, value: int) -> None:
        self._emit("word", (value & 0xFFFF,))

    def text(self, text: str, pad: int = 0) -> None:
        data = [screen_code(c) for c in text]
        while len(data) < pad:
            data.append(0x20)
        self.byte(*data)

    def asciz(self, text: str) -> None:
        self.byte(*[ord(c) for c in text], 0x00)

    def op(self, mnemonic: str, operand: str = "", comment: str = "") -> None:
        m = mnemonic.upper()
        operand = operand.strip()

        if m in IMPLIED:
            if operand:
                raise ValueError(f"{m} takes no operand: {operand}")
            self.byte(IMPLIED[m])
            if comment:
                pass
            return

        if m not in OPCODES:
            raise ValueError(f"unknown mnemonic: {m}")

        if m in ("BEQ", "BNE", "BCC", "BCS"):
            if not operand.startswith("label:"):
                raise ValueError(f"{m} expects label: <name>, got {operand}")
            target = operand.split(":", 1)[1]
            self._emit("branch", (OPCODES[m]["rel"], target))
            return

        if m in ("JMP", "JSR") and operand.startswith("label:"):
            target = operand.split(":", 1)[1]
            self._emit("target", (OPCODES[m]["abs"], target))
            return

        # Immediate low/high byte of a label: #<label:name or #>label:name
        if m in ("LDA", "LDX", "LDY") and (operand.startswith("#<label:") or operand.startswith("#>label:")):
            high = operand.startswith("#>")
            target = operand.split("label:", 1)[1]
            self._emit("imm_hi" if high else "imm_lo", (OPCODES[m]["imm"], target))
            return

        # Absolute address of a label, optionally ,X or ,Y indexed
        if operand.startswith("label:"):
            target, _, reg = operand.partition(",")
            target = target.split("label:", 1)[1]
            mode = f"abs,{reg.lower()}" if reg else "abs"
            opcode = OPCODES[m].get(mode)
            if opcode is None:
                raise ValueError(f"unsupported labeled mode {m} {operand}")
            self._emit("addr_fixup", (opcode, target))
            return

        mode, value = self._parse_operand(operand)
        opcode = OPCODES[m].get(mode)
        if opcode is None:
            raise ValueError(f"unsupported addressing mode {m} {operand} ({mode})")
        self.byte(opcode)
        if mode in ("imm", "zp"):
            self.byte(value)
        elif mode in ("abs", "abs,x", "abs,y"):
            self.word(value)
        elif mode == "(zp),y":
            self.byte(value)

    @staticmethod
    def _parse_operand(operand: str) -> tuple[str, int]:
        o = operand.replace(" ", "")
        # Immediate #$NN or #<label>
        if o.startswith("#"):
            v = o[1:]
            if v.startswith("$"):
                return "imm", int(v[1:], 16)
            return "imm", int(v)
        if o.startswith("("):
            match = re.fullmatch(r"\(\$([0-9A-Fa-f]{2})\),Y", o)
            if match:
                return "(zp),y", int(match.group(1), 16)
            raise ValueError(f"bad indirect operand: {operand}")
        match = re.fullmatch(r"\$([0-9A-Fa-f]{2,4})(?:,(X|Y))?", o)
        if not match:
            raise ValueError(f"bad operand: {operand}")
        digits = match.group(1)
        reg = match.group(2)
        value = int(digits, 16)
        if reg:
            mode = f"abs,{reg.lower()}"
        elif len(digits) <= 2:
            mode = "zp"
        else:
            mode = "abs"
        return mode, value

    @staticmethod
    def _size(kind: str) -> int:
        if kind in ("byte", "branch", "imm_lo", "imm_hi"):
            return 2 if kind != "byte" else 1
        if kind in ("word", "target", "addr_fixup", "trampoline"):
            return 3 if kind != "word" else 2
        raise ValueError(f"unknown item kind: {kind}")

    @staticmethod
    def _invert(opcode: int) -> int:
        return {0xF0: 0xD0, 0xD0: 0xF0, 0x90: 0xB0, 0xB0: 0x90}[opcode]

    def _layout(self) -> tuple[dict[int, int], dict[str, int], int]:
        """Return (item orig_id -> offset, label name -> offset, total size)."""
        offsets: dict[int, int] = {}
        pos = 0
        for orig_id, kind, _data in self.items:
            offsets[orig_id] = pos
            pos += self._size(kind)

        # First offset associated with each orig_id (trampolines share the branch's id)
        first_offset: dict[int, int] = {}
        for orig_id, _kind, _data in self.items:
            first_offset.setdefault(orig_id, offsets[orig_id])

        sorted_ids = sorted(first_offset)
        label_offsets: dict[str, int] = {}
        for name, orig_id in self.labels.items():
            # Label points to the first emitted item with orig_id >= recorded id
            idx = next((i for i, oid in enumerate(sorted_ids) if oid >= orig_id), len(sorted_ids))
            label_offsets[name] = first_offset[sorted_ids[idx]] if idx < len(sorted_ids) else pos
        return offsets, label_offsets, pos

    def _relax_branches(self) -> None:
        """Replace out-of-range relative branches with inverted branch + JMP trampoline."""
        while True:
            offsets, labels, _total = self._layout()
            expanded: list[tuple[int, str, tuple]] = []
            changed = False
            for orig_id, kind, data in self.items:
                if kind == "branch":
                    opcode, target = data
                    delta = labels[target] - (offsets[orig_id] + 2)
                    if -128 <= delta <= 127:
                        expanded.append((orig_id, kind, data))
                    else:
                        expanded.append((orig_id, "byte", (self._invert(opcode),)))
                        expanded.append((orig_id, "byte", (3,)))  # skip over the 3-byte JMP
                        expanded.append((orig_id, "trampoline", (target,)))
                        changed = True
                else:
                    expanded.append((orig_id, kind, data))
            if not changed:
                return
            self.items = expanded

    def resolve(self) -> bytes:
        self._relax_branches()
        offsets, labels, total = self._layout()
        out = bytearray()
        for orig_id, kind, data in self.items:
            if kind == "byte":
                out.append(data[0])
            elif kind == "word":
                out.extend(data[0].to_bytes(2, "little"))
            elif kind == "branch":
                opcode, target = data
                delta = labels[target] - (offsets[orig_id] + 2)
                if not -128 <= delta <= 127:
                    raise ValueError(f"branch out of range ({delta}) to {target} at ${offsets[orig_id] + CODE_ADDR:04X}")
                out.extend((opcode, delta & 0xFF))
            elif kind == "trampoline":
                addr = CODE_ADDR + labels[data[0]]
                out.extend((0x4C, addr & 0xFF, (addr >> 8) & 0xFF))
            elif kind == "target":
                opcode, target = data
                addr = CODE_ADDR + labels[target]
                out.extend((opcode, addr & 0xFF, (addr >> 8) & 0xFF))
            elif kind in ("imm_lo", "imm_hi"):
                opcode, target = data
                addr = CODE_ADDR + labels[target]
                byte = (addr >> 8) & 0xFF if kind == "imm_hi" else addr & 0xFF
                out.extend((opcode, byte))
            elif kind == "addr_fixup":
                opcode, target = data
                addr = CODE_ADDR + labels[target]
                out.extend((opcode, addr & 0xFF, (addr >> 8) & 0xFF))
            else:
                raise ValueError(f"unknown item kind: {kind}")
        assert len(out) == total
        return bytes(out)



# Zero page allocations ($02-$0B; $FB-$FE kept free for IRQ temp pointers)
ZP_CMD_LEN = 0x02
ZP_RESP_LO = 0x03
ZP_STAT_LO = 0x04
ZP_TMP = 0x05
ZP_SOCK = 0x08
ZP_PKT_BCD = 0x09
ZP_SRC_LO = 0xF0
ZP_SRC_HI = 0xF1
ZP_DST_LO = 0xF2
ZP_DST_HI = 0xF3
ZP_MAX = 0xF4
ZP_TO_LO = 0x0A
ZP_TO_HI = 0x0B
ZP_PKT_END = 0x0C  # response buffer end offset = read_len + 2
ZP_CHUNKS = 0x0D   # remaining chunk count
ZP_HELLO_TMR = 0x0E  # periodic HELLO countdown (only on $08 fallback)
ZP_TO_OUTER = 0x0F  # outer UCI response timeout (~7.6 s for 3.11 slow READ)
ZP_FRAME_READY = 0x10
ZP_FLIP_BANK = 0x11
ZP_FLIP_D018 = 0x12
ZP_FLIP_D016 = 0x13
ZP_FLIP_D011 = 0x14
ZP_SID_HEAD = 0x15
ZP_SID_TAIL = 0x16
ZP_SPLIT_COUNT = 0x17
ZP_SPLIT_IDX = 0x18
ZP_IRQ_TMP = 0x19
ZP_RASTER_READY = 0x1A

UCI_CTRL = 0xDF1C
UCI_CMD = 0xDF1D
UCI_ID = 0xDF1D
UCI_RESP = 0xDF1E
UCI_STAT = 0xDF1F

CMD_BUF = 0xC600  # 32 bytes command construction buffer
RESP_BUF = 0xC300  # 256 bytes response buffer (request max 250 bytes)
STAT_BUF = 0xC500  # 32 bytes status string buffer

def emit_startup(a: Asm) -> None:
    # ------------------------------------------------------------------
    # Startup: silent idle (black border, SID muted)
    # ------------------------------------------------------------------
    a.op("SEI")
    a.op("LDA", "#$00")
    a.op("STA", "$D020")
    a.op("STA", "$D021")

    # Disable CIA IRQs and install a safe RTI in the IRQ vector
    a.op("LDA", "#$7F")
    a.op("STA", "$DC0D")
    a.op("STA", "$DD0D")
    a.op("LDA", "$DC0D")
    a.op("LDA", "$DD0D")
    a.op("LDA", "#$01")
    a.op("STA", "$D019")
    a.op("LDA", "#<label:irq_rti")
    a.op("STA", "$0314")
    a.op("LDA", "#>label:irq_rti")
    a.op("STA", "$0315")

    # Silence SID registers $D400-$D418 and reset SID/FLIP/RASTER state
    a.op("LDA", "#$00")
    a.op("STA", f"${ZP_SID_HEAD:02X}")
    a.op("STA", f"${ZP_SID_TAIL:02X}")
    a.op("STA", f"${ZP_FRAME_READY:02X}")
    a.op("STA", f"${ZP_RASTER_READY:02X}")
    a.op("STA", f"${ZP_SPLIT_COUNT:02X}")
    a.op("STA", "$C100")  # RASTER_TABLE_BACK count = 0
    a.op("STA", "$C200")  # RASTER_TABLE_FRONT count = 0
    a.op("LDX", "#$00")
    a.label("sid_clear")
    a.op("LDA", "#$00")
    a.op("STA", "$D400,X")
    a.op("INX")
    a.op("CPX", "#$19")
    a.op("BNE", "label:sid_clear")

    # Initialize default screen & color RAM
    a.op("JSR", "label:init_screen")

    # Detect Ultimate II+ Command Interface ($DF1D = $C9, or $49 when UCI IRQ active).
    # Retry for ~1 s in case the Ultimate enables UCI shortly after C64 reset.
    a.op("LDA", "#$00")
    a.op("STA", f"${ZP_TO_LO:02X}")
    a.op("STA", f"${ZP_TO_HI:02X}")
    a.label("uci_id_retry")
    a.op("LDA", f"${UCI_ID:04X}")
    a.op("STA", f"${ZP_TMP:02X}")
    a.op("AND", "#$7F")  # bit 7 = IRQ active on firmware 3.15+
    a.op("CMP", "#$49")
    a.op("BEQ", "label:uci_present")
    a.op("INC", f"${ZP_TO_LO:02X}")
    a.op("BNE", "label:uci_id_retry")
    a.op("INC", f"${ZP_TO_HI:02X}")
    a.op("BNE", "label:uci_id_retry")

    # UCI absent: red border, show message, raw $DF1D value and hint, halt
    a.op("LDA", f"${ZP_TMP:02X}")
    a.op("JSR", "label:show_hex_a")
    a.op("LDA", "#$02")
    a.op("STA", "$D020")
    a.op("LDA", "#<label:txt_enable_uci")
    a.op("STA", f"${ZP_SRC_LO:02X}")
    a.op("LDA", "#>label:txt_enable_uci")
    a.op("STA", f"${ZP_SRC_HI:02X}")
    a.op("JSR", "label:show_diag_row5")
    a.op("LDA", "#<label:msg_no_uci")
    a.op("STA", f"${ZP_SRC_LO:02X}")
    a.op("LDA", "#>label:msg_no_uci")
    a.op("STA", f"${ZP_SRC_HI:02X}")
    a.op("LDA", "#$28")
    a.op("STA", f"${ZP_DST_LO:02X}")
    a.op("LDA", "#$04")
    a.op("STA", f"${ZP_DST_HI:02X}")
    a.op("LDA", "#$14")
    a.op("STA", f"${ZP_MAX:02X}")
    a.op("LDY", "#$00")
    a.op("JSR", "label:copy_ascii")
    a.label("halt_no_uci")
    a.op("JMP", "label:halt_no_uci")

    # ------------------------------------------------------------------
    # UCI present: IDENTIFY ($03 $01)
    # ------------------------------------------------------------------
    a.label("uci_present")
    a.op("LDA", "#$02")
    a.op("STA", f"${ZP_CMD_LEN:02X}")
    a.op("LDA", "#$03")
    a.op("STA", f"${CMD_BUF:04X}")
    a.op("LDA", "#$01")
    a.op("STA", f"${CMD_BUF + 1:04X}")
    a.op("JSR", "label:uci_transaction")
    a.op("JSR", "label:display_status_row4")
    a.op("JSR", "label:status_is_ok")
    a.op("BEQ", "label:ident_ok")
    a.op("JMP", "label:init_failed")

    # Show identify string (ASCII -> screen code) on row 1, column 11
    a.label("ident_ok")
    a.op("LDA", "#$00")
    a.op("STA", f"${ZP_SRC_LO:02X}")
    a.op("LDA", "#$C3")
    a.op("STA", f"${ZP_SRC_HI:02X}")
    a.op("LDA", "#$33")
    a.op("STA", f"${ZP_DST_LO:02X}")
    a.op("LDA", "#$04")
    a.op("STA", f"${ZP_DST_HI:02X}")
    a.op("LDA", "#$14")
    a.op("STA", f"${ZP_MAX:02X}")
    a.op("LDY", "#$00")
    a.op("JSR", "label:copy_ascii")

    # ------------------------------------------------------------------
    # Probe OPEN_UDP_LOCAL ($03 $0A) with remote port 0, host "0"
    # Supported firmware -> "82,PARAMETER(S) OUT OF RANGE"
    # Older firmware     -> "21,UNKNOWN COMMAND"
    # ------------------------------------------------------------------
    a.op("LDA", "#$08")
    a.op("STA", f"${ZP_CMD_LEN:02X}")
    for idx, value in enumerate([0x03, 0x0A, 0x00, 0x00, 0x00, 0x00, ord("0"), 0x00]):
        a.op("LDA", f"#${value:02X}")
        a.op("STA", f"${CMD_BUF + idx:04X}")
    a.op("JSR", "label:uci_transaction")
    a.op("JSR", "label:display_status_row4")

    # If status == "82" -> OPEN_UDP_LOCAL supported
    a.op("LDA", f"${STAT_BUF:04X}")
    a.op("CMP", "#$38")  # '8'
    a.op("BNE", "label:check_unknown_cmd")
    a.op("LDA", f"${STAT_BUF + 1:04X}")
    a.op("CMP", "#$32")  # '2'
    a.op("BNE", "label:check_unknown_cmd")
    a.op("JMP", "label:open_udp_local")

    # If status == "21" -> fall back to OPEN_UDP ($03 $08)
    a.label("check_unknown_cmd")
    a.op("LDA", f"${STAT_BUF:04X}")
    a.op("CMP", "#$32")  # '2'
    a.op("BNE", "label:init_failed")
    a.op("LDA", f"${STAT_BUF + 1:04X}")
    a.op("CMP", "#$31")  # '1'
    a.op("BNE", "label:init_failed")
    a.op("JMP", "label:use_open_udp")

    # ------------------------------------------------------------------
    # OPEN_UDP_LOCAL: $03 $0A <RPORT_LO> <RPORT_HI> <LPORT_LO> <LPORT_HI> "0.0.0.0\0"
    # Accepts datagrams from any sender whose source port == 6400.
    # Response: handle, local_port_lo, local_port_hi
    # ------------------------------------------------------------------
    a.label("open_udp_local")
    a.op("LDA", "#$0E")
    a.op("STA", f"${ZP_CMD_LEN:02X}")
    local_cmd = [0x03, 0x0A, 0x00, 0x19, 0x00, 0x19] + list(b"0.0.0.0\x00")
    for idx, value in enumerate(local_cmd):
        a.op("LDA", f"#${value:02X}")
        a.op("STA", f"${CMD_BUF + idx:04X}")
    a.op("JSR", "label:uci_transaction")
    a.op("JSR", "label:display_status_row4")
    a.op("JSR", "label:status_is_ok")
    a.op("BEQ", "label:local_opened")
    a.op("JMP", "label:init_failed")

    a.label("local_opened")
    a.op("LDA", "#$5C")  # row 2, col 12 = "LOCAL" ($045C)
    a.op("STA", f"${ZP_DST_LO:02X}")
    a.op("LDA", "#$04")
    a.op("STA", f"${ZP_DST_HI:02X}")
    a.op("LDA", "#$14")
    a.op("STA", f"${ZP_MAX:02X}")
    a.op("LDY", "#$00")
    a.op("LDA", "#<label:txt_local")
    a.op("STA", f"${ZP_SRC_LO:02X}")
    a.op("LDA", "#>label:txt_local")
    a.op("STA", f"${ZP_SRC_HI:02X}")
    a.op("JSR", "label:copy_ascii")
    a.op("LDA", f"${RESP_BUF:04X}")  # socket handle (first response byte)
    a.op("STA", f"${ZP_SOCK:02X}")
    a.op("JSR", "label:show_bound_port")  # response bytes 1-2 = local port
    a.op("LDA", "#$00")  # no HELLO needed on fixed-port $0A socket
    a.op("STA", f"${ZP_HELLO_TMR:02X}")
    a.op("JMP", "label:socket_ready")

    # ------------------------------------------------------------------
    # OPEN_UDP: $03 $08 <RPORT_LO> <RPORT_HI> "<HOST_IP>\0"
    # Connected UDP socket filtered to remote host IP and port 6400.
    # HOST_IP below must match the host machine sending the datagrams.
    # Response: one byte = socket handle
    # ------------------------------------------------------------------
    a.label("use_open_udp")
    a.op("LDA", "#$0F")
    a.op("STA", f"${ZP_CMD_LEN:02X}")
    remote_cmd = [0x03, 0x08, 0x00, 0x19] + list(b"10.0.0.234\x00")
    for idx, value in enumerate(remote_cmd):
        a.op("LDA", f"#${value:02X}")
        a.op("STA", f"${CMD_BUF + idx:04X}")
    a.op("JSR", "label:uci_transaction")
    a.op("JSR", "label:display_status_row4")
    a.op("JSR", "label:status_is_ok")
    a.op("BEQ", "label:remote_opened")
    a.op("JMP", "label:init_failed")

    a.label("remote_opened")
    a.op("LDA", "#$5C")  # row 2, col 12 = "REMOTE" ($045C)
    a.op("STA", f"${ZP_DST_LO:02X}")
    a.op("LDA", "#$04")
    a.op("STA", f"${ZP_DST_HI:02X}")
    a.op("LDA", "#$14")
    a.op("STA", f"${ZP_MAX:02X}")
    a.op("LDY", "#$00")
    a.op("LDA", "#<label:txt_remote")
    a.op("STA", f"${ZP_SRC_LO:02X}")
    a.op("LDA", "#>label:txt_remote")
    a.op("STA", f"${ZP_SRC_HI:02X}")
    a.op("JSR", "label:copy_ascii")
    a.op("LDA", f"${RESP_BUF:04X}")
    a.op("STA", f"${ZP_SOCK:02X}")
    # $08 does not report its ephemeral local port; host discovers it from HELLO
    a.op("LDA", "#$3F")  # '?'
    a.op("STA", "$0469")
    a.op("STA", "$046A")
    a.op("STA", "$046B")
    a.op("STA", "$046C")
    a.op("LDA", "#$01")  # send HELLO on first main-loop pass
    a.op("STA", f"${ZP_HELLO_TMR:02X}")

    # Socket open: green border (idle), display handle hex on row 2 col 30
    a.label("socket_ready")
    a.op("LDA", "#$05")
    a.op("STA", "$D020")
    a.op("LDA", f"${ZP_SOCK:02X}")
    a.op("JSR", "label:show_hex_a")

    # Step A: arm minimal vblank raster IRQ (line 250, direct $FFFE/$FFFF, no KERNAL).
    # Keep CIA1/CIA2 IRQs disabled so only VIC raster IRQ can fire.
    a.op("LDA", "#$7F")
    a.op("STA", "$DC0D")
    a.op("STA", "$DD0D")
    a.op("LDA", "$DC0D")
    a.op("LDA", "$DD0D")
    a.op("LDA", "#$35")
    a.op("STA", "$01")  # bank out KERNAL & BASIC ROMs; keep I/O ($D000-$DFFF) mapped
    a.op("LDA", "#<label:irq_vblank")
    a.op("STA", "$FFFE")
    a.op("LDA", "#>label:irq_vblank")
    a.op("STA", "$FFFF")
    a.op("LDA", "#<label:irq_rti")
    a.op("STA", "$FFFA")
    a.op("LDA", "#>label:irq_rti")
    a.op("STA", "$FFFB")
    a.op("LDA", "#$FA")  # raster line 250 (bottom border / vblank start)
    a.op("STA", "$D012")
    a.op("LDA", "$D011")
    a.op("AND", "#$7F")  # clear raster compare bit 8
    a.op("STA", "$D011")
    a.op("LDA", "#$01")
    a.op("STA", "$D019")  # clear pending VIC raster IRQ
    a.op("STA", "$D01A")  # enable VIC raster IRQ
    a.op("CLI")

def emit_main_loop(a: Asm) -> None:
    # ------------------------------------------------------------------
    # Main loop: poll READ_SOCKET ($03 $10 <handle> $FA $00)
    # Response: u16 actual_bytes_read (LSB first) + payload
    # ------------------------------------------------------------------
    a.label("main_loop")
    # On older firmware ($08 fallback), the local UDP port is ephemeral. Keep sending
    # "C64U-HELLO" so any new host process can discover the C64's port.
    a.op("LDA", f"${ZP_HELLO_TMR:02X}")
    a.op("BEQ", "label:main_no_hello")
    a.op("DEC", f"${ZP_HELLO_TMR:02X}")
    a.op("BNE", "label:main_no_hello")
    a.op("JSR", "label:send_hello")
    a.op("LDA", "#$80")  # resend HELLO ~128 * 1.3 ms ~= 0.17 s later
    a.op("STA", f"${ZP_HELLO_TMR:02X}")
    a.label("main_no_hello")
    # Throttle READ_SOCKET to ~780 Hz (~1.3 ms at 1 MHz) so the Ultimate's main
    # loop can service Ethernet RX interrupts between UCI commands.
    a.op("LDX", "#$00")
    a.label("poll_delay")
    a.op("INX")
    a.op("BNE", "label:poll_delay")
    a.op("LDA", "#$05")
    a.op("STA", f"${ZP_CMD_LEN:02X}")
    a.op("LDA", "#$03")
    a.op("STA", f"${CMD_BUF:04X}")
    a.op("LDA", "#$10")
    a.op("STA", f"${CMD_BUF + 1:04X}")
    a.op("LDA", f"${ZP_SOCK:02X}")
    a.op("STA", f"${CMD_BUF + 2:04X}")
    a.op("LDA", "#$FA")
    a.op("STA", f"${CMD_BUF + 3:04X}")  # LEN_LSB = 250
    a.op("LDA", "#$00")
    a.op("STA", f"${CMD_BUF + 4:04X}")  # LEN_MSB = 0
    a.op("JSR", "label:uci_transaction")
    a.op("JSR", "label:display_status_row4")
    a.op("JSR", "label:status_is_ok")
    a.op("BNE", "label:main_loop")

    # READ_SOCKET response: u16 payload_len at $C300 (excludes the 2-byte header),
    # then packet at $C302. Compute end offset = payload_len + 2 in ZP_PKT_END.
    a.op("LDA", f"${RESP_BUF:04X}")
    a.op("CMP", "#$06")  # 4-byte packet header + 2-byte PING chunk
    a.op("BCC", "label:main_loop")
    a.op("CLC")
    a.op("ADC", "#$02")
    a.op("STA", f"${ZP_PKT_END:02X}")
    a.op("LDA", f"${RESP_BUF + 2:04X}")
    a.op("CMP", "#$C6")  # PROTO_MAGIC (packet offset 0)
    a.op("BNE", "label:main_loop")
    a.op("LDA", f"${RESP_BUF + 3:04X}")
    a.op("CMP", "#$01")  # PROTO_VERSION (packet offset 1)
    a.op("BNE", "label:main_loop")

    # Increment 2-digit BCD packet counter on row 3, col 8 ($0480)
    a.op("SED")
    a.op("LDA", f"${ZP_PKT_BCD:02X}")
    a.op("CLC")
    a.op("ADC", "#$01")
    a.op("STA", f"${ZP_PKT_BCD:02X}")
    a.op("CLD")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("CLC")
    a.op("ADC", "#$30")
    a.op("STA", "$0480")
    a.op("LDA", f"${ZP_PKT_BCD:02X}")
    a.op("AND", "#$0F")
    a.op("CLC")
    a.op("ADC", "#$30")
    a.op("STA", "$0481")

    # Chunk loop: X = offset in $C300 response buffer (packet starts at 2),
    # packet header is $C302..$C305, so first chunk is at $C306 (X=6).
    a.op("LDA", f"${RESP_BUF + 5:04X}")  # chunk_count (packet offset 3)
    a.op("STA", f"${ZP_CHUNKS:02X}")
    a.op("LDX", "#$06")
    a.label("chunk_loop")
    a.op("LDA", f"${ZP_CHUNKS:02X}")
    a.op("BEQ", "label:main_loop")
    a.op("TXA")
    a.op("CMP", f"${ZP_PKT_END:02X}")  # X >= end of response data -> done
    a.op("BCS", "label:main_loop")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("CMP", "#$05")
    a.op("BEQ", "label:chunk_ping")
    a.op("CMP", "#$02")
    a.op("BEQ", "label:chunk_sid")
    a.op("CMP", "#$01")
    a.op("BEQ", "label:chunk_mem")
    a.op("CMP", "#$04")
    a.op("BEQ", "label:chunk_flip")
    a.op("CMP", "#$03")
    a.op("BEQ", "label:chunk_raster")
    a.op("JMP", "label:main_loop")

def emit_chunk_handlers(a: Asm) -> None:
    a.label("chunk_ping")
    a.op("LDA", "#$10")  # 'P' on row 3, col 25 = LAST CHUNK ($0491)
    a.op("STA", "$0491")
    a.op("LDA", "#$09")  # 'I'
    a.op("STA", "$0492")
    a.op("LDA", "#$0E")  # 'N'
    a.op("STA", "$0493")
    a.op("LDA", "#$07")  # 'G'
    a.op("STA", "$0494")
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("AND", "#$0F")
    a.op("STA", "$D020")  # border = PING token
    a.op("INX")
    a.op("DEC", f"${ZP_CHUNKS:02X}")
    a.op("JMP", "label:chunk_loop")

    # Push 25 SID register bytes ($D400-$D418) into the 256-byte lock-free ring buffer
    # at $C000. Popped 25 bytes/frame inside irq_vblank (AGENTS.md Rule #3).
    a.label("chunk_sid")
    a.op("INX")  # first of 25 SID register bytes
    a.op("TXA")
    a.op("PHA")
    # Lock-free full check: room exists if tail == head OR (tail - head) mod 256 >= 26
    a.op("LDA", f"${ZP_SID_TAIL:02X}")
    a.op("SEC")
    a.op("SBC", f"${ZP_SID_HEAD:02X}")
    a.op("BEQ", "label:sid_has_room")
    a.op("CMP", "#$1A")
    a.op("BCC", "label:sid_skip_push")
    a.label("sid_has_room")
    a.op("LDY", f"${ZP_SID_HEAD:02X}")
    a.op("LDA", "#$19")
    a.op("STA", f"${ZP_TMP:02X}")
    a.label("sid_ring_copy")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("STA", "$C000,Y")
    a.op("INX")
    a.op("INY")
    a.op("DEC", f"${ZP_TMP:02X}")
    a.op("BNE", "label:sid_ring_copy")
    a.op("STY", f"${ZP_SID_HEAD:02X}")  # publish after all 25 bytes are written
    a.label("sid_skip_push")
    a.op("PLA")
    a.op("CLC")
    a.op("ADC", "#$19")  # first_reg_offset + 25 = next chunk offset
    a.op("TAX")
    a.op("DEC", f"${ZP_CHUNKS:02X}")
    a.op("JMP", "label:chunk_loop")

    a.label("chunk_mem")
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("STA", f"${ZP_SRC_LO:02X}")  # dest addr lo
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("STA", f"${ZP_SRC_HI:02X}")  # dest addr hi
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("STA", f"${ZP_DST_LO:02X}")  # remaining len lo
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("STA", f"${ZP_DST_HI:02X}")  # remaining len hi
    a.op("INX")  # first payload byte; X ends at next chunk offset
    a.op("LDY", "#$00")
    a.label("mem_copy")
    a.op("LDA", f"${ZP_DST_LO:02X}")
    a.op("ORA", f"${ZP_DST_HI:02X}")
    a.op("BEQ", "label:mem_done")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("STA", f"(${ZP_SRC_LO:02X}),Y")
    a.op("INX")
    a.op("INY")
    a.op("DEC", f"${ZP_DST_LO:02X}")
    a.op("BNE", "label:mem_copy")
    a.op("LDA", f"${ZP_DST_HI:02X}")
    a.op("BEQ", "label:mem_done")
    a.op("DEC", f"${ZP_DST_HI:02X}")
    a.op("JMP", "label:mem_copy")
    a.label("mem_done")
    a.op("DEC", f"${ZP_CHUNKS:02X}")
    a.op("JMP", "label:chunk_loop")

    # Stage FLIP registers; applied atomically inside irq_vblank (AGENTS.md Rule #2).
    a.label("chunk_flip")
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("STA", f"${ZP_FLIP_BANK:02X}")
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("STA", f"${ZP_FLIP_D018:02X}")
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("STA", f"${ZP_FLIP_D016:02X}")
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("STA", f"${ZP_FLIP_D011:02X}")
    a.op("INX")  # advance past d011 to next chunk ID
    a.op("LDA", "#$01")
    a.op("STA", f"${ZP_FRAME_READY:02X}")  # publish after all 4 bytes are staged
    a.op("DEC", f"${ZP_CHUNKS:02X}")
    a.op("JMP", "label:chunk_loop")

    # Stage RASTER_LIST chunk into back buffer $C100; swapped to front buffer $C200
    # inside irq_vblank (works both standalone and paired with FLIP).
    # Format: count:u8, [line:u8, reg_lo:u8, val:u8] * count (max 80 entries).
    a.label("chunk_raster")
    a.op("INX")  # -> count
    a.op("LDA", f"${RESP_BUF:04X},X")
    a.op("CMP", "#$51")  # max 80 entries (1 + 80*3 = 241 bytes <= 256)
    a.op("BCS", "label:raster_abort")
    a.op("STA", f"${ZP_TMP:02X}")
    a.op("STA", "$C100")
    a.op("BEQ", "label:raster_done")  # count == 0 clears active split table on next vblank
    a.op("LDY", "#$01")
    a.label("raster_copy")
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")  # line
    a.op("STA", "$C100,Y")
    a.op("INY")
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")  # reg_lo
    a.op("STA", "$C100,Y")
    a.op("INY")
    a.op("INX")
    a.op("LDA", f"${RESP_BUF:04X},X")  # val
    a.op("STA", "$C100,Y")
    a.op("INY")
    a.op("DEC", f"${ZP_TMP:02X}")
    a.op("BNE", "label:raster_copy")
    a.label("raster_done")
    a.op("LDA", "#$01")
    a.op("STA", f"${ZP_RASTER_READY:02X}")  # publish after entire table is staged
    a.op("INX")  # advance past last byte to next chunk ID
    a.op("DEC", f"${ZP_CHUNKS:02X}")
    a.op("JMP", "label:chunk_loop")
    a.label("raster_abort")
    a.op("JMP", "label:main_loop")

def emit_uci_driver(a: Asm) -> None:
    # ------------------------------------------------------------------
    # UCI transaction: full state machine with timeout
    #   in:  ZP_CMD_LEN bytes at $C600
    #   out: response bytes at $C300 (ZP_RESP_LO = count),
    #        status ASCII string at $C500 (ZP_STAT_LO = count)
    # ------------------------------------------------------------------
    a.label("uci_transaction")
    a.label("uci_wait_idle")
    a.op("LDA", f"${UCI_CTRL:04X}")
    a.op("AND", "#$08")  # ERROR
    a.op("BEQ", "label:uci_idle_noerr")
    a.op("LDA", "#$08")  # CLR_ERR
    a.op("STA", f"${UCI_CTRL:04X}")
    a.label("uci_idle_noerr")
    a.op("LDA", f"${UCI_CTRL:04X}")
    a.op("AND", "#$30")  # STATE
    a.op("BEQ", "label:uci_is_idle")
    a.op("LDA", "#$02")  # DATA_ACC (drains queues)
    a.op("STA", f"${UCI_CTRL:04X}")
    a.op("LDA", "#$04")  # ABORT
    a.op("STA", f"${UCI_CTRL:04X}")
    a.op("JMP", "label:uci_wait_idle")
    a.label("uci_is_idle")
    a.op("LDA", f"${UCI_CTRL:04X}")
    a.op("AND", "#$01")  # CMD_BUSY
    a.op("BNE", "label:uci_wait_idle")

    # Clear status string buffer so short statuses don't leave stale characters
    a.op("LDA", "#$00")
    a.op("LDX", "#$1F")  # 32 bytes ($C500..$C51F)
    a.label("uci_clr_stat")
    a.op("STA", f"${STAT_BUF:04X},X")
    a.op("DEX")
    a.op("BNE", "label:uci_clr_stat")

    # Push command bytes
    a.op("LDX", "#$00")
    a.label("uci_send")
    a.op("TXA")
    a.op("CMP", f"${ZP_CMD_LEN:02X}")
    a.op("BCS", "label:uci_send_done")
    a.op("LDA", f"${CMD_BUF:04X},X")
    a.op("STA", f"${UCI_CMD:04X}")
    a.op("INX")
    a.op("JMP", "label:uci_send")
    a.label("uci_send_done")
    a.op("LDA", "#$01")  # PUSH_CMD
    a.op("STA", f"${UCI_CTRL:04X}")

    a.op("LDA", "#$00")
    a.op("STA", f"${ZP_RESP_LO:02X}")
    a.op("STA", f"${ZP_TO_LO:02X}")
    a.op("STA", f"${ZP_TO_HI:02X}")
    a.op("LDA", "#$04")  # 4 * 65536 iterations ~= 7.6 s at 1 MHz
    a.op("STA", f"${ZP_TO_OUTER:02X}")

    # Wait for Data Last (10) or Data More (11)
    a.label("uci_wait_resp")
    a.op("LDA", f"${UCI_CTRL:04X}")
    a.op("AND", "#$30")
    a.op("CMP", "#$20")
    a.op("BCS", "label:uci_resp_ready")
    a.op("DEC", f"${ZP_TO_LO:02X}")
    a.op("BNE", "label:uci_wait_resp")
    a.op("DEC", f"${ZP_TO_HI:02X}")
    a.op("BNE", "label:uci_wait_resp")
    a.op("DEC", f"${ZP_TO_OUTER:02X}")
    a.op("BNE", "label:uci_wait_reset")
    a.op("JMP", "label:uci_timeout")
    a.label("uci_wait_reset")
    a.op("LDA", "#$00")
    a.op("STA", f"${ZP_TO_LO:02X}")
    a.op("STA", f"${ZP_TO_HI:02X}")
    a.op("JMP", "label:uci_wait_resp")

    a.label("uci_resp_ready")
    a.op("LDA", f"${UCI_CTRL:04X}")
    a.op("AND", "#$80")  # DATA_AV
    a.op("BEQ", "label:uci_data_done")
    a.op("LDA", f"${ZP_RESP_LO:02X}")
    a.op("CMP", "#$FC")
    a.op("BCS", "label:uci_data_done")
    a.op("TAX")
    a.op("LDA", f"${UCI_RESP:04X}")
    a.op("STA", f"${RESP_BUF:04X},X")
    a.op("INC", f"${ZP_RESP_LO:02X}")
    a.op("JMP", "label:uci_resp_ready")
    a.label("uci_data_done")

    # Drain status queue (ASCII string like "00,OK") strictly while STAT_AV is set.
    # Never read $DF1F past the end of the status queue: on 3.16 that can surface
    # stale buffer bytes instead of $00 and corrupt the status string.
    a.op("LDA", "#$00")
    a.op("STA", f"${ZP_STAT_LO:02X}")
    a.label("uci_status_loop")
    a.op("LDA", f"${UCI_CTRL:04X}")
    a.op("AND", "#$40")  # STAT_AV
    a.op("BEQ", "label:uci_status_done")
    a.op("LDA", f"${ZP_STAT_LO:02X}")
    a.op("CMP", "#$1E")
    a.op("BCS", "label:uci_status_done")
    a.op("TAX")
    a.op("LDA", f"${UCI_STAT:04X}")
    a.op("STA", f"${STAT_BUF:04X},X")
    a.op("INC", f"${ZP_STAT_LO:02X}")
    a.op("JMP", "label:uci_status_loop")
    a.label("uci_status_done")

    # If Data More, ACK and wait for another block; otherwise ACK to return to Idle
    a.op("LDA", f"${UCI_CTRL:04X}")
    a.op("AND", "#$30")
    a.op("CMP", "#$30")
    a.op("BNE", "label:uci_ack_final")
    a.op("LDA", "#$02")  # DATA_ACC
    a.op("STA", f"${UCI_CTRL:04X}")
    a.op("LDA", "#$00")
    a.op("STA", f"${ZP_TO_LO:02X}")
    a.op("STA", f"${ZP_TO_HI:02X}")
    a.op("LDA", "#$04")
    a.op("STA", f"${ZP_TO_OUTER:02X}")
    a.op("JMP", "label:uci_wait_resp")
    a.label("uci_ack_final")
    a.op("LDA", "#$02")  # DATA_ACC -> Idle
    a.op("STA", f"${UCI_CTRL:04X}")
    a.op("RTS")

def emit_fault_handlers(a: Asm) -> None:
    a.label("uci_timeout")
    a.op("LDA", "#$04")  # purple border = UCI timeout
    a.op("STA", "$D020")
    a.op("LDA", "#<label:txt_timeout")
    a.op("STA", f"${ZP_SRC_LO:02X}")
    a.op("LDA", "#>label:txt_timeout")
    a.op("STA", f"${ZP_SRC_HI:02X}")
    a.op("JSR", "label:show_diag_row5")
    a.op("JSR", "label:show_stat_hex_row6")
    a.label("halt_timeout")
    a.op("JMP", "label:halt_timeout")

    a.label("init_failed")
    a.op("LDA", "#$04")  # purple border = UCI command failed (status on row 4)
    a.op("STA", "$D020")
    a.op("LDA", "#<label:txt_cmd_failed")
    a.op("STA", f"${ZP_SRC_LO:02X}")
    a.op("LDA", "#>label:txt_cmd_failed")
    a.op("STA", f"${ZP_SRC_HI:02X}")
    a.op("JSR", "label:show_diag_row5")
    a.op("JSR", "label:show_stat_hex_row6")
    a.op("JSR", "label:show_cmd_hex_row2")
    a.label("halt_init")
    a.op("JMP", "label:halt_init")

    # Show failing command target/opcode ($C600/$C601) as 4 hex digits at row 2 col 34
def emit_helpers(a: Asm) -> None:
    a.label("show_cmd_hex_row2")
    a.op("LDA", f"${CMD_BUF:04X}")
    a.op("PHA")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("JSR", "label:hex_nibble")
    a.op("STA", "$0474")
    a.op("PLA")
    a.op("AND", "#$0F")
    a.op("JSR", "label:hex_nibble")
    a.op("STA", "$0475")
    a.op("LDA", f"${CMD_BUF + 1:04X}")
    a.op("PHA")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("JSR", "label:hex_nibble")
    a.op("STA", "$0476")
    a.op("PLA")
    a.op("AND", "#$0F")
    a.op("JSR", "label:hex_nibble")
    a.op("STA", "$0477")
    a.op("RTS")

    # Show the first 12 raw bytes of $C500 as hex on row 6 ($04F0), for status debugging
    a.label("show_stat_hex_row6")
    a.op("LDA", "#$20")
    a.op("LDX", "#$27")
    a.label("clr_hex_row")
    a.op("STA", "$04F0,X")
    a.op("DEX")
    a.op("BNE", "label:clr_hex_row")
    a.op("LDA", "#$F0")
    a.op("STA", f"${ZP_DST_LO:02X}")
    a.op("LDA", "#$04")
    a.op("STA", f"${ZP_DST_HI:02X}")
    a.op("LDX", "#$00")
    a.label("hex_row_loop")
    a.op("TXA")
    a.op("CMP", "#$0C")
    a.op("BCS", "label:hex_row_done")
    a.op("LDA", f"${STAT_BUF:04X},X")
    a.op("PHA")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("JSR", "label:hex_nibble")
    a.op("LDY", "#$00")
    a.op("STA", f"(${ZP_DST_LO:02X}),Y")
    a.op("INC", f"${ZP_DST_LO:02X}")
    a.op("PLA")
    a.op("AND", "#$0F")
    a.op("JSR", "label:hex_nibble")
    a.op("LDY", "#$00")
    a.op("STA", f"(${ZP_DST_LO:02X}),Y")
    a.op("INC", f"${ZP_DST_LO:02X}")
    a.op("LDA", "#$20")
    a.op("LDY", "#$00")
    a.op("STA", f"(${ZP_DST_LO:02X}),Y")
    a.op("INC", f"${ZP_DST_LO:02X}")
    a.op("INX")
    a.op("JMP", "label:hex_row_loop")
    a.label("hex_row_done")
    a.op("RTS")

    # Clear row 5 ($04C8..$04EF) and copy ASCII from ($F0) there, keeping row 4 status
    a.label("show_diag_row5")
    a.op("LDA", "#$20")
    a.op("LDX", "#$27")
    a.label("clr_diag_row")
    a.op("STA", "$04C8,X")
    a.op("DEX")
    a.op("BNE", "label:clr_diag_row")
    a.op("LDA", "#$C8")
    a.op("STA", f"${ZP_DST_LO:02X}")
    a.op("LDA", "#$04")
    a.op("STA", f"${ZP_DST_HI:02X}")
    a.op("LDA", "#$28")
    a.op("STA", f"${ZP_MAX:02X}")
    a.op("JSR", "label:copy_ascii")
    a.op("RTS")

    # Vblank raster IRQ (line 250):
    #   - Idle (no SID, no FLIP): ~54 cycles incl. 7-cycle entry
    #   - Pop 25 SID bytes (unrolled): +~254 cycles
    #   - Atomic FLIP ($DD00/$D018/$D016/$D011): +~55 cycles
    # Never touches UCI ($DF1C-$DF1F) — see AGENTS.md Rule #1.
    a.label("irq_vblank")
    a.op("PHA")             # 3
    a.op("TYA")             # 2
    a.op("PHA")             # 3
    a.op("LDA", "#$01")     # 2
    a.op("STA", "$D019")    # 4 - ACK VIC raster IRQ
    a.op("INC", "$0427")    # 6 - 50/60 Hz visual heartbeat at row 0, col 39

    # 1. Pop 25 bytes from $C000 ring buffer to SID $D400-$D418 if a frame is queued
    a.op("LDY", f"${ZP_SID_TAIL:02X}")  # 3
    a.op("CPY", f"${ZP_SID_HEAD:02X}")  # 3
    a.op("BEQ", "label:irq_sid_done")   # 2 (3 taken)
    for r in range(25):
        a.op("LDA", "$C000,Y")          # 4 (page-aligned, never crosses)
        a.op("STA", f"${0xD400 + r:04X}")  # 4
        a.op("INY")                     # 2
    a.op("STY", f"${ZP_SID_TAIL:02X}")  # 3
    a.label("irq_sid_done")

    # 2. Apply staged VIC bank/screen flip atomically on vblank
    a.op("LDA", f"${ZP_FRAME_READY:02X}")  # 3
    a.op("BEQ", "label:irq_flip_done")     # 2 (3 taken)
    a.op("LDA", f"${ZP_FLIP_BANK:02X}")    # 3
    a.op("EOR", "#$03")                    # 2
    a.op("AND", "#$03")                    # 2
    a.op("STA", f"${ZP_IRQ_TMP:02X}")      # 3
    a.op("LDA", "$DD00")                   # 4 - preserve upper 6 bits (IEC lines)
    a.op("AND", "#$FC")                    # 2
    a.op("ORA", f"${ZP_IRQ_TMP:02X}")      # 3
    a.op("STA", "$DD00")                   # 4
    a.op("LDA", f"${ZP_FLIP_D018:02X}")    # 3
    a.op("STA", "$D018")                   # 4
    a.op("LDA", f"${ZP_FLIP_D016:02X}")    # 3
    a.op("STA", "$D016")                   # 4
    a.op("LDA", f"${ZP_FLIP_D011:02X}")    # 3
    a.op("AND", "#$7F")                    # 2 - keep RST8=0 so line 250 IRQ stays armed
    a.op("STA", "$D011")                   # 4
    a.op("LDA", "#$00")                    # 2
    a.op("STA", f"${ZP_FRAME_READY:02X}")  # 3
    a.label("irq_flip_done")

    # 3. Swap double-buffered RASTER_LIST ($C100 -> $C200) if a new table is staged
    a.op("LDA", f"${ZP_RASTER_READY:02X}")
    a.op("BEQ", "label:irq_raster_copy_done")
    a.op("LDA", "$C100")
    a.op("STA", "$C200")
    a.op("BEQ", "label:irq_raster_pub_done")
    a.op("STA", f"${ZP_IRQ_TMP:02X}")
    a.op("LDY", "#$01")
    a.label("irq_raster_copy_loop")
    a.op("LDA", "$C100,Y")
    a.op("STA", "$C200,Y")
    a.op("INY")
    a.op("LDA", "$C100,Y")
    a.op("STA", "$C200,Y")
    a.op("INY")
    a.op("LDA", "$C100,Y")
    a.op("STA", "$C200,Y")
    a.op("INY")
    a.op("DEC", f"${ZP_IRQ_TMP:02X}")
    a.op("BNE", "label:irq_raster_copy_loop")
    a.label("irq_raster_pub_done")
    a.op("LDA", "#$00")
    a.op("STA", f"${ZP_RASTER_READY:02X}")
    a.label("irq_raster_copy_done")

    # 4. Arm first mid-screen raster split if $C200 front buffer is non-empty
    a.op("LDA", "$C200")
    a.op("BEQ", "label:irq_no_splits")
    a.op("STA", f"${ZP_SPLIT_COUNT:02X}")
    a.op("LDA", "#$01")
    a.op("STA", f"${ZP_SPLIT_IDX:02X}")
    a.op("LDA", "$C201")  # first split line
    a.op("STA", "$D012")
    a.op("LDA", "$D011")
    a.op("AND", "#$7F")
    a.op("STA", "$D011")
    a.op("LDA", "#<label:irq_split")
    a.op("STA", "$FFFE")
    a.op("LDA", "#>label:irq_split")
    a.op("STA", "$FFFF")
    a.label("irq_no_splits")

    a.op("PLA")             # 4
    a.op("TAY")             # 2
    a.op("PLA")             # 4
    a.op("RTI")             # 6

    # Mid-screen raster split dispatcher:
    #   - Single split: ~83 cycles incl. 7-cycle entry
    #   - Coalesces consecutive entries on the same scanline in one IRQ.
    # Never touches UCI ($DF1C-$DF1F) — see AGENTS.md Rule #1.
    a.label("irq_split")
    a.op("PHA")
    a.op("TXA")
    a.op("PHA")
    a.op("TYA")
    a.op("PHA")
    a.op("LDA", "#$01")
    a.op("STA", "$D019")           # ACK VIC raster IRQ
    a.op("LDX", f"${ZP_SPLIT_IDX:02X}")
    a.op("LDA", "$C200,X")         # current split line
    a.op("STA", f"${ZP_IRQ_TMP:02X}")
    a.label("irq_split_same_line")
    a.op("INX")                    # -> reg_lo
    a.op("LDY", "$C200,X")
    a.op("INX")                    # -> val
    a.op("LDA", "$C200,X")
    a.op("CPY", "#$2F")            # clamp writes to VIC-II ($D000-$D02E)
    a.op("BCS", "label:irq_split_skip")
    a.op("STA", "$D000,Y")
    a.label("irq_split_skip")
    a.op("INX")                    # -> next entry's line
    a.op("DEC", f"${ZP_SPLIT_COUNT:02X}")
    a.op("BEQ", "label:irq_splits_done")
    a.op("LDA", "$C200,X")
    a.op("CMP", f"${ZP_IRQ_TMP:02X}")
    a.op("BEQ", "label:irq_split_same_line")
    a.op("STA", "$D012")
    a.op("STX", f"${ZP_SPLIT_IDX:02X}")
    a.op("JMP", "label:irq_split_exit")
    a.label("irq_splits_done")
    a.op("LDA", "#<label:irq_vblank")
    a.op("STA", "$FFFE")
    a.op("LDA", "#>label:irq_vblank")
    a.op("STA", "$FFFF")
    a.op("LDA", "#$FA")            # re-arm vblank at line 250
    a.op("STA", "$D012")
    a.op("LDA", "$D011")
    a.op("AND", "#$7F")
    a.op("STA", "$D011")
    a.label("irq_split_exit")
    a.op("PLA")
    a.op("TAY")
    a.op("PLA")
    a.op("TAX")
    a.op("PLA")
    a.op("RTI")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    a.label("init_screen")
    a.op("JSR", "label:copy_screen_template")
    a.op("LDA", "#$00")
    a.op("STA", "$D021")
    a.op("LDX", "#$00")
    a.label("color_loop")
    a.op("LDA", "#$01")  # white
    a.op("STA", "$D800,X")
    a.op("STA", "$D900,X")
    a.op("STA", "$DA00,X")
    a.op("STA", "$DB00,X")
    a.op("INX")
    a.op("BNE", "label:color_loop")
    a.op("RTS")

    # Copy 5 lines (200 bytes) from screen_template to $0400
    a.label("copy_screen_template")
    a.op("LDX", "#$00")
    a.label("copy_screen_loop")
    a.op("LDA", "label:screen_template,X")
    a.op("STA", "$0400,X")
    a.op("INX")
    a.op("CPX", "#$C8")  # 200 bytes
    a.op("BNE", "label:copy_screen_loop")
    a.op("RTS")

    # Copy up to ZP_MAX ASCII bytes from ($F0) into screen at ($F2), indexed by Y
    a.label("copy_ascii")
    a.op("LDY", "#$00")
    a.label("copy_ascii_loop")
    a.op("LDA", f"${ZP_MAX:02X}")
    a.op("BEQ", "label:copy_ascii_done")
    a.op("DEC", f"${ZP_MAX:02X}")
    a.op("LDA", f"(${ZP_SRC_LO:02X}),Y")
    a.op("BEQ", "label:copy_ascii_done")
    a.op("CMP", "#$41")
    a.op("BCC", "label:copy_raw")
    a.op("CMP", "#$5B")
    a.op("BCS", "label:copy_raw")
    a.op("AND", "#$1F")  # 'A'-'Z' -> screen codes 1-26
    a.op("JMP", "label:copy_store")
    a.label("copy_raw")
    a.op("CMP", "#$61")
    a.op("BCC", "label:copy_store")
    a.op("CMP", "#$7B")
    a.op("BCS", "label:copy_store")
    a.op("AND", "#$1F")  # 'a'-'z' -> screen codes 1-26
    a.label("copy_store")
    a.op("STA", f"(${ZP_DST_LO:02X}),Y")
    a.op("INY")
    a.op("JMP", "label:copy_ascii_loop")
    a.label("copy_ascii_done")
    a.op("RTS")

    # Display status string ($C500) on row 4 col 10 ($04AA), clearing stale chars
    a.label("display_status_row4")
    a.op("LDA", "#$20")  # screen code for space
    a.op("LDX", "#$1E")  # 30 columns
    a.label("clr_status_row")
    a.op("STA", "$04A9,X")
    a.op("DEX")
    a.op("BNE", "label:clr_status_row")
    a.op("LDA", "#$00")
    a.op("STA", f"${ZP_SRC_LO:02X}")
    a.op("LDA", "#$C5")
    a.op("STA", f"${ZP_SRC_HI:02X}")
    a.op("LDA", "#$AA")
    a.op("STA", f"${ZP_DST_LO:02X}")
    a.op("LDA", "#$04")
    a.op("STA", f"${ZP_DST_HI:02X}")
    a.op("LDA", "#$1E")
    a.op("STA", f"${ZP_MAX:02X}")
    a.op("LDY", "#$00")
    a.op("JSR", "label:copy_ascii")
    a.op("RTS")

    # Z flag set when status string begins with "00,OK"
    a.label("status_is_ok")
    a.op("LDA", f"${STAT_BUF:04X}")
    a.op("CMP", "#$30")
    a.op("BNE", "label:status_not_ok")
    a.op("LDA", f"${STAT_BUF + 1:04X}")
    a.op("CMP", "#$30")
    a.op("BNE", "label:status_not_ok")
    a.op("LDA", "#$00")
    a.op("RTS")
    a.label("status_not_ok")
    a.op("LDA", "#$01")
    a.op("RTS")

    # Show A as two hex digits at row 2 col 34/35 ($0472/$0473)
    a.label("show_hex_a")
    a.op("PHA")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("JSR", "label:hex_nibble")
    a.op("STA", "$0472")
    a.op("PLA")
    a.op("AND", "#$0F")
    a.op("JSR", "label:hex_nibble")
    a.op("STA", "$0473")
    a.op("RTS")
    a.label("hex_nibble")
    a.op("CMP", "#$0A")
    a.op("BCC", "label:hex_digit")
    a.op("CLC")
    a.op("ADC", "#$37")
    a.op("RTS")
    a.label("hex_digit")
    a.op("CLC")
    a.op("ADC", "#$30")
    a.op("RTS")

    # Send "C64U-HELLO" via WRITE_SOCKET ($03 $11 <handle> <data>) so the host
    # learns our ephemeral local port on the older-firmware $08 fallback path.
    a.label("send_hello")
    a.op("LDA", "#$0D")  # target + cmd + handle + 10 bytes
    a.op("STA", f"${ZP_CMD_LEN:02X}")
    for idx, value in enumerate([0x03, 0x11, 0x00] + list(b"C64U-HELLO")):
        a.op("LDA", f"#${value:02X}")
        a.op("STA", f"${CMD_BUF + idx:04X}")
    a.op("LDA", f"${ZP_SOCK:02X}")
    a.op("STA", f"${CMD_BUF + 2:04X}")
    a.op("JSR", "label:uci_transaction")
    a.op("RTS")

    # Show bound local port from OPEN_UDP_LOCAL response ($C301/$C302, LE)
    # as "PORT=XXXX" on row 2, col 20 ($0464..$046C)
    a.label("show_bound_port")
    a.op("LDA", "#<label:txt_port")
    a.op("STA", f"${ZP_SRC_LO:02X}")
    a.op("LDA", "#>label:txt_port")
    a.op("STA", f"${ZP_SRC_HI:02X}")
    a.op("LDA", "#$64")
    a.op("STA", f"${ZP_DST_LO:02X}")
    a.op("LDA", "#$04")
    a.op("STA", f"${ZP_DST_HI:02X}")
    a.op("LDA", "#$05")
    a.op("STA", f"${ZP_MAX:02X}")
    a.op("LDY", "#$00")
    a.op("JSR", "label:copy_ascii")
    a.op("LDA", f"${RESP_BUF + 2:04X}")  # local port hi
    a.op("PHA")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("JSR", "label:hex_nibble")
    a.op("STA", "$0469")
    a.op("PLA")
    a.op("AND", "#$0F")
    a.op("JSR", "label:hex_nibble")
    a.op("STA", "$046A")
    a.op("LDA", f"${RESP_BUF + 1:04X}")  # local port lo
    a.op("PHA")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("LSR")
    a.op("JSR", "label:hex_nibble")
    a.op("STA", "$046B")
    a.op("PLA")
    a.op("AND", "#$0F")
    a.op("JSR", "label:hex_nibble")
    a.op("STA", "$046C")
    a.op("RTS")

def emit_data(a: Asm) -> None:
    # ------------------------------------------------------------------
    # Text constants
    # ------------------------------------------------------------------
    a.label("screen_template")
    a.text("C64 ULTIMATE II+ DEMO ENGINE", 40)
    a.text("NET IDENT: ", 40)
    a.text("UDP MODE : ", 40)
    a.text("PKT RX: 00   LAST CHUNK: NONE", 40)
    a.text("UCI STAT: ", 40)

    a.label("irq_rti")
    a.op("RTI")

    a.label("txt_port")
    a.asciz("PORT=")
    a.label("txt_local")
    a.asciz("LOCAL")
    a.label("txt_remote")
    a.asciz("REMOTE")
    a.label("txt_timeout")
    a.asciz("UCI TIMEOUT")
    a.label("txt_cmd_failed")
    a.asciz("UCI COMMAND FAILED")
    a.label("txt_enable_uci")
    a.asciz("ENABLE UCI IN F2 MENU")
    a.label("msg_no_uci")
    a.asciz("UCI NOT DETECTED")

def build_prg() -> bytes:
    a = Asm()


    # BASIC header: 10 SYS 2061 ($080D)
    basic_header = bytes([
        0x0B, 0x08, 0x0A, 0x00, 0x9E,
        0x32, 0x30, 0x36, 0x31,
        0x00, 0x00, 0x00,
    ])

    emit_startup(a)
    emit_main_loop(a)
    emit_chunk_handlers(a)
    emit_uci_driver(a)
    emit_fault_handlers(a)
    emit_helpers(a)
    emit_data(a)

    code = a.resolve()
    prg_header = bytes([LOAD_ADDR & 0xFF, (LOAD_ADDR >> 8) & 0xFF])
    return prg_header + basic_header + code


def main() -> None:
    out_dir = "c64"
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "engine.prg")
    data = build_prg()
    with open(out_path, "wb") as f:
        f.write(data)
    print(f"[assemble] Generated UNIFIED binary {out_path} ({len(data)} bytes, load address 0x0801)")


if __name__ == "__main__":
    main()
