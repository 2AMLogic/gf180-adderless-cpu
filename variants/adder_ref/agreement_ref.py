"""The agreement suite of the adder-ref variant (DR-0006, issue #87).

The product suite (verification/agreement/suite.json) without its one
program that patches 0x71-0x77 as SHL aliases (`shift_alias`: on this core
those bytes are ADD of never-written registers), plus the ADD programs of
variants/adder_ref/agreement.json.  Every program is assembled by the
adder-ref assembler and run on the adder-ref simulator (the cycle
reference) and on the adder-ref RTL; the traces must agree cycle for
cycle and hold the rows their manifest gives.

The 23 shared programs use canonical encodings only, so their traces are
the product's committed ones (verification/agreement/traces/): the
adder-ref core must reproduce them byte for byte.  The ADD programs'
traces are committed under variants/adder_ref/traces/.

Standard library only (verification/agreement is too).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for path in (REPO / "verification", HERE):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from agreement import suite, traces  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "adder_ref_asm", HERE / "adder_ref_asm.py")
adder_ref_asm = importlib.util.module_from_spec(_spec)
sys.modules["adder_ref_asm"] = adder_ref_asm
_spec.loader.exec_module(adder_ref_asm)
_spec = importlib.util.spec_from_file_location(
    "adder_ref_sim", HERE / "adder_ref_sim.py")
adder_ref_sim = importlib.util.module_from_spec(_spec)
sys.modules["adder_ref_sim"] = adder_ref_sim
_spec.loader.exec_module(adder_ref_sim)

MANIFEST = HERE / "agreement.json"
TRACES = HERE / "traces"
PRODUCT_ALIASES = "shift_alias"     # the product program this core cannot run


class Program(suite.Program):
    """A program assembled by the adder-ref assembler, from an absolute
    source path."""

    def __init__(self, suite_, data):
        self.source = Path(data["source"])
        super().__init__(suite_, data)

    def image(self):
        if self._image is None:
            self._image = adder_ref_asm.assemble(
                self.source.read_text(encoding="utf-8"),
                str(self.source.relative_to(REPO))).image
        return self._image


def _entries(manifest, skip=()):
    """Manifest entries with their sources resolved."""
    for entry in json.loads(Path(manifest).read_text(encoding="utf-8"))["programs"]:
        if entry["name"] not in skip:
            yield dict(entry, source=str(
                (Path(manifest).parent / entry["source"]).resolve()))


class Suite:
    def __init__(self, product=suite.MANIFEST, manifest=MANIFEST):
        self.programs, self.shared, self.add = {}, [], []
        for entries, names in ((_entries(product, {PRODUCT_ALIASES}), self.shared),
                               (_entries(manifest), self.add)):
            for data in entries:
                program = Program(self, data)
                if program.name in self.programs:
                    raise ValueError(f"program {program.name!r} named twice")
                self.programs[program.name] = program
                names.append(program.name)

    def program(self, name):
        if name not in self.programs:
            raise ValueError(f"no program named {name!r} in the suite")
        return self.programs[name]

    def runs(self):
        for program in self.programs.values():
            for run in program.runs:
                yield run


def simulate(run):
    """suite.simulate on the adder-ref simulator."""
    cpu = adder_ref_sim.Cpu(run.image(), run.schedule.env())
    rows, opcodes = [], set()
    error, refused = None, None
    for _ in range(run.cycles):
        fetching = cpu.phase == "fetch" and not cpu.halt
        try:
            row = cpu.step()
        except adder_ref_sim.SimError as refusal:
            rows, error, refused = list(cpu.trace), refusal, cpu.cycle
            break
        if fetching:
            opcodes.add(row["byte"])
        rows.append(row)
    return suite.SimResult(rows, opcodes, error, refused)


def sim_records(program):
    """traces.sim_records on the adder-ref simulator."""
    records = []
    for run in program.runs:
        result = simulate(run)
        if result.error is None:
            records.append(traces.record(run, run.image(), "agree", result.rows))
        else:
            records.append(traces.record(
                run, run.image(), "unwritten_read", result.rows,
                (result.refused, str(result.error))))
    return records


LOADED = Suite()
