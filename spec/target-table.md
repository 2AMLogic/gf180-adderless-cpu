# Target specification

One row per parameter: the target the project engineers to, the fallback it
retreats to if the target proves costly, the stretch it reaches for if the
target lands cheaply, and the verification method — the test, tool or
measurement that will show the row met. Ratification commits to these
engineering targets and verification methods. Claiming that a CPU
implementation meets a target requires running its verification method and
recording the result as evidence. See the
[specification scope](README.md#scope-of-the-initial-ratification).

**Status: RATIFIED** — ratification is this file's own PR merging after two
independent reviews (see [README.md](README.md) § Change policy). The
`Status:` line is flipped to RATIFIED inside that PR.

Every value here is carried by a decision record (DR-nnnn under
[decisions/](decisions/)); the table cites the record that owns it.

| # | Parameter | Target | Fallback | Stretch | Verification method |
|---|---|---|---|---|---|
| 1 | Data width | 8 bits | — | — | DR-0001: check INC 0xFF and DEC 0x00, including C/Z, in simulator and RTL. |
| 2 | Program address | 11-bit PC, 2 KiB external read-only program store | 10-bit PC, 1 KiB | 12-bit PC, 4 KiB (new addressing decision) | DR-0001/0002: check same-cycle byte fetch, CALL straddling 0x7FF/0x000 and return to 0x001. Reject target 0x800. |
| 3 | Registers and stack | A plus 7 GPRs (R0–R6), eight 8-bit slots in total. Shared 8-entry return stack | — | 16 registers via a banked extension (future decision record) | DR-0002: test all register indices, interleaved CALL/IRQ, ninth push, pop order and underflow. |
| 4 | Arithmetic scope | INC, DEC, CMP, SHL, SHR, AND, OR, XOR. No ADD/SUB or two-word carry/borrow adder in any CPU logic | CMP restricted to equality | — | DR-0001: check ISA semantics, forbidden cells and mapped cones, including PC and stack updates. Require the gate-built ripple adder control to fail. |
| 5 | I/O | 8 output strobes, 8 input selects, one shared 8-bit peripheral bus | 4 strobes, 4 selects | — | DR-0003: check OUT write-enable and data setup/hold, adjacent IN select setup/hold, and the ACK-pin-to-vector round trip at each claimed clock. On same-port reads, require continuous select from first setup through second capture hold, reject a 1 ns dropout, and check driver release between reads. On a port change, allow an all-zero select interval and reject overlap. Check captures and bus ownership at RTL and gate level, including every select and driver-enable transition using routed min/max delays. |
| 6 | Interrupt | One level, vectored into page 7. Entry ≤8 cycles from qualifying first-stage IRQ sample E0 to first handler fetch unless a reserved opcode halts the CPU before acceptance or on the would-be acceptance edge. Return ≤4 cycles | Fixed vector, entry ≤12 cycles from E0 with the same halt exception | Return ≤2 cycles | DR-0004: measure E0-to-fetch cycles and IRQ pin assertion-to-fetch time across request phases. Pin-to-fetch target ≤9 periods when the next rising edge qualifies as E0 (pin meets setup/hold outside the sampling aperture), with the same halt exception. Require the faulting opcode, held continuation PC/address and no ACK until reset on the halt-priority path. Check all vectors, WAI, REI timing and the foreground branch after a handler helper returns with RET or early REI. |
| 7 | Supply | 5.0 V nominal on `gf180mcu_fd_sc_mcu7t5v0` | — | Analysis-only closure across the 3.30 V family | DR-0006: record resolved PDK, library, site and corner views. Verify mapped masters and supply connectivity. |
| 8 | Clock | ≥10 MHz at 5 V | ≥6 MHz | ≥25 MHz | DR-0006: extracted setup and hold STA at all five 5 V views with ROM and peripheral I/O delays. Report limiting path, slack and corner for each check. |
| 9 | Tooling | In-repo assembler and cycle-accurate simulator agreeing with RTL on every test program | Instruction-accurate agreement | — | DR-0005: compare paired traces with a GPR validity scoreboard, fail on first mismatch and exercise a one-cycle error as a negative control. |
| 10 | Area | ≤0.05 mm² CPU placement core, excluding program ROM and pads | ≤0.08 mm² | ≤0.03 mm² | DR-0006: measure the core outline on the DRC-clean, LVS-matched layout with klt. Archive dimensions and boundary in `measurements/`. |
| 11 | With-adder comparison | Plan with named baseline, common flow and defined deltas | — | Make and record the measurement | DR-0006: review shared constraints and variant-specific arithmetic/alias tests. Measure both cores with the same physical boundary and timing matrix. |

## What the fallback and stretch columns mean

- **Target** — the committed engineering value. Flow scripts, timing
  constraints and review gates are set to this.
- **Fallback** — the pre-agreed retreat if verification shows the target is
  not reachable at sane cost. Adopting a fallback is a new decision record;
  it is not automatic.
- **Stretch** — reached for only after the target verifies; never traded
  against the target.
