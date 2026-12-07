"""Where does an improvement pay?  A sketch of a study, not yet part of the library.

    python -m tools.sensitivity plant|<v2 model file> <minutes> <seeds>

Takes every number of a model that an improvement could move - process time,
scrap, setup time, repair time, units of a pool, length of a shift - changes one
at a time and says what it does to the output and the lead time of the main
product.  Every alternative runs with the same seeds as the base, and the
difference is taken seed by seed.

What it shows and what it does not:
  - one lever at a time: when the bottleneck moves, the second step is not in the table.
    Set the best lever and run again.
  - the simulation has one random stream for all draws, so a change shifts every later
    draw and the same seed is not the same day.  The +/- (standard error over the seeds)
    stays at 1 to 3 % for that reason; a stream per source would make it small (N14).
  - a lever has no bounds and no cost here.  A study as data would name them.
"""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

from prodsys2 import Model, kpis
from prodsys2.scenario import apply, keys


def levers(doc: dict) -> list[tuple[str, list[dict]]]:
    """(name, changes) for every number an improvement could move, with the change that is tried."""
    out = []
    for key, row in zip(keys("options", doc.get("options", [])), doc.get("options", [])):
        for part in ("mean", "piece"):
            x = (row.get("duration") or {}).get(part)
            if x:
                out.append((f"time {key} -10 %", [{"set": f"options[{key}].duration.{part}", "to": x * 0.9}]))
        if row.get("scrap"):
            out.append((f"scrap {key} halved", [{"set": f"options[{key}].scrap", "to": row["scrap"] / 2}]))
    for key, row in zip(keys("setups", doc.get("setups", [])), doc.get("setups", [])):
        x = (row.get("duration") or {}).get("mean")
        if x:
            out.append((f"setup {key} -50 %", [{"set": f"setups[{key}].duration.mean", "to": x * 0.5}]))
    for key, row in zip(keys("failures", doc.get("failures", [])), doc.get("failures", [])):
        x = (row.get("ttr") or {}).get("mean")
        if x:
            out.append((f"repair {key} -50 %", [{"set": f"failures[{key}].ttr.mean", "to": x * 0.5}]))
    for row in doc.get("pools", []):
        if row.get("unit") is None:
            out.append((f"+1 unit {row['id']}", [{"set": f"pools[{row['id']}].capacity", "to": row.get("capacity", 1) + 1}]))
    for key, row in zip(keys("calendars", doc.get("calendars", [])), doc.get("calendars", [])):
        on = row["on"]
        last = dict(on[-1]) if isinstance(on[-1], dict) else list(on[-1])
        last["to" if isinstance(last, dict) else 1] += 60
        out.append((f"shift {key} +60 min", [{"set": f"calendars[{key}].on", "to": [*on[:-1], last]}]))
    return out


def run(model: Model, seed: int, horizon: float) -> tuple[float, float]:
    sim = model.build(seed=seed)
    sim.run(until=horizon)
    k = kpis(model, sim.log, horizon)
    main = max(k["output"], key=k["output"].get)
    return k["output"][main], k["lead"][main]


def table(model: Model, horizon: float, seeds: int) -> None:
    def error(v: list) -> float:
        return statistics.stdev(v) / len(v) ** 0.5 if len(v) > 1 else 0.0

    t = time.perf_counter()
    base = [run(model, s, horizon) for s in range(1, seeds + 1)]
    rows = []
    for name, changes in levers(model.to_dict()):
        try:
            variant = apply(model, changes)
            res = [run(variant, s, horizon) for s in range(1, seeds + 1)]
        except Exception as e:
            rows.append((name, None, str(e)[:60]))
            continue
        out = [100 * (r[0] - b[0]) / b[0] for r, b in zip(res, base)]
        lead = [100 * (r[1] - b[1]) / b[1] for r, b in zip(res, base)]
        rows.append((name, statistics.mean(out), error(out), statistics.mean(lead), error(lead)))
    print(f"base: output {statistics.mean(b[0] for b in base):.0f}, lead time {statistics.mean(b[1] for b in base):.0f} min; "
          f"{len(rows)} levers x {seeds} seeds = {(len(rows) + 1) * seeds} runs in {time.perf_counter() - t:.1f} s")
    for name, out, out_se, *lead in sorted(rows, key=lambda r: (r[1] is None, -(r[1] or 0))):
        if out is None:
            print(f"  {name:38} cannot be applied: {out_se}")
        else:
            print(f"  {name:38} output {out:+6.1f} % (+/-{out_se:.1f})   lead time {lead[0]:+7.1f} % (+/-{lead[1]:.1f})")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    if sys.argv[1] == "plant":  # the plant of the model tests: saw, mill, worker with a shift, failures
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
        from test_model import plant

        model = plant()
    else:
        model = Model.read(sys.argv[1])
    table(model, float(sys.argv[2]), int(sys.argv[3]))
