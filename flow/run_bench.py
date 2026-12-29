#!/usr/bin/env python3
"""Run one bench set of the CPU flows on its own (cold starts for signoff item 9).

`make flow-cpu` and `make compare` also run these, but exit 1 on the recorded
sta-min hold miss.  Writes no evidence; exit 0 only on PASS.

  select     verification/tb_select_timing.v on the committed repaired
             netlist.  Needs openroad, iverilog and the gf180mcu PDK.
  adder-ref  the adder-ref baseline's two cocotb suites on its RTL, with the
             committed traces.  Needs iverilog and the PDK's cell models.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import flow_compare
import flow_cpu

REPO = flow_cpu.REPO
KLT = REPO / ".venv-fv" / "bin" / "klt"
WORK = REPO / flow_cpu.BUILD_REL / "bench"


def models(env) -> Path:
    found = subprocess.run(
        [str(KLT), "pdk", "find", "--format", "json", "--pdk",
         flow_cpu.PDK_VARIANT], capture_output=True, text=True, check=True,
        env=env)
    return (Path(json.loads(found.stdout)["root"]) / flow_cpu.PDK_VARIANT
            / "libs.ref" / flow_cpu.LIB / "verilog")


def select(env) -> tuple:
    pdk = models(env)
    os.environ.update(env)
    status, report, reasons = flow_cpu.select_checks(
        REPO / "flow/netlists/adderless_core_hold.v", pdk, WORK / "select")
    return status, f"{len(report['views'])} views", reasons


def adder_ref(env) -> tuple:
    core = REPO / flow_compare.VARIANTS["adder-ref"]["core"]
    status, info, reasons = flow_compare.simulate(
        KLT, env, "adder-ref", core, models(env), WORK / "adder-ref")
    return status, f"{sum(map(len, info['tests'].values()))} tests", reasons


BENCHES = {"select": select, "adder-ref": adder_ref}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("bench", choices=sorted(BENCHES))
    name = ap.parse_args().bench
    shutil.rmtree(WORK / name, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PDK=flow_cpu.PDK_VARIANT)
    status, size, reasons = BENCHES[name](env)
    for reason in reasons:
        print(reason)
    print(f"{name}: {status} ({size})")
    return flow_cpu.EXIT[status]


if __name__ == "__main__":
    sys.exit(main())
