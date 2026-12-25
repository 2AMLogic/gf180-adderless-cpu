#!/usr/bin/env python3
"""Source gate for the CPU RTL (issue #66).

Two checks, both on source text:

1. No adder (DR-0001): no word-level arithmetic or magnitude operator in
   any rtl/*.v file (rtl/smoke_reg.v, the toolchain exercise, is not CPU
   datapath).  Rejected: + - * / % (including +: and -: part selects),
   < > >=, and <= used as a comparison.  Accepted: nonblocking <=,
   shifts << >>, sensitivity lists @*, constant bit ranges.
2. The CPU top module's port list is exactly DR-0003's signal table plus
   clock and reset.

This reads source only.  It is not the mapped-netlist adder check of
DR-0001 § Verification method step 3, which needs synthesis.

Exit codes: 0 pass, 1 check failure, 2 could-not-run.  Stdlib only.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
NOT_DATAPATH = {"smoke_reg.v"}
TOP_FILE = "adderless_cpu.v"
TOP_MODULE = "adderless_cpu"

# name -> (direction, width)
TOP_PORTS = {
    "clk": ("input", 1), "rst_n": ("input", 1),
    "prog_addr": ("output", 11), "prog_data": ("input", 8),
    "strobe": ("output", 8), "select": ("output", 8),
    "data": ("inout", 8), "irq": ("input", 1),
    "ack": ("output", 1), "halt": ("output", 1),
}

TOKEN_RE = re.compile(
    r"(?P<skip>//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\""
    r"|`(?:timescale|default_nettype)[^\n]*|\s+)"
    r"|(?P<tok>\d*'[sS]?[bBoOdDhH][0-9a-fA-FxXzZ_?]+"
    r"|[A-Za-z_$`\\][A-Za-z0-9_$]*|\d[\d_]*"
    r"|@\s*\(\s*\*\s*\)|@\s*\*"
    r"|<<<|>>>|===|!==|<<|>>|<=|>=|==|!=|&&|\|\||\*\*|~&|~\||~\^|\^~"
    r"|.)",
    re.S)

FORBIDDEN = {"+", "-", "*", "/", "%", "**", "<", ">", ">="}
BOUNDARY = {";", "begin", "end", "else", ")"}
NAME_RE = re.compile(r"[A-Za-z_\\][A-Za-z0-9_$]*$")
KEYWORDS = {"begin", "end", "else", "assign", "if", "case", "return"}


def tokenize(text: str) -> list:
    """-> [(token, line)] with comments, strings and directives removed."""
    out, line = [], 1
    for m in TOKEN_RE.finditer(text):
        if m.group("tok") is not None:
            out.append((m.group("tok"), line))
        line += m.group(0).count("\n")
    return out


def skip_group(toks: list, i: int, close: str, open_: str) -> int:
    """toks[i] == close: -> index before the matching opener."""
    depth = 0
    while i >= 0:
        if toks[i][0] == close:
            depth += 1
        elif toks[i][0] == open_:
            depth -= 1
            if depth == 0:
                return i - 1
        i -= 1
    return -1


def is_nonblocking(toks: list, at: int) -> bool:
    """True when the <= at toks[at] assigns: what precedes it is exactly
    one lvalue standing at the start of a statement."""
    i = at - 1
    while i >= 0 and toks[i][0] == "]":
        i = skip_group(toks, i, "]", "[")
    if i >= 0 and toks[i][0] == "}":
        i = skip_group(toks, i, "}", "{")
    elif i >= 0 and NAME_RE.match(toks[i][0]) and toks[i][0] not in KEYWORDS:
        i -= 1
    else:
        return False
    if i < 0 or toks[i][0] in BOUNDARY:
        return True
    if toks[i][0] == ":":
        # a case label or block name, not the else arm of a ?: expression
        j = i - 1
        while j >= 0 and toks[j][0] not in (";", "begin", "end"):
            if toks[j][0] == "?":
                return False
            j -= 1
        return True
    return False


def operator_findings(text: str) -> list:
    """-> [(line, operator)]."""
    toks = tokenize(text)
    found = []
    for i, (tok, line) in enumerate(toks):
        if tok in FORBIDDEN:
            found.append((line, tok))
        elif tok == "<=" and not is_nonblocking(toks, i):
            found.append((line, "<= (comparison)"))
    return found


def port_findings(text: str) -> list:
    """-> [reasons] comparing the top module's ANSI port list."""
    code = " ".join(t for t, _ in tokenize(text))
    m = re.search(rf"\bmodule {TOP_MODULE} \((.*?)\) ;", code)
    if not m:
        return [f"module {TOP_MODULE} with a port list not found"]
    ports = {}
    for decl in m.group(1).split(","):
        d = re.fullmatch(
            r"\s*(input|output|inout) (?:wire |reg )?"
            r"(?:\[ (\d+) : 0 \] )?(\w+)\s*", decl)
        if not d:
            return [f"unparsed port declaration: {decl.strip()!r}"]
        ports[d.group(3)] = (d.group(1), int(d.group(2) or 0) + 1)
    return [f"port {n}: expected {TOP_PORTS.get(n)}, found {ports.get(n)}"
            for n in sorted(set(ports) | set(TOP_PORTS))
            if ports.get(n) != TOP_PORTS.get(n)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--rtl", default=str(REPO / "rtl"),
                    help="RTL directory to check")
    args = ap.parse_args()
    rtl = Path(args.rtl)
    files = sorted(p for p in rtl.glob("**/*")
                   if p.suffix in (".v", ".vh", ".sv", ".svh")
                   and p.name not in NOT_DATAPATH)
    if not (rtl / TOP_FILE).is_file():
        print(f"COULD_NOT_RUN: {rtl / TOP_FILE} not found")
        return 2
    reasons = []
    for path in files:
        for line, op in operator_findings(path.read_text(encoding="utf-8")):
            reasons.append(f"{path.name}:{line}: word-level operator {op}")
    reasons += [f"{TOP_FILE}: {r}" for r in
                port_findings((rtl / TOP_FILE).read_text(encoding="utf-8"))]
    for r in reasons:
        print(f"RTL_VIOLATION: {r}")
    print(f"checked {len(files)} RTL file(s): "
          f"{'FAIL' if reasons else 'PASS'}")
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
