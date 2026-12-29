"""Random programs, simulator against RTL (issue #104).

One cocotb test per seed (agreement/randprog.py).  ADDERLESS_SEEDS selects
them ("0-199", the default, or "3,7"); tools/random_agreement.py runs this
module through klt and sets ADDERLESS_RANDOM_DIR to collect what each seed
compared.
"""

import json
import os
from pathlib import Path

import cocotb

from agreement import compare, randprog, suite
from agreement.rtl_bench import TraceBench

SEEDS = randprog.parse_seeds(os.environ.get("ADDERLESS_SEEDS") or "0-199")
OUT_DIR = os.environ.get("ADDERLESS_RANDOM_DIR")


async def check_seed(dut, seed):
    run = randprog.generate(seed)
    sim = suite.simulate(run)
    assert sim.error is None, f"seed {seed}: the simulator refused: {sim.error}"
    bench = TraceBench(dut)
    await bench.boot(run.image(), run.schedule.env())
    rows = []
    for expected in sim.rows:
        rows.append(await bench.cycle())
        # Stop at the first differing row: a diverged core would only go on
        # to trip the bench on something less useful than the comparison.
        if rows[-1] != expected and not compare.compare(
                sim.rows[:len(rows)], rows).ok:
            break
    verdict = compare.compare(sim.rows[:len(rows)], rows, f"seed {seed}")
    if verdict.ok:
        verdict = compare.compare(sim.rows, rows, f"seed {seed}")
    if OUT_DIR:
        Path(OUT_DIR, f"seed_{seed}.json").write_text(json.dumps(
            {"sha256": run.digest(), "rows": verdict.rows}), encoding="utf-8")
    assert verdict.ok, (f"{verdict.reason}; re-run: make random-seed "
                        f"SEED={seed}")


def _seed_test(seed):
    async def test(dut):
        await check_seed(dut, seed)
    test.__name__ = test.__qualname__ = f"random_seed_{seed:04d}"
    return cocotb.test()(test)


for _seed in SEEDS:
    globals()[f"random_seed_{_seed:04d}"] = _seed_test(_seed)
