"""Cycle-accurate instruction-level simulator of the adderless CPU.

Written from the ratified decision records (spec/decisions/0001..0005),
not from any RTL.  Standard library only.  One :meth:`Cpu.step` is one
clock cycle: it emits the trace row for the cycle and then applies the
cycle's closing rising edge.  See sim/README.md for the trace format and
for what is not modelled (all timing inside a cycle).
"""

ROM_BYTES = 2048
PC_MASK = 0x7FF
STACK_DEPTH = 8
VECTOR_PAGE = 0x700


class SimError(Exception):
    """The program or the environment did something the records forbid."""


class UnwrittenRead(SimError):
    """A general register was read before it was written (DR-0002/0005)."""


class BusError(SimError):
    """The data bus does not have exactly the required driver (DR-0003)."""


class BusContention(BusError):
    """Two or more drivers are enabled at once, whatever their values."""


def is_reserved(op):
    """True for the 50 reserved opcode bytes of DR-0001."""
    if op >> 6 == 0b10:
        return ((op >> 3) & 7) >= 0b101
    if op >> 6 != 0b11:
        return False
    if op >> 4 == 0b1100:
        return bool(op & 1)
    if op >> 4 == 0b1110:
        return op >= 0xE6
    return op >= 0xF8


class Idle:
    """Environment with IRQ low and nothing driving the bus."""

    def drive(self, cycle, ack, strobe, select):
        """Return (irq level sampled at the closing edge, {driver: byte})."""
        return False, {}


class Cpu:
    def __init__(self, image, env=None):
        self.env = env if env is not None else Idle()
        self.reset(image)

    def reset(self, image=None):
        """Apply reset (DR-0002).  Restarts the cycle count and the trace."""
        if image is not None:
            if len(image) != ROM_BYTES:
                raise ValueError(f"image must be {ROM_BYTES} bytes, got {len(image)}")
            self.image = bytes(image)
        self.cycle = 0
        self.trace = []
        self.a = 0
        self.r = [None] * 7  # R0..R6; None means never written
        self.pc = 0
        self.z = self.c = self.ie = 0
        self.saved_z = self.saved_c = 0
        self.halt = 0
        self.stack = [None] * STACK_DEPTH  # by physical entry; None = invalid
        self.sp = 0  # entry the next push writes
        self.sync1 = self.sync2 = 0
        self.phase = "fetch"
        self.op = 0
        self.target = 0

    def run(self, cycles):
        """Step ``cycles`` clock cycles and return their rows."""
        return [self.step() for _ in range(cycles)]

    # -- one clock cycle -------------------------------------------------

    def step(self):
        self.cycle += 1
        phase = "halted" if self.halt else self.phase
        consume = phase in ("fetch", "operand")
        byte = self.image[self.pc] if consume else None

        ack = int(phase == "ack")
        strobe = 1 << (self.op & 7) if phase == "out2" else 0
        select = 0
        if phase == "in2":
            select = 1 << (self.op & 7)
        elif phase == "fetch" and byte & 0xF8 == 0xD8:  # IN #p, cycle 1
            select = 1 << (byte & 7)

        irq, external = self.env.drive(self.cycle, ack, strobe, select)
        owner, bus = self._resolve_bus(phase, external)

        row = {
            "cycle": self.cycle,
            "a": self.a,
            "r": list(self.r),
            "pc": self.pc,
            "z": self.z,
            "c": self.c,
            "ie": self.ie,
            "saved_z": self.saved_z,
            "saved_c": self.saved_c,
            "stack": list(self.stack),
            "addr": self.pc,
            "consume": int(consume),
            "byte": byte,
            "halt": self.halt,
            "ack": ack,
            "strobe": strobe,
            "select": select,
            "bus_owner": owner,
            "bus": bus,
        }
        self.trace.append(row)
        self._edge(phase, byte, bus, int(bool(irq)))
        return row

    def _resolve_bus(self, phase, external):
        drivers = dict(external)
        if phase == "out2":
            if "cpu" in drivers:
                raise ValueError("'cpu' is not an external driver name")
            drivers["cpu"] = self.a
        if len(drivers) > 1:
            raise BusContention(
                f"cycle {self.cycle}: drivers {sorted(drivers)} enabled at once"
            )
        required = {
            "out2": "cpu",
            "in2": f"port{self.op & 7}",
            "ack": "irqc",
        }.get(phase)
        owner, value = next(iter(drivers.items()), (None, None))
        if owner != required:
            raise BusError(
                f"cycle {self.cycle}: bus driver is {owner}, required {required}"
            )
        if owner is not None and not (isinstance(value, int) and 0 <= value <= 0xFF):
            raise BusError(f"cycle {self.cycle}: {owner} drives unknown value {value!r}")
        return owner, value

    # -- closing edge ----------------------------------------------------

    def _edge(self, phase, byte, bus, irq):
        # The boundary sees stage two as it stood before this edge.
        pending = self.sync2
        self.sync2, self.sync1 = self.sync1, irq

        if phase == "halted":
            return
        retired = getattr(self, "_" + phase)(byte, bus)
        if not retired:
            return
        if self.ie and pending:  # DR-0004: resulting IE, Z, C and PC
            self.saved_z, self.saved_c = self.z, self.c
            self.ie = 0
            self.phase = "ack"
        else:
            waiting = phase == "wait" or (phase == "fetch" and self.op == 0xE2)
            self.phase = "wait" if waiting else "fetch"

    # Each phase method applies its cycle's closing edge and returns True
    # when that edge is an interrupt acceptance boundary.

    def _advance(self):
        self.pc = (self.pc + 1) & PC_MASK

    def _fetch(self, op, bus):
        self.op = op
        self._advance()
        if is_reserved(op):
            self.halt = 1  # halt wins over any eligible interrupt
            return False
        major = op >> 6
        if major == 0b00:
            value = self._read(op & 7)
            self._write((op >> 3) & 7, value)
            return True
        if major == 0b01:
            self._group((op >> 3) & 7, op & 7)
            return True
        if major == 0b10 or op >> 4 == 0b1100 or op >> 4 == 0b1111:
            self.phase = "operand"
            return False
        if op >> 4 == 0b1101:
            self.phase = "in2" if op & 8 else "out2"
            return False
        if op == 0xE0:
            self.phase = "ret2"
            return False
        if op == 0xE1:
            self.phase = "rei2"
            return False
        if op == 0xE4:
            self.c = 0
        elif op == 0xE5:
            self.c = 1
        return True  # WAI (0xE2), NOP (0xE3), CLC, STC

    def _operand(self, byte, bus):
        op = self.op
        self._advance()
        if op >> 4 == 0b1100:  # MOV r,#imm8
            self._write((op >> 1) & 7, byte)
            self.z = int(byte == 0)
            return True
        self.target = ((op & 7) << 8) | byte
        if op >> 4 == 0b1111:  # CALL
            self.phase = "call3"
            return False
        ccc = (op >> 3) & 7
        if ccc == 0:  # JMP
            self.pc = self.target
            return True
        taken = (self.z, 1 - self.z, self.c, 1 - self.c)[ccc - 1]
        if taken:
            self.phase = "branch3"
            return False
        return True

    def _branch3(self, byte, bus):
        self.pc = self.target
        return True

    def _call3(self, byte, bus):
        self._push(self.pc)
        self.pc = self.target
        return True

    def _ret2(self, byte, bus):
        self.pc = self._pop()
        return True

    def _rei2(self, byte, bus):
        self.target = self._pop()
        self.phase = "rei3"
        return False

    def _rei3(self, byte, bus):
        self.pc = self.target
        self.z, self.c = self.saved_z, self.saved_c
        self.ie = 1
        return True

    def _out2(self, byte, bus):
        return True

    def _in2(self, byte, bus):
        self.a = bus
        self.z = int(bus == 0)
        return True

    def _wait(self, byte, bus):
        return True

    def _ack(self, byte, bus):
        self.target = VECTOR_PAGE | bus
        self._push(self.pc)
        self.phase = "redirect"
        return False

    def _redirect(self, byte, bus):
        self.pc = self.target
        self.phase = "fetch"
        return False

    # -- state helpers ---------------------------------------------------

    def _read(self, field):
        if field == 0:
            return self.a
        # MOV X,X is a read like any other (DR-0007).
        value = self.r[field - 1]
        if value is None:
            raise UnwrittenRead(f"cycle {self.cycle}: read of unwritten R{field - 1}")
        return value

    def _write(self, field, value):
        if field == 0:
            self.a = value
        else:
            self.r[field - 1] = value

    def _group(self, ooo, field):
        if ooo == 0:  # INC: fixed step, carry means "was all ones"
            old = self._read(field)
            new = (old + 1) & 0xFF
            self._write(field, new)
            self.c, self.z = int(old == 0xFF), int(new == 0)
        elif ooo == 1:  # DEC
            old = self._read(field)
            new = (old - 1) & 0xFF
            self._write(field, new)
            self.c, self.z = int(old == 0x00), int(new == 0)
        elif ooo in (2, 3, 4):  # AND, OR, XOR
            value = self._read(field)
            if ooo == 2:
                self.a &= value
            elif ooo == 3:
                self.a |= value
            else:
                self.a ^= value
            self.z = int(self.a == 0)
        elif ooo == 5:  # CMP
            value = self._read(field)
            self.z, self.c = int(self.a == value), int(self.a < value)
        elif ooo == 6:  # SHL (rrr ignored)
            self.c = self.a >> 7
            self.a = (self.a << 1) & 0xFF
            self.z = int(self.a == 0)
        else:  # SHR (rrr ignored)
            self.c = self.a & 1
            self.a >>= 1
            self.z = int(self.a == 0)

    def _push(self, value):
        self.stack[self.sp] = value  # a ninth push overwrites the oldest
        self.sp = (self.sp + 1) % STACK_DEPTH

    def _pop(self):
        top = (self.sp - 1) % STACK_DEPTH
        value = self.stack[top]
        if value is None:
            return 0x000  # underflow; the index stays (DR-0007)
        self.stack[top] = None
        self.sp = top
        return value
