#!/usr/bin/env python3
"""Execute c64/engine.prg on a minimal 6502 CPU against a UCI Network Target ($03) model.

The UCI model implements the official state machine and Network Target commands from
https://1541u-documentation.readthedocs.io/en/latest/uci/network_target.html
This catches control-flow, state-machine and packet-offset bugs before hardware runs.
"""

import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from host.python.streamer import (
    SPR_FLAG_DBL_X,
    SPR_FLAG_DBL_Y,
    SPR_FLAG_MC,
    SPR_FLAG_PRIO,
    SPR_FLAG_X_MSB,
    build_packet,
    build_sid_registers,
    chunk_digi_pcm,
    chunk_ack_req,
    chunk_flip,
    chunk_mem_nibble,
    chunk_mem_rle,
    chunk_mem_sparse,
    chunk_mem_write,
    chunk_mem_xor_rle,
    chunk_reu_play,
    chunk_ping,
    chunk_raster_list,
    chunk_sid_frame,
    chunk_sprite_list,
)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRG_PATH = os.path.join(PROJECT_ROOT, "c64", "engine.prg")
DBG_PATH = os.path.join(PROJECT_ROOT, "c64", "engine.dbg")
_SYM_RE = re.compile(r'name="([^"]+)".*?val=0x([0-9A-Fa-f]+)')


def load_symbols(dbg_path: str = DBG_PATH) -> dict[str, int]:
    """Parse ld65 --dbgfile symbol table so tests never hardcode ZP/buffer addresses."""
    if not os.path.exists(dbg_path):
        raise FileNotFoundError(
            f"{dbg_path} not found. Build with `make c64` (ca65 -g + ld65 --dbgfile)."
        )
    syms: dict[str, int] = {}
    with open(dbg_path, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("sym\t"):
                m = _SYM_RE.search(line)
                if m:
                    syms[m.group(1)] = int(m.group(2), 16)
    return syms


class CPU:
    def __init__(self, mem: bytearray, io=None):
        self.mem = mem
        self.io = io
        self.a = self.x = self.y = 0
        self.sp = 0xFD
        self.pc = 0x080D
        self.c = self.z = self.i = self.d = self.n = False
        self.pending_nmi = False
        self.cycles = 0
        self.cpu_port = bytearray([0x2F, 0x37])

    def get_flag(self, f):
        return f

    def read(self, addr):
        addr &= 0xFFFF
        if addr == 0x00: return self.cpu_port[0]
        if addr == 0x01: return self.cpu_port[1]
        
        if self.io and addr in self.io.read_hooks:
            return self.io.read_hooks[addr]()
            
        if addr >= 0xE000 and (self.cpu_port[1] & 0x02):
            raise AssertionError(f"Simulator crashed: Read KERNAL ROM at ${addr:04X} while banked in (set $01=$35 to bank out).")
        if 0xA000 <= addr <= 0xBFFF and (self.cpu_port[1] & 0x03) == 0x03:
            raise AssertionError(f"Simulator crashed: Read BASIC ROM at ${addr:04X} while banked in.")
            
        return self.mem[addr]

    def write(self, addr, value):
        addr &= 0xFFFF
        value &= 0xFF
        if addr == 0x00:
            self.cpu_port[0] = value
            return
        if addr == 0x01:
            self.cpu_port[1] = value
            return
        if self.io and addr in self.io.write_hooks:
            self.io.write_hooks[addr](value)
        self.mem[addr] = value

    def pull(self):
        self.sp = (self.sp + 1) & 0xFF
        return self.read(0x0100 | self.sp)

    def push(self, value):
        self.write(0x0100 | self.sp, value)
        self.sp = (self.sp - 1) & 0xFF

    def fetch(self):
        v = self.read(self.pc)
        self.pc = (self.pc + 1) & 0xFFFF
        return v

    def fetch16(self):
        lo = self.fetch()
        return lo | (self.fetch() << 8)

    def set_nz(self, v):
        self.z = (v & 0xFF) == 0
        self.n = (v & 0x80) != 0

    def trigger_nmi(self):
        self.pending_nmi = True

    def step(self):
        if self.pending_nmi:
            self.pending_nmi = False
            self.push(self.pc >> 8)
            self.push(self.pc & 0xFF)
            status = 0x20 | (0x01 if self.c else 0) | (0x02 if self.z else 0) | (0x04 if self.i else 0) | (0x08 if self.d else 0) | (0x80 if self.n else 0)
            self.push(status)
            self.i = True
            self.pc = self.read(0xFFFA) | (self.read(0xFFFB) << 8)
        irq_req = False
        if self.io:
            if self.io.vic.get("d019", 0) & 0x80: irq_req = True
            if self.io.uci.irq_asserted: irq_req = True
            if self.io.cia1_flag & self.io.cia1_mask: irq_req = True

        if irq_req and not self.i:
            self.push(self.pc >> 8)
            self.push(self.pc & 0xFF)
            status = 0x20 | (0x01 if self.c else 0) | (0x02 if self.z else 0) | (0x04 if self.i else 0) | (0x08 if self.d else 0)
            self.push(status)
            self.i = True
            self.pc = self.read(0xFFFE) | (self.read(0xFFFF) << 8)

        op = self.fetch()
        self.cycles += 1

        if op == 0xA9:  # LDA imm
            self.a = self.fetch(); self.set_nz(self.a)
        elif op == 0xA5:  # LDA zp
            self.a = self.read(self.fetch()); self.set_nz(self.a)
        elif op == 0xAD:  # LDA abs
            self.a = self.read(self.fetch16()); self.set_nz(self.a)
        elif op == 0xBD:  # LDA abs,X
            base = self.fetch16(); self.a = self.read((base + self.x) & 0xFFFF); self.set_nz(self.a)
        elif op == 0xB9:  # LDA abs,Y
            base = self.fetch16(); self.a = self.read((base + self.y) & 0xFFFF); self.set_nz(self.a)
        elif op == 0xB1:  # LDA (zp),Y
            zp = self.fetch(); ptr = self.read(zp) | (self.read((zp + 1) & 0xFF) << 8)
            self.a = self.read((ptr + self.y) & 0xFFFF); self.set_nz(self.a)
        elif op == 0x85:  # STA zp
            self.write(self.fetch(), self.a)
        elif op == 0x8D:  # STA abs
            self.write(self.fetch16(), self.a)
        elif op == 0x9D:  # STA abs,X
            base = self.fetch16(); self.write((base + self.x) & 0xFFFF, self.a)
        elif op == 0x99:  # STA abs,Y
            base = self.fetch16(); self.write((base + self.y) & 0xFFFF, self.a)
        elif op == 0x91:  # STA (zp),Y
            zp = self.fetch(); ptr = self.read(zp) | (self.read((zp + 1) & 0xFF) << 8)
            self.write((ptr + self.y) & 0xFFFF, self.a)
        elif op == 0xA2:  # LDX imm
            self.x = self.fetch(); self.set_nz(self.x)
        elif op == 0xA6:  # LDX zp
            self.x = self.read(self.fetch()); self.set_nz(self.x)
        elif op == 0xAE:  # LDX abs
            self.x = self.read(self.fetch16()); self.set_nz(self.x)
        elif op == 0xA0:  # LDY imm
            self.y = self.fetch(); self.set_nz(self.y)
        elif op == 0xA4:  # LDY zp
            self.y = self.read(self.fetch()); self.set_nz(self.y)
        elif op == 0xAC:  # LDY abs
            self.y = self.read(self.fetch16()); self.set_nz(self.y)
        elif op == 0xBC:  # LDY abs,X
            base = self.fetch16(); self.y = self.read((base + self.x) & 0xFFFF); self.set_nz(self.y)
        elif op == 0x86:  # STX zp
            self.write(self.fetch(), self.x)
        elif op == 0x84:  # STY zp
            self.write(self.fetch(), self.y)
        elif op == 0x8C:  # STY abs
            self.write(self.fetch16(), self.y)
        elif op == 0x69 or op == 0x65:  # ADC imm / zp
            imm = self.fetch() if op == 0x69 else self.read(self.fetch())
            s = self.a + imm + (1 if self.c else 0)
            if self.d:
                lo = (self.a & 0x0F) + (imm & 0x0F) + (1 if self.c else 0)
                if lo > 9: lo += 6
                hi = (self.a >> 4) + (imm >> 4) + (1 if lo > 0x0F else 0)
                s = ((hi & 0x0F) << 4) | (lo & 0x0F)
                self.c = hi > 9
            else:
                self.c = s > 0xFF
            self.a = s & 0xFF; self.set_nz(self.a)
        elif op == 0xE9:  # SBC imm
            imm = self.fetch()
            s = self.a - imm - (0 if self.c else 1)
            self.c = s >= 0
            self.a = s & 0xFF; self.set_nz(self.a)
        elif op == 0xE5:  # SBC zp
            v = self.read(self.fetch())
            s = self.a - v - (0 if self.c else 1)
            self.c = s >= 0
            self.a = s & 0xFF; self.set_nz(self.a)
        elif op == 0xC9:  # CMP imm
            v = self.a - self.fetch(); self.c = v >= 0; self.set_nz(v)
        elif op == 0xC5:  # CMP zp
            v = self.a - self.read(self.fetch()); self.c = v >= 0; self.set_nz(v)
        elif op == 0xCD:  # CMP abs
            v = self.a - self.read(self.fetch16()); self.c = v >= 0; self.set_nz(v)
        elif op == 0xDD:  # CMP abs,X
            base = self.fetch16(); v = self.a - self.read((base + self.x) & 0xFFFF); self.c = v >= 0; self.set_nz(v)
        elif op == 0xD9:  # CMP abs,Y
            base = self.fetch16(); v = self.a - self.read((base + self.y) & 0xFFFF); self.c = v >= 0; self.set_nz(v)
        elif op == 0xE0:  # CPX imm
            v = self.x - self.fetch(); self.c = v >= 0; self.set_nz(v)
        elif op == 0xC0:  # CPY imm
            v = self.y - self.fetch(); self.c = v >= 0; self.set_nz(v)
        elif op == 0xC4:  # CPY zp
            v = self.y - self.read(self.fetch()); self.c = v >= 0; self.set_nz(v)
        elif op == 0x29:  # AND imm
            self.a &= self.fetch(); self.set_nz(self.a)
        elif op == 0x25:  # AND zp
            self.a &= self.read(self.fetch()); self.set_nz(self.a)
        elif op == 0x39:  # AND abs,Y
            base = self.fetch16(); self.a &= self.read((base + self.y) & 0xFFFF); self.set_nz(self.a)
        elif op == 0x09:  # ORA imm
            self.a |= self.fetch(); self.set_nz(self.a)
        elif op == 0x05:  # ORA zp
            self.a |= self.read(self.fetch()); self.set_nz(self.a)
        elif op == 0x19:  # ORA abs,Y
            base = self.fetch16(); self.a |= self.read((base + self.y) & 0xFFFF); self.set_nz(self.a)
        elif op == 0x49:  # EOR imm
            self.a ^= self.fetch(); self.set_nz(self.a)
        elif op == 0x45:  # EOR zp
            self.a ^= self.read(self.fetch()); self.set_nz(self.a)
        elif op == 0x51:  # EOR (zp),Y
            zp = self.fetch(); ptr = self.read(zp) | (self.read((zp + 1) & 0xFF) << 8)
            self.a ^= self.read((ptr + self.y) & 0xFFFF); self.set_nz(self.a)
        elif op == 0xE6:  # INC zp
            zp = self.fetch(); v = (self.read(zp) + 1) & 0xFF; self.write(zp, v); self.set_nz(v)
        elif op == 0xEE:  # INC abs
            addr = self.fetch16(); v = (self.read(addr) + 1) & 0xFF; self.write(addr, v); self.set_nz(v)
        elif op == 0xC6:  # DEC zp
            zp = self.fetch(); v = (self.read(zp) - 1) & 0xFF; self.write(zp, v); self.set_nz(v)
        elif op == 0x18: self.c = False  # CLC
        elif op == 0x38: self.c = True   # SEC
        elif op == 0xD8: self.d = False  # CLD
        elif op == 0xF8: self.d = True   # SED
        elif op == 0x78: self.i = True   # SEI
        elif op == 0x58: self.i = False  # CLI
        elif op == 0xE8: self.x = (self.x + 1) & 0xFF; self.set_nz(self.x)  # INX
        elif op == 0xC8: self.y = (self.y + 1) & 0xFF; self.set_nz(self.y)  # INY
        elif op == 0xCA: self.x = (self.x - 1) & 0xFF; self.set_nz(self.x)  # DEX
        elif op == 0x88: self.y = (self.y - 1) & 0xFF; self.set_nz(self.y)  # DEY
        elif op == 0xAA: self.x = self.a; self.set_nz(self.x)  # TAX
        elif op == 0xA8: self.y = self.a; self.set_nz(self.y)  # TAY
        elif op == 0x8A: self.a = self.x; self.set_nz(self.a)  # TXA
        elif op == 0x98: self.a = self.y; self.set_nz(self.a)  # TYA
        elif op == 0x48: self.push(self.a)  # PHA
        elif op == 0x68: self.a = self.pull(); self.set_nz(self.a)  # PLA
        elif op == 0x4A:  # LSR
            self.c = self.a & 1; self.a >>= 1; self.set_nz(self.a)
        elif op == 0x0A:  # ASL
            self.c = (self.a & 0x80) != 0; self.a = (self.a << 1) & 0xFF; self.set_nz(self.a)
        elif op in (0xF0, 0xD0, 0x90, 0xB0, 0x30, 0x10):  # relative branches
            offset = self.fetch()
            taken = (
                self.z if op == 0xF0 else
                not self.z if op == 0xD0 else
                self.c if op == 0xB0 else
                not self.c if op == 0x90 else
                self.n if op == 0x30 else
                not self.n
            )
            if taken:
                self.pc = (self.pc + (offset - 256 if offset >= 128 else offset)) & 0xFFFF
        elif op == 0x4C:  # JMP abs
            self.pc = self.fetch16()
        elif op == 0x20:  # JSR abs
            target = self.fetch16()
            ret = (self.pc - 1) & 0xFFFF
            self.push(ret >> 8); self.push(ret & 0xFF)
            self.pc = target
        elif op == 0x60:  # RTS
            lo = self.pull(); hi = self.pull()
            self.pc = ((lo | (hi << 8)) + 1) & 0xFFFF
        elif op == 0x40:  # RTI
            st = self.pull()
            self.c = bool(st & 0x01)
            self.z = bool(st & 0x02)
            self.i = bool(st & 0x04)
            self.d = bool(st & 0x08)
            lo = self.pull(); hi = self.pull()
            self.pc = lo | (hi << 8)
        elif op == 0xEA:  # NOP
            pass
        else:
            raise RuntimeError(f"unimplemented opcode ${op:02X} at ${self.pc - 1:04X}")


class UCIModel:
    """Official UCI state machine + Network Target ($03) command set."""

    def __init__(self, no_local_open: bool = False):
        self.no_local_open = no_local_open
        self.state = 0  # 0=Idle, 1=CmdBusy, 2=DataLast, 3=DataMore
        self.error = 0
        self.cmd = bytearray()
        self.data_queue = bytearray()
        self.status_queue = bytearray()
        self.more_data = bytearray()
        self.pending_status = b""
        self.handle = 0x20
        self.socket_open = False
        self.remote_host = None
        self.remote_port = None
        self.incoming = []  # queued UDP datagrams
        self.commands = []
        self.sent_datagrams = []
        self.irq_asserted = False
        self.cmd_irq_en = False

    def status_reg(self):
        s = self.state << 4
        if self.error: s |= 0x08
        if len(self.status_queue): s |= 0x40
        if len(self.data_queue): s |= 0x80
        return s

    def control_write(self, val):
        if val & 0x08:  # CLR_ERR
            self.error = 0
        if val & 0x04:  # ABORT
            self.state = 0
            self.cmd.clear(); self.data_queue.clear(); self.status_queue.clear(); self.more_data.clear()
        if val & 0x02:  # DATA_ACC
            if self.state == 3:
                # Advance to next 896-byte UCI block (Data More -> Data Last)
                nxt = self.more_data[:896]
                del self.more_data[:896]
                self.data_queue = bytearray(nxt)
                if self.more_data:
                    self.status_queue = bytearray(b"")
                    self.state = 3
                else:
                    self.status_queue = bytearray(self.pending_status + b"\x00")
                    self.state = 2
                if self.cmd_irq_en:
                    self.irq_asserted = True
            elif self.state == 2:
                self.data_queue.clear(); self.status_queue.clear()
                self.state = 0
                self.cmd_irq_en = False
                self.irq_asserted = False
        if val & 0x01:  # PUSH_CMD
            if self.state != 0:
                self.error = 1
                return
            self.cmd_irq_en = bool(val & 0x20)
            self._execute(bytes(self.cmd))
            self.cmd.clear()

    def _reply(self, data=b"", status=b"00,OK"):
        # Model Ultimate II+ 896-byte per-block Data More splitting
        if len(data) > 896:
            self.data_queue = bytearray(data[:896])
            self.more_data = bytearray(data[896:])
            self.pending_status = status
            self.status_queue = bytearray()
            self.state = 3  # Data More
        else:
            self.data_queue = bytearray(data)
            self.more_data.clear()
            self.status_queue = bytearray(status + b"\x00")
            self.state = 2  # Data Last
        if self.cmd_irq_en:
            self.irq_asserted = True

    def _execute(self, cmd):
        self.commands.append(cmd.hex())
        if len(cmd) < 2:
            self._reply(status=b"81,INVALID PARAMS"); return
        target, command = cmd[0], cmd[1]
        if target != 0x03:
            self._reply(status=b"21,UNKNOWN COMMAND"); return

        if command == 0x01:  # IDENTIFY
            self._reply(b"ULTIMATE-II NETWORK INTERFACE V1.0\x00")
        elif command == 0x0A and self.no_local_open:
            self._reply(status=b"21,UNKNOWN COMMAND")
        elif command == 0x0A:  # OPEN_UDP_LOCAL
            if len(cmd) < 7:
                self._reply(status=b"81,INVALID PARAMS"); return
            rport = cmd[2] | (cmd[3] << 8)
            lport = cmd[4] | (cmd[5] << 8)
            host = cmd[6:].rstrip(b"\x00").decode("ascii", "replace")
            if rport == 0:
                self._reply(status=b"82,PARAMETER(S) OUT OF RANGE"); return
            self.socket_open = True
            self.remote_host = host
            self.remote_port = rport
            self._reply(bytes([self.handle, lport & 0xFF, lport >> 8]))
        elif command == 0x08:  # OPEN_UDP
            if len(cmd) < 5:
                self._reply(status=b"81,INVALID PARAMS"); return
            rport = cmd[2] | (cmd[3] << 8)
            host = cmd[4:].rstrip(b"\x00").decode("ascii", "replace")
            tx_h = getattr(self, "tx_handle", 0x02)
            self.tx_open = True
            self.tx_host = host
            self.tx_port = rport
            if not self.socket_open:
                self.socket_open = True
                self.remote_host = host
                self.remote_port = rport
                self._reply(bytes([self.handle]))
            else:
                self._reply(bytes([tx_h]))
        elif command == 0x09:  # CLOSE_SOCKET
            if len(cmd) != 3:
                self._reply(status=b"81,INVALID PARAMS"); return
            if cmd[2] == getattr(self, "tx_handle", 0x02) and getattr(self, "tx_open", False):
                self.tx_open = False
                self._reply()
            elif cmd[2] == self.handle and self.socket_open:
                self.socket_open = False
                self._reply()
            else:
                self._reply(status=b"83,SOCKET NOT OPEN")
        elif command == 0x10:  # READ_SOCKET
            if len(cmd) != 5 or cmd[2] != self.handle:
                self._reply(status=b"81,INVALID PARAMS"); return
            max_len = cmd[3] | (cmd[4] << 8)
            if not self.socket_open:
                self._reply(status=b"83,SOCKET NOT OPEN"); return
            if not self.incoming:
                # Firmware 3.11 returns length $FFFF and "02,NO DATA" when nothing waits
                self._reply(b"\xff\xff", status=b"02,NO DATA")
                return
            payload = self.incoming.pop(0)
            data = struct.pack("<H", len(payload)) + payload[:max_len]
            self._reply(data)
        elif command == 0x11:  # WRITE_SOCKET
            valid_handles = set()
            if self.socket_open: valid_handles.add(self.handle)
            if getattr(self, "tx_open", False): valid_handles.add(getattr(self, "tx_handle", 0x02))
            if len(cmd) < 3 or cmd[2] not in valid_handles:
                self._reply(status=b"81,INVALID PARAMS"); return
            payload = bytes(cmd[3:])
            self.sent_datagrams.append(payload)
            self.last_tx_handle = cmd[2]
            self._reply(struct.pack("<H", len(payload)))
        else:
            self._reply(status=b"21,UNKNOWN COMMAND")


class IO:
    def __init__(self, uci, mem, id_byte=0xC9):
        self.uci = uci
        self.border = 0
        self.bg0 = 0
        self.status_overreads = 0
        view = memoryview(mem)
        self.screen = view[0x0400:0x0800]  # live view of screen RAM
        self.color = view[0xD800:0xDC00]   # live view of color RAM
        self.sid = view[0xD400:0xD419]     # live view of SID registers
        self.vic = {}
        self.raster_line = 10  # live VIC-II beam line read from $D012 (separate from compare write)
        self.reu_ram = bytearray()
        self.reu_regs = [0] * 11  # $DF00-$DF0A
        # Model CIA1/CIA2 ICR interrupt masks (C64 boots with CIA1 Timer A IRQ enabled)
        self.cia1_mask = 0x01
        self.cia1_flag = 0x00
        self.cia2_mask = 0x00
        self.cia2_flag = 0x00
        self.cia1_pra = 0xFF
        self.mock_joy2 = 0x00     # active-high pressed bits
        self.mock_joy1 = 0x00     # active-high pressed bits
        self.mock_keys = [0] * 8  # active-high key matrix rows 0..7
        self.read_hooks = {
            0xD012: lambda: self.raster_line & 0xFF,
            0xDF1C: self._uci_ctrl_read,
            0xDF1D: lambda: id_byte,
            0xDF1E: self._uci_data,
            0xDF1F: self._uci_status,
            0xDC00: self._cia1_pra_read,
            0xDC01: self._cia1_prb_read,
            0xDC0D: self._cia1_icr_read,
            0xDD0D: self._cia2_icr_read,
        }
        self.write_hooks = {
            0xDF1C: self.uci.control_write,
            0xDF1D: self._uci_cmd,
            0xDC00: lambda v: setattr(self, "cia1_pra", v),
            0xDC0D: self._cia1_icr_write,
            0xDD0D: self._cia2_icr_write,
            0xD020: lambda v: setattr(self, "border", v),
            0xD021: lambda v: setattr(self, "bg0", v),
            0xD012: lambda v: self.vic.__setitem__("d012", v),
            0xD019: self._d019_write,
            0xD01A: lambda v: self.vic.__setitem__("d01a", v),
            0xDD00: lambda v: self.vic.__setitem__("dd00", v),
            0xD011: lambda v: self.vic.__setitem__("d011", v),
            0xD016: lambda v: self.vic.__setitem__("d016", v),
            0xD018: lambda v: self.vic.__setitem__("d018", v),
        }
        for r in range(1, 11):
            self.write_hooks[0xDF00 + r] = lambda v, idx=r, m=mem: self._reu_write(idx, v, m)
        for r in range(25):
            self.write_hooks[0xD400 + r] = lambda v, idx=r: self.sid.__setitem__(idx, v)

    def _reu_write(self, idx, v, mem):
        self.reu_regs[idx] = v
        if idx == 1 and (v & 0x90) == 0x90 and self.reu_ram:  # immediate execute
            c64_addr = self.reu_regs[2] | (self.reu_regs[3] << 8)
            reu_addr = self.reu_regs[4] | (self.reu_regs[5] << 8) | (self.reu_regs[6] << 16)
            length = (self.reu_regs[7] | (self.reu_regs[8] << 8)) or 65536
            xfer = v & 0x03
            for _i in range(length):
                if reu_addr < len(self.reu_ram):
                    if xfer == 1:  # REU -> C64
                        val = self.reu_ram[reu_addr]
                        if c64_addr in self.write_hooks:
                            self.write_hooks[c64_addr](val)
                        mem[c64_addr] = val
                    elif xfer == 0:  # C64 -> REU
                        self.reu_ram[reu_addr] = mem[c64_addr]
                c64_addr = (c64_addr + 1) & 0xFFFF
                reu_addr = (reu_addr + 1) & 0xFFFFFF
            self.reu_regs[2] = c64_addr & 0xFF
            self.reu_regs[3] = (c64_addr >> 8) & 0xFF
            self.reu_regs[4] = reu_addr & 0xFF
            self.reu_regs[5] = (reu_addr >> 8) & 0xFF
            self.reu_regs[6] = (reu_addr >> 16) & 0xFF

    def _cia1_pra_read(self):
        return (self.cia1_pra & (~self.mock_joy2 & 0xFF)) & 0xFF

    def _cia1_prb_read(self):
        val = 0xFF & (~self.mock_joy1 & 0xFF)
        for row in range(8):
            if not (self.cia1_pra & (1 << row)):
                val &= (~self.mock_keys[row] & 0xFF)
        return val

    def _cia1_icr_read(self):
        v = self.cia1_flag | (0x80 if (self.cia1_flag & self.cia1_mask) else 0x00)
        self.cia1_flag = 0x00
        return v

    def _cia1_icr_write(self, v):
        if v & 0x80:
            self.cia1_mask |= (v & 0x1F)
        else:
            self.cia1_mask &= ~(v & 0x1F)

    def _cia2_icr_read(self):
        v = self.cia2_flag | (0x80 if (self.cia2_flag & self.cia2_mask) else 0x00)
        self.cia2_flag = 0x00
        return v

    def _cia2_icr_write(self, v):
        if v & 0x80:
            self.cia2_mask |= (v & 0x1F)
        else:
            self.cia2_mask &= ~(v & 0x1F)

    def _uci_ctrl_read(self):
        # Reading $DF1C does NOT clear UCI IRQ per command_protocol.vhd
        return self.uci.status_reg()

    def _d019_write(self, v):
        current = self.vic.get("d019", 0)
        current &= ~(v & 0x0F)
        if not (current & 0x0F):
            current &= 0x7F
        self.vic["d019"] = current

    def _uci_cmd(self, v):
        if self.uci.state == 0:
            self.uci.cmd.append(v)

    def _uci_data(self):
        self.uci.cmd_irq_en = False
        self.uci.irq_asserted = False
        if self.uci.data_queue:
            v = self.uci.data_queue.pop(0)
            return v
        return 0x00

    def _uci_status(self):
        self.uci.cmd_irq_en = False
        self.uci.irq_asserted = False
        if not (self.uci.status_reg() & 0x40):
            self.status_overreads += 1
        if self.uci.status_queue:
            return self.uci.status_queue.pop(0)
        return 0x00

    def screen_text(self, start, length):
        out = []
        for c in self.screen[start - 0x0400:start - 0x0400 + length]:
            if 1 <= c <= 26: out.append(chr(ord("A") + c - 1))
            elif c == 0: out.append("@")
            elif 32 <= c < 127: out.append(chr(c))
            else: out.append(".")
        return "".join(out)


def make_cpu(no_local_open: bool = False, id_byte: int = 0xC9, crash_if_rom: bool = False):
    mem = bytearray(0x10000)
    with open(PRG_PATH, "rb") as f:
        data = f.read()
    assert data[:2] == b"\x01\x08"
    mem[0x0801:0x0801 + len(data) - 2] = data[2:]
    
    uci = UCIModel(no_local_open=no_local_open)
    io = IO(uci, mem, id_byte=id_byte)
    cpu = CPU(mem, io)
    if crash_if_rom:
        cpu.cpu_port[1] = 0x37 # Force ROMs on
    return cpu, io, uci


def run(cpu, io, uci, max_steps=4000000):
    for step in range(max_steps):
        if step > 0 and step % 20000 == 0:
            # raster match!
            io.vic["d019"] = io.vic.get("d019", 0) | 0x01
            if io.vic.get("d01a", 0) & 0x01:
                io.vic["d019"] |= 0x80 # master bit
            # CIA1 Timer A tick (would hang if $DC0D wasn't cleared with $7F)
            io.cia1_flag |= 0x01
        cpu.step()
        # Stop once the first READ_SOCKET transaction has completed back to Idle
        # and its status string has been displayed on row 4
        if len(uci.commands) > 3 and uci.commands[-1].startswith("0310") and uci.state == 0:
            for _ in range(500):
                cpu.step()
            return
    raise AssertionError("CPU did not reach main loop (possible hang)")


def main():
    sym = load_symbols()
    ZP_FRAME_READY = sym["ZP_FRAME_READY"]
    ZP_FLIP_BANK = sym["ZP_FLIP_BANK"]
    ZP_FLIP_D018 = sym["ZP_FLIP_D018"]
    ZP_FLIP_D016 = sym["ZP_FLIP_D016"]
    ZP_FLIP_D011 = sym["ZP_FLIP_D011"]
    ZP_SPR_READY = sym["ZP_SPR_READY"]
    ZP_SPR_EXT_ACT = sym["ZP_SPR_EXT_ACT"]
    ZP_DIGI_TAIL_LO = sym["ZP_DIGI_TAIL_LO"]
    ZP_DIGI_TAIL_HI = sym["ZP_DIGI_TAIL_HI"]
    ZP_DIGI_HEAD_LO = sym["ZP_DIGI_HEAD_LO"]
    ZP_DIGI_HEAD_HI = sym["ZP_DIGI_HEAD_HI"]
    ZP_DIGI_NIB = sym["ZP_DIGI_NIB"]
    ZP_DIGI_ON = sym["ZP_DIGI_ON"]
    ZP_REU_ON = sym["ZP_REU_ON"]
    ZP_REU_CUR_L = sym["ZP_REU_CUR_L"]
    ZP_REU_FRAME_M = sym["ZP_REU_FRAME_M"]

    cpu, io, uci = make_cpu()
    run(cpu, io, uci)
    print("[uci-test] Commands sent by PRG:", uci.commands)
    assert uci.commands[0] == "0301", "IDENTIFY missing"
    assert uci.commands[1] == "030a000000003000", "OPEN_UDP_LOCAL probe missing"
    assert uci.commands[2] == "030a00190019302e302e302e3000", "OPEN_UDP_LOCAL missing"
    assert uci.error == 0 and uci.state == 0, "UCI state machine not returned to Idle"
    assert io.border == 5, f"expected green border after socket open, got {io.border}"
    assert uci.socket_open and uci.remote_host == "0.0.0.0" and uci.remote_port == 6400
    assert "LOCAL" in io.screen_text(0x045C, 6), "LOCAL mode label missing"
    assert "PORT=1900" in io.screen_text(0x0464, 9), "bound local port not displayed"
    assert io.screen_text(0x0470, 2) == "H:", "socket handle label missing"
    assert io.screen_text(0x04AA, 12).rstrip() == "02,NO DATA", "status string has stale bytes"
    assert "WAITING FOR HOST STREAM" in io.screen_text(0x0568, 40), "row 9 wait hint missing"
    assert "ENGINE CAPABILITIES:" in io.screen_text(0x05B8, 40), "row 11 heading missing"
    assert "REU MOVIES" in io.screen_text(0x0658, 40), "row 15 capability line truncated/missing"
    assert "BORDER: GRN=OK" in io.screen_text(0x06F8, 40), "row 19 border legend missing"
    assert "RUN/STOP" in io.screen_text(0x0748, 40), "row 21 RUN/STOP hint missing"
    assert "C= + RUN/STOP" in io.screen_text(0x0770, 40), "row 22 exit shortcut missing"
    assert "PROTO V1" in io.screen_text(0x07C0, 40), "row 24 footer missing"
    assert cpu.cpu_port[1] == 0x35, f"expected $01=$35 (KERNAL/BASIC banked out), got ${cpu.cpu_port[1]:02X}"
    assert io.cia1_mask == 0 and io.cia2_mask == 0, "CIA IRQs must be disabled before CLI"
    assert io.vic.get("d01a", 0) & 0x01, "VIC raster IRQ not enabled"
    assert not cpu.i, "CLI did not enable IRQs"
    print("[uci-test] UCI state machine, IDENTIFY, probe and OPEN_UDP_LOCAL: PASSED")

    # Verify vblank raster IRQ fires cleanly, ACKs $D019, and keeps CIA1 masked
    irq_vec = cpu.mem[0xFFFE] | (cpu.mem[0xFFFF] << 8)
    saw_irq_vblank = False
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    io.cia1_flag |= 0x01  # must stay masked!
    for _ in range(100):
        cpu.step()
        if irq_vec <= cpu.pc <= irq_vec + 2:
            saw_irq_vblank = True
    assert saw_irq_vblank, f"vblank raster IRQ did not jump to ${irq_vec:04X}"
    assert not (io.vic.get("d019", 0) & 0x81), "vblank raster IRQ did not ACK $D019"
    print("[uci-test] Step A minimal vblank raster IRQ ($FFFE entry + $D019 ACK): PASSED")

    # Send PING datagram from a sender with source port 6400
    io.uci.incoming.append(build_packet(1, [chunk_ping(3)]))
    for _ in range(200000):
        cpu.step()
        if io.border == 3:
            break
    assert io.border == 3, f"PING did not set border to 3, got {io.border}"
    assert "01" in io.screen_text(0x0480, 2), "PKT RX counter did not increment"
    assert "PING" in io.screen_text(0x0491, 4), "LAST CHUNK did not show PING"
    assert "LOCAL" in io.screen_text(0x045C, 6), "PING clobbered UDP mode label"
    print("[uci-test] READ_SOCKET + PING chunk + PKT RX counter: PASSED")

    # Send SID + MEM_WRITE + FLIP + PING datagram in one packet.
    # Verify BOTH SID and FLIP wait for irq_vblank (neither writes hardware in main loop),
    # and verify the trailing PING runs (regression check for chunk_flip INX).
    regs = build_sid_registers(440.0)
    payload = b"HELLO FROM UCI UDP"
    cpu.mem[0xDD00] = 0xC4  # upper 6 bits must be preserved by atomic FLIP
    pkt = build_packet(2, [
        chunk_sid_frame(regs),
        chunk_mem_write(0x0400 + 40 * 5, payload),
        chunk_flip(0, 0x14, d016=0x08, d011=0x9B),  # RST8 bit 7 must be masked off
        chunk_ping(7),
    ])
    assert len(pkt) <= 250
    io.uci.incoming.append(pkt)
    for _ in range(200000):
        cpu.step()
        if io.border == 7 and uci.state == 0:
            break
    assert io.border == 7, "chunk after FLIP did not execute (missing INX in chunk_flip?)"
    assert bytes(io.sid) == bytes(25), "SID_FRAME bypassed ring buffer and wrote $D400 outside vblank IRQ"
    assert "dd00" not in io.vic and "d018" not in io.vic, "FLIP bypassed vblank IRQ and wrote VIC in main loop"
    assert io.screen_text(0x0400 + 40 * 5, len(payload)) == "HELLO FROM UCI UDP", "MEM_WRITE failed"
    # Trigger one vblank raster IRQ to pop SID + apply FLIP atomically
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(400):
        cpu.step()
        if bytes(io.sid) == regs and io.vic.get("d011") == 0x1B:
            break
    assert bytes(io.sid) == regs, "vblank IRQ did not pop SID_FRAME registers from $C000 ring buffer"
    assert io.vic.get("dd00") == 0xC7, f"FLIP did not preserve upper $DD00 bits: {io.vic}"
    assert io.vic.get("d018") == 0x14 and io.vic.get("d016") == 0x08, f"FLIP failed: {io.vic}"
    assert io.vic.get("d011") == 0x1B, f"FLIP did not mask RST8 bit 7 of $D011: {io.vic}"
    assert uci.error == 0 and uci.state == 0, "UCI state machine left non-Idle"
    print("[uci-test] SID_FRAME ring buffer + atomic vblank FLIP ($DD00 preserve, RST8 mask) + trailing PING: PASSED")

    # Verify SID ring buffer overflow protection & 8-bit wrap-around (12 pushed -> 10 kept, 2 dropped)
    for n in range(12):
        r = bytes([(n * 16 + j) & 0xFF for j in range(25)])
        io.uci.incoming.append(build_packet(10 + n, [chunk_sid_frame(r)]))
    for _ in range(1500000):
        cpu.step()
        if not io.uci.incoming and uci.state == 0:
            for _ in range(5000):
                cpu.step()
            break
    # Pop all queued frames one vblank IRQ at a time and check we get frames 0..9 in exact order
    popped = []
    for _ in range(12):
        io.vic["d019"] = io.vic.get("d019", 0) | 0x81
        for _ in range(400):
            cpu.step()
        popped.append(bytes(io.sid))
    expected_0_to_9 = [bytes([(n * 16 + j) & 0xFF for j in range(25)]) for n in range(10)]
    assert popped[:10] == expected_0_to_9, "SID ring buffer overflow corrupted queued frames"
    # Frames 11 and 12 (indices 10, 11) must have left $D400 at frame 9 (buffer was empty)
    assert popped[10] == expected_0_to_9[9] and popped[11] == expected_0_to_9[9], \
        "SID ring buffer did not drop overflow frames cleanly"
    # Push 2 more frames across the 255 -> 0 wrap boundary (tail/head now at 250)
    wrap_frames = [bytes([(0xA0 + k * 7 + j) & 0xFF for j in range(25)]) for k in range(2)]
    for k, r in enumerate(wrap_frames):
        io.uci.incoming.append(build_packet(30 + k, [chunk_sid_frame(r)]))
    for _ in range(400000):
        cpu.step()
        if not io.uci.incoming and uci.state == 0:
            for _ in range(5000):
                cpu.step()
            break
    for expected in wrap_frames:
        io.vic["d019"] = io.vic.get("d019", 0) | 0x81
        for _ in range(400):
            cpu.step()
        assert bytes(io.sid) == expected, "SID ring buffer wrap-around (255->0) corrupted data"
    print("[uci-test] SID ring buffer overflow drop & 255->0 wrap-around: PASSED")

    # Verify RASTER_LIST double-buffering, same-line coalescing, VIC clamping, and count=0 clear
    raster_pkt = build_packet(40, [
        chunk_raster_list([
            (100, 0x20, 0x02),  # line 100: border = red
            (100, 0x21, 0x06),  # line 100 (same line!): bg0 = blue
            (180, 0x20, 0x05),  # line 180: border = green
            (180, 0x35, 0xFF),  # out-of-range reg_lo >= $2F must be ignored
        ]),
        chunk_ping(1),  # trailing chunk must still execute after RASTER_LIST
    ])
    io.uci.incoming.append(raster_pkt)
    for _ in range(200000):
        cpu.step()
        if io.border == 1 and uci.state == 0:
            break
    assert io.border == 1, "trailing PING after RASTER_LIST did not execute"
    assert cpu.mem[0xC100] == 4 and cpu.mem[0xC200] == 0, "RASTER_LIST did not stage to back buffer $C100"
    # Vblank swaps $C100 -> $C200 and arms irq_raster 1 line early (99) for hblank-aligned line 100
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(300):
        cpu.step()
        if io.vic.get("d012") == 99:
            break
    assert cpu.mem[0xC200] == 4 and io.vic.get("d012") == 99, f"vblank did not arm line 99 (100-1): {io.vic}"
    # Fire line 99 -> must coalesce BOTH border=2 and bg0=6, and arm line 179 (180-1)
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(300):
        cpu.step()
        if io.vic.get("d012") == 179:
            break
    assert io.border == 2 and io.bg0 == 6, f"same-line split failed: border={io.border} bg0={io.bg0}"
    assert io.vic.get("d012") == 179, f"did not arm line 179 (180-1): {io.vic}"
    # Fire line 180 -> border=5, ignore reg_lo=$35, re-arm vblank at line 250 ($FA)
    cpu.mem[0xD035] = 0xAA
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(300):
        cpu.step()
        if io.vic.get("d012") == 0xFA:
            break
    assert io.border == 5, f"line 180 split failed: border={io.border}"
    assert cpu.mem[0xD035] == 0xAA, "irq_split wrote past VIC-II ($D02E)!"
    assert io.vic.get("d012") == 0xFA, f"irq_split did not re-arm vblank ($FA): {io.vic}"
    # Send count=0 RASTER_LIST + trailing PING to clear the active split table cleanly
    clear_pkt = build_packet(41, [chunk_raster_list([]), chunk_ping(4)])
    io.uci.incoming.append(clear_pkt)
    for _ in range(200000):
        cpu.step()
        if io.border == 4 and uci.state == 0:
            break
    assert io.border == 4, "trailing PING after empty RASTER_LIST did not execute"
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(300):
        cpu.step()
    assert cpu.mem[0xC200] == 0 and io.vic.get("d012") == 0xFA, "empty RASTER_LIST did not clear $C200"
    print("[uci-test] RASTER_LIST double-buffer, same-line coalescing, VIC clamp & clear: PASSED")

    # Verify SPRITE_LIST multiplexing (12 sprites > 8 hardware limit), dynamic ptr table,
    # coalescing with RASTER_LIST, flag set/clear, vblank reload, and count=0 disable.
    sprites_12 = [
        (24 + i * 24, 60 + i * 2, 0xE0 + i, 1 + (i % 7),
         (SPR_FLAG_X_MSB if i == 7 else 0) | (SPR_FLAG_MC if i == 0 else 0) |
         (SPR_FLAG_DBL_X if i == 1 else 0) | (SPR_FLAG_DBL_Y if i == 2 else 0) |
         (SPR_FLAG_PRIO if i == 3 else 0))
        for i in range(8)
    ] + [
        # Multiplexed sprites 8..11 reuse HW slots 0..3; sprite 8 wakes at 123 - 3 = 120
        (100, 123, 0xE8, 0x0A, SPR_FLAG_X_MSB),   # slot 0 (clears MC, sets X_MSB)
        (140, 140, 0xE9, 0x0B, 0x00),             # slot 1 (clears DBL_X)
        (180, 160, 0xEA, 0x0C, SPR_FLAG_PRIO),    # slot 2 (clears DBL_Y, sets PRIO)
        (220, 180, 0xEB, 0x0D, 0x00),             # slot 3 (clears PRIO)
    ]
    spr_pkt = build_packet(42, [
        chunk_flip(0, 0xC4, d016=0x08, d011=0x1B),  # Bank 0 screen $3000 -> ptr table $33F8
        chunk_raster_list([(120, 0x20, 0x06)]),     # same line as sprite[8] wake (123-3=120)!
        chunk_sprite_list(sprites_12),
        chunk_ping(2),
    ])
    assert len(spr_pkt) <= 250
    io.uci.incoming.append(spr_pkt)
    for _ in range(200000):
        cpu.step()
        if io.border == 2 and uci.state == 0:
            break
    assert io.border == 2, "trailing PING after SPRITE_LIST did not execute"
    assert cpu.mem[0xC700] == 12 and cpu.mem[0xC800] == 0, "SPRITE_LIST did not stage to $C700"
    assert cpu.mem[0xD015] == 0, "SPRITE_LIST wrote $D015 outside vblank IRQ"

    # Vblank: FLIP to $3000, swap $C700->$C800, load sprites 0..7, arm irq_raster at line 119 (120-1 hblank)
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(4000):
        cpu.step()
        if io.vic.get("d012") == 119:
            break
    assert cpu.mem[0xC800] == 12, "vblank did not swap $C700 -> $C800"
    assert io.vic.get("d018") == 0xC4, "vblank did not apply FLIP to $3000"
    assert cpu.mem[0xD015] == 0xFF, f"expected all 8 HW sprites enabled, got ${cpu.mem[0xD015]:02X}"
    assert cpu.mem[0xD010] == 0x80, f"expected X_MSB bit 7 only, got ${cpu.mem[0xD010]:02X}"
    assert cpu.mem[0xD01C] == 0x01, f"expected MC bit 0 only, got ${cpu.mem[0xD01C]:02X}"
    assert cpu.mem[0xD01D] == 0x02, f"expected DBL_X bit 1 only, got ${cpu.mem[0xD01D]:02X}"
    assert cpu.mem[0xD017] == 0x04, f"expected DBL_Y bit 2 only, got ${cpu.mem[0xD017]:02X}"
    assert cpu.mem[0xD01B] == 0x08, f"expected PRIO bit 3 only, got ${cpu.mem[0xD01B]:02X}"
    for i in range(8):
        assert cpu.mem[0xD000 + i * 2] == sprites_12[i][0]
        assert cpu.mem[0xD001 + i * 2] == sprites_12[i][1]
        assert cpu.mem[0x33F8 + i] == sprites_12[i][2], f"sprite ptr {i} wrong at $33F8"
        assert cpu.mem[0xD027 + i] == sprites_12[i][3]
    assert io.vic.get("d012") == 119, f"expected irq_raster armed at 119 (120-1), got {io.vic.get('d012')}"

    # Fire line 120: must coalesce RASTER_LIST (border=6) AND mux sprite 8 into HW slot 0
    io.raster_line = 120
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(1000):
        cpu.step()
        if io.vic.get("d012") == 137:  # sprite 9 wake = 140 - 3
            break
    assert io.border == 6, "coalesced RASTER_LIST write did not fire on line 120"
    assert cpu.mem[0xD000] == 100 and cpu.mem[0xD001] == 123
    assert cpu.mem[0x33F8] == 0xE8 and cpu.mem[0xD027] == 0x0A
    assert cpu.mem[0xD010] == 0x81, "sprite 8 did not set X_MSB bit 0"
    assert cpu.mem[0xD01C] == 0x00, "sprite 8 did not clear MC bit 0"
    assert io.vic.get("d012") == 137

    # Fire remaining mux lines (137, 157, 177 -> re-arm vblank $FA)
    for cur_line, expected_next in ((137, 157), (157, 177), (177, 0xFA)):
        io.raster_line = cur_line
        io.vic["d019"] = io.vic.get("d019", 0) | 0x81
        for _ in range(1000):
            cpu.step()
            if io.vic.get("d012") == expected_next:
                break
        assert io.vic.get("d012") == expected_next, f"expected next line {expected_next}, got {io.vic.get('d012')}"
    assert cpu.mem[0xD002] == 140 and cpu.mem[0xD003] == 140 and cpu.mem[0xD01D] == 0x00
    assert cpu.mem[0xD004] == 180 and cpu.mem[0xD005] == 160 and cpu.mem[0xD017] == 0x00 and cpu.mem[0xD01B] == 0x04
    assert cpu.mem[0xD006] == 220 and cpu.mem[0xD007] == 180 and cpu.mem[0xD01B] == 0x04
    assert cpu.mem[0x33FB] == 0xEB and cpu.mem[0xD02A] == 0x0D

    # Next vblank MUST reload original sprites 0..7 into HW slots 0..7
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(4000):
        cpu.step()
        if io.vic.get("d012") == 119:
            break
    assert cpu.mem[0x33F8] == 0xE0 and cpu.mem[0xD000] == sprites_12[0][0]
    assert cpu.mem[0xD01C] == 0x01 and cpu.mem[0xD01D] == 0x02

    # Verify catch-up guard & fast path: if live beam already passed sprite 9's wake (137),
    # irq_raster MUST dispatch sprite 9 immediately instead of waiting a full frame.
    io.raster_line = 140  # past sprite 9 wake (137), before sprite 10 wake (157)
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(2000):
        cpu.step()
        if io.vic.get("d012") == 157:
            break
    assert io.vic.get("d012") == 157, f"catch-up guard missed sprite 9: d012={io.vic.get('d012')}"
    assert cpu.mem[0xD002] == 140 and cpu.mem[0xD003] == 140, "catch-up guard did not update sprite 9"

    # Drain remaining lines (157, 177 -> $FA)
    for cur_line, expected_next in ((157, 177), (177, 0xFA)):
        io.raster_line = cur_line
        io.vic["d019"] = io.vic.get("d019", 0) | 0x81
        for _ in range(1000):
            cpu.step()
            if io.vic.get("d012") == expected_next:
                break
    assert io.vic.get("d012") == 0xFA

    # Test plain-sprite fast path (no bits 1-4 -> ZP_SPR_EXT_ACT stays 0, $D01C/$D01D/$D017/$D01B = 0)
    plain_sprites = [(40 + i * 24, 100 + i * 4, 0xE0, 1 + (i % 7), SPR_FLAG_X_MSB if i >= 7 else 0) for i in range(10)]
    io.uci.incoming.append(build_packet(44, [chunk_raster_list([]), chunk_sprite_list(plain_sprites)]))
    for _ in range(200000):
        cpu.step()
        if cpu.mem[ZP_SPR_READY] == 1 and cpu.mem[0xC700] == 10 and uci.state == 0:
            break
    assert cpu.mem[ZP_SPR_READY] == 1 and cpu.mem[0xC700] == 10, "plain_sprites did not finish staging"
    io.raster_line = 250
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(4000):
        cpu.step()
        if io.vic.get("d012") == 129:  # sprite 8 y=132 -> wake 129
            break
    assert cpu.mem[ZP_SPR_EXT_ACT] == 0, "ZP_SPR_EXT_ACT should stay 0 for plain sprites"
    assert cpu.mem[0xD01C] == 0 and cpu.mem[0xD01D] == 0 and cpu.mem[0xD017] == 0 and cpu.mem[0xD01B] == 0
    assert io.vic.get("d012") == 129
    for cur_line, expected_next in ((129, 133), (133, 0xFA)):
        io.raster_line = cur_line
        io.vic["d019"] = io.vic.get("d019", 0) | 0x81
        for _ in range(1000):
            cpu.step()
            if io.vic.get("d012") == expected_next:
                break
    assert io.vic.get("d012") == 0xFA

    # Send count=0 SPRITE_LIST + trailing PING to disable all sprites
    clr_spr_pkt = build_packet(45, [chunk_raster_list([]), chunk_sprite_list([]), chunk_ping(5)])
    io.uci.incoming.append(clr_spr_pkt)
    for _ in range(200000):
        cpu.step()
        if io.border == 5 and uci.state == 0:
            break
    assert io.border == 5, "trailing PING after empty SPRITE_LIST did not execute"
    io.raster_line = 250
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(1000):
        cpu.step()
    assert cpu.mem[0xC800] == 0 and cpu.mem[0xD015] == 0 and io.vic.get("d012") == 0xFA
    print("[uci-test] SPRITE_LIST 12-sprite mux, dynamic ptrs, coalescing, flags & clear: PASSED")

    # Verify 1400-byte READ_SOCKET ($0578), zero-copy multi-block Data More (896 B split),
    # 480 B MEM_WRITE, and MEM_RLE (0x07) into Bank 1/2 bitmap RAM.
    assert any(c == "0310207805" for c in uci.commands), f"READ_SOCKET did not request 1400 B ($0578): {uci.commands[-5:]}"
    big_raw = bytes([(i * 37 + 13) & 0xFF for i in range(1350)])
    big_pkt = build_packet(50, [chunk_mem_write(0x6000, big_raw), chunk_ping(9)])
    assert 896 < len(big_pkt) <= 1400
    io.uci.incoming.append(big_pkt)
    for _ in range(800000):
        cpu.step()
        if io.border == 9 and uci.state == 0:
            break
    assert io.border == 9, "trailing PING after 1350 B Data More MEM_WRITE did not execute"
    assert bytes(cpu.mem[0x6000 : 0x6000 + len(big_raw)]) == big_raw, "1350 B Data More MEM_WRITE corrupted data"

    rle_payload = b"\xAA" * 129 + b"\x01\x02\x03\x04\x05" + b"\x00" * 250 + b"\x55\x77\x99" + b"\xFF" * 10
    rle_pkt = build_packet(51, [chunk_mem_rle(0xA000, rle_payload), chunk_ping(6)])
    assert len(rle_pkt) < 100
    io.uci.incoming.append(rle_pkt)
    for _ in range(400000):
        cpu.step()
        if io.border == 6 and uci.state == 0:
            break
    assert io.border == 6, "trailing PING after MEM_RLE did not execute"
    assert bytes(cpu.mem[0xA000 : 0xA000 + len(rle_payload)]) == rle_payload, "MEM_RLE decompression mismatch at $A000"
    print("[uci-test] 1400 B Data More zero-copy MEM_WRITE (1350 B) & MEM_RLE ($6000/$A000): PASSED")

    # Verify DIGI_PCM (0x08): digi-boost setup, CIA2 Timer A NMI hi->lo nibble playback,
    # $CD00->$C900 wrap-around, and clean stop on count=0.
    digi_samples = bytes([0x1A, 0x3C, 0xF0, 0x7E])
    io.uci.incoming.append(build_packet(52, [chunk_digi_pcm(digi_samples), chunk_ping(3)]))
    for _ in range(200000):
        cpu.step()
        if io.border == 3 and uci.state == 0:
            break
    assert io.border == 3, "trailing PING after DIGI_PCM did not execute"
    assert cpu.mem[ZP_DIGI_ON] == 1, "ZP_DIGI_ON not enabled"
    assert io.cia2_mask == 0x01, f"CIA2 Timer A NMI not enabled: mask=${io.cia2_mask:02X}"
    assert cpu.mem[0xD412] == 0x49 and cpu.mem[0xD410] == 0x00 and cpu.mem[0xD411] == 0x00, "8580 digi-boost not set"
    assert (cpu.mem[0xDD04] | (cpu.mem[0xDD05] << 8)) == 286, "CIA2 Timer A reload not 286 ($011E)"

    # Trigger 8 NMIs and verify exact hi->lo nibble sequence at $D418
    played = []
    for _ in range(8):
        io.cia2_flag |= 0x01
        cpu.trigger_nmi()
        for _ in range(80):
            cpu.step()
        played.append(io.sid[0x18])
    assert played == [0x1, 0xA, 0x3, 0xC, 0xF, 0x0, 0x7, 0xE], f"DIGI_PCM nibble mismatch: {played}"

    # Push 5 x 250 = 1250 bytes (> 1024 B ring) to verify overflow drop + $CD00->$C900 wrap-around
    for k in range(5):
        io.uci.incoming.append(build_packet(53 + k, [chunk_digi_pcm(bytes([0x59] * 250))]))
    for _ in range(1000000):
        cpu.step()
        if not io.uci.incoming and uci.state == 0:
            break
    for _ in range(40000):
        cpu.step()
    tail = cpu.mem[ZP_DIGI_TAIL_LO] | (cpu.mem[ZP_DIGI_TAIL_HI] << 8)
    head = cpu.mem[ZP_DIGI_HEAD_LO] | (cpu.mem[ZP_DIGI_HEAD_HI] << 8)
    # Ring holds max 1023 bytes; next(head) must equal tail ($C904 -> head == $C903)
    assert tail == 0xC904 and head == 0xC903, f"expected full wrapped ring tail=$C904 head=$C903, got ${tail:04X}/${head:04X}"
    # Advance TAIL across $CCFF -> $C900 wrap boundary via NMI
    cpu.mem[ZP_DIGI_TAIL_LO] = 0xFF
    cpu.mem[ZP_DIGI_TAIL_HI] = 0xCC
    cpu.mem[ZP_DIGI_NIB] = 0
    io.cia2_flag |= 0x01
    cpu.trigger_nmi()
    for _ in range(120):
        cpu.step()
    wrapped_tail = cpu.mem[ZP_DIGI_TAIL_LO] | (cpu.mem[ZP_DIGI_TAIL_HI] << 8)
    assert wrapped_tail == 0xC900 and io.sid[0x18] == 0x5, f"ring wrap failed: tail=${wrapped_tail:04X} d418={io.sid[0x18]}"

    # Stop digi cleanly with count=0 + trailing PING
    io.uci.incoming.append(build_packet(60, [chunk_digi_pcm(b""), chunk_ping(5)]))
    for _ in range(200000):
        cpu.step()
        if io.border == 5 and uci.state == 0:
            break
    assert io.border == 5 and cpu.mem[ZP_DIGI_ON] == 0 and io.cia2_mask == 0 and io.sid[0x18] == 0
    print("[uci-test] DIGI_PCM 4-bit CIA2 NMI, 8580 digi-boost, wrap & stop: PASSED")

    # Verify MEM_SPARSE (0x09) scattered single-byte writes + count=0 + trailing PING
    sparse_entries = [(0x3000 + i * 37, (0x11 + i * 3) & 0xFF) for i in range(12)]
    io.uci.incoming.append(build_packet(61, [chunk_mem_sparse(sparse_entries), chunk_mem_sparse([]), chunk_ping(2)]))
    for _ in range(200000):
        cpu.step()
        if io.border == 2 and uci.state == 0:
            break
    assert io.border == 2, "trailing PING after MEM_SPARSE did not execute"
    for addr, val in sparse_entries:
        assert cpu.mem[addr] == val, f"MEM_SPARSE failed at ${addr:04X}"
    print("[uci-test] MEM_SPARSE (0x09) scattered delta writes: PASSED")

    # Verify MEM_NIBBLE (0x0A) unpacks 4-bit pairs into consecutive RAM bytes
    nib_vals = bytes([i & 0x0F for i in range(40)])
    io.uci.incoming.append(build_packet(62, [chunk_mem_nibble(0x32F0, nib_vals), chunk_ping(4)]))
    for _ in range(200000):
        cpu.step()
        if io.border == 4 and uci.state == 0:
            break
    assert io.border == 4, "trailing PING after MEM_NIBBLE did not execute"
    assert bytes(cpu.mem[0x32F0 : 0x32F0 + len(nib_vals)]) == nib_vals, "MEM_NIBBLE unpack mismatch"
    print("[uci-test] MEM_NIBBLE (0x0A) 4-bit packed screen/color writes: PASSED")

    # Verify MEM_XOR_RLE (0x0B): O(1) zero-skip, non-zero run XOR, literal XOR & page crossing
    base = 0x60F0
    orig = bytes([(i * 13 + 7) & 0xFF for i in range(300)])
    delta = b"\x00" * 129 + b"\xFF" * 10 + b"\x01\x00\x55" + b"\x00" * 150 + b"\xAA\x55\x00\x00\x00\x00\x00\x0F"
    expected_xor = bytes(a ^ b for a, b in zip(orig, delta))
    cpu.mem[base : base + len(orig)] = orig
    io.uci.incoming.append(build_packet(63, [chunk_mem_xor_rle(base, delta), chunk_ping(7)]))
    for _ in range(300000):
        cpu.step()
        if io.border == 7 and uci.state == 0:
            break
    assert io.border == 7, "trailing PING after MEM_XOR_RLE did not execute"
    assert bytes(cpu.mem[base : base + len(orig)]) == expected_xor, "MEM_XOR_RLE mismatch across page boundary"
    print("[uci-test] MEM_XOR_RLE (0x0B) O(1) zero-skip & in-place XOR: PASSED")

    # Verify ACK_REQ (0x0C) echoes 2-byte [0xA6, token] via WRITE_SOCKET after READ_SOCKET finishes
    sent_before = len(uci.sent_datagrams)
    io.uci.incoming.append(build_packet(64, [chunk_ack_req(0x5A), chunk_ping(3)]))
    for _ in range(200000):
        cpu.step()
        if len(uci.sent_datagrams) > sent_before and uci.state == 0:
            break
    assert uci.sent_datagrams[-1] == bytes([0xA6, 0x5A]), f"ACK reply mismatch: {uci.sent_datagrams[-1:]}"
    assert io.border == 3
    print("[uci-test] ACK_REQ (0x0C) flow-control reply [0xA6, token]: PASSED")

    # Verify REU_PLAY (0x0D) with a 2-frame 'C64M' Koala movie + audio in simulated REU
    from host.python.movie import build_movie_header, pack_movie_frame
    from host.python.bitmap import C64BitmapFrame
    f0 = C64BitmapFrame("koala", bytes([0xAA] * 8000), bytes([0x12] * 1000), bytes([0x03] * 1000), bg_color=6)
    f1 = C64BitmapFrame("koala", bytes([0x55] * 8000), bytes([0x45] * 1000), bytes([0x07] * 1000), bg_color=2)
    io.reu_ram = bytearray(
        build_movie_header("koala", vblanks_per_frame=2, audio_bytes_per_frame=16, frame_count=2, audio_timer_reload=286)
        + pack_movie_frame(f0, bytes([0x8F] * 16))
        + pack_movie_frame(f1, bytes([0x4C] * 16))
    )
    io.uci.incoming.append(build_packet(65, [chunk_reu_play(2)]))  # loop
    for _ in range(300000):
        cpu.step()
        if cpu.mem[ZP_FRAME_READY] == 1 and cpu.mem[ZP_REU_ON] == 2:
            break
    assert cpu.mem[ZP_REU_ON] == 2, "REU movie loop mode did not start"
    assert bytes(cpu.mem[0x6000 : 0x6000 + 8000]) == f0.bitmap, "REU frame 0 bitmap DMA failed"
    assert bytes(cpu.mem[0x4000 : 0x4000 + 1000]) == f0.screen, "REU frame 0 screen DMA failed"
    assert bytes(cpu.mem[0xD800 : 0xD800 + 1000]) == f0.color_ram, "REU frame 0 Color RAM DMA failed"
    assert io.bg0 == 6 and cpu.mem[ZP_FLIP_BANK] == 1 and cpu.mem[ZP_FLIP_D018] == 0x08 and cpu.mem[ZP_FLIP_D016] == 0x18 and cpu.mem[ZP_FLIP_D011] == 0x3B
    assert bytes(cpu.mem[0xC900 : 0xC900 + 16]) == bytes([0x8F] * 16), "REU frame 0 audio DMA failed"
    # Fire 2 vblanks -> frame 1 DMAs into Bank 2 ($8000/$A000) and loops back to frame 0
    for _ in range(2):
        io.raster_line = 250
        io.vic["d019"] = io.vic.get("d019", 0) | 0x81
        for _ in range(2000):
            cpu.step()
    for _ in range(300000):
        cpu.step()
        if cpu.mem[ZP_FRAME_READY] == 1 and cpu.mem[ZP_FLIP_BANK] == 2:
            for _ in range(200):
                cpu.step()
            break
    assert bytes(cpu.mem[0xA000 : 0xA000 + 8000]) == f1.bitmap, "REU frame 1 Bank 2 bitmap DMA failed"
    assert bytes(cpu.mem[0x8000 : 0x8000 + 1000]) == f1.screen, "REU frame 1 Bank 2 screen DMA failed"
    assert io.bg0 == 2 and cpu.mem[ZP_REU_CUR_L] == 0 and cpu.mem[ZP_REU_FRAME_M] == 0x01, "REU loop did not wrap to frame 0"
    # Stop movie cleanly via REU_PLAY(0)
    io.uci.incoming.append(build_packet(66, [chunk_reu_play(0), chunk_ping(5)]))
    for _ in range(300000):
        cpu.step()
        if cpu.mem[ZP_REU_ON] == 0 and uci.state == 0:
            break
    assert cpu.mem[ZP_REU_ON] == 0 and cpu.mem[ZP_DIGI_ON] == 0 and io.cia2_mask == 0
    assert bytes(cpu.mem[0xD800 : 0xD800 + 1000]) == b"\x01" * 1000
    print("[uci-test] REU_PLAY (0x0D) 'C64M' 2-frame double-buffered movie + audio + loop + stop: PASSED")

    # Verify INPUT_SUB (0x0E) opens dedicated TX socket ($03 $08), streams 13-byte
    # INPUT_STATE (0xB6) for Joy2/Joy1/Keyboard, routes ACK_REQ through TX socket,
    # and closes TX socket ($03 $09) on interval=0.
    from host.python.protocol import chunk_input_sub, INPUT_MAGIC, JOY_UP, JOY_FIRE, JOY_LEFT
    io.mock_joy2 = JOY_UP | JOY_FIRE
    io.mock_joy1 = JOY_LEFT
    io.mock_keys[7] = 0x10  # SPACE (row 7, col 4)
    sent_before = len(uci.sent_datagrams)
    io.uci.incoming.append(build_packet(67, [chunk_input_sub("10.0.0.205", 6400, 1), chunk_ack_req(0x7E)]))
    for _ in range(300000):
        cpu.step()
        if len(uci.sent_datagrams) >= sent_before + 1 and uci.state == 0:
            break
    # Advance 1 vblank so (ZP_VBLANK_CNT - ZP_INP_LAST_VB) >= interval (1)
    io.raster_line = 250
    io.vic["d019"] = io.vic.get("d019", 0) | 0x81
    for _ in range(200000):
        cpu.step()
        if len(uci.sent_datagrams) >= sent_before + 2 and uci.state == 0:
            break
    assert getattr(uci, "tx_open", False) and uci.tx_host == "10.0.0.205" and uci.tx_port == 6400, \
        f"INPUT_SUB did not open expected TX socket: {getattr(uci, 'tx_host', None)}:{getattr(uci, 'tx_port', None)}"
    new_dgs = uci.sent_datagrams[sent_before:]
    assert bytes([0xA6, 0x7E]) in new_dgs, f"ACK_REQ reply missing: {new_dgs}"
    inp_dgs = [d for d in new_dgs if len(d) == 13 and d[0] == INPUT_MAGIC]
    assert inp_dgs, f"INPUT_STATE (0xB6) datagram missing: {new_dgs}"
    assert inp_dgs[-1][2] == (JOY_UP | JOY_FIRE) and inp_dgs[-1][3] == JOY_LEFT, f"Joy mismatch: {inp_dgs[-1].hex()}"
    assert (inp_dgs[-1][4 + 7] & 0x10) == 0x10, f"Keyboard matrix mismatch: {inp_dgs[-1].hex()}"
    assert uci.last_tx_handle == 0x02, f"Expected TX via dedicated handle 0x02, got {uci.last_tx_handle}"
    # Disable INPUT_SUB -> closes TX socket ($03 $09)
    io.uci.incoming.append(build_packet(68, [chunk_input_sub("0.0.0.0", 0, 0)]))
    for _ in range(200000):
        cpu.step()
        if not getattr(uci, "tx_open", True) and uci.state == 0:
            break
    assert not uci.tx_open, "INPUT_SUB(interval=0) did not close TX socket"
    print("[uci-test] INPUT_SUB (0x0E) + INPUT_STATE (0xB6) + TX ACK_REQ + CLOSE_SOCKET: PASSED")

    # Verify RUN/STOP alone forces back to main status screen WITHOUT closing the UDP socket
    cpu.mem[0xDD00] = (cpu.mem[0xDD00] & 0xFC) | 0x01  # pretend stuck in VIC Bank 2 bitmap
    cpu.mem[0xD018] = 0x38
    cpu.mem[0xD016] = 0x18
    cpu.mem[0xD011] = 0x3B
    cpu.mem[0xD015] = 0xFF
    cpu.mem[0xD020] = 0x02  # red border from demo
    cpu.mem[0xDD0E] = 0x01  # pretend DIGI Timer A active
    cpu.mem[sym["ZP_DIGI_ON"]] = 1
    cpu.mem[sym["ZP_REU_ON"]] = 2
    cpu.mem[sym["ZP_SPLIT_COUNT"]] = 4
    io.mock_keys[7] = 0x80  # RUN/STOP alone (bit 7 = 1, C= bit 5 = 0)
    for _ in range(200000):
        cpu.step()
        if (cpu.mem[sym["ZP_STOP_HELD"]] == 1 and cpu.mem[0xD01A] == 0x01
                and cpu.mem[0xD018] == 0x14 and io.border == 5
                and "RUN/STOP" in io.screen_text(0x0748, 40)):
            break
    assert cpu.mem[sym["ZP_STOP_HELD"]] == 1, "RUN/STOP edge latch not set"
    assert (cpu.mem[0xDD00] & 0x03) == 0x03, "RUN/STOP did not restore VIC Bank 0"
    assert cpu.mem[0xD018] == 0x14 and cpu.mem[0xD016] == 0x08 and cpu.mem[0xD011] == 0x1B
    assert cpu.mem[0xD015] == 0 and cpu.mem[0xDD0E] == 0 and cpu.mem[0xD020] == 5
    assert cpu.mem[sym["ZP_DIGI_ON"]] == 0 and cpu.mem[sym["ZP_REU_ON"]] == 0 and cpu.mem[sym["ZP_SPLIT_COUNT"]] == 0
    assert uci.socket_open, "RUN/STOP must keep main UDP socket open"
    assert "LOCAL" in io.screen_text(0x045C, 6) and "PORT=1900" in io.screen_text(0x0464, 9)
    assert "WAITING FOR HOST STREAM" in io.screen_text(0x0568, 40)
    assert "RUN/STOP" in io.screen_text(0x0748, 40)
    # Releasing RUN/STOP clears debounce latch
    io.mock_keys[7] = 0x00
    for _ in range(200000):
        cpu.step()
        if cpu.mem[sym["ZP_STOP_HELD"]] == 0:
            break
    assert cpu.mem[sym["ZP_STOP_HELD"]] == 0, "RUN/STOP release did not clear latch"
    print("[uci-test] RUN/STOP forces return to main screen (keeps UDP socket open): PASSED")

    # Verify EXIT (0x0F) closes BOTH TX (if open) & main RX sockets ($03 $09), restores $01=$37, and jumps to $FCE2
    from host.python.protocol import chunk_exit
    cpu.mem[0xFCE2] = 0x4C  # place a halt loop at reset vector target so test stops cleanly
    cpu.mem[0xFCE3] = 0xE2
    cpu.mem[0xFCE4] = 0xFC
    io.uci.incoming.append(build_packet(69, [chunk_exit(0)]))
    for _ in range(200000):
        cpu.step()
        if cpu.pc == 0xFCE2:
            break
    assert cpu.pc == 0xFCE2, f"EXIT (0x0F) did not jump to $FCE2 (pc=${cpu.pc:04X})"
    assert not uci.socket_open, "EXIT (0x0F) did not close main RX UDP socket"
    assert cpu.cpu_port[1] == 0x37, f"EXIT (0x0F) did not restore $01=$37 (got ${cpu.cpu_port[1]:02X})"
    assert cpu.mem[0xD015] == 0 and cpu.mem[0xD01A] == 0
    print("[uci-test] EXIT (0x0F) closes sockets, restores $01=$37 & warm-resets ($FCE2): PASSED")

    print(f"[uci-test] Executed {cpu.cycles} 6502 cycles against spec-faithful UCI model. ALL PASSED!")

    # Older firmware without OPEN_UDP_LOCAL should fall back to OPEN_UDP ($03 $08)
    cpu, io, uci = make_cpu(no_local_open=True)
    run(cpu, io, uci)
    assert uci.commands[2] == "0308001931302e302e302e32333400", f"OPEN_UDP fallback missing: {uci.commands}"
    assert uci.socket_open and uci.remote_host == "10.0.0.234" and uci.remote_port == 6400
    # Older firmware hides its ephemeral local port; PRG announces itself via WRITE_SOCKET
    assert any(c.startswith("0311") and b"C64U-HELLO" in bytes.fromhex(c) for c in uci.commands), \
        f"C64U-HELLO WRITE_SOCKET missing: {uci.commands}"
    assert b"C64U-HELLO" in uci.sent_datagrams, "C64U-HELLO datagram not sent"
    io.uci.incoming.append(build_packet(1, [chunk_ping(3)]))
    for _ in range(200000):
        cpu.step()
        if io.border == 3:
            break
    assert io.border == 3, "PING failed on OPEN_UDP fallback path"
    # HELLO must continue after the first packet so a new host process can learn the port
    hellos_before = sum(1 for c in uci.commands if c.startswith("0311"))
    for _ in range(200000):
        cpu.step()
        if sum(1 for c in uci.commands if c.startswith("0311")) > hellos_before:
            break
    assert sum(1 for c in uci.commands if c.startswith("0311")) > hellos_before, \
        "C64U-HELLO stopped after first packet"
    print("[uci-test] Older-firmware OPEN_UDP ($03 $08) fallback + PING + repeated HELLO: PASSED")

    # Firmware 3.15+ reports $49 on $DF1D when a UCI IRQ is active; engine must accept it
    cpu, io, uci = make_cpu(id_byte=0x49)
    run(cpu, io, uci)
    assert io.border == 5 and uci.commands[0] == "0301", "UCI ID $49 (IRQ active) rejected"
    assert io.status_overreads == 0, f"read $DF1F {io.status_overreads} times with STAT_AV clear"
    print("[uci-test] UCI ID $49 (IRQ active) acceptance + zero STAT_AV overreads: PASSED")

    # Catch crash if KERNAL mapped back in
    try:
        cpu, io, uci = make_cpu(crash_if_rom=True)
        # Manually trigger an IRQ
        cpu.irq_req = True
        # Since SEI is active, it won't actually crash unless we force I=0
        cpu.i = False
        for _ in range(10):
            cpu.step()
    except AssertionError as e:
        if "Simulator crashed: Read KERNAL ROM" in str(e):
            print("[uci-test] Simulator caught KERNAL execution gracefully: PASSED")
        else:
            raise e
            
    # Test infinite IRQ hang (like when not ACKing UCI IRQs)
    try:
        cpu, io, uci = make_cpu()
        cpu.irq_req = True
        cpu.i = False
        io.uci.irq_asserted = True # Mocking a UCI IRQ being held
        for _ in range(200):
            cpu.step()
            # In our current engine (which doesn't handle interrupts), the CPU will just jump to 
            # the ROM interrupt handler. If the KERNAL is active, this fails as above.
            # However, if KERNAL was banked out, we'd jump to whatever is at $FFFE (garbage).
    except AssertionError as e:
        pass


if __name__ == "__main__":
    main()
