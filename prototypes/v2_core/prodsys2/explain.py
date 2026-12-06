"""Why?  Two questions, answered from the state and from the log.

Why does this token wait - a snapshot of everything that has not started:

    for w in waiting(sim):
        print(w["token"], w["op"], "->", "; ".join(w["why"]))
    print(summary(sim).most_common(5))     # what holds back the most work right now

What limits the output - the pools in the order in which they held work back:

    for line in bottleneck(sim)[:3]:
        print(line)                        # saw: busy 97 % of its time, 3410 min of waiting in front (61 %)

The reasons are the conditions of the rule, read without changing anything:
pool down / busy, changeover, material, helpers, the slot at the target.
Covers demands that wait for their start (queues of the pools).  Work that
has started and waits between two phases is in the log as "waiting" /
"blocked".
"""

from __future__ import annotations

from collections import Counter

from .analysis import limits
from .runtime import EPS


def blockers(sim, d, primary) -> list[str]:
    """What keeps demand ``d`` from starting on ``primary`` right now."""
    token = d.token
    opt = d.alts[primary.id] if d.alts else d.opt
    why = []
    if primary.down:
        why.append(f"{primary.id} is down ({', '.join(primary.down)})")
    if primary.free < opt.units:
        busy = sorted({r.d.token.id for r in primary.runs})
        why.append(f"{primary.id} is busy ({primary.capacity - primary.free:g} of {primary.capacity:g}"
                   + (f", with {', '.join(busy[:3])}" if busy else "") + ")")
    elif opt.mode is not None and primary.mode != opt.mode and primary.free < primary.capacity:
        why.append(f"{primary.id} changes over to {opt.mode} only when it is empty")
    if opt.consumes and not d.staged:
        if d.material:
            why.append("material is on its way: " + ", ".join(t.id for t in d.material if t.at != d.site))
        for typ, n, *unit in opt.consumes:
            unit = unit[0] if unit else "token"
            have = [t for t in sim.stock[typ] if t.order == token.order] or \
                   [t for t in sim.stock[typ] if t.order is None]
            want = n * token.qty if unit == "each" else n
            got = len(have) if unit == "token" else sum(t.qty for t in have)
            if got < want and not d.material:
                why.append(f"material {typ}: {got:g} of {want:g} in stock")
    groups = list(opt.phases[0][1]) + list(opt.claims[1:]) if opt.phases and not d.move else list(opt.claims[1:])
    for group in groups:
        pools = [sim.pools[pid] for pid in group]
        if not any(not p.down and p.free > 0 and (p.unit is None or p.free >= sim.need(p, token) - EPS)
                   for p in pools):
            state = ", ".join(f"{p.id} {'down' if p.down else 'busy'}" for p in pools)
            why.append(f"no {' | '.join(group)} free ({state})")
    for pid in opt.acquire:
        p = sim.pools[pid]
        if p.down or p.free < sim.need(p, token):
            why.append(f"limit {pid} is reached ({p.capacity - p.free:g} of {p.capacity:g})")
    if d.move and d.slot and d.target in sim.slots:
        p = sim.pools[sim.slots[d.target]]
        if p.down or p.free < sim.need(p, token):
            why.append(f"no room at {d.target} ({p.id}: {p.capacity - p.free:g} of {p.capacity:g})")
    if primary.free >= opt.units:
        why += [w for w in (ext.why(d, opt, primary) for ext in sim.extensions.values()) if w]
    return why


def waiting(sim) -> list[dict]:
    """Every demand that waits for its start, with what it waits for.  A
    late-bound demand (a move, a pull op) is listed once, with the reasons of
    every pool that could take it."""
    seen, out = {}, []
    for pool in sim.pools.values():
        ahead = 0
        for d in pool.queue:
            if d.started:
                continue
            why = blockers(sim, d, pool)
            if not why and ahead:
                why = [f"{ahead} demands are ahead of it at {pool.id}"]
            ahead += 1
            if id(d) in seen:
                seen[id(d)]["why"] += [w for w in why if w not in seen[id(d)]["why"]]
                continue
            row = {"token": d.token.id, "type": d.token.type, "op": (d.alts[pool.id] if d.alts else d.opt).op,
                   "at": d.site, "to": d.target, "since": d.t, "why": why}
            seen[id(d)] = row
            out.append(row)
    return sorted(out, key=lambda r: r["since"])


def summary(sim) -> Counter:
    """Reason -> number of waiting demands."""
    return Counter(w for row in waiting(sim) for w in row["why"])


def bottleneck(sim, top: int = 5) -> list[str]:
    """What limited the output of this run, in words, the strongest limit first."""
    rows = limits(sim.log, {p.id: p.capacity for p in sim.pools.values()}, sim.t or 1.0)[:top]
    out = []
    for r in rows:
        text = f"{r['pool']}: busy {r['busy']:.0%} of its available time"
        if r["down"] > 0.005:
            text += f", not available {r['down']:.0%} of the time"
        if r["blocked"] > 0.005:
            text += f", blocked {r['blocked']:.0%}"
        text += f"; tokens waited {r['queued']:.0f} min in front of it ({r['share']:.0%} of all waiting)"
        out.append(text)
    return out
