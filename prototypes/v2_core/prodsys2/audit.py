"""What must be true of every log, whatever the model.

    for line in audit(sim): print(line)        # [] if all is well

    log      every interval runs forward and lies inside the run
    pools    no pool does more at once than it has units
    tokens   no token is at two places at once
    state    no pool has more free units than it has, or less than none

The same holds for a plan and for the log of a real shop floor
(``audit_log(log, capacity)``): a plan that fails here cannot be followed.
The tests run it on every simulation they build.
"""

from __future__ import annotations

from collections import defaultdict

EPS = 1e-6
NO_HOLD = ("down", "late", "release", "backlog", "consume", "scrap")  # rows that name a pool without holding a unit


def audit_log(log: list[tuple], capacity: dict[str, float], now: float | None = None) -> list[str]:
    """Findings on a log.  ``capacity``: pool -> units, for the pools that count 1 per claim."""
    out: list[str] = []
    by_pool: dict[str, set] = defaultdict(set)
    by_token: dict[str, list] = defaultdict(list)
    for row in log:
        t0, t1, activity, op, site, token, _type, _order, pools, _qty, _info = row
        if t1 < t0 - EPS or t0 < -EPS or (now is not None and t1 > now + EPS):
            out.append(f"{activity} {op} of {token or pools}: the interval {t0:g}..{t1:g} does not lie in the run")
        if t1 - t0 <= EPS or activity in NO_HOLD:
            continue
        for pid in pools:
            if pid in capacity:  # the rows of one run (a batch, a tour) share their units: counted once
                by_pool[pid].add((t0, t1, activity, pools))
        if token:
            by_token[token].append((t0, t1, site, activity, op))
    for pid, runs in by_pool.items():
        events = sorted([(t0, 1) for t0, *_ in runs] + [(t1, -1) for _, t1, *_ in runs], key=lambda e: (e[0], e[1]))
        busy = worst = 0
        for t, step in _settled(events):
            busy += step
            if busy > capacity[pid] + EPS and busy > worst:
                worst, when = busy, t
        if worst:
            out.append(f"pool {pid}: {worst:g} runs at once at {when:g}, it has {capacity[pid]:g} units")
    for token, spans in by_token.items():
        spans.sort()
        for (a0, a1, site_a, act_a, op_a), (b0, b1, site_b, act_b, op_b) in zip(spans, spans[1:]):
            if b0 < a1 - EPS and site_a != site_b:
                out.append(f"token {token}: {act_a} {op_a} at {site_a} until {a1:g} and {act_b} {op_b} at {site_b} "
                           f"from {b0:g}: two places at once")
                break
    return out


def _settled(events: list) -> list:
    """Ends before starts when they are the same instant up to rounding."""
    out, i = [], 0
    while i < len(events):
        j = i
        while j < len(events) and events[j][0] - events[i][0] <= EPS:
            j += 1
        out += sorted(events[i:j], key=lambda e: e[1])
        i = j
    return out


def audit(sim) -> list[str]:
    """Findings on a simulation: its log and the state of its pools."""
    capacity = {p.id: p.capacity for p in sim.pools.values() if p.unit is None}
    out = audit_log(sim.log, capacity, sim.t)
    for p in sim.pools.values():
        if p.free > p.capacity + EPS or p.free < -EPS:
            out.append(f"pool {p.id}: {p.free:g} units free of {p.capacity:g}")
        lanes: dict = {}
        for d in p.queue:
            lanes.setdefault(sim.lane(d), []).append(d)
        if lanes != p.lanes:
            out.append(f"pool {p.id}: the lanes of its queue do not hold what waits ({len(p.queue)} wait)")
    if sim.open < 0:
        out.append(f"{sim.open} tokens are open: more finished than were released")
    return out
