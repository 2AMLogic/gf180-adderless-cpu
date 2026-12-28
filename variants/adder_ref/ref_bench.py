"""Benches of the adder-ref variant for the cocotb suites (DR-0006, issue #87).

verification/cpu_bench.py's scoreboard treats class 01, ooo = 110 as SHL
and so as reading no register, because the product ignores the rrr field
there.  On the adder-ref core those seven opcodes are `ADD A,r`, which
reads r like any other ALU operand; an `ADD` of a never-written register
is a read before the first write (DR-0002/0007) and both sides must
refuse it at the same cycle.  The two classes below add that one rule to
the product benches; everything else is the product's code.
"""

import cpu_bench
from agreement.rtl_bench import TraceBench


class Scoreboard:
    def _scoreboard(self, state, byte):
        if state == cpu_bench.FETCH:
            cls, mid, low = byte >> 6, byte >> 3 & 7, byte & 7
            if cls == 1 and mid == 6 and low != 0:    # ADD A,R(low - 1)
                assert low in self.written, (
                    f"program reads R{low - 1} before writing it "
                    f"(opcode {byte:#04x})")
        super()._scoreboard(state, byte)


class RefBench(Scoreboard, cpu_bench.Bench):
    """cpu_bench.Bench for the adder-ref core."""


class RefTraceBench(Scoreboard, TraceBench):
    """agreement.rtl_bench.TraceBench for the adder-ref core."""
