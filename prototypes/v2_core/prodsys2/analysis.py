"""Analysis on the log: the inverse of the model.

Every row the simulation used is in the log, so a log of a real shop floor
yields the same tables (eligibility, routes, flow, precedence graph) and
the time account of every pool.
"""

from __future__ import annotations

from collections import Counter, defaultdict

DERIVED = {"release", "backlog", "move", "travel", "setup", "down", "waiting", "blocked", "consume", "scrap", "produce"}


def mine_eligibility(log: list[tuple]) -> dict[tuple, tuple[int, float]]:
    """Log -> eligibility table: (op, activity, pools) -> (count, mean duration).

    The inverse of the model: every row the simulation used is in the log,
    so a log of a real shop floor yields the same table.  Interrupted parts
    of one activity are added up."""
    acc: dict[tuple, list] = defaultdict(lambda: [0, 0.0])
    for t0, t1, activity, op, _site, _token, _type, _order, pools, _qty, info in log:
        if activity not in DERIVED and pools:
            a = acc[(op, activity, pools)]
            a[0] += info != "interrupted"
            a[1] += t1 - t0
    return {k: (n, s / n) for k, (n, s) in acc.items() if n}


def traces(log: list[tuple]) -> dict[tuple, list]:
    seq: dict[tuple, list] = defaultdict(list)
    for _t0, _t1, activity, op, _site, token, typ, *_ in sorted(log, key=lambda r: r[:2]):
        if activity not in DERIVED and token and (not seq[(typ, token)] or seq[(typ, token)][-1] != op):
            seq[(typ, token)].append(op)
    return seq


def mine_routes(log: list[tuple]) -> dict[str, Counter]:
    """Log -> observed op sequences per token type with their frequency."""
    routes: dict[str, Counter] = defaultdict(Counter)
    for (typ, _token), ops in traces(log).items():
        routes[typ][tuple(ops)] += 1
    for typ, seen in routes.items():  # tokens still in flight show a prefix only
        for r in [r for r in seen if any(o != r and o[: len(r)] == r for o in seen)]:
            del seen[r]
    return routes


def mine_flow(log: list[tuple]) -> dict[str, Counter]:
    """Log -> directly-follows graph per token type: (op a, op b) -> count."""
    dfg: dict[str, Counter] = defaultdict(Counter)
    for (typ, _token), ops in traces(log).items():
        for a, b in zip(ops, ops[1:]):
            dfg[typ][(a, b)] += 1
    return dfg


def mine_precedence(log: list[tuple]) -> dict[str, dict]:
    """Log -> precedence graph per token type: op -> ops that directly precede it.

    ``a`` precedes ``b`` if it came first in every trace that has both; ops
    seen in both orders are independent.  Transitive edges are removed."""
    by: dict[str, list] = defaultdict(list)
    for (typ, _token), ops in traces(log).items():
        by[typ].append({op: i for i, op in reversed(list(enumerate(ops)))})
    out = {}
    for typ, seqs in by.items():
        ops = sorted({o for s in seqs for o in s})
        before = {(a, b) for a in ops for b in ops if a != b
                  and any(a in s and b in s for s in seqs)
                  and all(s[a] < s[b] for s in seqs if a in s and b in s)}
        out[typ] = {b: tuple(a for a in ops if (a, b) in before
                             and not any((a, c) in before and (c, b) in before for c in ops))
                    for b in ops}
    return out


def accounts(log: list[tuple], pool_id: str, horizon: float, capacity: int = 1) -> dict[str, float]:
    """Log -> time account of one pool: share of the horizon per state.

    The state machine of a resource is not stored anywhere; it is what the
    intervals say the pool did."""
    acc: dict[str, float] = defaultdict(float)
    legs = set()
    for t0, t1, activity, op, _site, _token, _type, _order, pools, qty, info in log:
        if pool_id in pools:
            if info.startswith("tour"):  # several tokens on one leg: the mover drove it once
                if (t0, t1, activity) in legs:
                    continue
                legs.add((t0, t1, activity))
            acc[f"down:{op}" if activity == "down" else activity] += (
                (min(t1, horizon) - min(t0, horizon))
                * ((qty / capacity if qty else 1) if activity == "down" else 1 / capacity))
    acc["idle"] = horizon - sum(acc.values())
    return {k: v / horizon for k, v in acc.items() if v > 1e-9}


IDLE = ("waiting", "blocked")


def limits(log: list[tuple], capacity: dict[str, float], horizon: float) -> list[dict]:
    """Log -> what limits the output: the pools in the order in which they hold work back.

    Per pool: ``busy`` = share of its available time it worked, ``down`` =
    share of the horizon it was not available, ``queued`` = minutes tokens
    stood in front of it (the time between the end of a token's last row and
    the start of its row on the pool), ``share`` = its part of all such
    minutes.  The first row is the bottleneck."""
    queued: dict[str, float] = defaultdict(float)
    last: dict[str, float] = {}
    for t0, t1, activity, _op, _site, token, _type, _order, pools, _qty, _info in sorted(log, key=lambda r: r[:2]):
        if not token or activity in ("down", "scrap", "consume", "produce", "late"):
            continue
        if pools and activity not in IDLE and token in last and t0 > last[token] + 1e-9:
            queued[pools[0]] += t0 - last[token]
        last[token] = max(t1, last.get(token, t1))
    total = sum(queued.values()) or 1.0
    out = []
    for pid, cap in capacity.items():
        acc = accounts(log, pid, horizon, cap)
        down = sum(v for k, v in acc.items() if k.startswith("down:"))
        work = 1.0 - down - acc.get("idle", 0.0) - sum(acc.get(k, 0.0) for k in IDLE)
        if work <= 1e-9 and not queued.get(pid):
            continue
        out.append({"pool": pid, "busy": work / (1.0 - down) if down < 1 else 0.0, "down": down,
                    "blocked": acc.get("blocked", 0.0), "queued": queued.get(pid, 0.0),
                    "share": queued.get(pid, 0.0) / total})
    return sorted(out, key=lambda r: (-r["queued"], -r["busy"]))
