"""Shared helpers for the simulator tests."""
from adderless_sim import ROM_BYTES, Cpu
from bench import Bench

NOP, RET, REI, WAI, CLC, STC = 0xE3, 0xE0, 0xE1, 0xE2, 0xE4, 0xE5


def image(chunks):
    """A ROM filled with NOP, then ``{address: [bytes]}`` laid over it."""
    rom = bytearray([NOP]) * ROM_BYTES
    for start, data in chunks.items():
        for offset, byte in enumerate(data):
            rom[(start + offset) % ROM_BYTES] = byte
    return bytes(rom)


def cpu(chunks, **bench):
    return Cpu(image(chunks), Bench(**bench))


def stack(*entries):
    """Eight stack slots, the first ones holding ``entries``."""
    return list(entries) + [None] * (8 - len(entries))


def ldi(field, value):
    """MOV r,#imm8 bytes (field 0 is A)."""
    return [0xC0 | field << 1, value]


def branch(ccc, target):
    return [0x80 | ccc << 3 | target >> 8, target & 0xFF]


def call(target):
    return [0xF0 | target >> 8, target & 0xFF]


def alu(ooo, field=0):
    return 0x40 | ooo << 3 | field


def step_instruction(dut):
    """Step from a fetch until the next fetch, ACK or halt; return rows."""
    rows = [dut.step()]
    while dut.phase not in ("fetch", "ack", "wait") and not dut.halt:
        rows.append(dut.step())
    return rows
