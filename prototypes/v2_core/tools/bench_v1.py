"""Run time of v1 and v2 on the v1 example models, by run length.

    python -m tools.bench_v1 export                  v1 models -> v2 model files (tools/_bench_models)
    python -m tools.bench_v1 all [workers]           every model x core x run length -> tools/bench_v1.jsonl
    python -m tools.bench_v1 report                  the tables of ANFORDERUNGEN.md from tools/bench_v1.jsonl
    python -m tools.bench_v1 one v1|v2 <model file> <minutes>
    python -m tools.bench_v1 profile <v2 model file> <minutes>
    python -m tools.bench_v1 parallel <v2 model file> <minutes> <runs>

The v1 models are the example files plus the models that ``tools.compare_v1``
keeps in tools/_v1_models (run it once before ``export``).  Every run is a
process of its own, so that memory is the memory of that run.  ``all`` goes on
to the next run length only if it is expected to stay under 2 minutes, 4 million
log rows and 3 GB.  It adds to the result file; ``report`` takes the last row of
every model, core and run length.

``one v2`` needs nothing but the standard library: this is the line to run on
another interpreter (``pypy -m tools.bench_v1 one v2 tools/_bench_models/<model>.json 10080``).
"""

from __future__ import annotations

import collections
import json
import statistics
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
V2 = HERE.parent
EX = HERE.parents[2] / "examples"
V1_MODELS = [
    *sorted((HERE / "_v1_models").glob("*.json")),
    EX / "modelling_and_simulation/simulation_example_data/conwip_example.json",
    EX / "modelling_and_simulation/simulation_example_data/example_configuration.json",
    EX / "modelling_and_simulation/simulation_example_data/most_trivial_example.json",
    EX / "tutorials/example_data/base_configuration.json",
]
MODELS = HERE / "_bench_models"
RESULTS = HERE / "bench_v1.jsonl"
HORIZONS = [1440, 10080, 43200, 525600]  # 1 day, 1 week, 30 days, 1 year
T = time.perf_counter


def quiet_v1():
    import prodsys
    from prodsys.simulation import sim as v1sim

    v1sim.VERBOSE = 0
    prodsys.set_logging("CRITICAL")
    return prodsys


def export() -> None:
    prodsys = quiet_v1()
    from prodsys2.v1 import to_model

    MODELS.mkdir(exist_ok=True)
    for path in V1_MODELS:
        try:
            model, notes = to_model(prodsys.ProductionSystemData.read(str(path)))
            model.write(str(MODELS / path.name))
            print(f"{path.stem}: {len(notes)} notes")
        except Exception as e:
            print(f"skip {path.stem}: {type(e).__name__} {str(e)[:100]}")


def one(core: str, path: str, horizon: float) -> dict:
    """One run and its KPIs, timed in parts."""
    res = {"core": core, "horizon": horizon}
    t0 = T()
    if core == "v1":
        prodsys = quiet_v1()
        t1 = T()
        psd = prodsys.ProductionSystemData.read(path)
        psd.seed = 1
        runner = prodsys.runner.Runner(production_system_data=psd)
        runner.initialize_simulation()
        t2 = T()
        runner.run(horizon)
        t3 = T()
        pp = runner.get_post_processor()
        out = pp.df_aggregated_output_and_throughput
        pp.df_aggregated_throughput_time, pp.df_aggregated_resource_states
        t4 = T()
        res.update(finished=float(out["Output"].sum()), rows=len(pp.df_raw))
        try:
            res["events"] = next(runner.env._eid)
        except Exception:
            pass
    else:
        from prodsys2 import Model, kpis

        t1 = T()
        model = Model.read(path)
        sim = model.build(seed=1)
        t2 = T()
        sim.run(until=horizon)
        t3 = T()
        kpis(model, sim.log, horizon)
        t4 = T()
        res.update(finished=sum(n for typ, n in sim.finished.items() if typ in model.products),
                   rows=len(sim.log), events=sim.fired)
    import resource

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1 << 20 if sys.platform == "darwin" else 1 << 10)
    res.update(imp=t1 - t0, build=t2 - t1, run=t3 - t2, kpi=t4 - t3, rss_mb=rss,
               py=sys.implementation.name + " " + sys.version.split()[0])
    return res


def in_process(core: str, path: Path, horizon: float) -> dict:
    cmd = [sys.executable, "-m", "tools.bench_v1", "one", core, str(path), str(horizon)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=900, cwd=V2)
        return json.loads(p.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        return {"error": "timeout 900 s"}
    except Exception:
        return {"error": (p.stderr.strip().splitlines() or ["?"])[-1][:200]}


def chain(v1_path: Path, core: str) -> int:
    path = v1_path if core == "v1" else MODELS / v1_path.name
    for i, h in enumerate(HORIZONS):
        r = in_process(core, path, h)
        for _ in range(2 if "error" not in r and r["run"] < 2.0 else 0):  # short: the best of three
            again = in_process(core, path, h)
            if "error" not in again and again["run"] < r["run"]:
                r = again
        r.update(model=v1_path.stem, core=core, horizon=h)
        with open(RESULTS, "a") as f:
            f.write(json.dumps(r) + "\n")
        longer = HORIZONS[i + 1] / h if i + 1 < len(HORIZONS) else 0
        if "error" in r or r["run"] * longer > 120 or r["rows"] * longer > 4e6 or r["rss_mb"] * longer > 3000:
            return i + 1
    return len(HORIZONS)


def run_all(workers: int) -> None:
    t = time.time()
    jobs = [(p, core) for p in V1_MODELS if (MODELS / p.name).exists() for core in ("v1", "v2")]
    with ThreadPoolExecutor(workers) as ex:
        n = sum(ex.map(lambda job: chain(*job), jobs))
    print(f"{n} runs in {time.time() - t:.0f} s -> {RESULTS.name}")


def report() -> None:
    by: dict = collections.defaultdict(dict)
    for line in open(RESULTS):
        r = json.loads(line)
        by[r["model"]][r["core"], int(r["horizon"])] = r

    def ok(r) -> bool:
        return r is not None and "error" not in r

    def cell(r) -> str:
        if not ok(r):
            return "–" if r is None else "error"
        x = r["run"] + r["kpi"]
        return f"{x * 1000:.0f} ms" if x < 0.995 else f"{x:.1f} s"

    ratios = collections.defaultdict(list)
    print("| model | v1 1 day | v2 | x | v1 1 week | v2 | x | v1 30 days | v2 | x | v2 1 year |\n|" + "---|" * 11)
    for name, d in sorted(by.items()):
        cells = []
        for h in HORIZONS[:3]:
            a, b = d.get(("v1", h)), d.get(("v2", h))
            x = (a["run"] + a["kpi"]) / max(b["run"] + b["kpi"], 1e-9) if ok(a) and ok(b) and a["run"] > 0.01 else None
            if x:
                ratios[h].append(x)
            cells += [cell(a), cell(b), f"{x:.1f}" if x else ""]
        print(f"| {name} | " + " | ".join(cells) + f" | {cell(d.get(('v2', HORIZONS[3])))} |")
    for h in HORIZONS[:3]:
        v = ratios[h]
        print(f"{h} min: {len(v)} models, v2 faster by {statistics.median(v):.1f} (median), {min(v):.1f} to {max(v):.1f}")
    print("\none week: memory, events, share of the KPIs in the time")
    for name, d in sorted(by.items()):
        a, b = d.get(("v1", 10080)), d.get(("v2", 10080))
        if ok(a) and ok(b):
            print(f"  {name[:40]:40} v1 {a['rss_mb']:5.0f} MB {a.get('events', 0):>9} events {a['finished']:>6.0f} finished "
                  f"kpi {a['kpi'] / (a['run'] + a['kpi']) * 100:2.0f} % | v2 {b['rss_mb']:4.0f} MB {b['events']:>8} events "
                  f"{b['finished']:>6.0f} finished kpi {b['kpi'] / (b['run'] + b['kpi']) * 100:2.0f} % "
                  f"{b['events'] / max(b['run'], 1e-9):>8,.0f} events/s")
    print("\nrun time of v2 against the run length before (linear would be 7, 4.3, 12.2)")
    for name, d in sorted(by.items()):
        v = [d.get(("v2", h)) for h in HORIZONS]
        print(f"  {name[:40]:40} " + " ".join(
            f"{b['run'] / a['run']:5.1f}" if ok(a) and ok(b) and a["run"] > 0.02 else "    –" for a, b in zip(v, v[1:])))


def profile(path: str, horizon: float) -> None:
    import cProfile
    import pstats

    from prodsys2 import Model

    model = Model.read(path)
    sim = model.build(seed=1)
    t = T()
    sim.run(until=horizon)
    wall = T() - t
    print(f"{wall:.3f} s, {sim.fired} events, {len(sim.log)} rows, {sim.fired / wall:,.0f} events/s")
    sim, pr = model.build(seed=1), cProfile.Profile()
    pr.enable()
    sim.run(until=horizon)
    pr.disable()
    stats = pstats.Stats(pr).stats
    total = sum(v[2] for v in stats.values())
    for (file, _line, name), (_cc, calls, own, _cum, _) in sorted(stats.items(), key=lambda kv: -kv[1][2])[:16]:
        print(f"{own / total * 100:5.1f} %  {calls:>9} calls  {file.split('/')[-1]}:{name}")


_model = None


def evaluation(job: tuple) -> float:
    """What a study does once per alternative: build, run, KPIs."""
    global _model
    from prodsys2 import Model, kpis

    path, horizon, seed = job
    if _model is None:
        _model = Model.read(path)
    sim = _model.build(seed=seed)
    sim.run(until=horizon)
    return sum(kpis(_model, sim.log, horizon)["output"].values())


def parallel(path: str, horizon: float, runs: int) -> None:
    t = T()
    for seed in range(8):
        evaluation((path, horizon, seed))
    single = 8 / (T() - t)
    print(f" 1 process:   {single:6.1f} runs/s")
    for workers in (4, 8, 12):
        with ProcessPoolExecutor(workers) as ex:
            list(ex.map(evaluation, [(path, horizon, s) for s in range(workers)]))  # import and read in every worker
            t = T()
            list(ex.map(evaluation, [(path, horizon, s) for s in range(runs)], chunksize=4))
            rate = runs / (T() - t)
        print(f"{workers:2} processes: {rate:6.1f} runs/s ({rate / single:.1f}x)")


if __name__ == "__main__":
    what, args = (sys.argv[1] if len(sys.argv) > 1 else ""), sys.argv[2:]
    if what == "export":
        export()
    elif what == "all":
        run_all(int(args[0]) if args else 4)
    elif what == "report":
        report()
    elif what == "one":
        print(json.dumps(one(args[0], args[1], float(args[2]))))
    elif what == "profile":
        profile(args[0], float(args[1]))
    elif what == "parallel":
        parallel(args[0], float(args[1]), int(args[2]))
    else:
        sys.exit(__doc__)
