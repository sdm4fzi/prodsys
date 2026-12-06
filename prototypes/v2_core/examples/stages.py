"""Staged modelling and model diagnosis on the v2 core -- spike.  Run: python -m examples.stages

One case (housings: saw -> mill -> assemble -> ship, 8 orders as lots), five
planning stages.  Every stage is the previous model plus a few rows.  No stage
needs placeholders for the aspects that come later; what is not modelled yet
is a named assumption, not a dummy object.

  S0 rough     routes, eligibility, times              load per resource, bottleneck
  S1 +setup    families, changeover, one fixture       what the fixture costs
  S2 +layout   places, distances, a forklift           transport share, lead time
  S3 +people   operators, assemblers, manual phases    who is the real bottleneck
  S4 +flow     buffer places, shifts, breakdowns       what the plan looks like on a real day

``diagnose(model)`` returns ALL findings of a model (not the first error), each
with a severity, the path of the offending row, a message in shop-floor terms
and a hint how to fix it.  ``profile(model)`` says which aspects are modelled
and which planning questions the model can answer as it is.
"""

from __future__ import annotations

import difflib
import random
from collections import defaultdict
from dataclasses import dataclass, field, replace

from prodsys2 import Option, Pool, Setup, Sim, Token, accounts
from .scenarios import const, expo, fixed, per_piece

DAY = 1440.0


@dataclass
class Model:
    pools: dict = field(default_factory=dict)  # id -> Pool arguments
    options: list = field(default_factory=list)
    places: dict = field(default_factory=dict)
    setups: dict = field(default_factory=dict)
    slots: dict = field(default_factory=dict)  # place -> pool of its buffer places
    calendars: dict = field(default_factory=dict)  # pool -> working windows of a day
    breakdowns: dict = field(default_factory=dict)  # pool -> (mean time to failure, to repair)
    orders: list = field(default_factory=list)  # (id, token type, quantity, route)
    stock: dict = field(default_factory=dict)  # purchased token types -> tokens on hand
    start: str = "plant"  # where orders enter
    horizon: float = DAY  # the orders are due within this time

    def pool(self, id: str, capacity: int = 1, **kw) -> None:
        self.pools[id] = dict(capacity=capacity, **kw)

    def refine(self, op: str, change) -> None:
        """Replace the rows of ``op`` (prefix match) by ``change(row)``."""
        self.options = [change(o) if o.op.startswith(op) else o for o in self.options]


# ------------------------------------------------------------------ the stages
def s0_rough(m: Model) -> None:
    """Which resource can do what, and how long does it take."""
    m.places["plant"] = (0, 0)
    for pid, cap in (("saw", 1), ("mill1", 1), ("mill2", 1), ("bench", 2)):
        m.pool(pid, cap, at="plant")
    m.options += [
        Option("saw", (("saw",),), per_piece(1.2)),
        Option("mill:H1", (("mill1",),), per_piece(4.0)), Option("mill:H1", (("mill2",),), per_piece(4.5)),
        Option("mill:H2", (("mill1",),), per_piece(6.5)), Option("mill:H2", (("mill2",),), per_piece(6.0)),
        Option("assemble", (("bench",),), per_piece(3.0)),
        Option("ship", site="token"),
    ]
    lots = [("H1", 40), ("H2", 30), ("H1", 60), ("H2", 40), ("H1", 30), ("H2", 30), ("H1", 50), ("H2", 20)]
    m.orders = [(f"BA{i + 1}", typ, qty, ["saw", f"mill:{typ}", "assemble", "ship"])
                for i, (typ, qty) in enumerate(lots)]


def s1_setup(m: Model) -> None:
    """Families need a changeover on the mills; H2 needs the one fixture."""
    m.pool("fixH2")  # a tool is a pool; it needs no place
    m.refine("mill:", lambda o: replace(o, mode=o.op[5:]))
    m.refine("mill:H2", lambda o: replace(o, claims=o.claims + (("fixH2",),)))
    for mill in ("mill1", "mill2"):
        m.setups[(mill, None, None)] = Setup(fixed(40.0))


def s2_layout(m: Model) -> None:
    """Where things stand and what carries the lots."""
    m.places.update(store=(0, 20), saw=(0, 0), mill1=(30, 0), mill2=(30, 15), bench=(60, 5), dock=(80, 5))
    for pid in ("saw", "mill1", "mill2", "bench"):
        m.pools[pid]["at"] = pid
    m.pool("forklift", at="store", speed=60.0, reaction=2.0)
    m.options.append(Option("move", (("forklift",),)))
    m.refine("ship", lambda o: replace(o, site="dock"))
    m.start = "store"


def s3_people(m: Model) -> None:
    """Who has to be there, and for which part of the work."""
    ops, fitters = ("op1", "op2"), ("as1", "as2")
    for w in ops:
        m.pool(w, at="saw", speed=60.0)
    for w in fitters:
        m.pool(w, at="bench")
    m.refine("saw", lambda o: replace(o, claims=o.claims + (ops,)))
    # milling: an operator loads and starts the lot, then the mill runs alone
    m.refine("mill:", lambda o: replace(o, phases=(("load", (ops,), const(6.0)), ("process", (), o.duration))))
    m.refine("assemble", lambda o: replace(o, claims=o.claims + (fitters,)))
    for key, setup in m.setups.items():
        m.setups[key] = replace(setup, claims=(ops,))


def s4_flow(m: Model) -> None:
    """Finite buffers, working times, disturbances."""
    for place, lots in (("mill1", 2), ("mill2", 2), ("bench", 2)):
        m.pool(f"in:{place}", lots)
        m.slots[place] = f"in:{place}"
    for w in ("op1", "op2", "forklift"):
        m.calendars[w] = [(0, 960)]  # two shifts
    for w in ("as1", "as2"):
        m.calendars[w] = [(0, 480)]  # early shift only
    m.breakdowns["mill1"] = (400.0, 45.0)


STAGES = [("S0 rough", s0_rough), ("S1 + changeover, fixture", s1_setup), ("S2 + layout, transport", s2_layout),
          ("S3 + operators, assemblers", s3_people), ("S4 + buffers, shifts, breakdowns", s4_flow)]


# ---------------------------------------------------------------- simulation
def simulate(m: Model, seed: int = 7) -> Sim:
    sim = Sim([Pool(pid, **kw) for pid, kw in m.pools.items()], m.options, m.places, m.setups, m.slots, seed=seed)
    by_windows = defaultdict(list)
    for pid, on in m.calendars.items():
        by_windows[tuple(on)].append(pid)
    for on, pids in by_windows.items():
        sim.shifts(pids, on=list(on))
    for pid, (ttf, ttr) in m.breakdowns.items():
        sim.breakdowns(pid, expo(ttf), expo(ttr))
    for typ, n in m.stock.items():
        sim.stock[typ] += [Token(f"{typ}{k}", typ, m.start, []) for k in range(n)]
    for oid, typ, qty, route in m.orders:
        sim.release(Token(oid, typ, m.start, list(route), order=oid, qty=qty))
    sim.run()
    return sim


# ----------------------------------------------------------------- diagnosis
@dataclass(frozen=True)
class Finding:
    severity: str  # error: cannot run | warning: runs, result is doubtful | info
    code: str
    path: str
    message: str
    hint: str = ""


def _mean(f, n: int) -> float:
    return f.expected(n)


def _groups(o: Option):
    yield from o.claims
    for _a, groups, _f in o.phases:
        yield from groups
    for pid in o.acquire + o.release:
        yield (pid,)


def _work(o: Option, qty: int):
    """Expected minutes per pool group for one execution: [(group, minutes)]."""
    if o.phases:
        total = sum(_mean(f, qty) for _a, _g, f in o.phases)
        out = [(g, total) for g in o.claims]
        out += [(g, _mean(f, qty)) for _a, groups, f in o.phases for g in groups]
        return out
    total = _mean(o.duration, qty)
    return [(g, total) for g in o.claims]


def _did_you_mean(name: str, known) -> str:
    close = difflib.get_close_matches(name, list(known), 1, 0.6)
    return f"did you mean '{close[0]}'?" if close else ""


def _common(a, b):
    return [(max(x0, y0), min(x1, y1)) for x0, x1 in a for y0, y1 in b if max(x0, y0) < min(x1, y1)]


def diagnose(m: Model) -> list[Finding]:
    out: list[Finding] = []
    add = lambda *a: out.append(Finding(*a))
    elig = defaultdict(list)
    for o in m.options:
        elig[o.op].append(o)
    name = lambda o: f"options[{o.op} @ {o.claims[0][0] if o.claims else o.site}]"
    always = [(0.0, DAY)]

    # 1  every reference points to something that exists
    for o in m.options:
        for g in _groups(o):
            for pid in g:
                if pid not in m.pools:
                    add("error", "POOL-UNKNOWN", name(o), f"claims '{pid}', which is not a pool",
                        _did_you_mean(pid, m.pools))
    for (pid, *_), _s in m.setups.items():
        if pid not in m.pools:
            add("error", "POOL-UNKNOWN", f"setups[{pid}]", f"changeover for '{pid}', which is not a pool",
                _did_you_mean(pid, m.pools))
    used_places = {m.start} | {kw.get("at") for kw in m.pools.values()} | {
        o.site for o in m.options if o.site not in ("primary", "token")}
    for place in sorted(p for p in used_places if p and p not in m.places):
        add("error", "PLACE-UNKNOWN", f"places[{place}]", f"'{place}' is used but has no coordinates",
            _did_you_mean(place, m.places) or "add it to places")

    # 2  every order can be finished: each op of its route has a row
    missing = defaultdict(list)
    for oid, _typ, qty, route in m.orders:
        for k, op in enumerate(route):
            if op not in elig:
                missing[op].append((oid, k, qty))
    for op, hits in missing.items():
        oid, k, _ = hits[0]
        add("error", "OP-NO-OPTION", f"orders[{oid}].route[{k}]",
            f"nothing can do '{op}': {len(hits)} orders ({sum(h[2] for h in hits)} pieces) can never finish",
            _did_you_mean(op, elig) or f"add an Option('{op}', ...)")

    # 3  material: what is consumed is bought or made
    made = {typ for o in m.options for typ, _f, _r in o.produces} | {typ for _o, typ, _q, _r in m.orders}
    for o in m.options:
        for typ, n in o.consumes:
            if typ not in made and typ not in m.stock:
                add("error", "MATERIAL-NO-SOURCE", name(o) + ".consumes",
                    f"needs {n} x '{typ}', which is neither in stock nor produced by any row",
                    _did_you_mean(typ, made | set(m.stock)) or f"add stock['{typ}'] or a row that produces it")
    need = defaultdict(int)
    for _oid, _typ, _qty, route in m.orders:
        for op in route:
            for typ, n in (elig[op][0].consumes if elig.get(op) else ()):
                need[typ] += n
    for typ, n in need.items():
        if typ in m.stock and typ not in made and m.stock[typ] < n:
            add("warning", "MATERIAL-SHORT", f"stock[{typ}]",
                f"the orders consume {n}, {m.stock[typ]} on hand: {n - m.stock[typ]} orders will wait forever",
                "raise the stock or add a replenishment order")

    # 4  layout: a token can get from where it is to where the work is
    def site(o, at):
        if o.site == "token":
            return at
        if o.site == "primary":
            return m.pools.get(o.claims[0][0], {}).get("at") if o.claims else None
        return o.site

    for o in m.options:
        if o.site == "primary" and o.claims and o.claims[0][0] in m.pools and not m.pools[o.claims[0][0]].get("at"):
            add("error", "PRIMARY-NO-PLACE", name(o), f"the work happens at '{o.claims[0][0]}', which has no place",
                "give the pool a place or set site= on the row")
    stranded = {}
    for oid, typ, _qty, route in m.orders:
        here = {m.start}
        for op in route:
            there = {site(o, at) for o in elig.get(op, ()) for at in here} - {None}
            for a in here:
                for b in there - {a}:
                    if not (elig.get(f"move:{a}>{b}") or elig.get(f"move:{typ}") or elig.get("move")):
                        stranded.setdefault((typ, a, b), oid)
            here = there or here
    for typ in sorted({k[0] for k in stranded}):  # one finding per cause, not per symptom
        hops = [(a, b) for t, a, b in stranded if t == typ]
        a, b = hops[0]
        add("error", "NO-MOVER", f"options[move:{typ}]",
            f"nothing moves '{typ}': {len(hops)} transfers of its route are impossible, first {a} -> {b} "
            f"(order {stranded[(typ, a, b)]})",
            "add Option('move', claims=((mover,),)) or put the stations at one place")
    for pid, kw in m.pools.items():
        if kw.get("speed", 0) > 0 and not kw.get("at"):
            add("error", "MOVER-NO-PLACE", f"pools[{pid}]", "moves, but has no start place", "set at=")

    # 5  changeover: families without a changeover time
    modes = defaultdict(set)
    for o in m.options:
        if o.mode and o.claims:
            modes[o.claims[0][0]].add(o.mode)
    for pid, ms in modes.items():
        if len(ms) > 1 and not any(k[0] == pid for k in m.setups):
            add("warning", "SETUP-FREE", f"setups[{pid}]",
                f"changes between {', '.join(sorted(ms))} without any changeover time",
                f"add setups[('{pid}', None, None)] or drop mode= if there is none")

    # 6  calendars: everybody a row needs is there at the same time
    for o in m.options:
        if not o.claims:
            continue
        common = m.calendars.get(o.claims[0][0], always)
        for g in list(_groups(o))[1:]:
            windows = [w for pid in g for w in m.calendars.get(pid, always)]
            if not _common(common, windows):
                add("error", "NEVER-TOGETHER", name(o),
                    f"{o.claims[0][0]} works {m.calendars.get(o.claims[0][0])}, {'/'.join(g)} work "
                    f"{sorted(set(windows))}: they never meet, the work can never start",
                    "align the calendars or add an alternative pool to the group")
                break
            if o.atomic:
                common = _common(common, windows)
        if o.atomic and common != always:
            longest = max(b - a for a, b in common)
            worst = max((_mean(o.duration, q) for _i, _t, q, r in m.orders if o.op in r), default=0.0)
            if worst > longest:
                add("error", "ATOMIC-NEVER-FITS", name(o),
                    f"must not be interrupted and takes {worst:.0f} min, the longest common shift is {longest:.0f} min",
                    "split the op, lengthen the shift or allow interruption")

    # 7  static load: expected work against available time in the horizon
    load, sole = defaultdict(float), defaultdict(set)
    for _oid, _typ, qty, route in m.orders:
        for op in route:
            rows = elig.get(op, ())
            for o in rows:
                for g, minutes in _work(o, qty):
                    for pid in g:
                        load[pid] += minutes / len(rows) / len(g)
                        if len(g) == 1 and all(any(pid in gg for gg in _groups(r)) for r in rows):
                            sole[pid].add(op)
    for pid, minutes in sorted(load.items(), key=lambda kv: -kv[1]):
        if pid not in m.pools:
            continue
        on = sum(b - a for a, b in m.calendars.get(pid, always)) / DAY
        ttf, ttr = m.breakdowns.get(pid, (1.0, 0.0))
        have = m.horizon * m.pools[pid]["capacity"] * on * ttf / (ttf + ttr)
        if minutes > 0.85 * have:
            no_alt = f"; no alternative for {', '.join(sorted(sole[pid]))}" if sole[pid] else ""
            add("warning" if minutes > have else "info", "OVERLOAD" if minutes > have else "TIGHT", f"pools[{pid}]",
                f"expected work {minutes:.0f} min, available {have:.0f} min in the horizon "
                f"({minutes / have:.0%}, without changeovers and transport){no_alt}",
                "more capacity, a longer calendar, another eligible resource or a later due date")

    # 8  rows nobody uses
    referenced = {pid for o in m.options for g in _groups(o) for pid in g} | set(m.slots.values()) | {
        pid for s in m.setups.values() for g in s.claims for pid in g}
    for pid in m.pools:
        if pid not in referenced:
            add("info", "POOL-UNUSED", f"pools[{pid}]", "no row claims it", "remove it or add the rows it is for")
    ops = {op for _o, _t, _q, r in m.orders for op in r} | {op for o in m.options for op in o.expand} | {
        op for o in m.options for _t, _f, r in o.produces for op in r}
    for o in m.options:
        if o.op not in ops and not o.op.startswith("move"):
            add("info", "ROW-UNUSED", name(o), "no route contains this op", "")
    rank = {"error": 0, "warning": 1, "info": 2}
    return sorted(out, key=lambda f: rank[f.severity])


ASSUMED = {"changeover": "no changeover times", "layout": "everything at one place",
           "transport": "moves take no time", "people & tools": "machines need nobody and nothing",
           "buffers": "buffers are unlimited", "calendars": "24 h operation", "breakdowns": "no breakdowns"}
PURPOSES = {"rough-cut capacity": (), "scheduling": ("changeover", "people & tools", "calendars"),
            "layout & material flow": ("layout", "transport", "buffers"),
            "robustness of a plan": ("calendars", "breakdowns", "buffers")}


def profile(m: Model) -> dict[str, bool]:
    work = [o for o in m.options if not o.op.startswith("move")]
    return {
        "changeover": any(o.mode for o in m.options),
        "layout": len({kw.get("at") for kw in m.pools.values()} - {None}) > 1,
        "transport": any(o.op.startswith("move") for o in m.options),
        "people & tools": any(len(o.claims) > 1 or o.phases for o in work),
        "buffers": bool(m.slots),
        "calendars": bool(m.calendars),
        "breakdowns": bool(m.breakdowns),
    }


# -------------------------------------------------------------------- reports
def report_stage(title: str, m: Model) -> None:
    findings = diagnose(m)
    count = {s: sum(1 for f in findings if f.severity == s) for s in ("error", "warning", "info")}
    have = profile(m)
    print(f"\n{title}   [{len(m.pools)} pools, {len(m.options)} rows, {len(m.places)} places, "
          f"{len(m.setups)} changeovers, {len(m.calendars)} calendars]")
    print(f"  diagnosis: {count['error']} errors, {count['warning']} warnings, {count['info']} notes")
    for f in findings:
        if f.code in ("OVERLOAD", "TIGHT"):
            print(f"    {f.severity:7} {f.code:9} {f.path}: {f.message}")
    print("  assumed:   " + ("; ".join(v for k, v in ASSUMED.items() if not have[k]) or "nothing"))
    if count["error"]:
        return
    sim = simulate(m)
    done = {oid: max(r[1] for r in sim.log if r[5] == oid) for oid, *_ in m.orders}
    busy = {}
    for pid in ("saw", "mill1", "mill2", "fixH2", "bench", "forklift", "op1", "op2", "as1"):
        if pid in m.pools:
            acc = accounts(sim.log, pid, sim.t, m.pools[pid]["capacity"])
            busy[pid] = 1.0 - acc.get("idle", 0.0) - sum(v for k, v in acc.items() if k.startswith("down"))
    top = sorted(busy.items(), key=lambda kv: -kv[1])[:4]
    print(f"  simulated: all orders done after {sim.t / 60:.1f} h, mean lead time "
          f"{sum(done.values()) / len(done) / 60:.1f} h, on time {sum(1 for t in done.values() if t <= m.horizon)}"
          f"/{len(done)};  busiest: " + ", ".join(f"{k} {v:.0%}" for k, v in top))
    print("  answers:   " + "; ".join(
        p + (" (open: " + ", ".join(a for a in needs if not have[a]) + ")" if not all(have[a] for a in needs) else " ok")
        for p, needs in PURPOSES.items()))


def report_broken() -> None:
    """The S4 model with nine typical modelling mistakes: one call lists them all."""
    m = Model()
    for _title, stage in STAGES:
        stage(m)
    m.orders.append(("BA9", "H1", 40, ["saw", "mill:H1", "asemble", "ship"]))   # op without a row
    m.options.append(Option("mill:H2", (("mil2",), ("fixH2",)), per_piece(6.0), mode="H2"))  # typo in a pool
    m.refine("assemble", lambda o: replace(o, consumes=(("sealkit", 1),)))                 # material without source
    m.pool("deburr_cell", at="celll")                                                      # unused pool, unknown place
    m.options.append(Option("wash", (("deburr_cell",),), const(5.0)))                      # row without a route
    m.options.append(Option("anneal", (("mill2",), ("as1",)), const(600.0), atomic=True))  # longer than the shift
    m.orders.append(("BA10", "H2", 10, ["saw", "mill:H2", "anneal", "assemble", "ship"]))
    m.calendars["saw"] = [(960, 1440)]                                                     # night shift, operators by day
    del m.setups[("mill2", None, None)]                                                    # families, no changeover
    m.options = [o for o in m.options if o.op != "move"]                                   # nothing moves the lots
    print("\nThe same model with typical mistakes: one call, every finding, each with a path and a hint")
    for f in diagnose(m):
        print(f"  {f.severity:7} {f.code:18} {f.path}\n{'':10}{f.message}" + (f"\n{'':10}-> {f.hint}" if f.hint else ""))


def main() -> None:
    m = Model()
    for title, stage in STAGES:
        stage(m)
        report_stage(title, m)
    report_broken()


if __name__ == "__main__":
    main()
