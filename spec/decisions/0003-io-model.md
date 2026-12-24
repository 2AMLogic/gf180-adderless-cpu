# DR-0003 — I/O model

- **Status:** RATIFIED
- **Decides:** the port model — output strobes, input selects, the shared
  data bus — and the cycle-level timing of port access.
- **Owns table rows:** target-table row 5 (I/O).
- **Supersedes:** the DRAFT "8 output strobes, 8 input selects, one 8-bit
  data bus" row (kept; now with cycle-exact timing and bus ownership rules).

## Decision

The processor talks to the outside world through **eight output strobes**,
**eight input selects**, and **one shared 8-bit bidirectional data bus**.
Peripheral transfers have no address bus, wait states, DMA or arbitration.
Each transfer is one instruction (`OUT #p` or `IN #p`, DR-0001) and the port
index is in the opcode.

| Signal group | Width | Direction | Driven by | Defined by |
|---|---|---|---|---|
| `prog_addr[10:0]` | 11 | output | CPU, byte address for the separate program ROM | DR-0001 |
| `prog_data[7:0]` | 8 | input | program ROM, combinational read in the fetch cycle | DR-0001, DR-0006 |
| `strobe[7:0]` | 8 | output | CPU, during `OUT` | this record |
| `select[7:0]` | 8 | output | CPU, during `IN` | this record |
| `data[7:0]` | 8 | bidirectional, tri-state | CPU in `OUT` cycle 2, selected peripheral in `IN` cycle 2, interrupt controller during `ack` (drive and release windows below) | this record |
| `irq` | 1 | input | interrupting controller | DR-0004 |
| `ack` | 1 | output | CPU, during the interrupt acknowledge cycle | DR-0004 |
| `halt` | 1 | output | CPU, on a reserved encoding (stop fetching) | DR-0001, DR-0005 |

This table is the complete top-level interface the RTL must present: every
core signal is listed here, and each control signal is defined by the
record named in the last column. Clock and reset are supplied by the
harness (repo charter), not by this record.

Ports are **index-addressed, not memory-mapped**: `OUT #3` pulses
`strobe[3]`; `IN #5` pulses `select[5]`. The 3-bit field caps the count at
8 each (fallback would halve to 4 — row 5 — with the same timing).

## Cycle-level timing (targets, verified by DR-0005)

For both OUT and IN, cycle 1 starts with PC and `prog_addr` at the
opcode address. Its closing edge consumes the opcode, latches the
port and advances PC once (wrapping at 0x7FF). Cycle 2 holds PC and
`prog_addr` at that next address, with no instruction byte consumed.
Use the latched port throughout transfer; the ROM value at the held
address becomes an opcode only in a subsequent fetch cycle. The closing
edge of cycle 2 retires the instruction and is the interrupt acceptance
boundary (DR-0001, DR-0004).

### `OUT #p` — 2 cycles

| Cycle | strobe[p] | data bus | Notes |
|---|---|---|---|
| 1 | 0 | turnaround | opcode byte fetched |
| 2 | **1** | **A** | external world samples `data` on the rising edge ending cycle 2 |

Let T be the configured clock period. The addressed strobe is a one-cycle
pulse in cycle 2 (nominally 100 ns at 10 MHz or 40 ns at 25 MHz). The
peripheral samples its write enable and data together at the rising edge
ending cycle 2. At the core pins, the entire `strobe[7:0]` vector must
be stable from T/4 before
that edge through 1 ns after it. Only the addressed bit is high. The
bus holds the value of A sampled at the start of cycle 2 throughout
the write aperture.
At every other rising edge the strobes must be zero over the same
aperture. Two consecutive OUTs to the same port therefore produce two
writes with an inactive sampling edge between them.

### `IN #p` — 2 cycles

| Cycle | select[p] | data bus | Notes |
|---|---|---|---|
| 1 | **1** after decode | turnaround | opcode fetched; peripheral samples select at the closing edge |
| 2 | 1 | **driven by external world** | CPU samples `data` on the rising edge ending cycle 2 |

At the CPU core pins the entire
`select[7:0]` vector must be stable and one-hot for the addressed port
from T/8 before the rising edge ending cycle 1 through 1 ns after the edge
ending cycle 2. This gives the peripheral T/8 setup (12.5 ns at 10 MHz,
5 ns at 25 MHz) and at least 1 ns hold at its select sampling edge.
DR-0006 budgets the complete ROM-to-decode-to-select path accordingly.

The selected peripheral drives in cycle 2. The closing rising edge loads A
and sets Z. For consecutive INs to the same port the select stays asserted
across both instructions. The peripheral counts two cycles per transfer,
releases the bus after each capture and drives again in the next cycle 2.
When the next instruction selects another port, the old selection is held
through the previous cycle-2 hold window. The new one-hot selection must
meet the next cycle-1 setup and hold window. During the change, the select
vector may be zero and must never select two ports.

### Bus ownership and timing

`data[7:0]` is the resolved bus. The CPU output enable is active only for
OUT data. A selected input peripheral or the interrupt controller is the
sole external driver in its assigned read window. While nobody drives, the
resolved bus is high-Z. Model each driver's enable separately so even two
drivers presenting the same value fail the ownership check.

For OUT, IN and ACK the receiver samples on the rising edge ending the
transfer cycle. At the core boundary the sender must provide stable data
from T/4 before this edge through
1 ns after it. A departing driver releases within 5 ns after the edge.
An incoming driver may begin driving at the falling edge of its assigned
cycle (the interface uses a 50% duty clock). The integrator must include
routing and pad delays in these interface budgets.

For a vectored interrupt, time the round trip at the CPU pins. The rising
clock edge that starts the ACK cycle is time zero. The CPU must raise
`ack` once between that edge and T/8 and keep it high through capture.
From the observed rising `ack` pin the controller has
at most 5T/8 to present a stable vector at `data[7:0]`, including
interconnect and output-enable delay. It may prepare the vector as soon
as it sees ACK, but must keep its driver off until at least T/2. Even at
both maximum delays the byte is valid by 3T/4, leaving T/4 for setup at
the capture edge T. The 1 ns data hold and 5 ns release limits apply.

| Clock | Latest ACK assertion | Maximum ACK-pin to valid vector | Earliest drive | Latest valid vector | Capture |
|---|---|---|---|---|---|
| 10 MHz | 12.5 ns | 62.5 ns | 50 ns | 75 ns | 100 ns |
| 25 MHz | 5 ns | 25 ns | 20 ns | 30 ns | 40 ns |

## Options considered

- **Memory-mapped I/O vs port-indexed (chosen):** port-indexed needs no
  address bus, no bus cycles beyond the transfer, and no address decoder in
  the peripheral fabric — it is the cheapest model consistent with a
  control processor that has no data memory space (DR-0001).
- **8 strobes / 8 selects (chosen):** matches the draft table; 8 is one
  3-bit field, which is why the fallback is 4/4 rather than 16/16. More
  strobes without widening the field means external decoding — the
  integrator's choice, not the ISA's.
- **Two-cycle transfers:** fetching and decoding the port index in the
  first cycle leaves the second cycle for the peripheral data transfer.

## Evidence

- PDK IO cells exist outside the core library (`libraries/gf180mcu_fd_io`
  in `efabless/gf180mcu-pdk`, `main` @ `ff2a6056a2e6`, fetched 2026-11-19).
  The integrator owns the pads. [PDK libraries](https://github.com/efabless/gf180mcu-pdk/tree/ff2a6056a2e6/libraries)

## Verification method

Maps to target-table row 5.

1. **cocotb strobe test:** run `OUT #p` for all eight ports, including
   consecutive writes. Monitor the full strobe vector and A's bus value
   throughout each write aperture. Have each receiver count its writes
   and record the sampled bytes. Check inactive edges and CPU release.
2. **cocotb select test:** run `IN #p` for all 8 ports. Check the
   full select vector throughout the declared setup/hold window, including
   both closing edges. Have the peripheral sample select at the cycle-1
   edge and drive its port-specific value in cycle 2. Check A and Z at the
   cycle-2 edge.
3. **Turnaround tests:** consecutive INs to the same port with different
   data, INs to different ports, repeated OUTs and OUT/IN/ACK transitions.
   Assert one-hot-or-zero selects and strobes and exactly the required
   driver throughout the sampling aperture, with no overlapping enables.
4. **Routed timing check:** run the same tests with external drivers at the
   declared setup/hold and turnaround limits at each claimed clock.
   Include every ordered pair of adjacent IN ports, using distinct bytes
   for the two transfers. Check the old select's hold, the new select's
   setup/hold and both captures with the DR-0006 ROM delay bounds.

   Use timing-capable cell models with extracted cell and interconnect
   delays annotated from SDF (Standard Delay Format). Verify annotation
   coverage on the strobe, select, ACK, data and output-enable paths.
   At each DR-0006 sign-off view, use the applicable min/max path delays
   and measure release and assertion from the same clock edge. When the
   port changes, require the latest old-select release at or before the
   earliest new-select assertion. All selects may be low between ports.
   For every data-driver handoff, require the latest release at or before
   the earliest next drive. Include the CPU output enable and the external
   enable and release delays for each port and the ACK controller.

   For each same-port pair, require the addressed select pin to stay high
   from the start of the first read's select setup window through the end
   of the second capture's 1 ns hold. Reject any falling edge in that
   interval. The peripheral must still release its data driver within
   5 ns of the first capture and keep it off until at least the falling
   edge of the second read's data cycle. As a negative control at 10 MHz,
   drop only the addressed select from +20 ns to +21 ns relative to the
   first capture. Keep both captured bytes correct and require the
   select continuity check to fail.

   Monitor every transition at the select pins and at the effective driver
   enables throughout each handoff, including between clock edges. Fail if
   two selects or two drivers are active at once, even for equal bus data.
   As negative controls, inject a 1 ns overlap between selects, then between
   equal-data drivers, wholly between sampling edges. Each must fail its
   respective monitor. Archive the delay view, annotation report and
   timestamped transitions with the result.

   Trigger the reference controller on the rising `ack` **pin**. Exercise
   earliest legal drive and worst-case response by driving at the falling
   edge and by settling the vector 5T/8 after observed ACK, respectively.
   Timestamp the launch edge, ACK pin, enables, settled byte and capture.
   Check the CPU deadline, pin-to-pin response, data aperture and captured
   byte independently. Delay ACK 1 ns past T/8 with a fast controller.
   With an early ACK, exceed the 5T/8 response limit by 1 ns while still
   meeting data setup. With ACK at its deadline, settle the byte 1 ns
   past 3T/4. Each case must fail its timing check. Shorten the OUT strobe
   setup or hold by 0.5 ns with correct data at capture and require the
   write-enable check to fail.
5. **Simulator agreement:** compare the selected port, bus owner, sampled
   data and ACK cycle with RTL per DR-0005. Use the routed pin waveforms
   in step 4 to establish physical setup, hold and propagation delays.
