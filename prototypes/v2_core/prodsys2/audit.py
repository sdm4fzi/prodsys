"""What must be true of every log, whatever the model.

    for line in audit(sim): print(line)        # [] if all is well

    log      every interval runs forward and lies inside the run
    pools    no pool does more at once than it has units
    tokens   no token is at two places at once, and no row works more pieces than its token has
    pieces   no piece is lost and none comes from nowhere: per token type, what was there
             + released + produced - consumed - scrapped is what the plant holds
    state    no pool has more free units than it has, or less than none

The same holds for a plan and for the log of a real shop floor
(``audit_log(log, capacity)``): a plan that fails here cannot be followed.
The tests run it on every simulation they build.

    balance(sim.log, sim.opening)              # the pieces of every token type, as a table
"""

from __future__ import annotations

from collections import defaultdict

EPS = 1e-6
PIECES = {"release": 1, "produce": 1, "consume": -1, "scrap": -1}  # rows that bring pieces into the plant or take them out
NO_HOLD = ("down", "late", "backlog", *PIECES)  # rows that name a pool without holding a unit


def balance(log: list[tuple], opening: dict | None = None) -> dict[str, dict[str, float]]:
    """The pieces of every token type: ``opening`` (there when the log began) + ``release`` +
    ``produce`` - ``consume`` - ``scrap`` = ``left``: in work or in stock, and part of no other token."""
    out: dict[str, dict[str, float]] = {}
    for typ, n in (opening or {}).items():
        out[typ] = {"opening": n, **dict.fromkeys(PIECES, 0), "left": n}
    for row in log:
        sign = PIECES.get(row[2])
        if sign:
            acc = out.get(row[6]) or out.setdefault(row[6], {"opening": 0, **dict.fromkeys(PIECES, 0), "left": 0})
            acc[row[2]] += row[9]
            acc["left"] += sign * row[9]
    return out


def held(sim) -> dict[str, float]:
    """The pieces by token type that the plant holds: in work or in stock, and part of no other token."""
    out: dict[str, float] = defaultdict(float)
    for token in [*sim.tokens.values(), *(t for tokens in sim.stock.values() for t in tokens)]:
        out[token.type] += token.qty
    return out


def audit_log(log: list[tuple], capacity: dict[str, float], now: float | None = None,
              opening: dict | None = None) -> list[str]:
    """Findings on a log.  ``capacity``: pool -> units, for the pools that count 1 per claim.
    ``opening``: token type -> pieces that were there when the log began; None: not known, then
    it is not asked whether more pieces of a type were consumed or lost than had come."""
    out: list[str] = []
    by_pool: dict[str, set] = defaultdict(set)
    by_token: dict[str, list] = defaultdict(list)
    came: dict[str, float] = {}  # token -> the pieces it came with
    lost: dict[str, list] = defaultdict(list)  # token -> (when, pieces scrapped)
    pieces = sorted((r for r in log if r[2] in PIECES), key=lambda r: (r[0], -PIECES[r[2]]))
    there, short = defaultdict(float, opening or {}), set()
    for t0, _t1, activity, op, _site, token, typ, _order, _pools, qty, _info in pieces:
        there[typ] += PIECES[activity] * qty
        if activity == "scrap":
            lost[token].append((t0, qty))
        elif activity != "consume":
            came[token] = max(qty, came.get(token, 0))
        if opening is not None and there[typ] < -EPS and typ not in short:
            short.add(typ)
            out.append(f"type {typ}: {activity} of {qty:g} pieces at {t0:g} ({op or token}), "
                       f"{there[typ] + qty:g} were there")
    for row in log:
        t0, t1, activity, op, site, token, _type, _order, pools, qty, _info = row
        if t1 < t0 - EPS or t0 < -EPS or (now is not None and t1 > now + EPS):
            out.append(f"{activity} {op} of {token or pools}: the interval {t0:g}..{t1:g} does not lie in the run")
        if t1 - t0 <= EPS or activity in NO_HOLD:
            continue
        if token in came:
            has = came[token] - sum(n for t, n in lost.get(token, ()) if t <= t0 + EPS)
            if qty > has + EPS:
                out.append(f"token {token}: {activity} {op} on {qty:g} pieces at {t0:g}, it has {has:g}")
                del came[token]  # said once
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
    out = audit_log(sim.log, capacity, sim.t, sim.opening)
    there, pieces = held(sim), balance(sim.log, sim.opening)
    for typ in sorted(set(there) | set(pieces)):
        left = pieces[typ]["left"] if typ in pieces else 0
        if abs(left - there.get(typ, 0)) > EPS:
            out.append(f"type {typ}: the log leaves {left:g} pieces, the plant holds {there.get(typ, 0):g}")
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
