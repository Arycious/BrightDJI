# SPDX-License-Identifier: GPL-3.0-or-later
"""Clean-room CEVA-X VLIW DSP assembler, line-reversal packer, simulator & N3 OFDM overlay builder.

Written 100% from scratch for BrightDJI (GPL-3.0-or-later) strictly from the MIT-licensed
hardware & instruction documentation in ``LAP87/OpenDJI`` (``findings/dsp/core.md``,
``isa.md``, ``vector.md``, ``data/ceva-x-instructions.csv``) and ``old-Jerry/sparrow2-research``.
Zero code from AGPL-3.0 repositories.

Key CEVA-X hardware properties handled here:
- 16-bit little-endian cells, 8 cells (16 bytes) per fetch line.
- 16-byte line reversal: ``lmap(m) = (m & ~0xF) | (0xE - (m & 0xF))`` — within each 16-byte
  line, execution starts at cell +0xE and proceeds down to +0x0, while lines advance upward.
- Taken branches cancel lower cells in the same 16-byte line -> branch/halt cells are padded
  into clean 16-byte lines with ``nop`` (``0x3CA0``), avoiding back-to-back 4-cell ``SC.mov`` stalls.
- Dual vector units (``VU0`` + ``VU1``, 8 x 32-bit words each = 64 B per ``vi0..vi11``):
  * ``VA.vmpyxp{8op,conj}`` computes 16 packed int16 complex products per instruction.
  * ``VB.vadd16{8op}`` / ``VB.vsub16{8op}`` compute 32 int16 lanes (16 complex butterflies).
- CPM Data DMA (``0x1C`` ext addr, ``0x20`` int addr, ``0x24`` ctrl|len; ``0x1C000000`` ext->int,
  ``0x5C000000`` int->ext; bit 29 = busy).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import struct
from typing import Sequence

CELL_NOP = 0x3CA0
CELL_HALT = 0x3007
CELL_RET = 0x3C1F

# Verified N3 Sparrow2 memory & DSP overlay layout (volatile RAM only)
N3_HARQRAM_DSP_BASE = 0x73200000
N3_AVATAR_DSP_OVERLAY_EXT = 0x732F0000  # clear above stock 244,800 B BLLK (0x73200000..0x7323BC40)
N3_AVATAR_SHM_HEARTBEAT = 0x73309F00    # clear top of N3 uncontested SHARERAM window
N3_AVATAR_DSP_INT_CODE = 0x02A000       # clear above stock ~0x290E0 program end
N3_AVATAR_DSP_INT_DATA = 0x010000       # clear above live-state hazard words 0x0014..0x0620
N3_AVATAR_DSP_SAFE_SP = 0x07EFFC        # top of 512 KiB internal data memory
N3_AVATAR_HEARTBEAT_MAGIC = 0x41565452  # "AVTR"

REG_MAP_SC: dict[str, int] = {
    **{f"r{i}": i for i in range(8)},
    **{f"g{i}": 8 + i for i in range(8)},
    **{f"modu{i}": 16 + i for i in range(4)},
    "mod4": 22,
    "mod3": 23,
    **{f"s{i}": 24 + i for i in range(4)},
    "mod0": 28,
    "mod1": 29,
    "mod2": 30,
    "sp": 31,
}

VLBF_FIELDS: dict[str, int] = {
    "vps0": 0xC6,
    "vmsn0": 0xAC,
    "vsatmod": 0xC2,
    "vrndx": 0xCA,
    "vrndv": 0x9E,
}

# Verified vps0 complex multiply right-shift table (vector.md section 4)
VPS0_SHIFT_MAP: dict[int, int] = {
    0: 16,
    1: 15,
    2: 15,
    3: 14,
    4: 13,
    5: 12,
    8: 11,
    9: 10,
    10: 9,
    11: 8,
    12: 7,
    13: 6,
    14: 5,
    15: 4,
}


def lmap_byte_offset(offset: int) -> int:
    """Map execution-order halfword byte offset <-> memory-order byte offset (self-inverse)."""
    if offset & 1:
        raise ValueError(f"CEVA-X cell offset must be 2-byte aligned, got {offset:#x}")
    return (offset & ~0xF) | (0xE - (offset & 0xF))


def pack_execution_cells_to_memory(cells: Sequence[int]) -> bytes:
    """Pack execution-order 16-bit cells into 16-byte line-reversed CEVA-X program memory."""
    padded = list(cells)
    while len(padded) % 8 != 0:
        padded.append(CELL_NOP)
    out = bytearray(len(padded) * 2)
    for idx, cell in enumerate(padded):
        exec_byte = idx * 2
        mem_byte = lmap_byte_offset(exec_byte)
        struct.pack_into("<H", out, mem_byte, cell & 0xFFFF)
    return bytes(out)


def unpack_memory_to_execution_cells(blob: bytes) -> list[int]:
    """Unpack line-reversed CEVA-X program memory back into execution-order 16-bit cells."""
    if len(blob) % 16 != 0:
        raise ValueError(f"CEVA-X memory image must be a multiple of 16 bytes, got {len(blob)}")
    ncells = len(blob) // 2
    out = [0] * ncells
    for idx in range(ncells):
        mem_byte = lmap_byte_offset(idx * 2)
        (out[idx],) = struct.unpack_from("<H", blob, mem_byte)
    return out


# ----------------------- Clean-room Instruction Encoders -----------------------


def enc_nop() -> tuple[int, ...]:
    return (CELL_NOP,)


def enc_halt_line(cur_cell_count: int) -> tuple[int, ...]:
    """Emit a safe halt (`0x3007`) isolated in its own 8-cell NOP-padded line."""
    pad_before = (-cur_cell_count) % 8
    return (CELL_NOP,) * pad_before + (CELL_HALT,) + (CELL_NOP,) * 7


def enc_ret_line(cur_cell_count: int) -> tuple[int, ...]:
    """Emit `SQ.ret` (`0x3C1F`) padded to finish its 8-cell line cleanly."""
    rem = 7 - (cur_cell_count % 8)
    return (CELL_RET,) + (CELL_NOP,) * rem


def enc_s_mov_modg(imm16: int) -> tuple[int, ...]:
    """`S.mov #imm16,modg` (0x1B disables scalar store saturation)."""
    return (0x8DE2, imm16 & 0xFFFF)


def enc_sc_mov_imm32(reg: str, imm32: int) -> tuple[int, ...]:
    """`SC.mov #imm32,REG` -> 4 cells: `F80p`, `hi16`, `B3B4|bit11`, `((imm&0x7FF)<<5)|R`."""
    if reg not in REG_MAP_SC:
        raise KeyError(f"Unknown SC register {reg!r}")
    val = imm32 & 0xFFFFFFFF
    p = (val >> 28) & 0xF
    hi16 = (val >> 12) & 0xFFFF
    op = 0xB3B5 if ((val >> 11) & 1) else 0xB3B4
    pay = ((val & 0x7FF) << 5) | REG_MAP_SC[reg]
    return (0xF800 | p, hi16, op, pay)


def enc_s_mov_imm32_a(acc: int, imm32: int, *, unsigned: bool = True) -> tuple[int, ...]:
    """`S.mov{u} #imm32,aN` -> 4 cells (`F8xx`, `hi16`, `8DEC/8DED`, `pay`)."""
    if not 0 <= acc <= 15:
        raise ValueError(f"Accumulator out of range: a{acc}")
    val = imm32 & 0xFFFFFFFF
    p = 0xF800 | ((val >> 27) & 0x1F)
    hi = (val >> 11) & 0xFFFF
    op = 0x8DEC | ((val >> 10) & 1)
    u = 1 if unsigned else 0
    pay = (((val >> 8) & 3) << 14) | (u << 13) | (1 << 12) | (acc << 8) | (val & 0xFF)
    return (p, hi, op, pay)


def enc_ls0_st_dw(acc: int, addr_reg: int, *, post_inc: bool = False) -> tuple[int, ...]:
    """`LS0.st{dw} aY,(rN)[+]` (1-cell form for `a0..a7`, `r0..r7`)."""
    if not (0 <= acc <= 7 and 0 <= addr_reg <= 7):
        raise ValueError("1-cell LS0.st{dw} requires a0..a7 and r0..r7")
    inc = 1 if post_inc else 0
    cell = 0x4800 | (0x40 * inc) | ((addr_reg >> 1) << 4) | ((addr_reg & 1) << 3) | acc
    return (cell,)


def enc_ls0_ld_dw(addr_reg: int, acc: int, *, post_inc: bool = False) -> tuple[int, ...]:
    """`LS0.ld{dw} (rN)[+],aM` (1-cell form for `r0..r7`, `a0..a7`)."""
    if not (0 <= acc <= 7 and 0 <= addr_reg <= 7):
        raise ValueError("1-cell LS0.ld{dw} requires r0..r7 and a0..a7")
    inc = 1 if post_inc else 0
    cell = 0x4200 | (0x40 * inc) | ((addr_reg >> 1) << 4) | ((addr_reg & 1) << 3) | acc
    return (cell,)


def enc_m0_add_sub(a: int, b: int, dst: int, *, add: bool = True) -> tuple[int, ...]:
    """`M0.add` / `M0.sub aA,aB,aD` -> 2 cells (`89E6`, `X`)."""
    for r in (a, b, dst):
        if not 0 <= r <= 15:
            raise ValueError(f"Accumulator out of range: a{r}")
    x = (0x4000 if add else 0x0000) | (dst << 8) | (b << 4) | a
    return (0x89E6, x)


def enc_cpm_out(g_reg: int, r_addr: int) -> tuple[int, ...]:
    """`SC.out{dw,cpm} gN,(rM)` -> write CPM register at address `rM`."""
    if not (0 <= g_reg <= 7 and 0 <= r_addr <= 7):
        raise ValueError("CPM out requires g0..g7 and r0..r7")
    return (0xB3B9, ((g_reg & 7) << 4) | (r_addr & 7))


def enc_cpm_in(r_addr: int, g_reg: int) -> tuple[int, ...]:
    """`SC.in{dw,cpm} (rM),gN` -> read CPM register at address `rM`."""
    if not (0 <= g_reg <= 7 and 0 <= r_addr <= 7):
        raise ValueError("CPM in requires r0..r7 and g0..g7")
    return (0xB3B8, ((g_reg & 7) << 4) | (r_addr & 7))


def enc_vb_vlbf(field_name: str, imm8: int) -> tuple[int, ...]:
    """`VB.vlbf #imm,FIELD` -> `BFF5`, `ff<<8 | imm8`."""
    if field_name not in VLBF_FIELDS:
        raise KeyError(f"Unknown VB.vlbf field {field_name!r}")
    return (0xBFF5, (VLBF_FIELDS[field_name] << 8) | (imm8 & 0xFF))


def enc_vlddw_8dw(r_ptr: int, vi_dst: int, *, mode: str = "plain", ls1: bool = False) -> tuple[int, ...]:
    """`LS0/LS1.vlddw{8dw} (rP)[+|+s0],viK[0]` -> 64-byte dual-vector load."""
    if not (0 <= r_ptr <= 7 and 0 <= vi_dst <= 11):
        raise ValueError("vlddw requires r0..r7 and vi0..vi11")
    mod_bits = {"plain": 0x00, "inc": 0x40, "s0": 0xC0}[mode]
    op = (0xA760 if ls1 else 0x8760) + (vi_dst >> 1)
    pay = 0x4000 | ((vi_dst & 1) << 15) | mod_bits | (r_ptr << 3)
    return (op, pay)


def enc_vstdw_8dw(vi_src: int, r_ptr: int, *, mode: str = "plain") -> tuple[int, ...]:
    """`LS0.vstdw{8dw} viK[0],(rP)[+s0]` -> 64-byte dual-vector store (`K in {0..11}`)."""
    if not (0 <= r_ptr <= 7 and 0 <= vi_src <= 11):
        raise ValueError("vstdw requires vi0..vi11 and r0..r7")
    mod_bits = {"plain": 0x00, "s0": 0xC0}[mode]
    pay = 0x4000 | (((vi_src >> 2) & 1) << 15) | mod_bits | (r_ptr << 3)
    if (vi_src & 3) == 0:
        return (0x87C0 + (vi_src >> 3), pay)
    return (0xC7C0 + (vi_src >> 3), pay, 0x3E00 + (vi_src & 3))


def enc_vb_vaddsub16(vi_a: int, vi_b: int, vi_dst: int, *, sub: bool = False) -> tuple[int, ...]:
    """`VB.vadd16{8op}` / `VB.vsub16{8op} viA[0],viB[0],viD[0]` (32 x int16 lanes = 16 complex)."""
    for v in (vi_a, vi_b, vi_dst):
        if not 0 <= v <= 11:
            raise ValueError("VB.vadd16/vsub16 requires vi0..vi11")
    base = 0xC000 if sub else 0x4000
    pay = base | (vi_b & 3) | (((vi_b >> 2) & 1) << 13) | 0x1C | (vi_a << 5) | (vi_dst << 9)
    if vi_b >= 8:
        return (0xFFE4, pay, 0x3808)
    return (0xBFE4, pay)


def enc_va_vmpyxp_conj(vi_a: int, vi_b: int, vi_dst: int, *, conj: bool = True) -> tuple[int, ...]:
    """`VA.vmpyxp{8op[,conj]} viA[0],viB[0],viD[0]` -> 16 packed int16 complex products."""
    for v in (vi_a, vi_b, vi_dst):
        if not 0 <= v <= 11:
            raise ValueError("VA.vmpyxp requires vi0..vi11")
    cbit = 1 if conj else 0
    return (
        0xD6A8 + (vi_a >> 1),
        ((vi_a & 1) << 15) | (vi_b << 8) | (cbit << 4) | vi_dst,
        0x38E0,
    )


class CevaxProgramBuilder:
    """Clean-room VLIW packet builder enforcing CEVA-X pipeline latency & line-reversal rules."""

    def __init__(self) -> None:
        self.cells: list[int] = []
        self._consecutive_mov32 = 0

    def emit(self, inst_cells: Sequence[int], *, is_mov32: bool = False) -> None:
        if is_mov32:
            if self._consecutive_mov32 >= 4:
                # Avoid the 8 back-to-back 4-cell SC.mov core stall (isa.md section 2)
                self.cells.append(CELL_NOP)
                self._consecutive_mov32 = 0
            self._consecutive_mov32 += 1
        else:
            self._consecutive_mov32 = 0
        # Never split a multi-cell instruction across an unaligned hazard if requested;
        # CEVA-X allows multi-cell across lines, while branches/halts align to full lines.
        self.cells.extend(c & 0xFFFF for c in inst_cells)

    def nops(self, count: int = 1) -> None:
        for _ in range(count):
            self.emit(enc_nop())

    def halt(self) -> None:
        self.cells.extend(enc_halt_line(len(self.cells)))

    def to_memory_bytes(self) -> bytes:
        return pack_execution_cells_to_memory(self.cells)


# ----------------------- Reference CEVA-X Simulator (for pytest) -----------------------


def _s16(v: int) -> int:
    v &= 0xFFFF
    return v - 0x10000 if (v & 0x8000) else v


@dataclass
class CevaxSim:
    """Deterministic functional simulator for our assembled CEVA-X OFDM/MRC DSP kernel."""

    data_mem: bytearray = field(default_factory=lambda: bytearray(512 * 1024))
    ext_mem: dict[int, int] = field(default_factory=dict)  # byte-addressed sparse external bus
    r: list[int] = field(default_factory=lambda: [0] * 8)
    g: list[int] = field(default_factory=lambda: [0] * 8)
    a: list[int] = field(default_factory=lambda: [0] * 16)
    s: list[int] = field(default_factory=lambda: [0] * 4)
    sp: int = N3_AVATAR_DSP_SAFE_SP
    modg: int = 0
    vlbf: dict[str, int] = field(default_factory=lambda: {"vps0": 1, "vsatmod": 0x0F, "vrndx": 0, "vrndv": 0})
    cpm: dict[int, int] = field(default_factory=dict)
    vi: list[bytearray] = field(default_factory=lambda: [bytearray(64) for _ in range(12)])
    halted: bool = False

    def write_ext_bytes(self, addr: int, payload: bytes) -> None:
        for i, b in enumerate(payload):
            self.ext_mem[(addr + i) & 0xFFFFFFFF] = b

    def read_ext_bytes(self, addr: int, size: int) -> bytes:
        return bytes(self.ext_mem.get((addr + i) & 0xFFFFFFFF, 0) for i in range(size))

    def read_ext_u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read_ext_bytes(addr, 4))[0]

    def _set_sc_reg(self, code: int, val: int) -> None:
        val &= 0xFFFFFFFF
        if 0 <= code <= 7:
            self.r[code] = val
        elif 8 <= code <= 15:
            self.g[code - 8] = val
        elif 24 <= code <= 27:
            self.s[code - 24] = val
        elif code == 31:
            self.sp = val

    def _write_u32_mem(self, addr: int, val: int) -> None:
        raw = struct.pack("<I", val & 0xFFFFFFFF)
        if 0 <= addr <= len(self.data_mem) - 4:
            self.data_mem[addr : addr + 4] = raw
        else:
            self.write_ext_bytes(addr, raw)

    def _read_u32_mem(self, addr: int) -> int:
        if 0 <= addr <= len(self.data_mem) - 4:
            return struct.unpack_from("<I", self.data_mem, addr)[0]
        return self.read_ext_u32(addr)

    def _on_cpm_write(self, reg_addr: int, val: int) -> None:
        self.cpm[reg_addr] = val & 0xFFFFFFFF
        if reg_addr == 0x24:
            ext_a = self.cpm.get(0x1C, 0)
            int_a = self.cpm.get(0x20, 0)
            size = val & 0x00FFFFFF
            is_out = bool(val & 0x40000000)
            if is_out:
                chunk = bytes(self.data_mem[int_a : int_a + size])
                self.write_ext_bytes(ext_a, chunk)
            else:
                chunk = self.read_ext_bytes(ext_a, size)
                self.data_mem[int_a : int_a + size] = chunk
            # Clear busy bit 29 after synchronous completion
            self.cpm[0x24] = 0

    def run_memory_image(self, prog_image: bytes, *, max_steps: int = 4096) -> int:
        cells = unpack_memory_to_execution_cells(prog_image)
        pc = 0
        steps = 0
        n = len(cells)
        while pc < n and steps < max_steps:
            steps += 1
            c0 = cells[pc]
            if c0 == CELL_NOP:
                pc += 1
                continue
            if c0 in (CELL_HALT, CELL_RET):
                self.halted = True
                break
            if c0 == 0x8DE2:
                self.modg = cells[pc + 1]
                pc += 2
                continue
            if (c0 & 0xFFE0) == 0xF800 and pc + 3 < n and cells[pc + 2] in (0xB3B4, 0xB3B5):
                p = c0 & 0xF
                hi16 = cells[pc + 1]
                b11 = 1 if cells[pc + 2] == 0xB3B5 else 0
                pay = cells[pc + 3]
                lo11 = (pay >> 5) & 0x7FF
                reg_code = pay & 0x1F
                imm = (p << 28) | (hi16 << 12) | (b11 << 11) | lo11
                self._set_sc_reg(reg_code, imm)
                pc += 4
                continue
            if (c0 & 0xFFE0) == 0xF800 and pc + 3 < n and cells[pc + 2] in (0x8DEC, 0x8DED):
                p5 = c0 & 0x1F
                hi = cells[pc + 1]
                b10 = cells[pc + 2] & 1
                pay = cells[pc + 3]
                b9_8 = (pay >> 14) & 3
                acc = (pay >> 8) & 0xF
                lo8 = pay & 0xFF
                imm = ((p5 << 27) | (hi << 11) | (b10 << 10) | (b9_8 << 8) | lo8) & 0xFFFFFFFF
                self.a[acc] = imm
                pc += 4
                continue
            if (c0 & 0xFF80) in (0x4800, 0x4840):
                inc = bool(c0 & 0x40)
                r_idx = (((c0 >> 4) & 3) << 1) | ((c0 >> 3) & 1)
                acc = c0 & 7
                self._write_u32_mem(self.r[r_idx], self.a[acc])
                if inc:
                    self.r[r_idx] = (self.r[r_idx] + 4) & 0xFFFFFFFF
                pc += 1
                continue
            if (c0 & 0xFF80) in (0x4200, 0x4240):
                inc = bool(c0 & 0x40)
                r_idx = (((c0 >> 4) & 3) << 1) | ((c0 >> 3) & 1)
                acc = c0 & 7
                self.a[acc] = self._read_u32_mem(self.r[r_idx])
                if inc:
                    self.r[r_idx] = (self.r[r_idx] + 4) & 0xFFFFFFFF
                pc += 1
                continue
            if c0 == 0x89E6:
                x = cells[pc + 1]
                is_add = bool(x & 0x4000)
                dst = (x >> 8) & 0xF
                b = (x >> 4) & 0xF
                a = x & 0xF
                self.a[dst] = ((self.a[a] + self.a[b]) if is_add else (self.a[a] - self.a[b])) & 0xFFFFFFFF
                pc += 2
                continue
            if c0 == 0xB3B9:
                pay = cells[pc + 1]
                g_idx = (pay >> 4) & 7
                r_idx = pay & 7
                self._on_cpm_write(self.r[r_idx], self.g[g_idx])
                pc += 2
                continue
            if c0 == 0xB3B8:
                pay = cells[pc + 1]
                g_idx = (pay >> 4) & 7
                r_idx = pay & 7
                self.g[g_idx] = self.cpm.get(self.r[r_idx], 0)
                pc += 2
                continue
            if c0 == 0xBFF5:
                pay = cells[pc + 1]
                ff = (pay >> 8) & 0xFF
                imm = pay & 0xFF
                for k, code in VLBF_FIELDS.items():
                    if code == ff:
                        self.vlbf[k] = imm
                pc += 2
                continue
            if 0x8760 <= c0 <= 0x8765 or 0xA760 <= c0 <= 0xA765:
                base_op = 0xA760 if c0 >= 0xA760 else 0x8760
                pay = cells[pc + 1]
                vi_k = ((c0 - base_op) << 1) | ((pay >> 15) & 1)
                mod = pay & 0xC0
                r_p = (pay >> 3) & 7
                addr = self.r[r_p]
                self.vi[vi_k][:] = self.data_mem[addr : addr + 64]
                if mod == 0x40:
                    self.r[r_p] = (addr + 32) & 0xFFFFFFFF
                elif mod == 0xC0:
                    self.r[r_p] = (addr + self.s[0]) & 0xFFFFFFFF
                pc += 2
                continue
            if c0 in (0x87C0, 0x87C1, 0xC7C0, 0xC7C1):
                pay = cells[pc + 1]
                mod = pay & 0xC0
                r_p = (pay >> 3) & 7
                hi_k = ((c0 & 1) << 3) | (((pay >> 15) & 1) << 2)
                if c0 >= 0xC7C0:
                    lo_k = cells[pc + 2] & 3
                    step = 3
                else:
                    lo_k = 0
                    step = 2
                vi_k = hi_k | lo_k
                addr = self.r[r_p]
                self.data_mem[addr : addr + 64] = self.vi[vi_k]
                if mod == 0xC0:
                    self.r[r_p] = (addr + self.s[0]) & 0xFFFFFFFF
                pc += step
                continue
            if c0 in (0xBFE4, 0xFFE4):
                pay = cells[pc + 1]
                is_sub = (pay & 0xC000) == 0xC000
                b_hi = 8 if c0 == 0xFFE4 else 0
                vi_b = b_hi | (((pay >> 13) & 1) << 2) | (pay & 3)
                vi_a = (pay >> 5) & 0xF
                vi_d = (pay >> 9) & 0xF
                out = bytearray(64)
                for lane in range(32):
                    va = _s16(struct.unpack_from("<H", self.vi[vi_a], lane * 2)[0])
                    vb = _s16(struct.unpack_from("<H", self.vi[vi_b], lane * 2)[0])
                    res = (va - vb) if is_sub else (va + vb)
                    struct.pack_into("<H", out, lane * 2, res & 0xFFFF)
                self.vi[vi_d] = out
                pc += 3 if c0 == 0xFFE4 else 2
                continue
            if 0xD6A8 <= c0 <= 0xD6AD:
                pay = cells[pc + 1]
                vi_a = ((c0 - 0xD6A8) << 1) | ((pay >> 15) & 1)
                vi_b = (pay >> 8) & 0xF
                conj = bool((pay >> 4) & 1)
                vi_d = pay & 0xF
                shift = VPS0_SHIFT_MAP.get(self.vlbf.get("vps0", 1), 15)
                out = bytearray(64)
                for j in range(16):
                    ar = _s16(struct.unpack_from("<H", self.vi[vi_a], j * 4)[0])
                    ai = _s16(struct.unpack_from("<H", self.vi[vi_a], j * 4 + 2)[0])
                    br = _s16(struct.unpack_from("<H", self.vi[vi_b], j * 4)[0])
                    bi = _s16(struct.unpack_from("<H", self.vi[vi_b], j * 4 + 2)[0])
                    if conj:
                        # (ar + i*ai) * (br - i*bi) = (ar*br + ai*bi) + i*(ai*br - ar*bi)
                        rr = (ar * br + ai * bi) >> shift
                        ri = (ai * br - ar * bi) >> shift
                    else:
                        rr = (ar * br - ai * bi) >> shift
                        ri = (ar * bi + ai * br) >> shift
                    struct.pack_into("<HH", out, j * 4, rr & 0xFFFF, ri & 0xFFFF)
                self.vi[vi_d] = out
                pc += 3
                continue
            raise RuntimeError(f"Unhandled CEVA-X cell {c0:#06x} at execution pc={pc}")
        return steps


# ----------------------- N3 Walksnail AR9201 OFDM DSP Kernel -----------------------


def build_avatar_ofdm_dsp_kernel(
    *,
    ext_iq_in: int = 0x73280000,
    ext_eq_out: int = 0x73281000,
    ext_heartbeat: int = N3_AVATAR_SHM_HEARTBEAT,
) -> bytes:
    """Assemble our clean-room N3 CEVA-X Dual-Vector 4-Antenna MRC + Butterfly OFDM kernel.

    Inputs in SHARERAM (`ext_iq_in`, 256 B = 4 antennas x 16 packed Q15 complex subcarriers + weights):
      +0x00: Antenna 0/1 subcarriers (64 B, 16 x complex int16)
      +0x40: Antenna 0/1 MRC channel H* weights (64 B, 16 x complex int16)
      +0x80: Antenna 2/3 subcarriers (64 B, N3 SPI0 inverted pair!)
      +0xC0: Antenna 2/3 MRC channel H* weights (64 B)
      +0x100: Butterfly partner wing + twiddle factors (128 B)
    Outputs in SHARERAM (`ext_eq_out`, 128 B):
      +0x00: 4-antenna MRC-combined Radix-2 sum wing (64 B, 16 complex subcarriers)
      +0x40: 4-antenna MRC-combined Radix-2 diff wing (64 B, 16 complex subcarriers)
    Heartbeat (`ext_heartbeat`, 8 B):
      +0x00: `0x41565452` ("AVTR" magic proving live DSP execution)
      +0x04: `0x00040900` (4R N3 01.00.0900 status word)
    """
    b = CevaxProgramBuilder()
    # 1. Safe scalar + dual-vector setup prologue
    b.emit(enc_s_mov_modg(0x001B))          # disable store saturation
    b.emit(enc_sc_mov_imm32("sp", N3_AVATAR_DSP_SAFE_SP), is_mov32=True)
    b.emit(enc_vb_vlbf("vsatmod", 0x0F))
    b.emit(enc_vb_vlbf("vrndx", 0x00))
    b.emit(enc_vb_vlbf("vrndv", 0x00))
    b.emit(enc_vb_vlbf("vps0", 0x01))       # shift >> 15 (Q15 complex fixed-point)
    b.emit(enc_sc_mov_imm32("s0", 0x0040), is_mov32=True)

    # 2. CPM Data DMA in: 384 bytes from SHARERAM ext_iq_in -> internal data RAM 0x10000
    b.emit(enc_sc_mov_imm32("r0", 0x001C), is_mov32=True)
    b.emit(enc_sc_mov_imm32("g0", ext_iq_in), is_mov32=True)
    b.emit(enc_cpm_out(0, 0))
    b.emit(enc_sc_mov_imm32("r1", 0x0020), is_mov32=True)
    b.emit(enc_sc_mov_imm32("g1", N3_AVATAR_DSP_INT_DATA), is_mov32=True)
    b.emit(enc_cpm_out(1, 1))
    b.emit(enc_sc_mov_imm32("r2", 0x0024), is_mov32=True)
    b.emit(enc_sc_mov_imm32("g2", 0x1C000000 | 384), is_mov32=True)
    b.emit(enc_cpm_out(2, 2))
    b.nops(3)

    # 3. Dual-Vector 4-Antenna Maximal Ratio Combining (SPI1 Ant0/1 + N3-inverted SPI0 Ant2/3)
    b.emit(enc_sc_mov_imm32("r3", N3_AVATAR_DSP_INT_DATA), is_mov32=True)
    b.emit(enc_vlddw_8dw(3, 0, mode="s0"))  # vi0 = Y_spi1 (16 complex)
    b.emit(enc_vlddw_8dw(3, 1, mode="s0"))  # vi1 = H_spi1 (16 complex)
    b.emit(enc_vlddw_8dw(3, 2, mode="s0"))  # vi2 = Y_spi0 (16 complex, N3 Ant 2&3)
    b.emit(enc_vlddw_8dw(3, 3, mode="s0"))  # vi3 = H_spi0 (16 complex)
    b.emit(enc_vlddw_8dw(3, 4, mode="s0"))  # vi4 = Butterfly partner wing B
    b.emit(enc_vlddw_8dw(3, 5, mode="s0"))  # vi5 = Twiddle W
    b.nops(4)  # respect vector load -> VA multiply distance

    # Y_0 * conj(H_0) -> vi6; Y_1 * conj(H_1) -> vi7; W * B -> vi8
    b.emit(enc_va_vmpyxp_conj(0, 1, 6, conj=True))
    b.emit(enc_va_vmpyxp_conj(2, 3, 7, conj=True))
    b.emit(enc_va_vmpyxp_conj(4, 5, 8, conj=False))
    b.nops(4)  # respect VA -> VB pipeline latency

    # Coherent 4R MRC sum: vi9 = vi6 + vi7
    b.emit(enc_vb_vaddsub16(6, 7, 9, sub=False))
    b.nops(2)

    # Radix-2 OFDM butterfly: vi0 = vi9 + vi8 (sum wing), vi4 = vi9 - vi8 (diff wing)
    b.emit(enc_vb_vaddsub16(9, 8, 0, sub=False))
    b.emit(enc_vb_vaddsub16(9, 8, 4, sub=True))
    b.nops(2)

    # Store 128 B equalized output to internal data RAM 0x10400
    out_int = N3_AVATAR_DSP_INT_DATA + 0x400
    b.emit(enc_sc_mov_imm32("r4", out_int), is_mov32=True)
    b.emit(enc_vstdw_8dw(0, 4, mode="s0"))
    b.emit(enc_vstdw_8dw(4, 4, mode="s0"))
    b.nops(2)

    # 4. CPM Data DMA out: 128 B internal 0x10400 -> SHARERAM ext_eq_out
    b.emit(enc_sc_mov_imm32("g0", ext_eq_out), is_mov32=True)
    b.emit(enc_cpm_out(0, 0))
    b.emit(enc_sc_mov_imm32("g1", out_int), is_mov32=True)
    b.emit(enc_cpm_out(1, 1))
    b.emit(enc_sc_mov_imm32("g2", 0x5C000000 | 128), is_mov32=True)
    b.emit(enc_cpm_out(2, 2))
    b.nops(3)

    # 5. Write live "AVTR" heartbeat + 4R N3 status into SHARERAM
    b.emit(enc_sc_mov_imm32("r5", ext_heartbeat), is_mov32=True)
    b.emit(enc_s_mov_imm32_a(0, N3_AVATAR_HEARTBEAT_MAGIC))
    b.emit(enc_s_mov_imm32_a(1, 0x00040900))
    b.nops(1)
    b.emit(enc_ls0_st_dw(0, 5, post_inc=True))
    b.emit(enc_ls0_st_dw(1, 5, post_inc=True))
    b.halt()
    return b.to_memory_bytes()


def write_c_header(out_path: Path, blob: bytes) -> None:
    """Emit a zero-dependency C99 header containing the assembled CEVA-X overlay image."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    hex_rows: list[str] = []
    for off in range(0, len(blob), 16):
        chunk = blob[off : off + 16]
        hex_rows.append("    " + ", ".join(f"0x{b:02x}u" for b in chunk))
    body = (
        "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
        "/* Auto-generated by tools/cevax_asm.py — Clean-room CEVA-X VLIW OFDM/4R-MRC DSP overlay\n"
        " * for DJI Goggles N3 (e3t_zv300, fw 01.00.0900, volatile HARQRAM0 0x732F0000). */\n"
        "#ifndef N3_AVATAR_DSP_OVERLAY_H\n"
        "#define N3_AVATAR_DSP_OVERLAY_H\n\n"
        "#include <stdint.h>\n\n"
        f"#define N3_AVATAR_DSP_OVERLAY_EXT_ADDR 0x{N3_AVATAR_DSP_OVERLAY_EXT:08x}u\n"
        f"#define N3_AVATAR_DSP_HEARTBEAT_ADDR   0x{N3_AVATAR_SHM_HEARTBEAT:08x}u\n"
        f"#define N3_AVATAR_DSP_HEARTBEAT_MAGIC  0x{N3_AVATAR_HEARTBEAT_MAGIC:08x}u\n"
        f"#define N3_AVATAR_DSP_OVERLAY_LEN      {len(blob)}u\n\n"
        "static const uint8_t N3_AVATAR_DSP_OVERLAY_BIN[N3_AVATAR_DSP_OVERLAY_LEN] = {\n"
        + ",\n".join(hex_rows)
        + "\n};\n\n#endif /* N3_AVATAR_DSP_OVERLAY_H */\n"
    )
    out_path.write_text(body, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    img = build_avatar_ofdm_dsp_kernel()
    hdr = root / "device" / "avatar-ofdm" / "dsp" / "n3_avatar_dsp_overlay.h"
    raw_bin = root / "device" / "avatar-ofdm" / "dsp" / "n3_avatar_dsp_overlay.bin"
    write_c_header(hdr, img)
    raw_bin.write_bytes(img)
    print(f"Generated {len(img)} B CEVA-X VLIW overlay -> {hdr} & {raw_bin}")
