"""Bench for the CPU tests (issue #66): clock, ROM, peripheral, interrupt
controller, bus monitor and the one place that observes CPU state.

One `await bench.cycle()` runs one clock period (T = 100 ns, DR-0003's
10 MHz column) and returns a Snapshot of that cycle: the state it started
with, the byte its closing edge consumes, and the pins late in the cycle.

Timing inside a cycle, from the rising edge that opens it:
  1 ns    external drivers from the previous cycle release
  12.5 ns ACK must already be high (T/8); the controller withdraws irq
  25 ns   irq takes the level the test asked for (bench.irq)
  50 ns   falling edge; an incoming external driver turns on
  75 ns   sample (3T/4): data, strobe and select
  99 ns   the same pins must not have moved
  100 ns  rising edge

The directed suite samples ownership and capture. With ADDERLESS_ROUTED
it observes the routed pins. Its architectural probes wait for the clock
tree and clock-to-Q delays. The next cycle's pin events are scheduled
from the actual clock edge, including time already spent reading state.

Mapped view (issue #81).  With ADDERLESS_STATE_MAP set, u_cpu.u_core is
the synthesized core and this module is the adaptation layer: the
architectural registers are groups of library flip-flops named in the
state map, a register write is a load (every flop's D forced to its own
Q, the written ones to the new bit, one clock edge, then released: the
cell models' state cannot be written through VPI), and the one-hot
state register is decoded through the map.  Every bench await flushes a
pending load before anything else happens.  test_cpu.py is the same
file for both views.
"""

import json
import os
from dataclasses import dataclass

import cocotb
from cocotb.handle import Force, Release
from cocotb.triggers import First, ReadOnly, Timer, ValueChange
from cocotb.types import LogicArray

NOP = 0xE3
ROM_SIZE = 2048
# Observe the routed state after clock-to-Q and before the T/8 ACK sample.
POST_EDGE_NS = 8

# adderless_core's state encoding; keep the two lists together.
(FETCH, OPND, JUMP, OUT, IN, RET, REI2, REI3, WAIT, ACK, VEC,
 HALT) = range(12)


@dataclass
class Snapshot:
    n: int            # cycle number since reset, from 1
    state: int
    pc: int
    byte: object      # ROM byte consumed at the closing edge, or None
    a: int
    z: int
    c: int
    ie: int
    halt: int
    stack: dict       # valid entries only: {index: return address}
    strobe: int
    select: int
    ack: int
    owner: object     # "cpu", "per<n>", "irqc", "spare" or None
    bus: object       # int, or None when nobody drives


def owner_name(bit):
    if bit == 0:
        return "cpu"
    if bit <= 8:
        return f"per{bit - 1}"
    return "irqc" if bit == 9 else "spare"


def ones(value):
    return bin(value).count("1")


class Monitor:
    """Watches every change of the driver enables, strobe and select,
    including changes between clock edges."""

    def __init__(self, dut):
        self.dut = dut
        self.enabled = True
        self.violations = []
        self.select_changes = []   # (time ns, value)

    async def run(self):
        d = self.dut
        while True:
            await First(ValueChange(d.drv_en), ValueChange(d.strobe),
                        ValueChange(d.select))
            await ReadOnly()
            if not self.enabled:
                continue
            now = cocotb.utils.get_sim_time(unit="ns")
            drv, strobe, select = (int(d.drv_en.value), int(d.strobe.value),
                                   int(d.select.value))
            if ones(drv) > 1:
                self.violations.append(
                    f"{now} ns: two bus drivers enabled ({drv:#05x})")
            if ones(strobe) > 1:
                self.violations.append(f"{now} ns: strobe {strobe:#04x}")
            if ones(select) > 1:
                self.violations.append(f"{now} ns: select {select:#04x}")
            if not self.select_changes or self.select_changes[-1][1] != select:
                self.select_changes.append((now, select))


class Reg:
    """One architectural register of the mapped core: `bits` flop
    handles, LSB first.  A write is queued for the next load."""

    def __init__(self, bench, flops):
        self.bench = bench
        self.flops = flops

    @property
    def value(self):
        if self.bench.pending:
            bits = [self.bench.pending.get(i, None) for i in self.flops]
            if any(b is not None for b in bits):
                known = [str(self.bench.flops[i][self.bench.q_pin[i]].value)
                         for i in self.flops]
                return LogicArray("".join(
                    b if b is not None else k
                    for b, k in zip(bits, known))[::-1])
        return LogicArray("".join(
            str(self.bench.flops[i][self.bench.q_pin[i]].value)
            for i in self.flops)[::-1])

    @value.setter
    def value(self, value):
        if isinstance(value, LogicArray):
            text = str(value)
        elif isinstance(value, int):
            text = format(value, f"0{len(self.flops)}b")
        else:
            text = str(value)
        for i, flop in enumerate(self.flops):
            self.bench.pending[flop] = text[len(text) - 1 - i]


class Stack:
    def __init__(self, bench, entries):
        self.entries = entries

    def __getitem__(self, index):
        return self.entries[index]


class Bench:
    def __init__(self, dut):
        self.routed = os.environ.get("ADDERLESS_ROUTED") == "1"
        if self.routed:
            dut = dut.klt_sdf_dut.bench
        self.dut = dut
        self.core = dut.u_cpu.u_core
        if self.routed:
            self.core = self.core.scalar
        self.pending = {}
        state_map = os.environ.get("ADDERLESS_STATE_MAP")
        if state_map:
            self._map_registers(json.load(open(state_map)))
        self._rom = None
        self.monitor = Monitor(dut)
        self.monitor.enabled = not self.routed
        cocotb.start_soon(self.monitor.run())

    def _map_registers(self, state_map):
        core = self.core
        self.flops = [core[f["inst"]] for f in state_map["flops"]]
        self.q_pin = {i: f["q_pin"] for i, f in enumerate(state_map["flops"])}
        self.d_pin = {i: f["d_pin"] for i, f in enumerate(state_map["flops"])}
        for name, bits in state_map["registers"].items():
            setattr(self, "_" + name, Reg(self, bits))
        self._stack = Stack(self, [Reg(self, bits)
                                   for bits in state_map["stack"]])
        bits = state_map["state"]["bits"]
        self.state_bits = [bits[k] for k in sorted(bits, key=int)]             if isinstance(bits, dict) else list(bits)     # rtl state -> flop
        self.state_one_hot = state_map["state"]["one_hot"]
        self.state_decode = {flop: n for n, flop in
                             enumerate(self.state_bits)}
        self.core = self

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self, "_" + name)

    def __getitem__(self, name):
        return self._stack if name == "stack" else getattr(self, "_" + name)

    async def _flush(self):
        """Apply pending register writes with one load edge, holding
        every other flop (RTL view: nothing to do)."""
        if not self.pending:
            return
        d = self.dut
        clk_was = int(d.clk.value)
        for i, flop in enumerate(self.flops):
            bit = self.pending.get(i)
            value = Force(bit if bit is not None else
                          flop[self.q_pin[i]].value)
            flop[self.d_pin[i]].value = value
        if self.routed and clk_was:
            await self._until(50)
        else:
            await Timer(1, unit="ns")
        d.clk.value = 0
        await Timer(50 if self.routed else 1, unit="ns")
        d.clk.value = 1
        if self.routed:
            self.edge_ps = cocotb.utils.get_sim_time(unit="ps")
        await Timer(POST_EDGE_NS if self.routed else 1, unit="ns")
        for i, flop in enumerate(self.flops):
            flop[self.d_pin[i]].value = Release()
        self.pending = {}
        if not clk_was:
            if self.routed:
                await self._until(50)
            d.clk.value = 0
        await Timer(1, unit="ns")

    # -- setup -------------------------------------------------------------

    def load(self, image):
        """image: {start address: bytes}; everything else is NOP."""
        rom = [NOP] * ROM_SIZE
        used = set()
        for start, data in image.items():
            for offset, byte in enumerate(data):
                addr = (start + offset) % ROM_SIZE
                assert addr not in used, f"ROM overlap at {addr:#05x}"
                used.add(addr)
                rom[addr] = byte
        for addr, byte in enumerate(rom):
            if self._rom is None or self._rom[addr] != byte:
                self.dut.rom[addr].value = byte
        self._rom = rom

    async def reset(self, image=None, scrub=True):
        """Load `image`, hold reset over a clock edge and release it at the
        start of cycle 1.  R0-R6 have no reset, so `scrub` returns them to
        unknown: a value left by an earlier program cannot be read back."""
        d = self.dut
        if self.routed:
            self.monitor.enabled = False
        if image is not None or self._rom is None:
            self.load(image or {})
        d.rst_n.value = 0
        d.clk.value = 0
        d.irq.value = 0
        d.per_oe.value = 0
        d.per_do.value = 0
        d.irqc_oe.value = 0
        d.irqc_do.value = 0
        d.spare_oe.value = 0
        d.spare_do.value = 0
        await Timer(20, unit="ns")
        if scrub:
            for i in range(7):
                getattr(self.core, f"r{i}").value = LogicArray("X" * 8)
            await self._flush()
        d.clk.value = 1
        await Timer(20, unit="ns")
        d.clk.value = 0
        await Timer(20, unit="ns")
        d.clk.value = 1
        if self.routed:
            self.edge_ps = cocotb.utils.get_sim_time(unit="ps")
        await Timer(POST_EDGE_NS if self.routed else 1, unit="ns")
        d.rst_n.value = 1
        self.n = 0
        self.irq = False
        self.auto_check = True
        self.in_data = {p: [] for p in range(8)}   # bytes each port returns
        self.writes = []                           # (port, byte) per OUT
        self.vectors = []                          # one per expected ACK
        self.written = {0}                         # register fields defined
        self._drive_port = None
        self._last_fetch = None
        self.monitor.enabled = True
        self.monitor.violations.clear()
        self.monitor.select_changes.clear()

    def poke(self, a=None, regs=None, z=None, c=None, ie=None, stack=None):
        """Deposit state before cycle 1.  regs: {field 1..7: value}; stack:
        return addresses, oldest first."""
        core = self.core
        if a is not None:
            core.a.value = a
        for field, value in (regs or {}).items():
            getattr(core, f"r{field - 1}").value = value
            self.written.add(field)
        for name, value in (("z", z), ("c", c), ("ie", ie)):
            if value is not None:
                getattr(core, name).value = value
        if stack is not None:
            assert len(stack) <= 8
            for i, addr in enumerate(stack):
                core.stack[i].value = addr
            core.valid.value = (1 << len(stack)) - 1
            core.sp.value = len(stack) % 8

    # -- observation (the only place that reads CPU state) -----------------

    def reg(self, field):
        name = "a" if field == 0 else f"r{field - 1}"
        return int(getattr(self.core, name).value)

    def valid_stack(self):
        valid = int(self.core.valid.value)
        return {i: int(self.core.stack[i].value)
                for i in range(8) if valid >> i & 1}

    def state(self):
        if hasattr(self, "state_bits"):
            if not self.state_one_hot:      # binary register, LSB first
                return int("".join(
                    str(self.flops[i][self.q_pin[i]].value)
                    for i in reversed(self.state_bits)), 2)
            hot = [self.state_decode[i] for i in self.state_bits
                   if str(self.flops[i][self.q_pin[i]].value) == "1"]
            assert len(hot) == 1, f"state register is not one-hot: {hot}"
            return hot[0]
        return int(self.core.state.value)

    def flags(self):
        c = self.core
        return int(c.z.value), int(c.c.value), int(c.ie.value)

    # -- one clock period ---------------------------------------------------

    def _scoreboard(self, state, byte):
        """No program may read a GPR before writing it (DR-0002).  MOV X,X
        is a read like any other (DR-0007)."""
        if state == OPND and self._last_fetch >> 4 == 0xC:
            self.written.add(self._last_fetch >> 1 & 7)
        if state != FETCH:
            return
        self._last_fetch = byte
        cls, mid, low = byte >> 6, byte >> 3 & 7, byte & 7
        reads = cls == 0 or (cls == 1 and mid < 6)
        if reads:
            assert low in self.written, (
                f"program reads R{low - 1} before writing it "
                f"(opcode {byte:#04x})")
        if cls == 0:
            self.written.add(mid)

    async def cycle(self):
        d = self.dut
        await self._flush()
        self.n += 1
        if self.routed:
            await self._until(12.5)
        else:
            await Timer(1, unit="ns")              # t = 1
            d.irqc_oe.value = 0
            d.per_oe.value = 0
            await Timer(11.5, unit="ns")           # t = 12.5 = T/8
        ack_early = int(d.ack.value)
        vector = None
        if ack_early:
            assert self.vectors, "ACK with no vector scheduled"
            vector = self.vectors.pop(0)
            self.irq = False
            d.irq.value = 0
        await Timer(12.5, unit="ns")               # t = 25
        d.irq.value = int(self.irq)
        await Timer(25, unit="ns")                 # t = 50
        d.clk.value = 0
        if vector is not None:
            d.irqc_do.value = vector
            d.irqc_oe.value = 1
        port = self._drive_port
        if port is not None:
            assert self.in_data[port], f"IN #{port}: no data scheduled"
            d.per_do.value = self.in_data[port].pop(0) << (8 * port)
            d.per_oe.value = 1 << port
        await Timer(25, unit="ns")                 # t = 75
        await ReadOnly()
        snap = self._sample()
        assert snap.ack == ack_early, "ACK not asserted by T/8"
        await Timer(24, unit="ns")                 # t = 99
        await ReadOnly()
        late = self._sample()
        assert (late.strobe, late.select, late.bus, late.owner) == (
            snap.strobe, snap.select, snap.bus, snap.owner), \
            f"cycle {self.n}: pins moved inside the capture window"
        self._scoreboard(snap.state, snap.byte)

        # What the outside world samples at the closing edge.
        for p in range(8):
            if snap.strobe >> p & 1:
                self.writes.append((p, snap.bus))
        if port is not None:
            self._drive_port = None
        elif snap.select:
            self._drive_port = snap.select.bit_length() - 1
        await Timer(1, unit="ns")                  # t = 100
        d.clk.value = 1
        if self.auto_check:
            self.check_invariants(snap)
        if self.routed:
            self.edge_ps = cocotb.utils.get_sim_time(unit="ps")
            await Timer(1, unit="ns")
            d.irqc_oe.value = 0
            d.per_oe.value = 0
            await self._until(POST_EDGE_NS)
        return snap

    async def _until(self, ns):
        """Wait to an offset from the last physical rising edge, including
        time already spent waiting for clock-tree and clock-to-Q delays."""
        deadline = self.edge_ps + int(ns * 1000)
        left = deadline - cocotb.utils.get_sim_time(unit="ps")
        assert left >= 0, "bench missed a scheduled pin event"
        if left:
            await Timer(left, unit="ps")

    def _sample(self):
        d = self.dut
        state = self.state()
        drv = int(d.drv_en.value)
        owner = owner_name(drv.bit_length() - 1) if drv else None
        bits = str(d.data.value).lower()
        if drv:
            bus = int(d.data.value)        # raises on an unknown bit
        else:
            assert bits == "z" * 8, f"undriven bus reads {bits}"
            bus = None
        z, c, ie = self.flags()
        pc = int(d.prog_addr.value)
        assert pc == int(self.core.pc.value)
        return Snapshot(
            n=self.n, state=state, pc=pc,
            byte=int(d.prog_data.value) if state in (FETCH, OPND) else None,
            a=self.reg(0), z=z, c=c, ie=ie, halt=int(d.halt.value),
            stack=self.valid_stack(), strobe=int(d.strobe.value),
            select=int(d.select.value), ack=int(d.ack.value),
            owner=owner, bus=bus)

    def check_invariants(self, s):
        assert not self.monitor.violations, self.monitor.violations
        assert (s.owner == "cpu") == (s.strobe != 0), \
            f"cycle {s.n}: CPU drives the bus outside OUT, or not in it"
        if s.owner == "cpu":
            assert s.bus == s.a, f"cycle {s.n}: bus {s.bus} is not A"
        assert s.halt == (s.state == HALT)
        assert s.ack == (s.state == ACK)
        if s.halt:
            assert (s.strobe, s.select, s.ack, s.owner) == (0, 0, 0, None)

    async def run(self, cycles):
        return [await self.cycle() for _ in range(cycles)]

    async def run_instruction(self, limit=8):
        """Run from a fetch cycle to the next one (or HALT, WAIT, ACK).
        -> the cycles of this instruction."""
        assert self.state() == FETCH
        out = [await self.cycle()]
        await Timer(1, unit="ps")
        while self.state() not in (FETCH, HALT, WAIT, ACK):
            out.append(await self.cycle())
            await Timer(1, unit="ps")
            assert len(out) < limit
        return out

    async def settle_pins(self):
        """Wait for combinational pins while the reset test holds the clock."""
        await Timer(25_000 if self.routed else 1, unit="ps")

    async def settle(self):
        """Let the last closing edge's updates land before reading state."""
        await self._flush()
        await Timer(1, unit="ps")
