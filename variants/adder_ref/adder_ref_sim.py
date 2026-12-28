"""Cycle-accurate simulator of the adder-ref variant (DR-0006, issue #87).

sim/adderless_sim.py's :class:`Cpu` with exactly one ISA feature added:
on the seven SHL-slot aliases (class 01, ooo = 110, rrr != 000) the
closing edge of the fetch cycle computes A <- (A + r) mod 256, C <-
carry-out, Z <- result == 0, in one cycle, writing no register but A.

Written from DR-0006, not from the RTL: it is the independent cycle
reference the adder-ref RTL is checked against.  Everything else is the
product simulator's code.  Standard library only.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

_spec = importlib.util.spec_from_file_location(
    "adderless_sim_base", REPO / "sim" / "adderless_sim.py")
sim = importlib.util.module_from_spec(_spec)
sys.modules["adderless_sim_base"] = sim
_spec.loader.exec_module(sim)


class Cpu(sim.Cpu):
    """The adder-ref CPU.  See sim/README.md for the trace format."""

    def _group(self, ooo, field):
        if ooo == 6 and field != 0:               # ADD A,R(field - 1)
            total = self.a + self._read(field)
            self.a = total & 0xFF
            self.c, self.z = total >> 8, int(self.a == 0)
            return
        super()._group(ooo, field)


SimError = sim.SimError
UnwrittenRead = sim.UnwrittenRead
BusError = sim.BusError
ROM_BYTES = sim.ROM_BYTES
