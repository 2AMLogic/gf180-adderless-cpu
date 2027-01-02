#!/usr/bin/env python3
"""Smoke-verification evidence for rtl/smoke_reg.v (issue #2).

Regenerate, check, and negative-control the committed report, so the repo
has a runnable verification harness before any RTL or spec work depends
on it.  Claim covered: the smoke design resets to 0 and follows d on each
rising edge under Icarus.  It says nothing about the CPU, the ISA, or any
spec content -- it proves the toolchain and the evidence path.

Pattern copied from 2AMLogic/gf180-dx7 @
69f0464147172f3d4a5506fc2a0c555008d3f36e
(tools/functional_verification.py), reduced to one test and no playback.

Modes
  check (default)  re-run the committed request and compare verdicts and
                   RTL hashes with verification/evidence/smoke.json.
                   Wall-clock fields and absolute paths are not compared.
  --write          re-run and (re)write the committed report.
  --control        run the same request against the SMOKE_MUTATE build
                   and require the smoke test to FAIL there (otherwise a
                   vacuous pass is indistinguishable from a working
                   harness); with --write, records verification/
                   evidence/smoke-control.json only when the control
                   verdict is OK -- a BLOCKED or FAIL control is not a
                   control record and leaves the committed one untouched.

Statuses and exit codes
  PASS 0   re-run matches the committed report, every test passed
  FAIL 1   a verdict, count, or recorded environment differs, or a test
           fails
  NOT_RUN / BLOCKED 2   klt, cocotb or iverilog is missing (never a pass)
  STALE 3  the committed report names different RTL hashes than the tree

The pinned toolchain is `klayout-tools==0.9.2` + `cocotb==2.1.0` in a venv
(`make smoke` creates .venv-fv inside the checkout); no host tool is
installed or changed.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parent.parent

EVID = REPO / "verification" / "evidence"

COPIED_FROM = ("2AMLogic/gf180-dx7 @ "
               "69f0464147172f3d4a5506fc2a0c555008d3f36e")

# compared on both sides; everything else in the klt envelope is
# wall-clock or machine-local
ENV_KEYS = ("engine", "engine_version", "cocotb_version", "random_seed")

EXIT = {"PASS": 0, "FAIL": 1, "NOT_RUN": 2, "BLOCKED": 2, "STALE": 3}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rtl_hashes(rtl) -> dict:
    return {rel: sha256_file(REPO / rel) for rel in rtl}


def normalize(report: dict) -> dict:
    """The comparable core of a report: verdicts, counts, recorded
    environment, provenance.  No timing, no paths."""
    env = report.get("environment", {})
    return {
        "status": report.get("status"),
        "counts": [report.get(k) for k in
                   ("test_count", "passed_count", "failed_count",
                    "skipped_count")],
        "tests": sorted((t["name"], t["status"])
                        for t in report.get("tests", [])),
        "environment": {k: env.get(k) for k in ENV_KEYS},
        "provenance": report.get("provenance", {}),
    }


def compare(committed: dict, fresh: dict, current_hashes: dict) -> tuple:
    """-> (status, [reasons]).  STALE wins over a re-run: a report naming
    other RTL than the tree is not evidence for the tree, whatever a
    re-run says."""
    named = committed.get("provenance", {}).get("rtl_sha256")
    if named != current_hashes:
        diff = sorted(k for k in set(named or {}) | set(current_hashes)
                      if (named or {}).get(k) != current_hashes.get(k))
        return "STALE", [f"committed report names different RTL: {diff}"]
    if fresh.get("status") != "pass":
        bad = [t["name"] for t in fresh.get("tests", [])
               if t["status"] != "passed"]
        return "FAIL", [f"re-run status {fresh.get('status')}: {bad}"]
    a, b = normalize(committed), normalize(fresh)
    if a == b:
        return "PASS", []
    reasons = [f"{k}: committed={a[k]!r} rerun={b[k]!r}"
               for k in a if a[k] != b[k] and k != "tests"
               and k != "provenance"]
    if a["provenance"] != b["provenance"]:
        reasons.append(f"provenance: committed={a['provenance']!r} "
                       f"rerun={b['provenance']!r}")
    ta, tb = dict(a["tests"]), dict(b["tests"])
    for name in sorted(set(ta) | set(tb)):
        if ta.get(name) != tb.get(name):
            reasons.append(f"test {name}: committed={ta.get(name)} "
                           f"rerun={tb.get(name)}")
    return "FAIL", reasons


def control_verdict(report: dict) -> tuple:
    """A negative control passes only if the mutant makes every smoke
    test fail (and at least one ran).  -> (status, message) with status
    in {"PASS", "FAIL", "BLOCKED"}: a run that executed no tests is a
    harness breakage (BLOCKED), not a FAIL verdict."""
    tests = {t["name"]: t["status"] for t in report.get("tests", [])}
    if not tests:
        return "BLOCKED", (f"no tests ran; report status "
                           f"{report.get('status')}")
    ok = all(s == "failed" for s in tests.values())
    if ok:
        return "PASS", "mutant fails the smoke test"
    return "FAIL", f"mutant did NOT fail: {tests}"


def tooling(venv: Path) -> tuple:
    """-> (klt path | None, why-not)."""
    klt = venv / "bin" / "klt"
    if not klt.exists():
        return None, f"{klt} missing (run `make smoke`)"
    for b in ("iverilog", "vvp"):
        if shutil.which(b) is None:
            return None, f"{b} not found on PATH"
    probe = subprocess.run([str(venv / "bin" / "python"), "-c",
                            "import cocotb"], capture_output=True)
    if probe.returncode != 0:
        return None, f"cocotb not importable in {venv}"
    return klt, ""


def run_klt(klt: Path, request: Path, outdir: Path, env: dict):
    """Run klt; -> the JSON report, or None when klt produced none
    (a BLOCKED harness breakage, not a FAIL verdict)."""
    proc = subprocess.run(
        [str(klt), "functional-verification", str(request),
         "--outdir", str(outdir), "--format", "json"],
        cwd=str(REPO), env=env, capture_output=True, text=True)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        sys.stderr.write(proc.stdout[-2000:] + proc.stderr[-2000:])
        print("BLOCKED: klt produced no JSON report", file=sys.stderr)
        return None


def klt_version(klt: Path) -> str:
    return subprocess.run([str(klt), "--version"], capture_output=True,
                          text=True).stdout.strip()


def provenance(settings: "Settings", klt: Path, defines: dict,
               claim: str) -> dict:
    return {
        "claim": claim,
        "rtl_sha256": rtl_hashes(settings.rtl),
        "request_sha256": sha256_file(settings.request),
        "klt_version": klt_version(klt),
        "copied_from": COPIED_FROM,
        "defines": defines,
    }


def scrub(report: dict, request: Path) -> dict:
    """Drop machine-local noise from the committed copy: artifact path
    records, the absolute source_defines keys klt records (rewritten
    relative to ``request``'s directory), and absolute path prefixes inside
    test error messages (wall-clock fields stay as informational evidence;
    compare() ignores them)."""
    out = json.loads(json.dumps(report))
    env = out.get("environment", {})
    for k in ("results_xml", "test_log", "build_log"):
        env.pop(k, None)
    sd = env.get("source_defines")
    if isinstance(sd, dict):
        env["source_defines"] = {
            os.path.relpath(k, request.parent): v for k, v in sd.items()
        }
    repo_prefix = str(REPO) + "/"
    scratch_re = re.compile(r"/tmp/fv-smoke-[A-Za-z0-9_]+")
    for t in out.get("tests", []):
        msg = t.get("error_message")
        if isinstance(msg, str):
            msg = scratch_re.sub("<scratch>", msg)
            t["error_message"] = msg.replace(repo_prefix, "")
    return out


@dataclasses.dataclass(frozen=True)
class Settings:
    """Everything that makes a run through this runner one suite's run: the
    committed request and records, the RTL the evidence names, the mutant
    build, the two claims, and the steps a suite does its own way.

    Each entry point (this file, tools/cpu.py, tools/agreement.py,
    tools/random_agreement.py) builds its own and hands it to run().
    Nothing here is read from, or written to, this module's globals, so
    importing one entry point cannot change what another one runs."""
    request: Path
    report: Path
    control: Path
    # repo-relative RTL files whose hashes the evidence names
    rtl: tuple
    # The negative control: mutant_define is compiled into every source of
    # the request whose path ends with mutant_source_suffix, and the same
    # suite must fail under it.
    mutant_source_suffix: str
    mutant_define: dict
    # what the recorded evidence claims
    claim: str
    control_claim: str
    # A suite passes its own function where its step differs; provenance
    # is called with these settings first.
    run_klt: Callable = run_klt
    provenance: Callable = provenance
    compare: Callable = compare
    control_verdict: Callable = control_verdict


SETTINGS = Settings(
    request=EVID / "smoke-request.json",
    report=EVID / "smoke.json",
    control=EVID / "smoke-control.json",
    rtl=("rtl/smoke_reg.v",),
    # inverted capture in the smoke design
    mutant_source_suffix="rtl/smoke_reg.v",
    mutant_define={"SMOKE_MUTATE": None},
    claim=("smoke design resets to 0 and follows d on each "
           "rising edge under Icarus; not the CPU, the ISA, or "
           "any spec content"),
    control_claim=("negative control: the SMOKE_MUTATE build (inverted "
                   "capture) fails the same smoke test the committed "
                   "report passes"))


def parser(description: str) -> argparse.ArgumentParser:
    """The flags every entry point of this runner takes."""
    ap = argparse.ArgumentParser(description=description,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--write", action="store_true",
                    help="write the committed evidence from this run")
    ap.add_argument("--control", action="store_true",
                    help="run the SMOKE_MUTATE build; the smoke test must "
                         "fail (negative control)")
    ap.add_argument("--venv", default=str(REPO / ".venv-fv"))
    return ap


def run(settings: Settings, args: argparse.Namespace,
        report: Path | None = None) -> int:
    """Run ``settings``' suite in the mode ``args`` (write, control, venv)
    selects; -> the exit code.  ``report`` is this run's report: the one a
    check compares with and a write writes.  It defaults to the committed
    ``settings.report``; a caller that must not touch the committed record
    passes a scratch path."""
    report = settings.report if report is None else report
    request = settings.request

    klt, why = tooling(Path(args.venv))
    if klt is None:
        print(f"NOT_RUN: {why}")
        return EXIT["NOT_RUN"]

    env = dict(os.environ)
    outdir = Path(tempfile.mkdtemp(prefix="fv-smoke-"))
    try:
        if args.control:
            # The mutant request is a scratch copy, so its request-relative
            # paths must be rebased onto the scratch dir (dx7 does the same
            # for its scratch copy): sources, the matching source_defines
            # keys, and the testbench search_path.
            req = json.loads(request.read_text(encoding="utf-8"))
            base = request.parent.resolve()
            orig_sources = req.get("sources", [])
            mutant_sources = [s for s in orig_sources
                              if s.endswith(settings.mutant_source_suffix)]
            if not mutant_sources:
                print(f"BLOCKED: no source ending "
                      f"{settings.mutant_source_suffix} "
                      f"in {request.name} sources")
                return EXIT["BLOCKED"]

            # relpath counts path components lexically. A symlinked TMPDIR
            # can have a different depth from the directory klt reads.
            rq = outdir.resolve() / "request-mutant.json"

            def rebase(rel: str) -> str:
                return os.path.relpath((base / rel).resolve(), start=rq.parent)

            req["sources"] = [rebase(s) for s in orig_sources]
            req.setdefault("options", {})["source_defines"] = {
                rebase(s): dict(settings.mutant_define)
                for s in mutant_sources}
            req["testbench"]["search_path"] = rebase(
                req["testbench"]["search_path"])
            rq.write_text(json.dumps(req, indent=2) + "\n", encoding="utf-8")
            # recorded in the request's own (machine-independent) naming
            defines = {s: dict(settings.mutant_define)
                       for s in mutant_sources}
            claim = settings.control_claim
        else:
            rq = request
            defines = {}
            claim = settings.claim

        fresh = settings.run_klt(klt, rq, outdir / "run", env)
        if fresh is None:
            return EXIT["BLOCKED"]
        fresh["provenance"] = settings.provenance(settings, klt, defines,
                                                  claim)

        if args.control:
            status, msg = settings.control_verdict(fresh)
            prefix = {"PASS": "CONTROL_OK", "FAIL": "CONTROL_DEFECT",
                      "BLOCKED": "CONTROL_BLOCKED"}[status]
            if args.write:
                # Only a passing control is a control record: a run that
                # executed no tests (BLOCKED) or whose mutant did not
                # fail (FAIL) must not replace the committed evidence.
                if status == "PASS":
                    settings.control.write_text(
                        json.dumps(scrub(fresh, request), indent=1,
                                   sort_keys=True) + "\n", encoding="utf-8")
                else:
                    print(f"{prefix} evidence not written: "
                          f"{settings.control} kept "
                          f"(a {status} control is not a control record)")
            print(prefix + " " + msg)
            return EXIT[status]

        if args.write:
            report.write_text(json.dumps(scrub(fresh, request), indent=1,
                                         sort_keys=True) + "\n",
                              encoding="utf-8")
            print(f"WROTE {report} status={fresh.get('status')}")
            return 0 if fresh.get("status") == "pass" else 1

        if not report.exists():
            print(f"NOT_RUN: no committed report at {report}")
            return EXIT["NOT_RUN"]
        committed = json.loads(report.read_text(encoding="utf-8"))
        status, reasons = settings.compare(committed, fresh,
                                           rtl_hashes(settings.rtl))
        print(status + ("" if not reasons else ": " + "; ".join(reasons)))
        return EXIT[status]
    finally:
        if not os.environ.get("FV_KEEP"):
            shutil.rmtree(outdir, ignore_errors=True)


def main(argv=None) -> int:
    return run(SETTINGS, parser(__doc__).parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
