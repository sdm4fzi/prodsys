"""Can every prodsys v1 scenario of this repository be migrated?

    python -m tools.survey_v1 [horizon]

Takes every model file (examples/**/*.json) and every example script that
builds a production system, and for each one: gets the v1 model, runs it in
v1, translates it, checks it, runs it in v2.  Each scenario runs in a process
of its own with a time limit, so one that hangs or crashes is a row of the
table and not the end of the survey.  Writes tools/survey_v1.json.

Every scenario runs with three seeds in both cores.

Verdicts
  same        both run, the mean of the final products agrees within 15 %
  unstable    both run and jam: the result of one core alone varies by more than a factor of two
              from seed to seed, and the ranges of the two cores overlap
  differs     both run, the final products differ by more
  v2 only     v1 does not run the scenario (or finishes nothing), v2 does
  stuck       neither finishes anything
  invalid     the model is broken: v1 refuses it, the v2 check says what is wrong
  v2 fails    translation, check or run of v2 fails, or v2 finishes nothing where v1 does
  no model    the file / script holds no production system
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import runpy
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EX = ROOT / "examples"
OUT = Path(__file__).parent / "survey_v1.json"
LIMIT = 600  # seconds per scenario
SEEDS = (1, 2, 3)
SKIP_SCRIPTS = ("optimization", "RL_", "hydra_app", "analytics_example")  # no model of their own / train or optimise


def candidates() -> list[tuple[str, str]]:
    files = sorted(p for p in EX.rglob("*.json") if "initial_solutions" not in p.parts)
    scripts = sorted(p for p in EX.rglob("*.py") if not any(s in str(p.relative_to(EX)) for s in SKIP_SCRIPTS))
    return [("file", str(p.relative_to(ROOT))) for p in files] + [("script", str(p.relative_to(ROOT))) for p in scripts]


# -- one scenario, in its own process ---------------------------------------------------
def load(kind: str, rel: str):
    """The v1 model of a file, or the one an example script simulates.  A script
    is run as written (from its folder, else from the repository root); the
    model is the one it hands to the runner."""
    import prodsys
    import prodsys.express as psx

    path = ROOT / rel
    if kind == "file":
        return prodsys.ProductionSystemData.read(str(path))
    seen: list = []
    init = prodsys.runner.Runner.__init__

    def spy(self, production_system_data=None, *args, **kw):
        seen.append(production_system_data)
        init(self, production_system_data, *args, **kw)

    prodsys.runner.Runner.__init__ = spy
    cwd, g, error = os.getcwd(), {}, None
    try:
        for folder in (path.parent, ROOT):
            os.chdir(folder)
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    g = runpy.run_path(str(path), run_name="__main__")
                error = None
                break
            except FileNotFoundError as e:
                error = e
            except Exception as e:  # noqa: BLE001 - the script fails in v1; a model may exist all the same
                error = e
                break
    finally:
        os.chdir(cwd)
        prodsys.runner.Runner.__init__ = init
    psd = next((v for v in seen if isinstance(v, prodsys.ProductionSystemData)), None)
    if psd is None:
        psd = next((v for v in g.values() if isinstance(v, prodsys.ProductionSystemData)), None)
    if psd is None:
        system = next((v for v in g.values() if isinstance(v, psx.ProductionSystem)), None)
        psd = system.to_model() if system is not None else None
    if psd is None and error is not None:
        raise error
    return psd


def one(kind: str, rel: str, horizon: float) -> dict:
    import prodsys
    from prodsys.simulation import sim as v1sim

    from prodsys2.v1 import to_model
    from prodsys2.validate import errors

    v1sim.VERBOSE = 0
    prodsys.set_logging("CRITICAL")
    res: dict = {"kind": kind, "path": rel}
    try:
        psd = load(kind, rel)
    except Exception as e:  # noqa: BLE001 - the survey reports whatever goes wrong
        return {**res, "load_error": f"{type(e).__name__}: {str(e)[:200]}"}
    if psd is None or not psd.resource_data:
        return {**res, "load_error": "no production system"}
    text = psd.model_dump_json()
    res["size"] = {"resources": len(psd.resource_data), "processes": len(psd.process_data),
                   "products": len(psd.product_data)}
    res["uses"] = sorted({type(x).__name__.replace("Data", "") for group in (
        psd.process_data, psd.resource_data, psd.state_data, psd.time_model_data, psd.source_data,
        getattr(psd, "dependency_data", None) or [], getattr(psd, "primitive_data", None) or [],
        getattr(psd, "order_data", None) or []) for x in group}
        | ({"Schedule"} if psd.schedule else set()))
    try:
        res["v1_runs"] = []
        for seed in SEEDS:
            v1 = prodsys.ProductionSystemData.model_validate_json(text)
            v1.seed = seed
            runner = prodsys.runner.Runner(production_system_data=v1)
            runner.initialize_simulation()
            t = time.time()
            runner.run(horizon)
            res.setdefault("v1_wall", time.time() - t)
            pp = runner.get_post_processor()
            res["v1_runs"].append({str(k): float(v) for k, v in pp.df_aggregated_output_and_throughput["Output"].items()})
        res["v1"] = res["v1_runs"][0]
    except Exception as e:  # noqa: BLE001
        res["v1_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    try:
        model, notes = to_model(prodsys.ProductionSystemData.model_validate_json(text))
        res["notes"] = notes
        res["check"] = [str(f) for f in errors(model)]
        res["final"] = sorted(set(model.products) - {c[0] for o in model.options for c in o.consumes})
        res["uses_ext"] = sorted(model.build(seed=1).extensions)
        if not res["check"]:  # a model with errors is not run
            res["v2_runs"] = []
            for seed in SEEDS:
                sim = model.build(seed=seed)
                t = time.time()
                sim.run(until=horizon)
                res.setdefault("v2_wall", time.time() - t)
                res["v2_runs"].append({k: float(v) for k, v in sim.finished.items() if k != "service"})
                res.setdefault("v2_open", sim.open)
            res["v2"] = res["v2_runs"][0]
    except Exception as e:  # noqa: BLE001
        res["v2_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    return res


def verdict(r: dict) -> str:
    if "load_error" in r:
        return "no model"
    if r.get("check") and "v1_error" in r:
        return "invalid"
    if "v2_error" in r or r.get("check"):
        return "v2 fails"
    final = r.get("final") or list(r["v2"])
    va = [sum(run.get(k, 0.0) for k in final) for run in r.get("v1_runs", [])] or [0.0]
    vb = [sum(run.get(k, 0.0) for k in final) for run in r.get("v2_runs", [])] or [0.0]
    a, b = sum(va) / len(va), sum(vb) / len(vb)
    r["v1_mean"], r["v2_mean"] = a, b
    if a == 0 and b == 0:
        return "stuck"
    if a == 0:
        return "v2 only"
    if b == 0:
        return "v2 fails"
    if abs(b - a) <= 0.15 * a:
        return "same"
    jams = max(va) > 2 * max(min(va), 1.0) or max(vb) > 2 * max(min(vb), 1.0)
    return "unstable" if jams and max(va) >= min(vb) and max(vb) >= min(va) else "differs"


# -- all of them ------------------------------------------------------------------------
def run_one(kind: str, rel: str, horizon: float) -> dict:
    env = {**os.environ, "MPLBACKEND": "Agg", "PLOTLY_RENDERER": "json", "BROWSER": "/usr/bin/true"}
    cmd = [sys.executable, "-m", "tools.survey_v1", "--one", kind, rel, str(horizon)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=LIMIT, env=env,
                           cwd=Path(__file__).resolve().parents[1])
        line = next((x for x in reversed(p.stdout.splitlines()) if x.startswith("{")), None)
        if line is None:
            return {"kind": kind, "path": rel, "load_error": f"crashed: {p.stderr.strip().splitlines()[-1][:200] if p.stderr.strip() else 'no output'}"}
        return json.loads(line)
    except subprocess.TimeoutExpired:
        return {"kind": kind, "path": rel, "load_error": f"no answer within {LIMIT} s"}


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--one":
        out = one(sys.argv[2], sys.argv[3], float(sys.argv[4]))
        print(json.dumps(out))
        return
    horizon = float(sys.argv[1]) if len(sys.argv) > 1 else 2000.0
    todo = candidates()
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda c: run_one(*c, horizon), todo))
    for r in results:
        r["verdict"] = verdict(r)
    OUT.write_text(json.dumps({"horizon": horizon, "results": results}, indent=1))
    width = max(len(r["path"]) for r in results) - len("examples/")
    for r in sorted(results, key=lambda r: (r["verdict"], r["path"])):
        a, b = r.get("v1_mean", 0.0), r.get("v2_mean", 0.0)
        why = r.get("load_error") or r.get("v2_error") or "; ".join(r.get("check", [])) or r.get("v1_error", "")
        print(f"{r['verdict']:9} {r['path'][len('examples/'):]:{width}} v1 {a:7.0f}  v2 {b:7.0f}  {why[:110]}")
    counts: dict = {}
    for r in results:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    print("\n" + ", ".join(f"{v}: {n}" for v, n in sorted(counts.items())), f"({len(results)} scenarios)")


if __name__ == "__main__":
    main()
