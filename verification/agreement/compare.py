"""Comparator of paired simulator and RTL traces (DR-0005, agreement rule).

``compare(sim, rtl)`` walks both traces from cycle 1 and reports the first
cycle and field that differ.  Exactly two things are masked, both written
``null`` in a trace: a general register never written since reset, and an
invalid return-stack entry.  Nothing else is: a ``null`` where the other
side has a value, or a string where a value belongs (how the RTL side
records unknown bits), fails.  A missing, extra or shifted row fails even
when the final state matches, and so does a trace that ends early or late.

Every row carries the keys of ``sim/README.md``'s trace format.
Standard library only.
"""

from collections import namedtuple

FIELDS = ("cycle", "a", "r", "pc", "z", "c", "ie", "saved_z", "saved_c",
          "stack", "addr", "consume", "byte", "halt", "ack", "strobe",
          "select", "bus_owner", "bus")

BITS = {"z", "c", "ie", "saved_z", "saved_c", "consume", "halt", "ack"}
LIMITS = {"cycle": None, "a": 0xFF, "pc": 0x7FF, "addr": 0x7FF,
          "byte": 0xFF, "strobe": 0xFF, "select": 0xFF, "bus": 0xFF,
          "r": 0xFF, "stack": 0x7FF}
SLOTS = {"r": 7, "stack": 8}        # lists whose entries may be null
MAY_BE_NULL = {"byte", "bus", "bus_owner"}

AGREE = "agree"
BLOCKING = ("schema", "empty")      # nothing was compared: never a verdict

Verdict = namedtuple("Verdict", "ok kind cycle field reason rows")


def _show(value):
    if value is None:
        return "none"
    if isinstance(value, str):
        return f"unknown bits {value!r}"
    return f"{value:#x}"


def _is_int(value, limit):
    return (isinstance(value, int) and not isinstance(value, bool)
            and value >= 0 and (limit is None or value <= limit))


def _schema(rows, side):
    """Why ``rows`` is not a trace in the simulator's format, or None."""
    if not isinstance(rows, list):
        return f"{side}: trace is a {type(rows).__name__}, not a list of rows"
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != set(FIELDS):
            return (f"{side}: row {i + 1} does not have exactly the keys "
                    f"of the trace format")
        for field in FIELDS:
            value = row[field]
            where = f"{side} cycle {row['cycle']}: {field}"
            if isinstance(value, str) and side == "rtl":
                continue                # unknown bits; compare() reports them
            if field in SLOTS:
                entries = value if isinstance(value, list) else []
                unknown_ok = side == "rtl"   # unknown bits; compare() reports them
                if not (isinstance(value, list) and len(value) == SLOTS[field]
                        and all(v is None or _is_int(v, LIMITS[field])
                                or (unknown_ok and isinstance(v, str))
                                for v in entries)):
                    return f"{where} is not a list of {SLOTS[field]} values"
            elif field == "bus_owner":
                if not (value is None or isinstance(value, str)):
                    return f"{where} is not a driver name or null"
            elif field in BITS:
                if value not in (0, 1) or isinstance(value, bool):
                    return f"{where} is not 0 or 1"
            elif field in MAY_BE_NULL:
                if value is not None and not _is_int(value, LIMITS[field]):
                    return f"{where} is not a byte or null"
            elif not _is_int(value, LIMITS[field]):
                return f"{where} is not in range"
    return None


def _same(prefix, other, ignore=()):
    """Field-wise equality of two equal-length lists of rows."""
    if len(prefix) != len(other):
        return False
    return all(not _difference(a, b, ignore) for a, b in zip(prefix, other))


def _difference(want, got, ignore=()):
    """First differing field of two rows, or None.

    want: the simulator's row (the reference for validity); got: the RTL's.
    -> (field, kind, want, got) with kind in {"unknown", "validity",
    "field"}.
    """
    for field in FIELDS:
        if field in ignore:
            continue
        a, b = want[field], got[field]
        if field in SLOTS:
            for i, (x, y) in enumerate(zip(a, b)):
                name = f"{field}[{i}]"
                if x is None:
                    continue            # never written / invalid: masked
                if isinstance(x, str) or isinstance(y, str):
                    return name, "unknown", x, y
                if y is None:
                    return name, "validity", x, y
                if x != y:
                    return name, "field", x, y
        elif field != "bus_owner" and (isinstance(a, str) or isinstance(b, str)):
            return field, "unknown", a, b
        elif a != b:
            return field, "field", a, b
    return None


def _verdict(kind, rows, cycle=None, field=None, reason=""):
    return Verdict(kind == AGREE, kind, cycle, field, reason, rows)


def compare(sim, rtl, what=""):
    """Compare a simulator trace with an RTL trace, both from cycle 1.

    -> Verdict.  ``kind`` says why the traces disagree:
      agree        every field of every row matches
      schema       a trace is not in the trace format
      empty        a trace has no rows (nothing was compared)
      start        a trace does not begin at cycle 1
      unknown      a defined value has an unknown bit
      validity     a register or stack entry is valid on one side only
      field        two defined values differ
      missing_row  the RTL runs one cycle ahead from a row it has no row for
      extra_row    the RTL runs one cycle behind from an extra row
      early_end    the RTL trace ends before the simulator's
      late_end     the RTL trace goes on after the simulator's
    ``cycle`` and ``field`` name the first difference; ``rows`` is the
    number of rows compared before it.
    """
    label = f"{what}: " if what else ""
    problem = _schema(sim, "sim") or _schema(rtl, "rtl")
    if problem:
        return _verdict("schema", 0, reason=label + problem)
    if not sim or not rtl:
        return _verdict("empty", 0, reason=(
            label + f"simulator trace has {len(sim)} rows, RTL trace "
            f"{len(rtl)}; nothing was compared"))
    for side, rows in (("simulator", sim), ("RTL", rtl)):
        if rows[0]["cycle"] != 1:
            return _verdict("start", 0, rows[0]["cycle"], "cycle",
                            label + f"{side} trace starts at cycle "
                            f"{rows[0]['cycle']}, not 1")
    common = min(len(sim), len(rtl))
    for i in range(common):
        difference = _difference(sim[i], rtl[i])
        if not difference:
            continue
        field, kind, want, got = difference
        cycle = sim[i]["cycle"]
        where = f"cycle {cycle}, field {field}"
        # A row that is missing or extra shows up as a difference from
        # that row on; recognise it when the rest still lines up.
        after = len(sim) - i - 1
        if (kind != "unknown" and i + after < len(rtl)
                and _same(sim[i + 1:], rtl[i:i + after], ignore=("cycle",))):
            return _verdict("missing_row", i, cycle, field, (
                label + f"cycle {cycle}: the RTL trace has no row for this "
                f"cycle and runs one cycle ahead from here (first difference "
                f"{where}: simulator {field} {_show(want)}, RTL "
                f"{_show(got)})"))
        after = len(rtl) - i - 1
        if (kind != "unknown" and i + after < len(sim)
                and _same(sim[i:i + after], rtl[i + 1:], ignore=("cycle",))):
            return _verdict("extra_row", i, cycle, field, (
                label + f"cycle {cycle}: the RTL trace has an extra row "
                f"here and runs one cycle behind from it (first difference "
                f"{where}: simulator {field} {_show(want)}, RTL "
                f"{_show(got)})"))
        if kind == "unknown":
            return _verdict(kind, i, cycle, field, (
                label + f"{where}: an unknown bit in a defined value "
                f"(simulator {_show(want)}, RTL {_show(got)})"))
        if kind == "validity":
            return _verdict(kind, i, cycle, field, (
                label + f"{where}: simulator {_show(want)}, RTL "
                f"{_show(got)} (the RTL side has no value)"))
        return _verdict(kind, i, cycle, field, (
            label + f"{where}: simulator {_show(want)}, RTL {_show(got)}"))
    if len(rtl) < len(sim):
        return _verdict("early_end", common, reason=(
            label + f"the RTL trace ends at cycle {rtl[-1]['cycle']}; the "
            f"simulator's has {len(sim) - len(rtl)} more row(s), the last "
            f"at cycle {sim[-1]['cycle']}"))
    if len(rtl) > len(sim):
        return _verdict("late_end", common, reason=(
            label + f"the RTL trace has {len(rtl) - len(sim)} extra row(s) "
            f"after cycle {sim[-1]['cycle']}, the last at cycle "
            f"{rtl[-1]['cycle']}"))
    return _verdict(AGREE, common)


def rows_differ(want, got):
    """Field-wise difference of two single rows, as (field, kind, want,
    got), or None.  Used for the record's expected rows."""
    return _difference(want, got)


def check_rows(rows, expected, what=""):
    """Check a trace against rows written out from a decision record.

    expected: [(cycle, {field: value})].  A list field is given in short
    form: the valid stack entries, oldest first.  -> the first problem as
    a string, or None.
    """
    label = f"{what}: " if what else ""
    by_cycle = {row["cycle"]: row for row in rows}
    for cycle, fields in expected:
        if cycle not in by_cycle:
            return (f"{label}no row for cycle {cycle} of the record's table")
        row = by_cycle[cycle]
        for field, value in fields.items():
            if field == "stack" and isinstance(value, tuple):
                actual = list(row["stack"])      # by physical entry
            elif field == "stack":
                actual = [v for v in row["stack"] if v is not None]
            else:
                actual = row[field]
            if actual == (value[0] if isinstance(value, tuple) else value):
                continue
            want = value[0] if isinstance(value, tuple) else value
            shown = (lambda v: v if isinstance(v, list) else _show(v))
            return (f"{label}cycle {cycle}, field {field}: the trace has "
                    f"{shown(actual)}, the record {shown(want)}")
    return None
