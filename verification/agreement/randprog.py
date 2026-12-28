"""Random legal programs from a seed, with their input schedules (issue #104).

``generate(seed)`` returns a :class:`RandomRun`: a 2,048-byte image and the
outside world it runs against (IRQ requests with their vectors, and the
bytes each port returns).  It has what ``suite.simulate`` and the RTL bench
take from a directed run: ``image()``, ``schedule`` and ``cycles``.  The
same seed gives the same image and schedule in any process.

**The defined end.**  Every program finishes by fetching one reserved opcode
byte at its ``end`` label, which halts the core (DR-0001).  A run is that
many cycles plus ``TAIL`` halted ones.  A program that has not halted within
``CYCLE_LIMIT`` cycles, or halts anywhere else, raises :class:`EndError`: it
is never cut short and compared.

Legal and finite by construction:

- R0..R6 are all written before anything else runs, so no read is of an
  unwritten register (DR-0002).
- Branches go forward, except one loop shape counted down in R6, which no
  other generated instruction writes.
- Subroutines only call deeper ones (two levels), so at most five nested
  interrupts plus a helper fit the eight-entry stack.
- ``WAI`` appears only in code that runs with IE set.  When the core waits
  with no request left, one is added after the current cycle, which cannot
  change any earlier cycle.
- A program has either loops or a handler helper that returns with an early
  REI (nested interrupts), never both: a nested entry replaces the saved
  flags (DR-0004), which could disturb a loop's exit test.
- Every port has more data than any program reads.

Standard library only.
"""

import hashlib
import json
import random

from . import suite

CYCLE_LIMIT = 10_000       # cycles within which a program must halt
TAIL = 4                   # halted cycles compared after the end
MAX_REQUESTS = 5           # planned IRQ requests (stack bound, above)
PORT_BYTES = 512           # data scheduled per port
RESERVED = tuple(op for op in range(256) if suite.sim.is_reserved(op))

COUNTER = "R6"                                     # loop counter only
WRITABLE = ("A", "R0", "R1", "R2", "R3", "R4", "R5")
READABLE = WRITABLE + (COUNTER,)
CONDITIONS = ("JZ", "JNZ", "JC", "JNC")
EDGES = (0x00, 0x01, 0x7F, 0x80, 0xFE, 0xFF)


class EndError(Exception):
    """A generated program missed its defined end."""


class _Writer:
    def __init__(self, rng):
        self.rng = rng
        self.lines = []
        self.labels = 0

    def label(self):
        self.labels += 1
        return f"L{self.labels}"

    def emit(self, text):
        self.lines.append(f"        {text}")

    def mark(self, label):
        self.lines.append(f"{label}:")

    def immediate(self):
        rng = self.rng
        return rng.choice(EDGES) if rng.random() < 0.4 else rng.randrange(256)

    def plain(self):
        """One instruction with no control transfer."""
        rng = self.rng
        kind = rng.choices(
            ("mov", "imm", "unary", "logic", "shift", "in", "out", "flag"),
            (14, 12, 16, 22, 8, 9, 9, 10))[0]
        if kind == "mov":
            self.emit(f"MOV {rng.choice(WRITABLE)},{rng.choice(READABLE)}")
        elif kind == "imm":
            target = rng.choice(WRITABLE)
            name = "LDA" if target == "A" else "MOV"
            self.emit(f"{name} {target},#{self.immediate():#04x}")
        elif kind == "unary":
            self.emit(f"{rng.choice(('INC', 'DEC'))} {rng.choice(WRITABLE)}")
        elif kind == "logic":
            name = rng.choice(("AND", "OR", "XOR", "CMP"))
            self.emit(f"{name} A,{rng.choice(READABLE)}")
        elif kind == "shift":
            self.emit(rng.choice(("SHL", "SHR")))
        elif kind in ("in", "out"):
            self.emit(f"{kind.upper()} #{rng.randrange(8)}")
        else:
            self.emit(rng.choice(("NOP", "CLC", "STC")))

    def block(self, items, callees=(), wai=False):
        """``items`` random items: instructions, forward branches over some
        of the following items, calls to ``callees`` and, with ``wai``,
        WAI."""
        rng = self.rng
        pending = []                       # [items still to skip, label]
        for _ in range(items):
            roll = rng.random()
            if roll < 0.18:
                label = self.label()
                name = "JMP" if rng.random() < 0.15 else rng.choice(CONDITIONS)
                self.emit(f"{name} {label}")
                pending.append([rng.randrange(4), label])
            elif roll < 0.27 and callees:
                self.emit(f"CALL {rng.choice(callees)}")
            elif roll < 0.31 and wai:
                self.emit("WAI")
            else:
                self.plain()
            for skip in pending:
                skip[0] -= 1
            for skip in [s for s in pending if s[0] < 0]:
                self.mark(skip[1])
                pending.remove(skip)
        for _, label in pending:
            self.mark(label)

    def loop(self, callees, wai):
        top = self.label()
        self.emit(f"MOV {COUNTER},#{self.rng.randrange(1, 5)}")
        self.mark(top)
        self.block(self.rng.randrange(2, 9), callees, wai)
        self.emit(f"DEC {COUNTER}")
        self.emit(f"JNZ {top}")

    def routine(self, name, items, ending, callees=(), wai=False):
        self.mark(name)
        self.block(items, callees, wai)
        self.emit(ending)


def source(rng):
    """-> (assembly source, the handlers' labels).  ``end`` holds a NOP
    that generate() replaces with a reserved byte."""
    w = _Writer(rng)
    nesting = rng.random() < 0.3

    registers = [f"R{i}" for i in range(7)]
    rng.shuffle(registers)
    for name in registers:
        w.emit(f"MOV {name},#{w.immediate():#04x}")

    # IE is still clear here (unless a subroutine returns with REI), so no
    # WAI in this stretch or in what it calls.
    w.block(rng.randrange(0, 12), ("s0", "t0"))
    w.emit("CALL enable")
    for _ in range(rng.randrange(2, 6)):
        callees = ("s0", "s1", "t0", "t1")
        if not nesting and rng.random() < 0.4:
            w.loop(callees, wai=True)
        else:
            w.block(rng.randrange(4, 20), callees, wai=True)
    w.mark("end")
    w.emit("NOP")

    w.mark("enable")
    w.emit("REI")
    for name, callees, wai in (("s0", ("t0",), False),
                               ("s1", ("t0", "t1"), True),
                               ("t0", (), False), ("t1", (), True)):
        w.routine(name, rng.randrange(0, 7), rng.choice(("RET", "RET", "REI")),
                  callees, wai)

    helper = "early" if nesting else "helper"
    w.routine(helper, rng.randrange(1, 4), "REI" if nesting else "RET")

    w.lines.append("        .org 0x700")
    handlers = [f"isr{i}" for i in range(rng.randrange(1, 4))]
    for name in handlers:
        w.routine(name, rng.randrange(0, 8), "REI", (helper,))
    return "\n".join(w.lines) + "\n", handlers


class RandomRun:
    """One generated program and its schedule."""

    def __init__(self, seed, text, image, data, cycles):
        self.seed = seed
        self.source = text
        self._image = image
        self.data = data                       # the schedule, as a manifest's
        self.schedule = suite.Schedule(data)
        self.cycles = cycles

    def image(self):
        return self._image

    def digest(self):
        """SHA-256 over the image, the schedule and the length."""
        text = json.dumps({"image": self._image.hex(), "schedule": self.data,
                           "cycles": self.cycles}, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()

    def __repr__(self):
        return f"<RandomRun seed {self.seed}: {self.cycles} cycles>"


def parse_seeds(text):
    """"0-19" or "3,7,11-12" -> the list of seeds."""
    seeds = []
    for part in text.split(","):
        first, _, last = part.partition("-")
        seeds += range(int(first), int(last or first) + 1)
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError(f"seeds {text!r}: empty or repeated")
    return seeds


def run_to_end(image, data, end, rng, vectors, limit=CYCLE_LIMIT):
    """Simulate until the core halts, adding to ``data["requests"]`` when it
    waits with none left.  -> the cycle count of the run (with TAIL).

    Raises EndError when the program does not halt at ``end`` within
    ``limit`` cycles, or waits with IE clear; SimError passes through."""
    env = suite.Schedule(data).env()
    cpu = suite.sim.Cpu(image, env)
    while cpu.cycle < limit:
        row = cpu.step()
        if row["halt"]:
            stopped = (row["pc"] - 1) & suite.sim.PC_MASK
            if stopped != end:
                raise EndError(f"halted at {stopped:#05x}, not at the end "
                               f"label {end:#05x} (cycle {row['cycle']})")
            return row["cycle"] - 1 + TAIL
        if (cpu.phase == "wait" and not env.requests
                and not (cpu.sync1 or cpu.sync2)):
            if not cpu.ie:
                raise EndError(f"waits with IE clear at cycle {cpu.cycle}")
            request = [cpu.cycle + 1 + rng.randrange(6), rng.choice(vectors)]
            data["requests"].append(request)
            env.requests.append(tuple(request))
    raise EndError(f"not at its end after {limit} cycles")


def generate(seed):
    """The program and schedule of ``seed``."""
    rng = random.Random(seed)
    text, handlers = source(rng)
    program = suite.asm.assemble(text, f"seed {seed}")
    end = program.labels["end"]
    image = bytearray(program.image)
    image[end] = rng.choice(RESERVED)
    image = bytes(image)
    vectors = [program.labels[name] & 0xFF for name in handlers]
    data = {
        "requests": sorted([rng.randrange(1, 300), rng.choice(vectors)]
                           for _ in range(rng.randrange(1, MAX_REQUESTS + 1))),
        "ports": {str(port): [rng.randrange(256) for _ in range(PORT_BYTES)]
                  for port in range(8)},
    }
    try:
        cycles = run_to_end(image, data, end, rng, vectors)
    except (EndError, suite.sim.SimError) as error:
        raise EndError(f"seed {seed}: {error}") from error
    return RandomRun(seed, text, image, data, cycles)
