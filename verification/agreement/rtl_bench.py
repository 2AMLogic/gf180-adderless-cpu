"""TraceBench: the RTL side of the agreement suite (issue #68).

A cpu_bench.Bench (issue #66) whose outside world is the simulator's own
``sim/bench.Bench``: every cycle it hands that environment the CPU's pins
(ACK at T/8, strobe and select after the falling edge) and applies the IRQ
level and bus drivers it returns.  So the IRQ schedule and the external
drivers are the same code on both sides, fed each side's own pins.

``cycle()`` keeps cpu_bench's timing points (T = 100 ns) and returns the
row the simulator writes for the cycle (``sim/README.md``, trace format):
the state after the preceding rising edge, and the pins in the transfer
window.  A general register is in the row only once the scoreboard has
seen a write to it; before that it is ``None``, as in the simulator.
An unknown bit in a defined value raises UnknownBits.
"""

import re

from cocotb.triggers import ReadOnly, Timer

import cpu_bench
from cpu_bench import FETCH, OPND, owner_name

PERIPHERAL = re.compile(r"per(\d)\Z")   # cpu_bench's owner name for a port
PORT = re.compile(r"port(\d)\Z")        # the simulator's driver name


class UnknownBits(Exception):
    """A defined value had an unknown bit at the sample point."""


class TraceBench(cpu_bench.Bench):
    env = None        # the simulator's bench.Bench for the current run

    async def boot(self, image, env):
        """Load a 2,048-byte image, apply reset and start cycle 1 with
        ``env`` as the outside world."""
        self.load({0: bytes(image)})
        self.env = env
        await self.reset()

    # -- observation --------------------------------------------------------

    def _int(self, handle, field):
        value = handle.value
        try:
            return int(value)
        except (ValueError, TypeError):
            raise UnknownBits(f"cycle {self.n}: {field} has unknown bits "
                              f"({value})") from None

    def _observe(self):
        """-> (Snapshot for cpu_bench's checks, r0..r6 or None, the eight
        stack entries or None, saved_z, saved_c), all as of now."""
        d, core = self.dut, self.core
        regs = [self._int(core.a, "a")] + [
            self._int(getattr(core, f"r{i}"), f"r[{i}]")
            if i + 1 in self.written else None for i in range(7)]
        valid = self._int(core.valid, "stack")
        entries = [self._int(core.stack[i], f"stack[{i}]") if valid >> i & 1
                   else None for i in range(8)]
        enabled = self._int(d.drv_en, "bus_owner")
        if enabled:
            owner = owner_name(enabled.bit_length() - 1)
            bus = self._int(d.data, "bus")
        else:
            owner = bus = None
            bits = str(d.data.value).lower()
            assert bits == "z" * 8, f"cycle {self.n}: undriven bus reads {bits}"
        state = self.state()      # the bench's read: decoded on a mapped core
        pc = self._int(d.prog_addr, "addr")
        assert pc == self._int(core.pc, "pc"), f"cycle {self.n}: prog_addr is not PC"
        snap = cpu_bench.Snapshot(
            n=self.n, state=state, pc=pc,
            byte=self._int(d.prog_data, "byte") if state in (FETCH, OPND)
            else None,
            a=regs[0], z=self._int(core.z, "z"), c=self._int(core.c, "c"),
            ie=self._int(core.ie, "ie"), halt=self._int(d.halt, "halt"),
            stack={i: v for i, v in enumerate(entries) if v is not None},
            strobe=self._int(d.strobe, "strobe"),
            select=self._int(d.select, "select"), ack=self._int(d.ack, "ack"),
            owner=owner, bus=bus)
        saved = (self._int(core.saved_z, "saved_z"),
                 self._int(core.saved_c, "saved_c"))
        return snap, regs[1:], entries, saved

    @staticmethod
    def _row(s, regs, entries, saved):
        """The simulator's row for this cycle, from the observation."""
        owner = None if s.owner is None else PERIPHERAL.sub(r"port\1", s.owner)
        return {
            "cycle": s.n,
            "a": s.a,
            "r": list(regs),
            "pc": s.pc,
            "z": s.z,
            "c": s.c,
            "ie": s.ie,
            "saved_z": saved[0],
            "saved_c": saved[1],
            "stack": list(entries),
            "addr": s.pc,
            "consume": int(s.byte is not None),
            "byte": s.byte,
            "halt": s.halt,
            "ack": s.ack,
            "strobe": s.strobe,
            "select": s.select,
            "bus_owner": owner,
            "bus": s.bus,
        }

    # -- one clock period ---------------------------------------------------

    async def cycle(self):
        d = self.dut
        self.n += 1
        await Timer(1, unit="ns")                  # t = 1
        d.irqc_oe.value = 0                         # last cycle's drivers release
        d.per_oe.value = 0
        await Timer(11.5, unit="ns")               # t = 12.5 = T/8
        ack_early = int(d.ack.value)
        if ack_early:
            d.irq.value = 0                        # the controller withdraws
        await Timer(37.5, unit="ns")               # t = 50: falling edge
        d.clk.value = 0
        # This lane has zero-delay cell models. Let the select latch open
        # before passing the current cycle's vector to the peripheral model.
        await Timer(1, unit="ps")
        level, drivers = self.env.drive(
            self.n, ack_early, int(d.strobe.value), int(d.select.value))
        d.irq.value = int(level)
        for name, byte in drivers.items():
            if name == "cpu":
                continue                           # the CPU drives itself
            peripheral = PORT.fullmatch(name)
            if peripheral:
                port = int(peripheral.group(1))
                d.per_do.value = byte << (8 * port)
                d.per_oe.value = 1 << port
            elif name == "irqc":
                d.irqc_do.value = byte
                d.irqc_oe.value = 1
            else:                                  # a second driver of any name
                d.spare_do.value = byte
                d.spare_oe.value = 1
        await Timer(24999, unit="ps")               # t = 75: transfer window
        await ReadOnly()
        snap, regs, entries, saved = self._observe()
        await Timer(24, unit="ns")                 # t = 99
        await ReadOnly()
        late = self._observe()[0]
        assert snap.ack == ack_early, "ACK not asserted by T/8"
        assert (late.strobe, late.select, late.bus, late.owner) == (
            snap.strobe, snap.select, snap.bus, snap.owner), \
            f"cycle {self.n}: pins moved inside the capture window"
        self._scoreboard(snap.state, snap.byte)
        await Timer(1, unit="ns")                  # t = 100: the closing edge
        d.clk.value = 1
        if self.auto_check:
            self.check_invariants(snap)
        return self._row(snap, regs, entries, saved)
