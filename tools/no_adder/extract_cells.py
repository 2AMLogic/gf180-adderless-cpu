#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Extract cell pin directions and logic functions from a Liberty file.

Writes the small JSON the hermetic no-adder tests need.  Cells with a
latch, statetable or three-state output are left out on purpose: the
checker fails on a cell it has no function for.  Stdlib only.

    python3 -I tools/no_adder/extract_cells.py LIBERTY SOURCE_NOTE > OUT.json
"""

import hashlib
import json
import re
import sys

TOKEN = re.compile(r'/\*.*?\*/|\\\n|"(?:\\.|[^"\\])*"|[{}();:,]|[^\s{}();:,"\\]+', re.S)


def parse(text):
    """Liberty -> (name, args, attributes, children)."""
    toks = [t for t in TOKEN.findall(text)
            if not t.startswith("/*") and t != "\\\n"]
    pos = 0

    def group(name, args):
        nonlocal pos
        attrs, kids = {}, []
        while pos < len(toks) and toks[pos] != "}":
            key = toks[pos]
            pos += 1
            if toks[pos] == ":":
                pos += 1
                val = []
                while toks[pos] not in (";", "}"):
                    val.append(toks[pos].strip('"'))
                    pos += 1
                pos += toks[pos] == ";"
                attrs[key] = " ".join(val)
            elif toks[pos] == "(":
                pos += 1
                a = []
                while toks[pos] != ")":
                    if toks[pos] != ",":
                        a.append(toks[pos].strip('"'))
                    pos += 1
                pos += 1
                if toks[pos] == "{":
                    pos += 1
                    kids.append(group(key, a))
                    pos += 1
                else:
                    pos += toks[pos] == ";"
            else:
                pos += 1
        return (name, args, attrs, kids)

    return group("", [])


def main():
    path, note = sys.argv[1], sys.argv[2]
    raw = open(path, "rb").read()
    library = parse(raw.decode())[3][0]
    cells = {}
    for kind, args, _attrs, kids in library[3]:
        if kind != "cell":
            continue
        cell = {"inputs": [], "outputs": {}}
        usable = True
        for k, a, attrs, _ in kids:
            if k in ("latch", "statetable", "latch_bank", "ff_bank"):
                usable = False
            elif k == "ff":
                cell["ff"] = {"state": a, **attrs}
            elif k == "pin":
                if "three_state" in attrs:
                    usable = False
                elif attrs.get("direction") == "input":
                    cell["inputs"].append(a[0])
                elif attrs.get("direction") == "output":
                    if "function" not in attrs:
                        usable = False
                    else:
                        cell["outputs"][a[0]] = attrs["function"]
        if usable and cell["outputs"]:
            cells[args[0]] = cell
    json.dump({"library": library[1][0], "source": note,
               "liberty_sha256": hashlib.sha256(raw).hexdigest(),
               "licence": "Apache-2.0, Copyright 2022 GlobalFoundries PDK Authors",
               "cells": cells}, sys.stdout, indent=1, sort_keys=True)
    print()


if __name__ == "__main__":
    main()
