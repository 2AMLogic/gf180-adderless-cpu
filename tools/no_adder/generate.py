#!/usr/bin/env python3
"""Regenerate netlists/ and elaborated/ from circuits/.

Needs `klt` (pinned in the Makefile), `yosys` and an installed gf180mcu PDK;
the tests use the committed outputs and need none of them.

    make no-adder-netlists
"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIBRARY, CORNER = "gf180mcu_fd_sc_mcu7t5v0", "tt_025C_5v00"


def main():
    klt = shutil.which(sys.argv[1] if len(sys.argv) > 1 else "klt")
    if klt is None:
        sys.exit("klt not found")
    klt = str(Path(klt).absolute())
    versions = {
        tool: subprocess.run([tool, flag], check=True, capture_output=True,
                             text=True).stdout.strip()
        for tool, flag in ((klt, "--version"), ("yosys", "-V"))}
    for src in sorted((HERE / "circuits").glob("*.v")):
        top = src.stem
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            shutil.copy(src, tmp / src.name)
            (tmp / "request.json").write_text(json.dumps({
                "schema": "klt.synthesize.request/1", "engine": "yosys",
                "sources": [src.name], "hdl_toplevel": top,
                "pdk": {"cell_library": LIBRARY, "corner": CORNER},
                "constraints": {"clock_period_ns": None},
                "outputs": {"dir": "out"}}))
            subprocess.run([klt, "synthesize", "request.json"], cwd=tmp,
                           check=True, capture_output=True, text=True)
            shutil.copy(tmp / "out" / f"{top}_synth.v",
                        HERE / "netlists" / f"{top}.v")
            subprocess.run(
                ["yosys", "-q", "-p",
                 f"read_verilog {src.name}; hierarchy -top {top}; proc; "
                 "write_json elab.json"], cwd=tmp, check=True)
            design = json.loads((tmp / "elab.json").read_text())
            (HERE / "elaborated" / f"{top}.json").write_text(
                json.dumps(design, separators=(",", ":")) + "\n")
        print(top)
    (HERE / "netlists" / "PROVENANCE.json").write_text(json.dumps({
        "command": "make no-adder-netlists",
        "netlist": "klt synthesize (request written by generate.py)",
        "elaborated": "yosys: read_verilog; hierarchy -top; proc; write_json",
        "cell_library": LIBRARY, "corner": CORNER,
        "klt": versions[klt], "yosys": versions["yosys"]}, indent=1) + "\n")


if __name__ == "__main__":
    main()
