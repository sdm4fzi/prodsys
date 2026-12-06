"""Behaviour of v2 against v1: the same model, both simulators, the same KPIs.

    python -m tools.compare_v1 [horizon] [seeds] [name filter]

For each example model of the repository: run v1, translate the model
(prodsys2.v1.to_model), run v2, compare output, throughput time and the time
shares of every resource.  The random streams cannot match, so both are
averaged over several seeds.

Two kinds of examples: model files (JSON), and scripts of the express API.
A script is run once to get its model, which is kept in tools/_v1_models.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import runpy
import sys
import time
from collections import defaultdict
from pathlib import Path

import prodsys
import prodsys.express as psx
from prodsys.simulation import sim as v1sim

from prodsys2.v1 import to_model
from prodsys2.validate import errors

ROOT = Path(__file__).resolve().parents[3]
EX = ROOT / "examples"
CACHE = Path(__file__).parent / "_v1_models"
MODELS = [
    ("conwip", EX / "modelling_and_simulation/simulation_example_data/conwip_example.json"),
    ("most trivial", EX / "modelling_and_simulation/simulation_example_data/most_trivial_example.json"),
    ("base configuration", EX / "tutorials/example_data/base_configuration.json"),
    ("example configuration", EX / "modelling_and_simulation/simulation_example_data/example_configuration.json"),
    ("control configuration (DAG product)", EX / "control/control_example_data/control_configuration.json"),
]
# v1 does not run these example files of its own repository (checked 2026-12-05):
#   optimization/optimization_example/base_scenario.json      "Required production processes {'P6'} are not available"
#   tutorials/example_data/control_configuration.json         "No initial marking found" (cyclic product)
#   .../system_resource_with_robot_example.json               AttributeError: 'Resource' object has no attribute 'router'
#   .../link_transport_conveyor_with_model_layout_example.json  runs, finishes no product in 1000 min
SCRIPTS = [  # (name, script in examples/modelling_and_simulation, what it shows)
    ("ports with capacity", "most_trivial_example_with_ports"),
    ("order source", "order_source_example"),
    ("shift calendar", "non_scheduled_state_example"),
    ("rework", "rework_processes_example"),
    ("AGV charging", "agv_charging_example"),
    ("worker and resource dependency", "dependency_example"),
    ("assembly", "assembly_example"),
    ("assembly with worker", "assembly_with_worker_dependency_example"),
    ("lots and workpiece carrier", "batch_controller_example"),
    ("workpiece carrier", "workpiece_carrier_example"),
    ("process model with lots", "process_model_example"),
    ("link transport", "link_transport_example"),
    ("link transport with capabilities", "link_transport_example_with_capabilities"),
]


def model_of_script(script: str) -> Path:
    """Run an express-API example once and keep the model it builds."""
    path = CACHE / f"{script}.json"
    if path.exists():
        return path
    CACHE.mkdir(exist_ok=True)
    cwd = os.getcwd()
    os.chdir(EX / "modelling_and_simulation")
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            g = runpy.run_path(f"{script}.py", run_name="__main__")
    finally:
        os.chdir(cwd)
    psd = next((v for v in g.values() if isinstance(v, prodsys.ProductionSystemData)), None)
    if psd is None:
        psd = next(v for v in g.values() if isinstance(v, psx.ProductionSystem)).to_model()
    psd.write(str(path))
    return path


def union(intervals) -> float:
    total, end = 0.0, -1.0
    for a, b in sorted(intervals):
        if b > end:
            total += b - max(a, end)
            end = b
    return total


def run_v1(path: Path, horizon: float, seed: int) -> dict:
    psd = prodsys.ProductionSystemData.read(str(path))
    psd.seed = seed
    runner = prodsys.runner.Runner(production_system_data=psd)
    runner.initialize_simulation()
    t = time.time()
    runner.run(horizon)
    wall = time.time() - t
    pp = runner.get_post_processor()
    out = {"wall": wall, "events": len(runner.event_logger.get_data_as_dataframe())}
    for typ, row in pp.df_aggregated_output_and_throughput.iterrows():
        out[f"output {typ}"] = float(row["Output"])
    for typ, v in pp.df_aggregated_throughput_time.items():
        out[f"lead {typ}"] = float(v)
    df = pp.df_aggregated_resource_states
    for _, row in df.iterrows():
        name = {"PR": "busy", "ST": "setup", "UD": "down"}.get(row["Time_type"])
        if name:
            out[f"{name} {row['Resource']}"] = float(row["percentage"]) / 100
    return out


def run_v2(path: Path, horizon: float, seed: int) -> tuple[dict, list]:
    psd = prodsys.ProductionSystemData.read(str(path))
    model, notes = to_model(psd)
    notes = notes + [f"check: {f}" for f in errors(model)]
    sim = model.build(seed=seed)
    t = time.time()
    sim.run(until=horizon)
    out = {"wall": time.time() - t, "events": sim.fired}
    born, last = {}, {}
    for t0, t1, act, _op, _site, token, *_ in sim.log:
        if act == "release":
            born[token] = t0
        elif token:
            last[token] = max(last.get(token, 0.0), t1)
    for typ, tokens in sim.stock.items():
        if typ == "service":
            continue
        out[f"output {typ}"] = float(len(tokens))
        if tokens:
            out[f"lead {typ}"] = sum(last[t.id] - born[t.id] for t in tokens) / len(tokens)
    spans = defaultdict(lambda: defaultdict(list))
    for t0, t1, act, _op, _site, _token, _typ, _order, pools, _qty, _info in sim.log:
        name = {"process": "busy", "move": "busy", "travel": "busy", "setup": "setup", "down": "down"}.get(act)
        if name and t1 > t0:
            for p in pools[:1]:
                spans[p][name].append((t0, min(t1, horizon)))
    for r in psd.resource_data:  # v1 reports the share of time in which at least one unit is in the state
        for name in ("busy", "setup", "down"):
            share = union(spans[r.ID][name]) / horizon
            if share > 0 or name == "busy":
                out[f"{name} {r.ID}"] = share
    return out, notes


def compare(name: str, path: Path, horizon: float, seeds: int) -> dict:
    a, b, notes = defaultdict(list), defaultdict(list), []
    for seed in range(1, seeds + 1):
        for k, v in run_v1(path, horizon, seed).items():
            a[k].append(v)
        res, notes = run_v2(path, horizon, seed)
        for k, v in res.items():
            b[k].append(v)
    mean = lambda xs: sum(xs) / len(xs)
    rows = []
    for k in sorted(set(a) | set(b), key=lambda k: (["output", "lead", "busy", "setup", "down", "wall", "events"]
                                                    .index(k.split()[0]), k)):
        x, y = (mean(a[k]) if k in a else None), (mean(b[k]) if k in b else None)
        spread = (max(a[k]) - min(a[k])) if k in a else 0.0
        rows.append((k, x, y, spread))
    return {"name": name, "file": file_of(path), "rows": rows, "notes": notes}


def file_of(path: Path) -> str:
    if path.parent == CACHE:
        return f"examples/modelling_and_simulation/{path.stem}.py"
    return str(path.relative_to(ROOT))


def show(result: dict) -> None:
    print(f"\n{result['name']}  ({result['file']})")
    print(f"  {'':34}{'v1':>10}{'v2':>10}{'diff':>9}   v1 range over seeds")
    for k, x, y, spread in result["rows"]:
        if x is None or y is None:
            print(f"  {k:34}{'' if x is None else format(x, '10.3f'):>10}{'' if y is None else format(y, '10.3f'):>10}")
            continue
        share = k.split()[0] in ("busy", "setup", "down")
        diff = f"{(y - x) * 100:+.1f} pp" if share else (f"{(y - x) / x:+.0%}" if x else "")
        fmt = (lambda v: f"{v:10.1%}") if share else (lambda v: f"{v:10.2f}")
        rng = f"{spread * 100:.1f} pp" if share else f"{spread:.2f}"
        print(f"  {k:34}{fmt(x)}{fmt(y)}{diff:>9}   {rng}")
    for n in result["notes"]:
        print(f"  note: {n}")


def main() -> None:
    v1sim.VERBOSE = 0
    prodsys.set_logging("CRITICAL")
    horizon = float(sys.argv[1]) if len(sys.argv) > 1 else 5000.0
    seeds = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    only = sys.argv[3].lower() if len(sys.argv) > 3 else ""
    results = []
    todo = [(n, lambda p=p: p, "file") for n, p in MODELS] + [(n, lambda s=s: model_of_script(s), "script") for n, s in SCRIPTS]
    for name, path_of, source in todo:
        if only and only not in name.lower():
            continue
        try:
            path = path_of()
            results.append({**compare(name, path, horizon, seeds), "source": source})
            show(results[-1])
        except Exception as exc:  # a model one of the two cannot run is a finding, not a crash
            print(f"\n{name}: {type(exc).__name__}: {exc}")
            results.append({"name": name, "source": source, "error": f"{type(exc).__name__}: {exc}"})
    if not only:
        (Path(__file__).parent / "compare_v1.json").write_text(json.dumps(
            {"horizon": horizon, "seeds": seeds, "results": results}, indent=1))


if __name__ == "__main__":
    main()
