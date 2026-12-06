"""What is good: the goal of planning and control as data, and the numbers it is measured by.

    goal = {"cost": {"late": 2.0,                  # per minute an order is late
                     "late_order": 100.0,          # per late order
                     "wip": 0.01,                  # per piece and minute in the plant
                     "setup": 30.0,                # per changeover
                     "scrap": 5.0,                 # per scrapped piece
                     "minute": {"travel": 0.2},    # per minute of an activity
                     "pool": {"worker": 0.6}},     # per unit and minute a pool is available
            "targets": {"on_time": 0.95,           # share of the orders finished by their due date
                        "output": {"bracket": 200},     # finished tokens of a type, at least
                        "lead": {"bracket": 120}}}      # mean minutes from release to finish, at most

    kpis(model, log)        the numbers of a log
    evaluate(model, log)    the numbers, what they cost by the goal of the model, which targets are met
    rank(model, logs)       several logs - of rules, scenarios, plans - the best first

The numbers are computed from the log and the model alone, the same way for
a simulation, a plan and the feedback of the shop floor (an interval that is
still open has ``t1 = None``).  ``evaluate(model, sim)`` takes a simulation
as it stands, with what is in work.
"""

from __future__ import annotations

from collections import defaultdict

from .state import open_rows, state_at

EPS = 1e-9
COST = {
    "late": "per minute an order is finished after its due date (an order that is still open: until the end)",
    "late_order": "per order that is late",
    "wip": "per piece and minute between release and finish",
    "setup": "per changeover",
    "scrap": "per scrapped piece",
    "minute": "activity -> per minute of that activity (travel, setup, waiting, ...)",
    "pool": "pool -> per unit and minute the pool is available (staff, rented equipment)",
}
TARGETS = {
    "on_time": "share of the orders with a due date that are finished by it, at least",
    "output": "token type -> finished tokens, at least",
    "lead": "token type -> mean minutes from release to finish, at most",
}
PARTS = {"cost": COST, "targets": TARGETS, "horizon": "the time the goal is measured over; default: the end of the log"}
PER_KEY = ("minute", "pool", "output", "lead")


def problems(goal: dict, pools=(), types=(), activities=()) -> list[tuple]:
    """(where, what is wrong) for a goal; [] if it is fine."""
    out = []
    for part, value in goal.items():
        if part not in PARTS:
            out.append((f"goal {part}", f"unknown part; known: {', '.join(PARTS)}"))
            continue
        if part == "horizon":
            if not isinstance(value, (int, float)) or value <= 0:
                out.append(("goal horizon", "a time greater than 0"))
            continue
        for key, x in (value or {}).items():
            w = f"goal {part} {key}"
            if key not in PARTS[part]:
                out.append((w, f"unknown; known: {', '.join(PARTS[part])}"))
            elif key in PER_KEY:
                known = {"pool": pools, "minute": activities}.get(key, types)
                if not isinstance(x, dict):
                    out.append((w, f"expected {PARTS[part][key].split(':')[0]}"))
                    continue
                for name, number in x.items():
                    if known and name not in known:
                        out.append((f"{w} {name}", f"not known; known: {', '.join(sorted(known))}"))
                    if not isinstance(number, (int, float)) or number < 0:
                        out.append((f"{w} {name}", "a number, not negative"))
            elif not isinstance(x, (int, float)) or x < 0 or (key == "on_time" and x > 1):
                out.append((w, "a share between 0 and 1" if key == "on_time" else "a number, not negative"))
    return out


def _log(log) -> tuple:
    """(rows, end): a simulation is taken as it stands, with its open intervals."""
    if hasattr(log, "pools") and hasattr(log, "log"):
        return list(log.log) + open_rows(log), log.t
    return log, None


def kpis(model, log, horizon: float | None = None) -> dict:
    """The numbers of a log: output, lead time, lateness, WIP, changeovers, scrap, minutes, pools."""
    log, now = _log(log)
    end = horizon or now or max((r[1] for r in log if r[1] is not None), default=0.0)
    still = {t["id"] for t in state_at(model, log, end).tokens}  # open at the end, or held back
    capacity = {p.id: p.capacity for p in model.pools if p.unit is None}
    released, last, qty, typ = {}, {}, {}, {}
    lost: dict = defaultdict(float)
    minutes: dict = defaultdict(float)
    held: dict = defaultdict(float)
    down: dict = defaultdict(float)
    runs, setups = set(), 0
    for t0, t1, activity, _op, _site, token, type_, _order, pools, n, _info in log:
        if t0 > end:
            continue
        t1 = end if t1 is None or t1 > end else t1
        if activity == "release":
            released[token], qty[token], typ[token] = t0, n, type_
        elif activity == "scrap":
            lost[token] += n
        elif activity == "down":
            for pid in pools:
                down[pid] += (t1 - t0) * (n or capacity.get(pid, 1))
        elif t1 > t0 and (t0, t1, activity, pools) not in runs:  # the rows of a batch or a tour are one piece of work
            runs.add((t0, t1, activity, pools))
            minutes[activity] += t1 - t0
            setups += activity == "setup"
            for pid in pools:
                held[pid] += t1 - t0
        if token in released and t1 > last.get(token, -1.0):
            last[token] = t1
    output: dict = defaultdict(int)
    lead: dict = defaultdict(list)
    piece_minutes = token_minutes = 0.0
    for token, t0 in released.items():
        open_ = token in still
        stay = (end if open_ else last[token]) - t0
        piece_minutes += stay * qty[token]
        token_minutes += stay
        if not open_ and lost[token] < qty[token]:
            output[typ[token]] += 1
            lead[typ[token]].append(stay)
    # orders with a due date: an order is finished when all its lots are
    orders = {o.id: o for o in model.orders if o.due is not None}
    lots: dict = defaultdict(list)
    for token in list(released) + [t for t in still if t not in released]:
        root = token if token in orders else token.rsplit(".", 1)[0]
        if root in orders:
            lots[root].append(token)
    due = on_time = late = 0
    late_minutes = 0.0
    for oid, o in orders.items():
        mine = lots.get(oid, [])
        done = bool(mine) and not any(t in still for t in mine)
        finish = max(last[t] for t in mine) if done else end
        if not done and (o.due > end or (not mine and o.release > end)):
            continue  # not due yet
        due += 1
        if finish > o.due + EPS:
            late += 1
            late_minutes += finish - o.due
        else:
            on_time += 1
    return {
        "horizon": end,
        "output": dict(output),
        "lead": {t: sum(v) / len(v) for t, v in lead.items()},
        "lead_max": {t: max(v) for t, v in lead.items()},
        "orders": {"due": due, "on_time": on_time, "late": late, "late_minutes": late_minutes},
        "on_time": on_time / due if due else None,
        "wip": {"piece_minutes": piece_minutes, "tokens": token_minutes / end if end else 0.0},
        "setups": setups,
        "scrap": sum(lost.values()),
        "minutes": dict(minutes),
        "pools": {pid: {"available": cap * end - down[pid], "held": held[pid],
                        "share": held[pid] / (cap * end - down[pid]) if cap * end - down[pid] > EPS else 0.0}
                  for pid, cap in capacity.items()},
    }


def evaluate(model, log, horizon: float | None = None, goal: dict | None = None) -> dict:
    """The numbers of a log, what they cost by the goal, and which targets are met."""
    goal = model.goal if goal is None else goal
    k = kpis(model, log, horizon or goal.get("horizon"))
    rate = goal.get("cost", {})
    amounts = {"late": k["orders"]["late_minutes"], "late_order": k["orders"]["late"],
               "wip": k["wip"]["piece_minutes"], "setup": k["setups"], "scrap": k["scrap"]}
    cost = {name: rate[name] * amount for name, amount in amounts.items() if rate.get(name)}
    cost.update({f"minute.{a}": r * k["minutes"].get(a, 0.0) for a, r in rate.get("minute", {}).items()})
    cost.update({f"pool.{p}": r * k["pools"].get(p, {}).get("available", 0.0) for p, r in rate.get("pool", {}).items()})
    want = goal.get("targets", {})
    targets = []
    if "on_time" in want:
        targets.append(("on_time", want["on_time"], k["on_time"], k["on_time"] is not None and k["on_time"] >= want["on_time"] - EPS))
    for t, n in want.get("output", {}).items():
        targets.append((f"output.{t}", n, k["output"].get(t, 0), k["output"].get(t, 0) >= n))
    for t, n in want.get("lead", {}).items():
        targets.append((f"lead.{t}", n, k["lead"].get(t), t in k["lead"] and k["lead"][t] <= n + EPS))
    return {"kpis": k, "cost": cost, "total": sum(cost.values()),
            "targets": [{"target": a, "want": b, "is": c, "met": bool(d)} for a, b, c, d in targets],
            "met": all(d for *_, d in targets)}


def rank(model, logs: dict, horizon: float | None = None, goal: dict | None = None) -> list[dict]:
    """Several logs by the goal: those that meet the targets first, then by cost."""
    out = [{"name": name, **evaluate(model, log, horizon, goal)} for name, log in logs.items()]
    return sorted(out, key=lambda r: (not r["met"], r["total"]))
