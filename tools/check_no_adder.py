#!/usr/bin/env python3
"""Mapped-netlist no-adder check (DR-0001, verification method step 3; #67).

Reads a gate-level Verilog netlist and the cell functions, writes a cone
inventory and a verdict (JSON).  Also reads the elaborated design (Yosys
`proc; write_json`) and refuses word arithmetic there.

METHOD.  Every verdict comes from logic functions (BDDs).  Net, instance,
port and module names are only copied into the report -- with one
exception, the word of a source (HOW WORDS ARE IDENTIFIED), which is read
from the elaborated design's names and can only set a carry signature
aside, never create or excuse anything else.

Sources are the module's input bits and the flip-flop and latch outputs.
A cone ends at every output bit, every flip-flop or latch input pin and
every gate output that drives nothing.  Four things fail a netlist:

1. Any `addf`/`addh` instance of any drive strength (by cell name; this is
   the one test that reads a netlist name, and it is the library's cell
   name).
2. A two-word carry signature on ANY gate output, not only cone ends: some
   setting of the other sources leaves the function as x ^ y ^ (u AND v),
   up to input and output inversion, in four distinct sources, AND the
   four sources form a carry chain (THE TWO-WORD RULE).  Bit 1 and above
   of any two-word sum or difference has this form (ripple, lookahead,
   carry-select or not, shifted operand or not, selected through a mux or
   not), since setting the sources is "each control selection".  Every
   witness of a gate is judged; the first one set aside does not set the
   gate aside.
3. A cone end that matches none of these classes ("unclassified"):
     constant, wire (copy or inversion: shifts and moves)
     reduction   AND or OR of literals
     bitwise     any function of exactly two sources
     step        x ^ AND(lower bits) is +1; x ^ AND(inverted bits) is -1
     comparator  peeled pair by pair: (x, y) unequal decides a constant,
                 x == y defers to the remaining pairs
     mux         some source s whose two cofactors are themselves in these
                 classes and either use different sources, or are both
                 wires/two-source functions with s not interchangeable with
                 their sources (which keeps majority and parity out)
4. An unknown cell, undriven or multiply driven net, combinational loop, or
   a construct this reader does not parse.  Nothing is skipped.

HOW WORDS ARE IDENTIFIED.  A step word is rebuilt from the functions: bit
0 is a cone equal to NOT v, and bit k a cone equal to x ^ AND(bits 0..k-1)
(inverted bits for -1).  A comparator's two words and their order come
from the pair-by-pair peel.  Bitwise and mux cones list their sources and
the select.  These never read a name.

THE TWO-WORD RULE (DR-0001 rule 3, in its terms).  A carry signature
(x, y, u, v) is a two-word carry -- a failure -- only when x and y are
bits of two different DATA words and u, v are the same lower bit of those
two words.  A data word is any word DR-0001 rule 3 protects: a register,
the program counter, a stack entry, the stack index, input data or an
operand immediate.  The design declares which words or fields are control
(an opcode field, the cycle state); a decoder may combine bits of those,
and bits of one word with each other, without being an adder.  Each
source's word comes from the elaborated design's names: the netlist
source `a[3]` is bit 3 of the elaborated word `a`.  A netlist alias of a
source, and every other elaborated word holding the same bit (a field
packed into a wider vector), gives it another reading; a signature is set
aside only if every reading sets it aside.  Two words that each hold both
operands are not two words.  A source that is no bit of any elaborated
word, under any of its names, has an unknown word: it excuses nothing and
may be any carry bit.  The
positions are compared through one shift: x = X[k] and y = Y[k-d] (an
operand may be shifted, a + (r << 1)), and the carry must be X[j] and
Y[j-d] with j < k.  Without an elaborated design no source has a word
and every signature is a two-word carry.

LIMITS.
* A magnitude comparator and a subtractor that keeps only its borrow are
  the SAME Boolean function.  If synthesis has removed every difference bit,
  the netlist is a comparator and passes.  The subtractor is caught here only
  while difference logic survives in the netlist, and by the pre-mapping
  check when it was written with `-`.
* A one-bit sum is XOR; it passes as `bitwise`.
* Addition of a constant other than +1/-1 is not a two-word sum.  Some
  such bits fall into the mux class (cofactors that are wires or XORs).
  Neither is a sum of one word with a shifted copy of itself (a * 3): the
  rule needs two words.  Likewise two fields of one vector that the
  design never names separately are read as one word.
* The classes are strict.  Decode or control logic that DR-0001 does not
  forbid can come out "unclassified".  It also sets unreachable state
  encodings.  Both are failures to look at, not reasons to loosen it.
* Flip-flops bound the cones: arithmetic spread over several clock cycles
  (a bit-serial adder) is not seen.  Latches are checked both closed (a
  boundary) and open (a D-to-Q gate); latches on more than one enable are
  reported as incomplete.  Three-state cells fail.
* A search or BDD budget that runs out is a failure, reported under
  `incomplete` with the gate or cone it stopped at, never as a pass.

SCALE (issues #81, #84).  Every cone is built in its own BDD, numbered from
the cone end (a shared order made a CPU-sized netlist exhaust the node
budget), and a gate output's carry test runs once, in the first cone it
is met in.  Up to EXACT_SUPPORT sources the region test is exhaustive
and finds every witness; the first is judged for the record.  Above that,
the chain search enumerates only the quadruples the two-word rule can
accept -- two words, one shift, the carry below the operands -- and tests
each exhaustively; it needs the words, so it runs on an elaborated
design, and it never splits a source.  Without words a wide gate falls
back to restricting one source at a time, the source most gate functions
of the cone depend on first, within SEARCH_BUDGET residuals; that search
can find a signature but cannot rule one out once it has split a binate
source, so a wide gate with nothing found is then `incomplete`.  Cone
classification gives up after MUX_BUDGET functions and tests for a
comparator only up to EXACT_SUPPORT sources; either limit is reported as
`incomplete`.  The mux search tries the select whose cofactors use the
fewest sources first, which is the select that splits a leaf off a tree.

Exit codes: 0 pass, 1 check failure, 2 could-not-run.  Stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_CELLS = REPO / "tools" / "no_adder" / "cells.json"
ADDER_CELL_RE = re.compile(r"__add[fh](_|$)")
NODE_BUDGET = 6_000_000
CACHE_LIMIT = 3_000_000          # apply/restrict memo entries, then flushed
GC_AT = 1_500_000                 # nodes, then the classifier collects
MUX_BUDGET = 4000
EXACT_SUPPORT = 24
SEARCH_BUDGET = 100


class CheckError(Exception):
    """The input cannot be read at all (exit 2)."""


class Budget(Exception):
    pass


# ---------------------------------------------------------------------- BDD
class BDD:
    """Reduced ordered BDD.  0 and 1 are the terminals."""

    def __init__(self):
        self.nodes = [(1 << 30, 0, 0), (1 << 30, 1, 1)]
        self.unique = {}
        self.cache = {}

    def node(self, var, lo, hi):
        if lo == hi:
            return lo
        key = (var, lo, hi)
        if key not in self.unique:
            if len(self.nodes) >= NODE_BUDGET:
                raise Budget("BDD node budget exhausted")
            self.unique[key] = len(self.nodes)
            self.nodes.append(key)
        return self.unique[key]

    def var(self, v):
        return self.node(v, 0, 1)

    def apply(self, op, a, b):
        if op == "&":
            if a == 0 or b == 0:
                return 0
            if a == 1 or a == b:
                return b
            if b == 1:
                return a
        elif op == "|":
            if a == 1 or b == 1:
                return 1
            if a == 0 or a == b:
                return b
            if b == 0:
                return a
        else:
            if a == b:
                return 0
            if a == 0:
                return b
            if b == 0:
                return a
        key = (op, a, b) if a < b else (op, b, a)
        if key not in self.cache:
            va, vb = self.nodes[a][0], self.nodes[b][0]
            v = min(va, vb)
            al, ah = self.nodes[a][1:] if va == v else (a, a)
            bl, bh = self.nodes[b][1:] if vb == v else (b, b)
            self.remember(key, self.node(
                v, self.apply(op, al, bl), self.apply(op, ah, bh)))
        return self.cache[key]

    def remember(self, key, value):
        if len(self.cache) >= CACHE_LIMIT:
            self.cache.clear()
        self.cache[key] = value
        return value

    def neg(self, a):
        return self.apply("^", a, 1)

    def restrict(self, f, v, val):
        var, lo, hi = self.nodes[f]
        if var > v:
            return f
        if var == v:
            return hi if val else lo
        key = ("r", f, v, val)
        if key not in self.cache:
            self.remember(key, self.node(var, self.restrict(lo, v, val),
                                         self.restrict(hi, v, val)))
        return self.cache[key]

    def diff(self, f, v):
        return self.apply("^", self.restrict(f, v, 0), self.restrict(f, v, 1))

    def forall(self, f, v):
        return self.apply("&", self.restrict(f, v, 0), self.restrict(f, v, 1))

    def support(self, f):
        key = ("s", f)
        if key not in self.cache:
            if f < 2:
                self.cache[key] = frozenset()
            else:
                v, lo, hi = self.nodes[f]
                self.cache[key] = (self.support(lo) | self.support(hi)) | {v}
        return self.cache[key]

    def collect(self, roots):
        """Free every node no root reaches (the search's dead ends).
        -> remap: old id -> new id, 0 for a freed node.  The apply and
        restrict memo is dropped with them."""
        mark = bytearray(len(self.nodes))
        stack = list(roots)
        while stack:
            n = stack.pop()
            if n <= 1 or mark[n]:
                continue
            mark[n] = 1
            stack.append(self.nodes[n][1])
            stack.append(self.nodes[n][2])
        remap = [0] * len(self.nodes)
        remap[1] = 1  # Terminals keep their ids, including on child edges.
        nodes = [(1 << 30, 0, 0), (1 << 30, 1, 1)]
        for old in range(2, len(self.nodes)):
            if mark[old]:
                remap[old] = len(nodes)
                nodes.append(self.nodes[old])
        for i in range(2, len(nodes)):
            _, lo, hi = nodes[i]
            nodes[i] = (nodes[i][0], remap[lo], remap[hi])
        self.nodes = nodes
        self.unique = {(v, lo, hi): i for i, (v, lo, hi) in enumerate(nodes)}
        self.cache = {}
        return remap


# ------------------------------------------------------------- classifiers
def carry_signature(bdd, f, fanout=None):
    """-> (x, y, u, v) if some setting of the other sources leaves f
    x^y^(u&v) in four distinct sources.

    Up to EXACT_SUPPORT sources the region test below is exhaustive.  A
    larger function is first restricted one source at a time -- the
    source the most gate functions of its cone depend on first, both
    values, smallest residual first -- until a residual is small enough
    for that test.  fanout maps a source to that count.  Splitting a
    source loses every signature that uses it, so a search that split a
    binate source (only those can be in a signature) and found nothing
    has proved nothing: like one that used up SEARCH_BUDGET residuals,
    it raises Budget -- incomplete, never a pass."""
    if len(bdd.support(f)) <= EXACT_SUPPORT:
        return carry_region(bdd, f)
    heap = [(len(bdd.support(f)), 0, f)]
    seen, order, lossy = set(), 0, False
    while heap:
        _, _, g = heapq.heappop(heap)
        if g in seen:
            continue
        seen.add(g)
        supp = bdd.support(g)
        if len(supp) < 4:
            continue
        if len(supp) <= EXACT_SUPPORT:
            found = carry_region(bdd, g)
            if found:
                return found
            continue
        two_sided = binate(bdd, g)
        if len(two_sided) < 4:
            continue
        if len(seen) > SEARCH_BUDGET:
            raise Budget("carry search budget exhausted")
        w = max(supp, key=lambda v: ((fanout or {}).get(v, 0), -v))
        lossy = lossy or w in two_sided
        for value in (0, 1):
            h = bdd.restrict(g, w, value)
            order += 1
            heapq.heappush(heap, (len(bdd.support(h)), order, h))
    if lossy:
        raise Budget("carry search not exhaustive: signatures using a "
                     "split source were not tested")
    return None


def binate(bdd, f):
    """-> the sources f both rises and falls with."""
    out = set()
    for v in bdd.support(f):
        lo, hi = bdd.restrict(f, v, 0), bdd.restrict(f, v, 1)
        if bdd.apply("&", lo, bdd.neg(hi)) and \
                bdd.apply("&", bdd.neg(lo), hi):
            out.add(v)
    return out


def carry_region(bdd, f):
    """-> (x, y, u, v) if a region where x and y both matter for every
    value of u and v has v mattering to u somewhere in it."""
    supp = sorted(bdd.support(f))
    if len(supp) < 4:
        return None
    d = {v: bdd.diff(f, v) for v in supp}
    for i, x in enumerate(supp):
        for y in supp[i + 1:]:
            both = bdd.apply("&", d[x], d[y])
            both = bdd.forall(bdd.forall(both, x), y)
            if both == 0:
                continue
            rest = [v for v in supp if v not in (x, y)]
            for j, u in enumerate(rest):
                over_u = bdd.forall(both, u)
                if over_u == 0:
                    continue
                for v in rest[j + 1:]:
                    square = bdd.forall(over_u, v)
                    if square and bdd.apply("&", square,
                                            bdd.diff(d[u], v)):
                        return (x, y, u, v)
    return None


# ------------------------------------------------------------ two-word rule
BIT_RE = re.compile(r"(.*?)\s*\[(\d+)\]$")


class Words:
    """Word, bit and role of each source, from the elaborated design.

    A word is a named net of the elaborated top module (a port, a
    register, a wire), or one entry of a memory; its bits are the net's,
    LSB first.  The netlist source `a[3]` is bit 3 of the word `a`.  A
    source has one view (word, position, role) for every word that holds
    its elaborated bit under any name the netlist gives it, so a netlist
    alias or a field packed into a wider vector keeps its identity.  A
    bit in a declared control word or field has role `control`, every
    other bit `data`; a source that is no bit of any word has no view and
    excuses nothing.  Without a design every source is unknown."""

    def __init__(self, design=None, top=None, control=()):
        self.width, self.upto, self.offset = {}, {}, {}
        self.bits, self.holders = {}, {}
        if design is not None:
            modules = design.get("modules") or {}
            if top is None:
                used = {c["type"] for m in modules.values()
                        for c in m.get("cells", {}).values()}
                tops = [n for n in modules if n not in used]
                if len(tops) != 1:
                    raise CheckError(f"elaborated design: cannot pick a "
                                     f"top module: {tops}")
                top = tops[0]
            mod = modules.get(top)
            if mod is None:
                raise CheckError(f"elaborated design: no module {top}")
            for name, net in mod.get("netnames", {}).items():
                if net.get("hide_name", 0):
                    continue
                self._word(name, len(net["bits"]), net.get("upto", 0),
                           net.get("offset", 0))
                self.bits[name] = net["bits"]
                for pos, ident in enumerate(net["bits"]):
                    if isinstance(ident, int):      # not a constant
                        self.holders.setdefault(ident, []).append((name, pos))
            for name, mem in mod.get("memories", {}).items():
                for i in range(mem["size"]):
                    self._word(f"{name}[{i}]", mem["width"], 0, 0)
        self.top = top
        self.control = set(control)
        self.control_fields = set()
        self.control_bits = set()
        for field in self.control - self.width.keys():
            match = re.fullmatch(r"(.+)\[(\d+):(\d+)\]", field)
            if not match:
                continue
            word, high, low = match.groups()
            high, low = int(high), int(low)
            if not 0 <= low <= high < self.width.get(word, 0):
                raise CheckError(f"invalid control field {field}")
            self.control_fields.add(field)
            self.control_bits.update((word, i) for i in range(low, high + 1))

    def _word(self, name, width, upto, offset):
        self.width[name] = width
        self.upto[name] = upto
        self.offset[name] = offset

    def describe(self):
        """-> the rule's inputs, for the record."""
        return {"top": self.top, "control_words": sorted(
                    n for n in self.control if n in self.width),
                "control_fields": sorted(self.control_fields),
                "words": {n: {"width": w, "role": (
                    "control" if n in self.control else "data")}
                    for n, w in sorted(self.width.items())}}

    def _find(self, name):
        """-> (word, position or None) of a netlist name, or None."""
        found = BIT_RE.fullmatch(name)
        word, bit = (found[1], int(found[2])) if found else (name, None)
        if word not in self.width:
            return None
        width = self.width[word]
        if bit is None:
            return (word, 0 if width == 1 else None)
        bit -= self.offset[word]
        if not 0 <= bit < width:
            return (word, None)         # recoded past the declared width
        return (word, width - 1 - bit if self.upto[word] else bit)

    def look(self, *names):
        """-> [(word, position or None, role)] of a netlist source, given
        every name the netlist has for it (its own first).  Empty if no
        name is a bit of an elaborated word."""
        views = []
        for name in names:
            found = self._find(name)
            if found is None:
                continue
            word, pos = found
            views.append(found)
            if pos is not None and word in self.bits:
                views += self.holders.get(self.bits[word][pos], [])
        views = list(dict.fromkeys(views))
        control = any(w in self.control or (w, p) in self.control_bits
                      for w, p in views)     # the declaration is of the bit
        return [(w, p, "control" if control else "data") for w, p in views]


def frames(x, y, info):
    """Readings of operands (x, y) under the two-word rule.  info maps a
    source to its views.  -> (readings, reason): each reading is
    (X, Y, shift, bit), bit `bit` of word X against bit `bit - shift` of
    word Y; shift and bit are None if a position is unknown, and X and Y
    too if a source is unknown.  With no reading, reason says why the
    rule sets the pair aside ({} stands for the operand it names)."""
    if not info[x] or not info[y]:
        return [(None, None, None, None)], None
    for s in (x, y):
        word, _, role = info[s][0]
        if role == "control":
            return [], (s, f"operand {{}} is a control bit of {word}")
    held_x = {w for w, _, _ in info[x]}
    held_y = {w for w, _, _ in info[y]}
    out = []
    for X, i, _ in info[x]:
        for Y, k, _ in info[y]:
            # Two words that each hold both bits (a word and a wider view
            # of it) do not make the bits operands of two words.
            if X == Y or (Y in held_x and X in held_y):
                continue
            if i is None or k is None:
                out.append((X, Y, None, None))
            else:
                out.append((X, Y, i - k, i))
    return out, None if out else (None, "operands are two bits of one word")


def carry_reading(u, v, reading, info, names):
    """-> (two-word carry?, reason, record fields) of carry sources (u, v)
    under one reading of the operands.  An unknown source may be any bit,
    so it excuses nothing."""
    X, Y, shift, bit = reading
    fields = {"words": [X, Y]}
    if bit is None:
        return True, "operand position unknown", fields
    fields["bit"] = bit

    def places(s):          # [(word, position in the operands' frame)]
        if not info[s]:
            return [(X, None), (Y, None)]
        return [(w, None if p is None else p + (shift if w == Y else 0))
                for w, p, _ in info[s] if w in (X, Y)]

    at_u, at_v = places(u), places(v)
    for s, at in ((u, at_u), (v, at_v)):
        if not at:
            return False, (f"carry source {names[s]} is not a bit of "
                           f"either operand word"), fields
    pairs = [(p, q) for wp, p in at_u for wq, q in at_v if wp != wq]
    if not pairs:
        return False, "carry sources are two bits of one word", fields
    for p, q in pairs:
        known = p if q is None else q
        if p is not None and q is not None and p != q:
            continue
        if known is None or known < bit:
            if known is not None and info[u] and info[v]:
                if p is None or q is None:
                    return True, "carry position unknown", fields
                fields["carry_bit"] = known
                return True, None, fields
            return True, "carry position unknown", fields
    p, q = pairs[0]
    if p != q:
        return False, (f"carry sources are bits {p} and {q} of the "
                       f"operands' frame, not one bit"), fields
    return False, f"carry bit {p} is not below operand bit {bit}", fields


def judge(witness, info, names):
    """-> (two-word carry?, reason, record fields) of a carry signature
    under the two-word rule.  A signature is set aside only if every
    reading of its sources sets it aside."""
    x, y, u, v = witness
    own = {"words": [info[s][0][0] if info[s] else names[s]
                     for s in (x, y)]}
    for s in (x, y):
        if not info[s]:
            return True, (f"operand {names[s]} is not a bit of any "
                          f"elaborated word"), own
    readings, reason = frames(x, y, info)
    if not readings:
        s, text = reason
        return False, text if s is None else text.format(names[s]), own
    results = [carry_reading(u, v, r, info, names) for r in readings]
    two_word = next((r for r in results if r[0]), None)
    if two_word:
        return two_word
    if own["words"][0] == own["words"][1]:
        return False, "operands are two bits of one word", own
    return results[0]


def chain_search(bdd, f, info, names):
    """-> a carry signature of f that the two-word rule does not set
    aside, or None.  Exhaustive over the quadruples the rule can accept:
    for each pair of operands it admits, every pair of sources that can
    be the carry (the same bit of both operand words below the operands,
    or any pair when a position is unknown) is tested with the region
    test.  Only binate sources can be in a signature.  Never splits a
    source, so it never raises the search budget."""
    supp = sorted(bdd.support(f))
    if len(supp) < 4:
        return None
    bina = sorted(binate(bdd, f))
    if len(bina) < 4:
        return None
    deriv = {}

    def d(v):
        if v not in deriv:
            deriv[v] = bdd.diff(f, v)
        return deriv[v]

    place, anywhere = {}, []
    for v in supp:
        if not info[v]:
            anywhere.append(v)          # unknown: may be any bit
        for word, pos, _ in info[v]:
            place.setdefault((word, pos), []).append(v)
    for i, x in enumerate(bina):
        for y in bina[i + 1:]:
            readings, _ = frames(x, y, info)
            if not readings:
                continue
            region = bdd.forall(bdd.forall(
                bdd.apply("&", d(x), d(y)), x), y)
            if region == 0:
                continue
            candidates = []
            if any(bit is None for *_, bit in readings):
                candidates = [(u, v) for u in bina for v in bina]
            else:
                for X, Y, shift, bit in readings:
                    spare = anywhere + place.get((X, None), []) + \
                        place.get((Y, None), [])
                    for j in range(bit):
                        at_x = place.get((X, j), []) + spare
                        at_y = place.get((Y, j - shift), []) + spare
                        candidates += [(u, v) for u in at_x for v in at_y]
                        candidates += [(v, u) for u in at_x for v in at_y]
            candidates = [c for c in dict.fromkeys(candidates)
                          if c[0] != c[1] and not {x, y} & set(c)]
            for u, v in candidates:
                square = bdd.forall(bdd.forall(region, u), v)
                if square and bdd.apply("&", square, bdd.diff(d(u), v)):
                    return (x, y, u, v)
    return None


def cube_literals(bdd, f, dead):
    """Literals [(var, polarity)] if f is a single path to the other
    terminal (dead=0: an AND of literals; dead=1: an OR), else None."""
    lits = []
    while f > 1:
        v, lo, hi = bdd.nodes[f]
        if lo == dead:
            lits.append((v, 1))
            f = hi
        elif hi == dead:
            lits.append((v, 0))
            f = lo
        else:
            return None
    return lits if f == 1 - dead else None


def step_shape(bdd, f):
    """-> (target, direction, lower bits) if f = x ^ AND(uniform literals)."""
    supp = bdd.support(f)
    for x in sorted(supp):
        lo, hi = bdd.restrict(f, x, 0), bdd.restrict(f, x, 1)
        if hi != bdd.neg(lo) or lo < 2:
            continue
        lits = cube_literals(bdd, lo, 0)
        if lits and len({p for _, p in lits}) == 1:
            return (x, "+1" if lits[0][1] else "-1",
                    tuple(v for v, _ in lits))
    return None


def comparator_pairs(bdd, f, memo):
    """-> [(x, y, kind)], most significant first, or None."""
    if f < 2:
        return []
    if f in memo:
        return memo[f]
    memo[f] = None
    supp = sorted(bdd.support(f))
    for i, x in enumerate(supp):
        for y in supp[i + 1:]:
            c = {(a, b): bdd.restrict(bdd.restrict(f, x, a), y, b)
                 for a in (0, 1) for b in (0, 1)}
            if c[0, 0] != c[1, 1] or c[1, 0] > 1 or c[0, 1] > 1:
                continue
            rest = comparator_pairs(bdd, c[0, 0], memo)
            if rest is None:
                continue
            if c[1, 0] == c[0, 1]:
                pair = (x, y, "equality")
            else:           # orient so that x=1, y=0 gives 1
                pair = (x, y, "order") if c[1, 0] else (y, x, "order")
            memo[f] = [pair] + rest
            return memo[f]
    return None


class Classifier:
    def __init__(self, bdd):
        self.bdd = bdd
        self.memo = {}
        self.cmp_memo = {}
        self.stack = []             # functions being classified, innermost last

    def classify(self, f):
        """-> class description (dict with variable numbers) or None.

        Classification is a search, and most of what it builds is thrown
        away: the cofactors of the selects not taken.  When the BDD has
        grown past GC_AT the classifier collects it, keeping the
        classified functions and the ones in progress; ids change, so a
        caller re-reads its function from the stack after a nested call
        and recomputes a cofactor it still needs."""
        if f in self.memo:
            return self.memo[f]
        if len(self.memo) >= MUX_BUDGET:
            raise Budget("mux search budget exhausted")
        if len(self.bdd.nodes) > GC_AT:
            remap = self.bdd.collect(set(self.memo) | set(self.stack) | {f})
            self.memo = {remap[root]: desc for root, desc in self.memo.items()}
            self.stack = [remap[x] for x in self.stack]
            f, self.cmp_memo = remap[f], {}
        self.stack.append(f)
        try:
            desc = self._classify()
        finally:
            f = self.stack.pop()
        self.memo[f] = desc
        return desc

    def _classify(self):
        f = self.stack[-1]
        bdd = self.bdd
        supp = sorted(bdd.support(f))
        if not supp:
            return {"class": "constant", "value": f}
        if len(supp) == 1:
            return {"class": "wire", "inverted": f != bdd.var(supp[0]),
                    "sources": supp}
        for dead, op in ((0, "and"), (1, "or")):
            if cube_literals(bdd, f, dead) is not None:
                return {"class": "reduction", "op": op, "sources": supp}
        if len(supp) == 2:
            table = 0
            for m in range(4):
                g = f
                while g > 1:
                    v, lo, hi = bdd.nodes[g]
                    g = hi if m >> supp.index(v) & 1 else lo
                table |= g << m
            return {"class": "bitwise", "sources": supp, "truth": table}
        step = step_shape(bdd, f)
        if step:
            x, direction, lower = step
            return {"class": f"step({direction})", "target": x,
                    "lower_bits": sorted(lower), "sources": supp}
        pairs = comparator_pairs(bdd, f, self.cmp_memo) \
            if len(supp) <= EXACT_SUPPORT else None
        if pairs:
            return {"class": "comparator", "sources": supp,
                    "pairs_msb_first": [list(p[:2]) for p in pairs],
                    "pair_kinds": [p[2] for p in pairs]}
        return self._mux(supp)

    def _mux(self, supp):
        bdd = self.bdd
        f = self.stack[-1]
        tries = []
        for s in supp:
            g, h = bdd.restrict(f, s, 0), bdd.restrict(f, s, 1)
            tries.append((len(bdd.support(g)) + len(bdd.support(h)), s))
        # The select that leaves the fewest sources in its cofactors
        # splits a leaf off a tree; a data source split leaves two nearly
        # whole trees, which the budget would be spent on first.
        for _, s in sorted(tries):
            f = self.stack[-1]
            g, h = bdd.restrict(f, s, 0), bdd.restrict(f, s, 1)
            if bdd.support(g) == bdd.support(h) and any(
                    bdd.restrict(g, v, 1) == bdd.restrict(h, v, 0)
                    for v in bdd.support(g)):
                continue        # s and v play the same part: parity or vote
            low = self.classify(g)
            if not low:
                continue
            # Two branches over the same sources are a decode (one leaf
            # per setting of the selects); each is classified on its own.
            f = self.stack[-1]
            high = self.classify(bdd.restrict(f, s, 1))
            if high:
                return {"class": "mux", "select": s, "sources": supp,
                        "when_0": low, "when_1": high}
        return None


def step_words(cones):
    """Words stepped by +1/-1, rebuilt from the classified cones (the
    functions' target and lower bits, never names): bit 0 is a wire
    cone equal to NOT v, bit k a step cone over bits 0..k-1."""
    inverted = {c["sources"][0] for c in cones
                if c["class"] == "wire" and c["inverted"]}
    steps = {}
    for c in cones:
        if c["class"].startswith("step("):
            steps.setdefault(c["class"][5:-1], []).append(
                (c["target"], frozenset(c["lower_bits"])))
    words = []
    for direction, second in (("+1", 0b0110), ("-1", 0b1001)):
        for v0 in sorted(inverted):
            word, lower = [v0], {v0}
            while True:
                if len(word) == 1:
                    nxt = [x for c in cones if c["class"] == "bitwise"
                           and c["truth"] == second and v0 in c["sources"]
                           for x in c["sources"] if x != v0]
                else:
                    nxt = [t for t, low in steps.get(direction, [])
                           if low == lower]
                if len(nxt) != 1:
                    break
                word.append(nxt[0])
                lower = lower | {nxt[0]}
            if len(word) > 1:
                words.append({"step": direction, "bits_lsb_first": word})
    return words


# ----------------------------------------------------------------- netlist
TOKEN_RE = re.compile(
    r"(?P<skip>//[^\n]*|/\*.*?\*/|\(\*.*?\*\)|`[^\n]*|\s+)"
    r"|(?P<tok>\\\S+|\d*'[sS]?[bBoOdDhH][0-9a-fA-F_xXzZ?]+"
    r"|[A-Za-z_$][A-Za-z0-9_$]*|\d+|.)", re.S)


class Module:
    def __init__(self, name):
        self.name = name
        self.ranges = {}            # net -> (msb, lsb) or None
        self.ports = {}             # net -> direction
        self.order = []             # header port order
        self.assigns = []           # (lhs bits, rhs bits)
        self.instances = []         # (type, name, {pin: bits or []})


class Parser:
    def __init__(self, text):
        self.toks = [m.group("tok") for m in TOKEN_RE.finditer(text)
                     if m.group("tok") is not None]
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def next(self, want=None):
        tok = self.peek()
        if tok is None or (want is not None and tok != want):
            raise CheckError(f"netlist: expected {want!r}, got {tok!r}")
        self.i += 1
        return tok

    def name(self):
        tok = self.next()
        if not (tok[0] == "\\" or tok[0].isalpha() or tok[0] == "_"):
            raise CheckError(f"netlist: expected a name, got {tok!r}")
        return tok.lstrip("\\")

    def number(self):
        tok = self.next()
        if not tok.isdigit():
            raise CheckError(f"netlist: expected a number, got {tok!r}")
        return int(tok)

    def modules(self):
        mods = {}
        while self.peek() is not None:
            self.next("module")
            mod = Module(self.name())
            if self.peek() == "(":
                self.next()
                while self.peek() != ")":
                    mod.order.append(self.name())
                    if self.peek() == ",":
                        self.next()
                self.next()
            self.next(";")
            while self.peek() != "endmodule":
                self.statement(mod)
            self.next()
            mods[mod.name] = mod
        return mods

    def statement(self, mod):
        head = self.peek()
        if head in ("input", "output", "inout", "wire"):
            self.next()
            rng = None
            if self.peek() == "[":
                self.next()
                msb = self.number()
                self.next(":")
                rng = (msb, self.number())
                self.next("]")
            while True:
                net = self.name()
                mod.ranges[net] = rng
                if head != "wire":
                    mod.ports[net] = head
                if self.next() == ";":
                    return
        elif head == "assign":
            self.next()
            lhs = self.expr(mod)
            self.next("=")
            rhs = self.expr(mod)
            self.next(";")
            if len(lhs) != len(rhs) or any(b[0] is None for b in lhs):
                raise CheckError("netlist: assign width or target unsupported")
            mod.assigns.append((lhs, rhs))
        else:
            cell, inst, pins = self.name(), self.name(), {}
            self.next("(")
            while self.peek() != ")":
                self.next(".")
                pin = self.name()
                self.next("(")
                pins[pin] = [] if self.peek() == ")" else self.expr(mod)
                self.next(")")
                if self.peek() == ",":
                    self.next()
            self.next()
            self.next(";")
            mod.instances.append((cell, inst, pins))

    def expr(self, mod):
        """-> bits, MSB first.  A bit is (net, index) or (None, 0/1)."""
        tok = self.peek()
        if tok == "{":
            self.next()
            bits = self.expr(mod)
            while self.next() == ",":
                bits += self.expr(mod)
            return bits
        if "'" in tok:
            self.next()
            width, rest = tok.split("'")
            rest = rest.lstrip("sS")
            digits = rest[1:].replace("_", "")
            base = {"b": 2, "o": 8, "d": 10, "h": 16}[rest[0].lower()]
            if not width or re.search("[xXzZ?]", digits):
                raise CheckError(f"netlist: unsupported constant {tok}")
            value = int(digits, base)
            return [(None, value >> i & 1)
                    for i in reversed(range(int(width)))]
        net = self.name()
        if self.peek() == "[":
            self.next()
            msb = lsb = self.number()
            if self.peek() == ":":
                self.next()
                lsb = self.number()
            self.next("]")
        elif mod.ranges.get(net) is None:
            return [(net, None)]
        else:
            msb, lsb = mod.ranges[net]
        step = -1 if msb >= lsb else 1
        return [(net, i) for i in range(msb, lsb + step, step)]


def port_bits(mod, net):
    rng = mod.ranges.get(net)
    if rng is None:
        return [(net, None)]
    msb, lsb = rng
    step = -1 if msb >= lsb else 1
    return [(net, i) for i in range(msb, lsb + step, step)]


def bit_name(bit):
    return bit[0] if bit[1] is None else f"{bit[0]}[{bit[1]}]"


def flatten(mods, top):
    """-> (inputs, outputs, gates [(cell, inst, pins)], aliases)."""
    inputs, outputs, gates, aliases = [], [], [], []

    def walk(mod, prefix, depth):
        if depth > 32:
            raise CheckError("netlist: recursive hierarchy")

        def flat(bit):
            return bit if bit[0] is None else (prefix + bit[0], bit[1])

        for lhs, rhs in mod.assigns:
            aliases.extend((flat(a), flat(b)) for a, b in zip(lhs, rhs))
        for cell, inst, pins in mod.instances:
            pins = {p: [flat(b) for b in bits] for p, bits in pins.items()}
            if cell not in mods:
                gates.append((cell, prefix + inst, pins))
                continue
            child, sub = mods[cell], prefix + inst + "."
            for pin, bits in pins.items():
                if child.ports.get(pin) not in ("input", "output"):
                    raise CheckError(f"netlist: bad port {pin} on {cell}")
                inner = [(sub + n, i) for n, i in port_bits(child, pin)]
                if bits and len(bits) != len(inner):
                    raise CheckError(f"netlist: width mismatch on {pin}")
                for a, b in zip(inner, bits):
                    aliases.append((a, b) if child.ports[pin] == "input"
                                   else (b, a))
            walk(child, sub, depth + 1)

    ordered = [n for n in top.order if n in top.ports] or list(top.ports)
    for net in ordered:
        if top.ports[net] == "inout":
            raise CheckError(f"netlist: inout port {net} is not supported")
        (inputs if top.ports[net] == "input" else outputs).extend(
            port_bits(top, net))
    walk(top, "", 0)
    return inputs, outputs, gates, aliases


# ----------------------------------------------------------- cell functions
def evaluate(bdd, text, env):
    """Liberty boolean expression -> BDD."""
    toks = re.findall(r"[A-Za-z_]\w*|[01]|[()!&|^'*+]", text)
    pos = 0

    def peek():
        return toks[pos] if pos < len(toks) else None

    def take():
        nonlocal pos
        pos += 1
        return toks[pos - 1]

    def atom():
        tok = take()
        if tok == "!":
            value = bdd.neg(atom())
        elif tok == "(":
            value = either()
            take()
        elif tok in ("0", "1"):
            value = int(tok)
        else:
            value = env[tok]
        while peek() == "'":
            take()
            value = bdd.neg(value)
        return value

    def parity():
        value = atom()
        while peek() == "^":
            take()
            value = bdd.apply("^", value, atom())
        return value

    def both():
        value = parity()
        while peek() in ("&", "*"):
            take()
            value = bdd.apply("&", value, parity())
        return value

    def either():
        value = both()
        while peek() in ("|", "+"):
            take()
            value = bdd.apply("|", value, both())
        return value

    return either()


# ------------------------------------------------------------- mapped check
def build_cone(driver, root, failures):
    """-> (bdd, values, names): a fresh BDD for one cone, its bits'
    functions and the sources' names.  A source (input or state-cell
    output) is numbered when first met walking the cone from its end,
    so the variable order follows the netlist's shape.  An undriven
    net or a combinational loop is recorded and read as a source."""
    bdd = BDD()
    names, values = [], {(None, 0): 0, (None, 1): 1}

    def depends(bit):
        how = driver.get(bit)
        if how is None or how[0] in ("in", "state"):
            return []
        return [how[1]] if how[0] == "alias" else list(how[2].values())

    def add_source(bit):
        values[bit] = bdd.var(len(names))
        names.append(bit_name(bit))

    stack, open_ = [root], set()
    while stack:
        bit = stack[-1]
        if bit in values:
            stack.pop()
            continue
        how = driver.get(bit)
        if how is None:
            failures.append(f"undriven net {bit_name(bit)}")
            add_source(bit)
            stack.pop()
            continue
        if how[0] in ("in", "state"):
            add_source(bit)
            stack.pop()
            continue
        todo = [b for b in depends(bit) if b not in values]
        if todo:
            if bit in open_:
                failures.append(f"combinational loop at {bit_name(bit)}")
                add_source(bit)
                stack.pop()
                continue
            open_.add(bit)
            stack.extend(reversed(todo))
            continue
        if how[0] == "alias":
            values[bit] = values[how[1]]
        else:
            env = {p: values[b] for p, b in how[2].items()}
            values[bit] = evaluate(bdd, how[1], env)
        stack.pop()
    return bdd, values, names


def transparent_cell(info):
    """A latch cell as the combinational gate it is while its enable is open."""
    latch, outputs = info["latch"], {}
    state, inverse = latch["state"]
    value = f"({latch['data_in']})"
    if "clear" in latch:
        value = f"({value} & !({latch['clear']}))"
    if "preset" in latch:
        value = f"({value} | ({latch['preset']}))"
    for pin, func in info["outputs"].items():
        if func not in (state, inverse):
            raise CheckError(f"cells: latch output {pin} is not a state pin")
        outputs[pin] = value if func == state else f"(!{value})"
    return {"inputs": info["inputs"], "outputs": outputs}


def latch_enables(text, cells, top_name):
    """-> the distinct (enable function, enable nets) the netlist's latches use.
    A net is followed back through assignments and non-inverting buffers
    (place-and-route buffers an enable tree), which cannot change which
    latches are open together."""
    mods = Parser(text).modules()
    _, _, gates, aliases = flatten(mods, mods[top_name])
    source = dict(aliases)
    for cell, _, pins in gates:
        outputs = cells.get(cell, {}).get("outputs") or {}
        if len(outputs) != 1:
            continue
        (out, function), = outputs.items()
        wanted = function.strip("() ")
        if re.fullmatch(r"[A-Za-z_]\w*", wanted) and set(pins) == {out, wanted} \
                and pins[out] and pins[wanted]:
            source[pins[out][0]] = pins[wanted][0]

    def root(bit):
        seen = set()
        while bit in source and bit not in seen:
            seen.add(bit)
            bit = source[bit]
        return bit

    found = set()
    for cell, _, pins in gates:
        latch = cells.get(cell, {}).get("latch")
        if latch:
            names = sorted(set(re.findall(r"[A-Za-z_]\w*", latch["enable"])))
            found.add((latch["enable"], tuple(
                bit_name(root(pins[n][0])) if pins.get(n) else "" for n in names)))
    return found


def check_mapped(text, cells, top_name=None, words=None):
    """-> (failures, inventory dict).  The netlist is checked with latches
    as state boundaries (closed) and, if it has any, again with every latch
    as the gate it is while open, so arithmetic cannot hide behind a
    transparent D-to-Q path.  Latches on different enables can be open in
    mixtures that neither pass covers: that is reported as incomplete."""
    failures, inventory = check_boundaries(text, cells, top_name, words)
    if not any("latch" in cells.get(name, {}) for name in inventory["cells"]):
        return failures, inventory
    enables = latch_enables(text, cells, inventory["top"])
    opened = {name: transparent_cell(info) if "latch" in info else info
              for name, info in cells.items()}
    through, seen = check_boundaries(text, opened, inventory["top"],
                                     words)
    failures += [f"transparent latches: {f}" for f in through
                 if f not in failures]
    if len(enables) > 1:
        reason = (f"analysis incomplete: latches use {len(enables)} different "
                  "enables; mixed transparency is not verified")
        failures.append(reason)
        inventory["incomplete"].append(
            {"check": "latch transparency", "reason": reason})
    inventory["transparent_latches"] = {
        "carry_signatures": seen["carry_signatures"],
        "cones": seen["cones"], "incomplete": seen["incomplete"]}
    return failures, inventory


def check_boundaries(text, cells, top_name=None, words=None):
    """-> (failures, inventory dict).  Every cone is built in its own
    BDD (a shared order makes large cones exhaust the node budget); a
    gate output's carry test is done once, in the first cone it is met
    in.  A test or classification that runs out of budget is reported
    under inventory["incomplete"] and fails the netlist.  words (a Words)
    gives each source its word; without it every carry signature is a
    two-word carry."""
    mods = Parser(text).modules()
    if top_name is None:
        used = {c for m in mods.values() for c, _, _ in m.instances}
        tops = [n for n in mods if n not in used]
        if len(tops) != 1:
            raise CheckError(f"netlist: cannot pick a top module: {tops}")
        top_name = tops[0]
    if top_name not in mods:
        raise CheckError(f"netlist: no module {top_name}")
    inputs, outputs, gates, aliases = flatten(mods, mods[top_name])
    failures, incomplete = [], []

    driver = {}                      # bit -> ("in"|"alias"|"gate"|"state", ...)

    def drive(bit, how):
        if bit[0] is None or bit in driver:
            failures.append(f"multiply driven net {bit_name(bit)}"
                            if bit[0] is not None else
                            "constant driven by an output")
        else:
            driver[bit] = how

    for bit in inputs:
        drive(bit, ("in",))
    for lhs, rhs in aliases:
        drive(lhs, ("alias", rhs))
    state, ends, loads = [], [], set()
    histogram = {}
    for cell, inst, pins in gates:
        histogram[cell] = histogram.get(cell, 0) + 1
        if ADDER_CELL_RE.search(cell):
            failures.append(f"adder cell {cell} (instance {inst})")
        info = cells.get(cell)
        if info is None:
            failures.append(f"cell with no known function: {cell} "
                            f"(instance {inst})")
            continue
        unknown = set(pins) - set(info["inputs"]) - set(info["outputs"])
        if unknown or any(len(b) > 1 for b in pins.values()) or \
                any(not pins.get(p) for p in info["inputs"]):
            failures.append(f"bad pin connections on {cell} {inst}")
            continue
        args = {p: pins[p][0] for p in info["inputs"]}
        loads.update(args.values())
        sequential = "ff" in info or "latch" in info
        for pin, func in info["outputs"].items():
            if pins.get(pin):
                kind = "state" if sequential else "gate"
                drive(pins[pin][0], (kind, func, args, info, inst, cell))
                if sequential:
                    state.append(pins[pin][0])
        if sequential:
            ends.extend((bit, f"{inst}.{pin}") for pin, bit in args.items())
    ends = [(bit, f"output {bit_name(bit)}") for bit in outputs] + ends
    loads.update(b for b, _ in ends)
    pending = list(loads)            # an alias counts only if it is read
    while pending:
        how = driver.get(pending.pop())
        if how and how[0] == "alias" and how[1] not in loads:
            loads.add(how[1])
            pending.append(how[1])
    public = {}                      # gate output -> names aliasing it
    synonyms = {}                    # source name -> names aliasing it
    for lhs, rhs in aliases:
        if rhs in driver and driver[rhs][0] == "gate":
            public.setdefault(rhs, []).append(bit_name(lhs))
        root, seen = rhs, {lhs}
        while root not in seen and driver.get(root, ("",))[0] == "alias":
            seen.add(root)
            root = driver[root][1]
        if root[0] is not None:
            synonyms.setdefault(bit_name(root), []).append(bit_name(lhs))

    analysed, carries, cones = {}, [], []
    dangling = [(b, f"unused gate output {bit_name(b)}")
                for b, how in driver.items()
                if how[0] == "gate" and b not in loads]
    visited = set()

    def analyse(bit, label):
        try:
            bdd, values, names = build_cone(driver, bit, failures)
        except Budget as exc:
            reason = f"{type(exc).__name__}: {exc}"
            visited.add(bit)
            incomplete.append({"cone": label, "check": "cone build",
                               "reason": reason})
            failures.append(f"analysis incomplete: cone {label}: {reason}")
            cones.append({"output": label, "class": "incomplete",
                          "reason": reason, "sources": [], "gates": 0,
                          "cells": {}})
            return
        visited.update(values)
        gate_bits = [b for b in values
                     if b in driver and driver[b][0] == "gate"]
        fanout, info = None, None
        for g in gate_bits:
            if g in analysed:
                continue
            f = values[g]
            if fanout is None and words is None and \
                    len(bdd.support(f)) > EXACT_SUPPORT:
                fanout = {}
                for b in gate_bits:
                    for v in bdd.support(values[b]):
                        fanout[v] = fanout.get(v, 0) + 1
            aside = None            # a first witness the rule sets aside
            try:
                if len(bdd.support(f)) > EXACT_SUPPORT:
                    found = None if words is not None else \
                        carry_signature(bdd, f, fanout)
                else:
                    found = carry_region(bdd, f)
                if words is not None:
                    if info is None:
                        info = {v: words.look(n, *synonyms.get(n, []))
                                for v, n in enumerate(names)}
                    if not (found and judge(found, info, names)[0]):
                        other = chain_search(bdd, f, info, names)
                        if other:
                            aside, found = found, other
            except Budget as exc:
                analysed[g] = None
                incomplete.append({"gate": driver[g][4], "net": bit_name(g),
                                   "check": "two-word carry",
                                   "reason": f"{type(exc).__name__}: {exc}"})
                continue
            for witness in filter(None, (aside, found)):
                two_word, reason, fields = \
                    (True, None, {}) if words is None else \
                    judge(witness, info, names)
                carries.append({
                    "gate": driver[g][4], "cell": driver[g][5],
                    "net": bit_name(g), "aliases": public.get(g, []),
                    "sources": [names[v] for v in witness],
                    "verdict": "two-word carry" if two_word else "excluded",
                    **fields, **({"reason": reason} if reason else {})})
                analysed[g] = witness if two_word else None
        cone_cells = {}
        for b in gate_bits:
            cone_cells[driver[b][5]] = cone_cells.get(driver[b][5], 0) + 1
        classifier = Classifier(bdd)
        f = values[bit]
        # Classification can renumber f. Variable numbers stay stable.
        sources = bdd.support(f)
        reason = None
        try:
            found = classifier.classify(f)
        except Budget as exc:
            found, reason = None, f"{type(exc).__name__}: {exc}"
            incomplete.append({"cone": label, "check": "cone class",
                               "reason": reason})
        if found is None:
            failures.append(f"unclassified cone: {label}")
            found = {"class": "incomplete" if reason else "unclassified",
                     "sources": sorted(sources)}
            if reason:
                found["reason"] = reason
        cones.append({"output": label, **named(found, names),
                      "gates": len(gate_bits), "cells": cone_cells})
    for bit, label in ends + dangling:
        analyse(bit, label)
    # Gates no end or unused output leads to (an isolated feedback loop).
    for b, how in driver.items():
        if how[0] == "gate" and b not in visited:
            analyse(b, f"unreached gate output {bit_name(b)}")

    for c in carries:
        if c["verdict"] != "two-word carry":
            continue
        x, y, u, v = c["sources"]
        failures.append(f"two-word carry at {c['net']} (gate {c['gate']}): "
                        f"{x} ^ {y} ^ ({u} & {v})")
    failures += [f"analysis incomplete: {c['net']} (gate {c['gate']}): "
                 f"{c['reason']}" for c in incomplete if "gate" in c]
    return failures, {"top": top_name, "cells": histogram,
                      "step_words": step_words(cones[:len(ends)]),
                      "cones": cones, "carry_signatures": carries,
                      "exclusion_scope": f"gate outputs with at most "
                                         f"{EXACT_SUPPORT} sources",
                      "excluded_signatures": sum(
                          c["verdict"] == "excluded" for c in carries),
                      "two_word_carries": sum(
                          c["verdict"] == "two-word carry" for c in carries),
                      "words": words.describe() if words else None,
                      "incomplete": incomplete}

def named(desc, names):
    """Replace variable numbers in a class description by source names."""
    out = {}
    for key, val in desc.items():
        if key == "sources" or key == "lower_bits":
            out[key] = [names[v] for v in val]
        elif key in ("target", "select"):
            out[key] = names[val]
        elif key == "pairs_msb_first":
            out[key] = [[names[v] for v in p] for p in val]
        elif key in ("when_0", "when_1"):
            out[key] = named(val, names)
        else:
            out[key] = val
    return out


# -------------------------------------------------------- pre-mapping check
# Word cells an elaborated design may contain.  Anything else that starts
# with "$" fails: $add $sub $alu $fa $lcu $macc $mul $div $mod $neg $lt ...
ALLOWED_WORD_CELLS = re.compile(
    r"\$(not|pos|and|or|xor|xnor|reduce_(and|or|xor|xnor|bool)"
    r"|logic_(not|and|or)|mux|pmux|bmux|demux|bwmux|bweqx|eq|ne|eqx|nex"
    r"|shl|shr|sshl|sshr|shift|shiftx|tribuf|scopeinfo"
    r"|[as]?dffc?e?|aldffe?|dffsre?|adlatch|dlatch(sr)?"
    r"|memrd(_v2)?|memwr(_v2)?|meminit(_v2)?|mem(_v2)?)")


def check_elaborated(design):
    """design: parsed Yosys write_json -> (failures, cell type counts)."""
    modules = design.get("modules")
    if not modules:
        raise CheckError("elaborated design has no modules")
    failures, counts = [], {}
    for mod_name, mod in modules.items():
        for inst, cell in mod.get("cells", {}).items():
            kind = cell["type"]
            counts[kind] = counts.get(kind, 0) + 1
            if kind in modules and \
                    not modules[kind].get("attributes", {}).get("blackbox"):
                continue
            if not ALLOWED_WORD_CELLS.fullmatch(kind):
                failures.append(f"elaborated cell {kind} in {mod_name} "
                                f"({inst}) is arithmetic or unknown")
    return failures, counts


# --------------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--netlist", required=True, type=Path)
    pre = ap.add_mutually_exclusive_group(required=True)
    pre.add_argument("--elaborated", type=Path,
                     help="Yosys `proc; write_json` of the same design")
    pre.add_argument("--mapped-only", action="store_true",
                     help="skip the pre-mapping check (recorded as not run)")
    ap.add_argument("--cells", type=Path, default=DEFAULT_CELLS)
    ap.add_argument("--top")
    ap.add_argument("--control-word", action="append", default=[],
                    metavar="NAME",
                    help="control word NAME or field NAME[high:low] whose "
                         "bits a decoder may combine; repeatable")
    ap.add_argument("--out", required=True, type=Path,
                    help="inventory and verdict (JSON)")
    args = ap.parse_args(argv)

    report = {"schema": "adderless.no-adder/1", "verdict": "fail",
              "inputs": {}, "failures": [], "premapping": "not run"}
    status = 1
    try:
        def read(path, key):
            raw = path.read_bytes()
            report["inputs"][key] = {
                "file": path.name,
                "sha256": hashlib.sha256(raw).hexdigest()}
            return raw.decode()

        library = json.loads(read(args.cells, "cells"))
        words = None
        if args.elaborated:
            design = json.loads(read(args.elaborated, "elaborated"))
            failures, counts = check_elaborated(design)
            report["premapping"] = {"word_cells": counts,
                                    "failures": failures}
            report["failures"] += failures
            words = Words(design, args.top, args.control_word)
        failures, inventory = check_mapped(
            read(args.netlist, "netlist"), library["cells"], args.top, words)
        report["failures"] += failures
        report.update(inventory)
        if not report["failures"]:
            report["verdict"], status = "pass", 0
    except (CheckError, OSError, ValueError, KeyError, RecursionError) as exc:
        report["failures"].append(f"could not run: {exc}")
        status = 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1) + "\n")
    print(f"no-adder: {report['verdict'].upper()} {args.netlist} -> {args.out}")
    for line in report["failures"][:20]:
        print(f"  {line}")
    return status


if __name__ == "__main__":
    sys.exit(main())
