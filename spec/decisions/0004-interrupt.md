# DR-0004 — Interrupt model

- **Status:** RATIFIED
- **Decides:** the interrupt structure — level count, vectoring, masking —
  and the entry/return sequences with their cycle budgets.
- **Owns table rows:** target-table row 6 (interrupt).
- **Supersedes:** the DRAFT "one level, vectored" row (kept; now with the
  vector mechanism, cycle budgets, and the entry/return cost figures the
  issue asks for).

## Decision

**One level-sensitive request, one handler level, 256 vector addresses.**
The interrupt controller holds `irq` high until acknowledgement. Two
rising-edge flip-flops in the CPU synchronize this input. At an instruction
boundary the CPU accepts if the second stage is high and IE is set. Entry
uses the retiring instruction's resulting PC, Z, C and IE, then clears IE.
This order also applies if the retiring instruction is REI. There is no
pending-event latch. A pulse that has passed through
both stages and disappeared while masked is lost. A level still visible
when REI unmasks is eligible, including a request held high through a
previous acknowledgement. To request just one service, the controller
withdraws the level on ACK and lets the low level propagate before REI.

IE resets to zero. Firmware can bootstrap with `CALL init`, putting the
continuation PC on the ordinary return stack. The initialization routine
finishes with `REI`, which pops that PC and enables interrupts. The saved
Z and C bits reset to zero, so this first REI returns with both flags clear.
`WAI` advances PC past itself and waits at an instruction boundary.
With IE clear it waits until reset. A reserved opcode asserts halt
instead of accepting an interrupt on its fetch edge. Even an enabled,
pending IRQ cannot resume a halted CPU (DR-0001); reset is required.

### Entry (target ≤ 8 cycles from E0 to first handler fetch)

T is the CPU clock period.

| Interval | Action at its closing rising edge |
|---|---|
| Synchronize and finish instruction | At the first eligible boundary, retire the current instruction, save its resulting Z/C in two dedicated bits, clear IE and start the ACK cycle. In WAI use the PC following WAI. |
| ACK (one cycle) | Assert the ACK pin by T/8 after the opening edge. The controller responds to that pin within 5T/8 under the DR-0003 bus contract. On the **edge ending ACK**, capture the vector and push the next unexecuted PC. |
| Redirect (one cycle) | Load PC from `{3'b111, captured_vector}`. The first handler fetch starts immediately after this edge at 0x700–0x7FF; the live bus is no longer used. |

Measure entry for an enabled, running or waiting CPU, with the controller
holding a valid request through ACK. Let E0 be the first rising edge
that captures the asserted pin in stage one with a stable result in time
for stage two to sample it at E1. The core can use stage two at E2. The
next instruction boundary is at most two edges later (longest
instruction, three cycles). ACK and redirect take two more edges.
Thus the first handler fetch starts by E6 in the cycle model. The target
is at most 8 elapsed clock periods from E0 to the rising edge that starts
the first handler fetch. This includes synchronization and instruction
completion and leaves two cycles of margin over the derived bound.
Time spent masked or in reset is outside that bound. A controller that
misses the ACK sampling edge cannot extend the cycle.

If the pin asserts outside the first-stage sampling aperture, meets its
setup and hold requirements at the next rising edge, and stays asserted,
that next edge is E0, at most one period after assertion. Under those
phase assumptions the modeled pin-to-fetch latency is at most 7 periods
and the target allows at most 9. An asynchronous transition within the
sampling aperture has no deterministic sampling edge or pin-to-fetch
deadline. Use the observed qualifying E0 for the cycle-count verdict.

Both entry deadlines apply unless a reserved opcode asserts halt before
interrupt acceptance, including on an otherwise eligible acceptance edge.
In that case the CPU halts as specified in DR-0001 and the request cannot
start entry until reset. A missed deadline without the specified fault
is a failure. A later halt cannot excuse an earlier missed deadline.

The fixed-vector fallback omits the peripheral vector read and has a
12-cycle limit measured from the same E0, subject to the same halt
exception. The former
four-cycle entry stretch is withdrawn: synchronization, instruction
completion and vector sampling all consume its budget.

### Return (target ≤ 4 cycles)

REI takes three cycles, with the opcode consumed at the closing edge of
cycle 1, the return PC popped at the closing edge of cycle 2, and PC,
saved Z/C and IE committed at the closing edge of cycle 3 (DR-0001).
Measure from the start of the REI fetch to the start of the resumed fetch
(or immediate interrupt entry for a still-asserted request). The resumed
opcode costs its own cycles. A plain RET takes two cycles and pops the
return PC and redirects together at the closing edge of cycle 2. RET
leaves IE and the current flags unchanged. Firmware preserves any live
A or GPR values it uses.

There is one saved Z/C pair. Every subroutine called by a handler must
return with RET to keep the interrupted context intact. The handler uses
REI when the interrupted PC is on top of the stack and it is ready
to restore flags and unmask. The stack holds untagged PCs. An early REI
in a helper pops the helper's return PC, restores the saved pair and sets
IE even though the foreground return PC is still on the stack. Any IRQ
accepted from that boundary onward replaces the saved pair with the
then-current flags. The outer REI will restore that replacement pair.

A future two-cycle REI would have to combine pop and restore.

## Options considered

- **One level (chosen) vs several:** the draft says one; a priority encoder
  plus per-level masking costs control logic the ISA has no use for. One
  level + `WAI` covers the chartered control workloads (see DR-0001's
  omission table).
- **Concatenated vector (chosen) vs arithmetic vectoring:** a classic
  vectored scheme computes base + offset — that is an adder, banned here.
  Concatenation gives the same dispatch behavior with zero arithmetic;
  the cost is vector locality (all vectors share page 7), which is a
  linker concern, not a hardware one.
- **Auto-mask at entry (chosen) vs manual `DI`:** automatic masking removes
  the race a manual `DI` has between sampling the request and disabling;
  the ISA carries no `DI`/`EI` encodings, so there is no way to build the
  racy pattern.

## Evidence

- The `irq`/`ack` interface is realized with the PDK's signal I/O context
  (`libraries/gf180mcu_fd_io` in `efabless/gf180mcu-pdk`, `main`
  @ `ff2a6056a2e6`, fetched 2026-11-19 —
  <https://github.com/efabless/gf180mcu-pdk>): the interrupt model consumes
  ordinary core-side signals; the pad stage is the integrator's.
- The vector page arithmetic-free scheme is a direct consequence of the
  no-adder rule (DR-0001 § The no-adder rule); no external source asserts
  or denies it — this record is a design choice documented for review.
- Cycle budgets are targets set against the DR-0001 per-instruction cycle
  table (worst pre-request instruction = taken two-byte branch, 3 cycles);
  they will be confirmed or retreated per row 6's verification method.

## Verification method

Maps to target-table row 6.

1. From reset execute CALL/init/REI and confirm the continuation PC, IE
   and both flags. Interrupt between CMP and its dependent branch; change
   Z/C in the handler and verify REI restores the original branch decision.
2. Sweep request phase through each instruction class, including a taken
   three-cycle branch. Record pin assertion time, qualifying E0 (observe
   stage one and its capture by stage two at E1), acceptance boundary,
   ACK closing edge and the edge starting the first handler fetch.
   Report both E0-to-fetch elapsed cycles and pin-to-fetch elapsed time
   for each legal-path phase. Check the E0 bound in RTL and the cycle
   simulator, starting at E0 even if the CPU never accepts the request.
   Check the pin-to-fetch budget for phases meeting the stated sampling
   assumptions. Exercise REI and immediate re-entry and check the return
   bound.
   Separately exercise the reserved-opcode halt-priority fixture in
   DR-0005, with the same qualifying sample phase as its legal NOP
   counterpart. For the fault case, compare the consumed opcode, exact
   halt edge and held continuation PC and `prog_addr`. Require no ACK,
   interrupt push or further byte consumption through both entry deadlines
   and until reset. Apply the halt exception only for the specified fault
   before acceptance. Require the legal counterpart to meet both deadlines
   under the stated sampling assumptions.
3. Sweep all 256 vectors with the ACK-pin-driven controller and timing
   checks in DR-0003. Release the data driver just after the required
   hold time at the edge ending ACK. Check the captured page-7 address,
   pushed PC and exclusive bus ownership.
4. Exercise a pulse fully withdrawn while masked, a level spanning REI,
   a request held through a second service, enabled and masked WAI, and a
   handler returning with RET. Check service count and return PCs. Run
   DR-0005's paired helper-return programs to check the foreground flags
   and branch direction across a second request.
