"""Run the directed CPU regression with delays extracted from the recorded route."""

from collections import defaultdict
import copy
import hashlib
import re
import shutil
import subprocess
import sys

import flow_physical as physical
import flow_cpu as cpu
import check_no_adder as netlists
import select_timing as timing

TOP = physical.TOP
CORNER = "tt_025C_5v00"
LOAD_PF = 0.05
SLEW_NS = 1.0
WORK = cpu.REPO / cpu.BUILD_REL / "routed-sim"
EVIDENCE = cpu.VEVID / "cpu-routed.json"
SCOPE = "bench.u_cpu.u_core.scalar"
# OpenSTA writes ns to five decimal places. Even the shortest nonzero
# routed wire delay must be representable by the simulator.
TIMESCALE = "`timescale 1ns/1fs\n"
WIRE = re.compile(r"    \(INTERCONNECT (\S+) (\S+) ((?:\([\d.]+::[\d.]+\) ?){1,2})\)")


def require_equal(actual, expected, what):
    if actual != expected:
        raise ValueError(f"{what} differs: got {str(actual)[:160]}, expected {str(expected)[:160]}")


def extract(par, netlist):
    """Bind both P&R outputs, then reproduce the max-RC extraction used by STA."""
    baseline = physical.load_json(cpu.EVID / "cpu-par.json")["flow"]
    require_equal(baseline["verdict"], "PASS", "recorded route verdict")
    def_file = physical.par_file(TOP + ".def")
    ids = {p.name: cpu.sha256(p) for p in (netlist, def_file)}
    for name, digest in ids.items():
        require_equal(digest, baseline["route_artifacts"][name], name)
        require_equal(digest, par["flow"]["route_artifacts"][name], name)
    libs = physical.PDK_LIBS
    rc = physical.load_json(cpu.EVID / "cpu-sta-extracted.json")["rc_conditions"]["max"]
    rules = libs.parents[1] / "libs.tech/librelane" / rc["rules"]
    techlef = libs / "techlef" / rc["tech_lef"]
    require_equal(cpu.sha256(techlef), rc["tech_lef_sha256"], techlef.name)
    require_equal(cpu.sha256(rules), rc["rules_sha256"], rules.name)
    liberty = libs / "lib" / f"{cpu.LIB}__{CORNER}.lib"
    require_equal(cpu.sha256(liberty), baseline["physical_inputs"][
        str(liberty.relative_to(libs.parents[1]))], liberty.name)
    spef = WORK / "core.spef"
    raw = WORK / "route.sdf"
    for step, lines in [
        ("extract", physical.extraction_script(spef, techlef, rules)),
        ("sdf", physical.routed_script(CORNER, spef, LOAD_PF, SLEW_NS, techlef) +
         [f"report_parasitic_annotation -report_unannotated > {WORK / 'parasitics.rpt'}",
          f"write_sdf -digits 5 -no_timestamp -no_version {raw}"]),
    ]:
        script = WORK / f"{step}.tcl"
        script.write_text("\n".join(lines) + "\n")
        if error := cpu.run_openroad(script):
            raise ValueError(error)
    require_equal(physical.spef_digest(spef), rc["spef_content_sha256"], "extracted SPEF")
    return raw, {"route_artifacts": ids, "liberty_corner": CORNER,
                 "liberty_sha256": cpu.sha256(liberty), "rc_corner": "max",
                 "rc_rules_sha256": rc["rules_sha256"], "spef_content_sha256": rc["spef_content_sha256"],
                 "clock_period_ns": cpu.CLOCK_NS, "load_pf": LOAD_PF, "slew_ns": SLEW_NS,
                 "raw_sdf_sha256": cpu.sha256(raw)}


def scalar_name(bit):
    name, index = bit
    return name if index is None else f"{name}_{index}"


def scalar_view(netlist):
    """Split only wire and port declarations. Check every cell type and pin connection."""
    original = netlists.Parser(netlist.read_text()).modules()[TOP]
    path = WORK / "scalar_core.v"
    script = WORK / "split.ys"
    script.write_text(f'read_verilog "{netlist}"\nsplitnets -ports -format _\n'
                      f'rename {TOP} scalar_core\nwrite_verilog -noattr -noexpr -norename "{path}"\n')
    cpu.run_group(["yosys", "-Q", "-T", "-s", str(script)], check=True)
    text = path.read_text()
    scalar = netlists.Parser(text).modules()["scalar_core"]
    path.write_text(TIMESCALE + text)
    # The routed writer connects every pin directly. An assignment would
    # require resolving aliases before comparing the wire inventory.
    if original.assigns or scalar.assigns:
        raise ValueError("unsupported assignment in routed netlist")
    pins = {(kind, inst): {p: [(scalar_name(b), None) for b in bits]
                           for p, bits in ports.items()}
            for kind, inst, ports in original.instances}
    require_equal({(k, i): p for k, i, p in scalar.instances}, pins, "split cell connections")

    declarations, connections, ports = [], [], {}
    renames = {}
    for name in original.order:
        bounds = original.ranges[name]
        width = f" [{bounds[0]}:{bounds[1]}]" if bounds else ""
        direction = original.ports[name]
        declarations.append(f"{direction}{width} {name}")
        indices = range(min(bounds), max(bounds) + 1) if bounds else [None]
        for i in indices:
            port = scalar_name((name, i))
            original_bit = netlists.bit_name((name, i))
            renames[original_bit] = port
            connections.append(f".{port}({original_bit})")
            ports[port] = direction
    require_equal(scalar.ports, ports, "split core ports")
    # Expose the existing portless cocotb bench below klt's SDF wrapper.
    adapter = WORK / "adapter.v"
    adapter.write_text(TIMESCALE +
                       "module routed_bench(output wire [10:0] addr);\n"
                       "  tb_cpu bench();\n  assign addr = bench.prog_addr;\nendmodule\n"
                       f"module {TOP}(" + ", ".join(declarations) + ");\n"
                       "  scalar_core scalar(" + ",\n    ".join(connections) + ");\nendmodule\n")
    return path, adapter, scalar, renames


def wire_connections(core):
    """Every driven source/sink pair in the scalarized routed Verilog."""
    cells = physical.load_json(netlists.DEFAULT_CELLS)["cells"]
    sources, sinks = defaultdict(list), defaultdict(list)
    for port, direction in core.ports.items():
        (sources if direction == "input" else sinks)[port].append(port)
    for kind, name, pins in core.instances:
        for pin, bits in pins.items():
            if bits:
                ((wire, index),) = bits
                if index is not None or wire is None:
                    raise ValueError(f"expected a scalar connection at {name}/{pin}")
                terminals = sources if pin in cells[kind]["outputs"] else sinks
                terminals[wire].append(f"{name}/{pin}")
    required = set()
    for net, loads in sinks.items():
        if len(sources[net]) != 1:
            raise ValueError(f"expected one driver of {net}")
        required.update((sources[net][0], load) for load in loads)
    return required


def routed_sdf(raw, instances, renames, required):
    """Retain each wire's original delays and prove every routed load is present."""
    root = timing.ROOT_WIRES.search(raw)
    if not root:
        raise ValueError("missing routed INTERCONNECT block")
    found, wires = set(), []
    nonzero = 0
    for line in root[1].splitlines():
        wire = WIRE.fullmatch(line)
        if not wire:
            raise ValueError(f"unsupported routed wire: {line}")
        source, sink, delays = wire.groups()
        pair = (renames.get(source, source), renames.get(sink, sink))
        if pair not in required or pair in found:
            raise ValueError(f"unexpected or duplicate routed wire: {source} -> {sink}")
        found.add(pair)
        nonzero += any(float(v) != 0 for v in re.findall(r"[\d.]+", delays))
        wires.append(f"    (INTERCONNECT {pair[0]} {pair[1]} {delays})\n")
    if missing := required - found:
        raise ValueError(f"missing routed wire: {min(missing)}")
    if not nonzero:
        raise ValueError("no extracted nonzero routed wire delays")
    # OpenSTA puts the top-level wire block ahead of every cell block.
    header, cells = raw[:root.start()], raw[root.end():]
    if "(CELLTYPE" in header or "(INTERCONNECT" in cells:
        raise ValueError("unexpected SDF interconnect outside of the core wire block")
    cells, merged = timing.cell_delay_envelopes(cells, instances)
    root_text = root[0].replace(root[1], "".join(wires)).replace(f'"{TOP}"', '"scalar_core"')
    text = header.replace(f'(DESIGN "{TOP}")', '(DESIGN "scalar_core")') + root_text + cells
    return text, merged, {"total": len(found), "non_zero": nonzero, "unclassified": 0}


def check_parasitics(report, renames, wires):
    """OpenSTA may omit the dangling outputs of CTS load cells. Every
    source with an actual sink must have its extracted parasitics."""
    match = re.fullmatch(r"Found (\d+) unannotated drivers\.\n(.*?)"
                         r"Found 0 partially unannotated drivers\.\s*", report, re.S)
    if not match:
        raise ValueError("missing or partial SPEF annotation")
    unloaded = match[2].split()
    require_equal(len(unloaded), int(match[1]), "unannotated driver count")
    drivers = {source for source, _ in wires}
    for name in unloaded:
        if renames.get(name, name) in drivers:
            raise ValueError(f"missing SPEF annotation on connected driver {name}")
    return len(unloaded)


def simulate(env, netlist, raw, record):
    libs = physical.PDK_LIBS
    models = libs / "verilog"
    original_model = models / f"{cpu.LIB}.v"
    model, arcs, _ = timing.unconditional_models(original_model.read_text())
    model_file = WORK / "cells.v"
    model_file.write_text(TIMESCALE + model)
    instances = timing.mapped_instances(netlist.read_text(), arcs, cpu.LIB)
    timing.check_characterization((libs / "lib" / f"{cpu.LIB}__{CORNER}.lib").read_text(),
                                  {cell for cell, paths in instances.values() if paths})
    scalar, adapter, core, renames = scalar_view(netlist)
    raw_bytes = raw.read_bytes()
    require_equal(hashlib.sha256(raw_bytes).hexdigest(), record["raw_sdf_sha256"], "extracted SDF")
    required = wire_connections(core)
    record["unloaded_drivers_without_parasitics"] = check_parasitics(
        (WORK / "parasitics.rpt").read_text(), renames, required)
    sdf, merged, wires = routed_sdf(raw_bytes.decode(), instances, renames, required)
    sdf_path = WORK / "timing.sdf"
    sdf_path.write_text(sdf)
    sdf_digest = hashlib.sha256(sdf.encode()).hexdigest()
    synth = cpu.REPO / cpu.BUILD_REL / "synth-cpu"
    smap = WORK / "state-map.json"
    cpu.dump(smap, cpu.state_map(netlists, (synth / f"{TOP}_synth.v").read_text(),
                                 (synth / f"synth_{TOP}.run.log").read_text()))
    mapped = physical.load_json(cpu.VEVID / "cpu-mapped.json")
    require_equal(cpu.sha256(smap), mapped["provenance"]["state_map_sha256"], "state map")
    req = cpu.fv_request(WORK / "request.json", scalar, smap, models)
    doc = physical.load_json(req)
    # Keep request paths portable across PDK installs.
    shutil.copyfile(models / "primitives.v", WORK / "primitives.v")
    doc["sources"][-2:] = ["primitives.v", model_file.name, adapter.name]
    doc["hdl_toplevel"] = "routed_bench"
    doc["options"] = {"random_seed": 1, "sdf": {"file": sdf_path.name, "scope": SCOPE,
                                                "corner": "max"}}
    doc["env"]["ADDERLESS_ROUTED"] = "1"
    # klt launches cocotb in its --outdir. A relative path keeps the
    # request, its digest, and the reported environment checkout-independent.
    doc["env"]["ADDERLESS_STATE_MAP"] = "../state-map.json"
    cpu.dump(req, doc)
    report, code, why = cpu.run([str(physical.KLT), "functional-verification", str(req),
                                 "--outdir", str(WORK / "run"), "--format", "json"], env)
    if report is None:
        raise ValueError(why)
    physical.dump(WORK / "report.json", report)
    tests = report["tests"]
    expected = sorted(t["name"] for t in mapped["tests"])
    require_equal(sorted(t["name"] for t in tests), expected, "directed suite")
    if code or report["status"] != "pass" or any(t["status"] != "passed" for t in tests):
        print(f"FAIL: {report['passed_count']}/{len(tests)} passed. See {WORK / 'report.json'}")
        return None
    require_equal((report["test_count"], report["passed_count"], report["failed_count"],
                   report["skipped_count"]), (len(expected), len(expected), 0, 0), "suite counts")
    annotation = report["environment"]["sdf"]
    require_equal(annotation["annotated"], True, "SDF annotation")
    require_equal(annotation["interconnect_delays"], wires, "annotated routed wires")
    require_equal(annotation["scope"], SCOPE, "annotation scope")
    require_equal(annotation["file"]["sha256"], "sha256:" + sdf_digest, "annotated SDF")
    require_equal(report["provenance"]["sdf_sha256"], sdf_digest, "SDF provenance")
    if set(annotation["dropped"]) - {"timingcheck"}:
        raise ValueError(f"dropped delay annotations: {annotation['dropped']}")
    require_equal(report["environment"]["sources"][0]["sha256"], cpu.sha256(scalar),
                  "simulated core")
    record.update(original_models_sha256=cpu.sha256(original_model), state_map_sha256=cpu.sha256(smap),
                  cell_arcs_merged=merged, timed_cells=sum(bool(paths) for _, paths in instances.values()),
                  test_cpu_sha256=cpu.sha256(cpu.REPO / "verification/test_cpu.py"),
                  cpu_bench_sha256=cpu.sha256(cpu.REPO / "verification/cpu_bench.py"))
    report["routed_simulation"] = record
    return report


def comparable(report):
    """Keep the original klt report on disk. Only run times and the three
    logs containing times and checkout paths may vary between reruns."""
    stable = copy.deepcopy(report)
    for name in ("results_xml", "test_log", "build_log"):
        stable["environment"].pop(name, None)
    for test in stable["tests"]:
        test.pop("real_time_s", None)
    return stable


def verify(par, env, write):
    """Reproduce the route and run every directed CPU test with extracted SDF.
    --from-par reuses the physical flow's verified route observation.
    --write publishes the passing simulation report."""
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    try:
        netlist = physical.par_file(TOP + ".v")
        raw, record = extract(par, netlist)
        report = simulate(env, netlist, raw, record)
        if report is None:
            return cpu.EXIT["FAIL"]
        if write:
            physical.dump(EVIDENCE, report)
        else:
            drift = physical.smoke.diff_paths(comparable(physical.load_json(EVIDENCE)),
                                              comparable(report))
            if drift:
                print("FAIL: committed routed simulation differs at " + ", ".join(drift[:8]))
                return cpu.EXIT["FAIL"]
    except (OSError, KeyError, ValueError, subprocess.SubprocessError, netlists.CheckError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return cpu.EXIT["BLOCKED"]
    print(f"PASS: {report['passed_count']} directed tests with extracted SDF ({EVIDENCE.name})")
    return 0


if __name__ == "__main__":
    sys.exit(physical.main(verify))
