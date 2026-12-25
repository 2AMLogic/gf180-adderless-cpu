# sim: cycle-accurate instruction-level simulator

The reference the RTL is judged against (DR-0005). It is written from
[DR-0001 to DR-0005 and DR-0007](../spec/decisions/), not from any RTL, in
standard-library Python.

| File | Contents |
|---|---|
| `adderless_sim.py` | The CPU model: one `Cpu.step()` per clock cycle, one trace row per step. |
| `bench.py` | The outside world: IRQ sources, interrupt controller, port peripherals, fault injection. |
| `run.py` | Command line: raw image in, JSON Lines trace out. |
| `test_*.py` | DR-0005 expected traces, conformance, interrupt timing, negative controls. |

```sh
make sim-tests
python3 sim/run.py image.bin --cycles 100 --request 6:0x10 --port 5=0x00
```

The image is exactly 2,048 raw bytes; no assembler is needed.

## Inputs

* **Reset.** `Cpu(image, env)` and `Cpu.reset([image])` start in the DR-0002
  reset state, restart the cycle count at 1 and empty the trace. Reset is not
  applied in the middle of a cycle, and `run.py` applies it once, at the start.
* **IRQ and bus drivers.** `env.drive(cycle, ack, strobe, select)` returns
  `(irq, {driver: byte})`. It is called once per cycle with the CPU's output
  pins, so it can react to ACK. `irq` is the pin level that the edge closing
  `cycle` samples. So a request whose qualifying sample is E0 = *n* is first
  high for `cycle == n`.
* `bench.Bench` implements it: `requests=[(e0, vector)]` holds IRQ until the
  ACK pin rises, withdraws it and drives the vector; `irq=` is a raw waveform;
  `vectors=` answers ACKs no request accounts for; `ports=` gives the bytes
  each peripheral drives in the second cycle of a selected pair.

Driver names are `cpu`, `port0` to `port7` and `irqc`.

## Trace format

One row per clock cycle, from the first cycle after reset. A row gives the
state **after the preceding rising edge** (the reset state for cycle 1) and
what the pins do **during this cycle**. `run.py` writes one JSON object per
line with these keys. The RTL side has to produce the same rows.

| Key | Encoding | Meaning |
|---|---|---|
| `cycle` | integer from 1 | Cycle number since reset. |
| `a` | 0..255 | Accumulator. |
| `r` | list of 7: 0..255 or `null` | R0..R6. `null` is validity 0 (never written since reset); its contents are not compared. |
| `pc` | 0..2047 | Program counter. |
| `z`, `c`, `ie` | 0 or 1 | Flags. |
| `saved_z`, `saved_c` | 0 or 1 | Interrupt flag-save bits (DR-0004). |
| `stack` | list of 8: 0..2047 or `null` | Return stack by **physical entry** 0..7. `null` is an invalid entry; its contents are not compared. The first push after reset goes to entry 0. |
| `addr` | 0..2047 | Settled `prog_addr[10:0]`. |
| `consume` | 0 or 1 | 1 if the closing edge of this cycle consumes a ROM byte. |
| `byte` | 0..255 or `null` | The byte consumed; `null` when `consume` is 0. |
| `halt` | 0 or 1 | `halt` pin. |
| `ack` | 0 or 1 | `ack` pin. |
| `strobe`, `select` | 0..255 | The 8-bit vectors; bit *p* is port *p*. |
| `bus_owner` | driver name or `null` | Sole enabled driver in the cycle's transfer window. `null` means high-Z. |
| `bus` | 0..255 or `null` | Value on `data[7:0]`; `null` when high-Z. |

The synchronizer stages, the circular stack index and the sequencing state are
not part of the trace.

## Errors

The simulator stops with an exception (`run.py` exits 1) rather than produce a
value the records leave undefined or forbid:

* `UnwrittenRead`: a read of a GPR not written since reset.
* `BusContention`: two or more drivers enabled in one cycle, even with equal
  values.
* `BusError`: the transfer window does not have exactly the required driver
  (OUT cycle 2: `cpu`; IN cycle 2: that port; ACK: `irqc`; otherwise none), or
  the driver's value is not a byte.

The row for the failing cycle is in `Cpu.trace` only if the bus check passed.

## Not modelled

* **All timing inside a cycle**: setup, hold, release, turnaround, ACK
  assertion and vector response deadlines, one-hot changes between edges and
  pin-to-fetch time for asynchronous IRQ. Those DR-0003/0004 checks need the
  routed netlist. A bus row describes the transfer window only.
* Metastability: the IRQ pin is sampled cleanly on every edge.
* The assembler, the RTL and the comparison of the two traces: those are
  the agreement suite's ([verification/agreement](../verification/agreement/README.md)).

## Cases settled by DR-0007

[DR-0007](../spec/decisions/0007-unwritten-self-move-empty-pop.md) decides two
cases the earlier records left open:

* `MOV X,X` on a never-written register reads it, so it raises
  `UnwrittenRead`.
* A pop of an empty return stack (`RET` or `REI`) leaves the stack index where
  it was, so the next push fills the same physical entry it would have.
