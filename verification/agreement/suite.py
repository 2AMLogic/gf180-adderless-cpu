"""The agreement suite's programs (issue #68).

``suite.json`` names every program: its assembly source, how many cycles
it runs, and its input schedule (IRQ requests, the raw IRQ level, vectors
and port data).  Both sides take the image, the reset, the schedule and
the bus drivers from this one manifest: the simulator runs the image with
``sim/bench.Bench`` built from the schedule, and the RTL bench feeds the
same ``Bench`` the CPU's pins.  ``simulate()`` is the simulator side;
``verification/agreement/rtl_bench.py`` is the RTL side.

Numbers in the manifest are decimals or ``0x`` strings.  Reserved opcode
bytes go into the image directly (``patch``): the assembler refuses them.
Standard library only; ``sim/`` and ``asm/`` are loaded by path.
"""

import hashlib
import importlib.util
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent           # verification/agreement
REPO = HERE.parents[1]
MANIFEST = HERE / "suite.json"
TRACES = HERE / "traces"

AGREE = "agree"                    # the traces must agree (the default)
UNWRITTEN_READ = "unwritten_read"  # both sides must refuse the program


def _load(name, relative):
    """Import a standard-library module of this repo by path, without
    putting its directory on sys.path."""
    spec = importlib.util.spec_from_file_location(name, REPO / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


asm = _load("adderless_asm", "asm/adderless_asm.py")
sim = _load("adderless_sim", "sim/adderless_sim.py")
bench = _load("adderless_bench", "sim/bench.py")


def number(value):
    """A manifest number: an int, or a decimal / 0x / 0b string."""
    if isinstance(value, str):
        return int(value, 0)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise ValueError(f"{value!r} is not a number")


def _byte(value):
    value = number(value)
    if not 0 <= value <= 0xFF:
        raise ValueError(f"{value:#x} is not a byte")
    return value


def _word(value):
    value = number(value)
    if not 0 <= value <= 0x7FF:
        raise ValueError(f"{value:#x} is not an 11-bit address")
    return value


FULL = "full"   # stack rows spelled by physical entry, not oldest first


def parse_field(field, value):
    """A field value as the comparator writes it, from the manifest's
    spelling (hex strings, null).  A stack is the valid entries oldest
    first, or {"full": [eight entries]} by physical entry; the latter
    compares as the tuple (entries,)."""
    if field == "stack":
        if isinstance(value, dict) and set(value) == {FULL}:
            if len(value[FULL]) != 8:
                raise ValueError("a full stack row names exactly eight entries")
            return ([None if v is None else _word(v) for v in value[FULL]],)
        return None if value is None else [_word(v) for v in value]
    if field in ("pc", "addr"):
        return None if value is None else _word(value)
    if field in ("a", "byte", "strobe", "select", "bus"):
        return None if value is None else _byte(value)
    if field in ("r",):
        return None if value is None else [None if v is None else _byte(v)
                                           for v in value]
    if field in ("z", "c", "ie", "saved_z", "saved_c", "consume", "halt",
                 "ack"):
        if value not in (0, 1):
            raise ValueError(f"{field} must be 0 or 1, not {value!r}")
        return value
    if field == "bus_owner":
        return value
    raise ValueError(f"no trace field named {field!r}")


def parse_rows(expected):
    """[[cycle, {field: value}], ...] from the manifest -> the form
    compare.check_rows takes."""
    return [(number(cycle), {field: parse_field(field, value)
                             for field, value in fields.items()})
            for cycle, fields in expected]


class Schedule:
    """The outside world of one run, as the manifest spells it."""

    def __init__(self, data):
        unknown = set(data) - {"requests", "irq_high", "vectors", "ports"}
        if unknown:
            raise ValueError(f"unknown schedule keys: {sorted(unknown)}")
        self.requests = [(number(e0), _byte(vector))
                         for e0, vector in data.get("requests", [])]
        self.irq_high = [(number(first), None if last is None else number(last))
                         for first, last in data.get("irq_high", [])]
        self.vectors = [_byte(v) for v in data.get("vectors", [])]
        self.ports = {}
        for port, values in data.get("ports", {}).items():
            port = number(port)
            if not 0 <= port <= 7:
                raise ValueError(f"port {port} is not 0..7")
            self.ports[port] = ([_byte(v) for v in values]
                                if isinstance(values, list) else _byte(values))

    def env(self):
        """A fresh outside world for one run: the simulator's bench.Bench.
        Both sides call its drive() with the CPU's pins, so the IRQ
        schedule and the bus drivers are the same code on both."""
        ranges = self.irq_high

        def irq(cycle):
            return any(first <= cycle and (last is None or cycle <= last)
                       for first, last in ranges)

        return bench.Bench(requests=list(self.requests),
                           irq=irq if ranges else None,
                           vectors=list(self.vectors),
                           ports={p: (list(v) if isinstance(v, list) else v)
                                  for p, v in self.ports.items()})


class Run:
    """One boot of a program: an image, a schedule and a cycle count."""

    def __init__(self, program, data):
        self.program = program
        self.index = len(program.runs)
        self.cycles = number(data["cycles"])
        self.schedule = Schedule(data.get("schedule", {}))
        self.patches = [(number(address), _byte(value))
                        for address, value in data.get("patch", [])]
        self.image_of = data.get("image", program.name)   # a program name
        self.expect = data.get("expect", AGREE)
        if self.expect not in (AGREE, UNWRITTEN_READ):
            raise ValueError(f"{program.name}: unknown expectation "
                             f"{self.expect!r}")
        self.case = data.get("case", "")
        self.rows = parse_rows(data.get("rows", []))

    def image(self):
        """The 2,048-byte ROM this run boots."""
        image = bytearray(self.program.suite.program(self.image_of).image())
        for address, value in self.patches:
            image[address] = value
        return bytes(image)

    def __repr__(self):
        where = f" ({self.case})" if self.case else ""
        return f"<Run {self.program.name}{where}: {self.cycles} cycles>"


class Program:
    def __init__(self, suite, data):
        self.suite = suite
        self.name = data["name"]
        self.source = HERE / data["source"]
        self.runs = []
        self._image = None
        single = {key: data[key] for key in
                  ("cycles", "schedule", "patch", "image", "expect", "rows")
                  if key in data}
        if "each" in data:
            each = data["each"]
            for value in each["bytes"]:
                run = dict(single, patch=[[each["address"], value]],
                           case=f"byte {number(value):#04x} at "
                                f"{number(each['address']):#05x}")
                self.runs.append(Run(self, run))
        elif "runs" in data:
            for run in data["runs"]:
                self.runs.append(Run(self, dict(single, **run)))
        else:
            self.runs.append(Run(self, single))

    def image(self):
        """The assembled source as a 2,048-byte ROM image."""
        if self._image is None:
            self._image = asm.assemble(
                self.source.read_text(encoding="utf-8"),
                str(self.source.relative_to(REPO))).image
        return self._image

    def __repr__(self):
        return f"<Program {self.name}: {len(self.runs)} run(s)>"


class Suite:
    def __init__(self, path=MANIFEST):
        self.path = Path(path)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if set(data) != {"programs"}:
            raise ValueError("suite.json must have exactly a 'programs' key")
        self.programs = {}
        for entry in data["programs"]:
            program = Program(self, entry)
            if program.name in self.programs:
                raise ValueError(f"program {program.name} named twice")
            if not program.name.replace("_", "").isalnum():
                raise ValueError(f"program name {program.name!r}")
            self.programs[program.name] = program

    def program(self, name):
        if name not in self.programs:
            raise ValueError(f"no program named {name!r} in the suite")
        return self.programs[name]

    def runs(self):
        for program in self.programs.values():
            for run in program.runs:
                yield run


class SimResult:
    """What the simulator did with one run.

    rows is complete when error is None.  With an error (the records
    forbid what the program did) the rows stop at the cycle that failed,
    which ``refused`` names.  opcodes are the bytes fetched as opcodes,
    not as operands.
    """

    def __init__(self, rows, opcodes, error, refused=None):
        self.rows = rows
        self.opcodes = opcodes
        self.error = error
        self.refused = refused


def simulate(run):
    """Run the simulator on a run's image and schedule."""
    cpu = sim.Cpu(run.image(), run.schedule.env())
    rows, opcodes = [], set()
    error, refused = None, None
    for _ in range(run.cycles):
        fetching = cpu.phase == "fetch" and not cpu.halt
        try:
            row = cpu.step()
        except sim.SimError as refusal:
            # step() records the row of the failing cycle before the edge
            rows, error, refused = list(cpu.trace), refusal, cpu.cycle
            break
        if fetching:
            opcodes.add(row["byte"])
        rows.append(row)
    return SimResult(rows, opcodes, error, refused)


def image_sha256(image):
    return hashlib.sha256(image).hexdigest()
