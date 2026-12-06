"""Checks on the tables, before anything runs.

    for f in check(model):
        print(f)           # error  option weld#2: claims pool 'welder_3' that does not exist

An ``error`` is a model that cannot work as written (a token would wait
forever or the run would crash); a ``warning`` is a model that runs but
probably does not mean what it says.  Each check is one small function in
``CHECKS``.  An extension checks its own columns and settings
(``Extension.check``); the context ``c`` it gets is the one used here.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import Model, Product
from .routing import op_of
from .time import DISTRIBUTIONS, Time

SITES = ("primary", "token")


@dataclass(frozen=True, slots=True)
class Finding:
    level: str  # "error" | "warning"
    where: str  # the row: "pool saw", "option weld#2", "product housing"
    text: str

    def __str__(self) -> str:
        return f"{self.level:7} {self.where}: {self.text}"


class Context:
    """The model with the lookups every check needs."""

    def __init__(self, m: Model):
        self.m = m
        self.pools = {p.id: p for p in m.pools}
        self.rows: dict[str, list] = {}
        for o in m.options:
            self.rows.setdefault(o.op, []).append(o)
        self.out: list[Finding] = []
        self.names = {}  # option -> "option op#k"
        for op, rows in self.rows.items():
            for k, o in enumerate(rows):
                self.names[id(o)] = f"option {op}" + (f"#{k + 1}" if len(rows) > 1 else "")

    def error(self, where: str, text: str) -> None:
        self.out.append(Finding("error", where, text))

    def warn(self, where: str, text: str) -> None:
        self.out.append(Finding("warning", where, text))

    def name(self, o) -> str:
        return self.names[id(o)]

    def primary(self, o):
        """The primary pool of a row, if it has one that exists."""
        return self.pools.get(o.claims[0][0]) if o.claims and o.claims[0] else None

    def is_move(self, op: str) -> bool:
        return op == "move" or op.startswith(("move:", "move@"))

    def ops_of(self, p: Product) -> list:
        return [op_of(n) for n in p.graph] if p.graph is not None else list(p.route)

    def reachable_ops(self) -> set:
        """Ops some token can ever need: routes, graphs and what rows insert."""
        seen, todo = set(), [op for p in self.m.products.values() for op in self.ops_of(p)]
        todo += [op for s in self.m.services for op in s.route]
        while todo:
            op = todo.pop()
            if op in seen:
                continue
            seen.add(op)
            for o in self.rows.get(op, ()):
                todo += list(o.expand) + [x for _, ops in o.branch for x in ops]
                todo += [x for _, _, route in o.produces for x in route]
        return seen


def _times(o):
    yield "duration", o.duration
    for a, _, t in o.phases:
        yield f"phase {a}", t


# -- the checks ------------------------------------------------------------------------
def pools(c: Context) -> None:
    """Pools: capacity, place, and whether any row claims them."""
    for p in c.m.pools:
        w = f"pool {p.id}"
        if p.capacity <= 0:
            c.error(w, f"capacity {p.capacity}: nothing can ever hold it")
        if p.at is not None and p.at not in c.m.places:
            c.error(w, f"stands at place {p.at!r} that does not exist")
        if p.speed > 0 and p.at is None:
            c.error(w, "is movable (speed > 0) but has no start place")
    used = {pid for o in c.m.options for g in o.claims for pid in g}
    used |= {pid for o in c.m.options for _, groups, _ in o.phases for g in groups for pid in g}
    used |= {pid for o in c.m.options for pid in o.acquire + o.release}
    used |= {pid for s in c.m.setups.values() for g in s.claims for pid in g}
    used |= set(c.m.slots.values()) | set(c.m.out_slots.values())
    for p in c.m.pools:
        if p.id not in used:
            c.warn(f"pool {p.id}", "no row claims it")


def claims(c: Context) -> None:
    """Rows: the pools they claim exist, the primary is one pool, the site is a place."""
    for o in c.m.options:
        w = c.name(o)
        groups = list(o.claims) + [g for _, gs, _ in o.phases for g in gs]
        for g in groups:
            if not g:
                c.error(w, "has an empty claim group")
            for pid in g:
                if pid not in c.pools:
                    c.error(w, f"claims pool {pid!r} that does not exist")
        for pid in o.acquire + o.release:
            if pid not in c.pools:
                c.error(w, f"keeps / gives back pool {pid!r} that does not exist")
        if o.claims and len(o.claims[0]) != 1:
            c.error(w, f"the primary claim must be one pool, not the alternatives {o.claims[0]}; "
                       f"write one row per pool")
        primary = c.primary(o)
        if o.site == "primary":
            if not c.is_move(o.op) and primary is None and not o.acquire:
                c.error(w, "site is 'primary' but the row has no primary pool; give a place or 'token'")
            elif primary is not None and not c.is_move(o.op) and primary.at is None:
                c.error(w, f"site is 'primary' but pool {primary.id} has no place")
        elif o.site not in SITES and o.site not in c.m.places:
            c.error(w, f"site {o.site!r} is neither 'primary', 'token' nor a place")
        if primary is not None and o.units > primary.capacity:
            c.error(w, f"takes {o.units} units of {primary.id}, which has {primary.capacity}")
        if c.is_move(o.op) and primary is None:
            c.error(w, "a move row needs a mover as primary pool")


def times(c: Context) -> None:
    """Durations: known distribution, no negative time, spread where one is expected."""
    def one(w: str, label: str, t: Time) -> None:
        if not isinstance(t, Time):
            return
        if t.dist not in DISTRIBUTIONS:
            c.error(w, f"{label}: unknown distribution {t.dist!r}")
        if t.mean < 0 or t.piece < 0 or t.sd < 0 or t.cv < 0:
            c.error(w, f"{label}: negative time")
        if t.dist == "empirical" and not t.samples:
            c.error(w, f"{label}: empirical distribution without samples")
        if t.dist == "lognormal" and t.expected() <= 0:
            c.error(w, f"{label}: lognormal needs a positive mean")
        if t.dist in ("normal", "lognormal", "uniform", "triangular") and not (t.sd or t.cv):
            c.warn(w, f"{label}: {t.dist} without spread (sd / cv) is a constant")
        if t.dist in ("uniform", "triangular") and (t.sd or t.cv * t.expected()) > t.expected():
            c.error(w, f"{label}: half width larger than the mean gives negative times")

    for o in c.m.options:
        for label, t in _times(o):
            one(c.name(o), label, t)
    for key, s in c.m.setups.items():
        one(f"setup {key[0]} {key[1]}>{key[2]}", "duration", s.duration)
    for s in c.m.sources:
        one(f"source {s.product}", "inter-arrival", s.every)
        if s.every.expected() <= 0:
            c.error(f"source {s.product}", "inter-arrival time 0 releases tokens without end")
    for f in c.m.failures:
        one(f"failure {f.pool}", "time to failure", f.ttf)
        one(f"failure {f.pool}", "time to repair", f.ttr)
        if f.ttf.expected() <= 0:
            c.error(f"failure {f.pool}", "time to failure 0: the pool never works")


def routes(c: Context) -> None:
    """Products: a row for every op, a graph without a cycle, a place to appear."""
    for p in c.m.products.values():
        w = f"product {p.type}"
        if p.at and p.at not in c.m.places:
            c.error(w, f"appears at place {p.at!r} that does not exist")
        if not p.at and (p.route or p.graph):
            c.error(w, "has no place where its tokens appear (at)")
        if p.graph is not None:
            for node, pre in p.graph.items():
                for q in pre:
                    if q not in p.graph:
                        c.error(w, f"node {node!r} waits for {q!r}, which is not a node of the graph")
            if _cycle(p.graph):
                c.error(w, "the precedence graph has a cycle: no node of it can ever start")
            if p.width < 1:
                c.error(w, f"width {p.width}: no op may run")
            if p.width > 1 and not any(all(o.site == "token" for o in c.rows.get(op_of(n), ())) for n in p.graph):
                c.warn(w, f"width {p.width} has no effect: only ops with site 'token' run side by side")
    for op in sorted(c.reachable_ops()):
        if op not in c.rows:
            users = [p.type for p in c.m.products.values() if op in c.ops_of(p)]
            c.error(f"op {op}", "no row can perform it" + (f" (needed by {', '.join(users)})" if users else ""))
    reachable = c.reachable_ops()
    for op in c.rows:
        if op not in reachable and not c.is_move(op) and c.m.products:
            c.warn(f"op {op}", "no product needs it")


def _cycle(graph: dict) -> bool:
    state: dict = {}

    def visit(n) -> bool:
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        if any(visit(q) for q in graph.get(n, ()) if q in graph):
            return True
        state[n] = 2
        return False

    return any(visit(n) for n in graph)


def moves(c: Context) -> None:
    """Layout: slots, links and regions name places; a mover for every product that changes place."""
    m = c.m
    for place, pid in list(m.slots.items()) + list(m.out_slots.items()):
        if place not in m.places:
            c.error(f"slots of {place}", "the place does not exist")
        if pid not in c.pools:
            c.error(f"slots of {place}", f"pool {pid!r} does not exist")
    for a, b in m.links:
        for x in (a, b):
            if x not in m.places:
                c.error(f"link {a}>{b}", f"place {x!r} does not exist")
    sites = set()
    for p in m.products.values():
        places = {p.at}
        for op in c.ops_of(p):
            for o in c.rows.get(op, ()):
                if o.site == "primary" and o.claims and o.claims[0][0] in c.pools:
                    places.add(c.pools[o.claims[0][0]].at)
                elif o.site not in SITES:
                    places.add(o.site)
        places.discard(None)
        places.discard("")
        if len(places) > 1:
            sites |= places
            general = c.rows.get("move") or c.rows.get(f"move:{p.type}")
            regional = any(op.startswith("move@") or op.startswith("move:") and ">" in op for op in c.rows)
            if not general and not regional:
                c.error(f"product {p.type}", f"its ops lie at {len(places)} places but no move row can carry it")
    for region, (gate, inside) in m.regions.items():
        w = f"region {region}"
        if gate not in m.places:
            c.error(w, f"gate {gate!r} is not a place")
        for x in inside:
            if x not in m.places:
                c.error(w, f"place {x!r} does not exist")
        if not c.rows.get(f"move@{region}") and not c.rows.get("move"):
            c.error(w, f"no 'move@{region}' row: nothing moves tokens inside the region")
    for op, rows in c.rows.items():
        if op.startswith("move@") and op[5:] not in m.regions:
            c.error(f"option {op}", f"region {op[5:]!r} does not exist")


def modes(c: Context) -> None:
    """Changeovers: setup rows for the modes the rows of a pool need."""
    by_pool: dict[str, set] = {}
    for o in c.m.options:
        if o.mode is not None and o.claims and o.claims[0]:
            by_pool.setdefault(o.claims[0][0], set()).add(o.mode)
    for (pid, a, b), s in c.m.setups.items():
        w = f"setup {pid} {a}>{b}"
        if pid not in c.pools:
            c.error(w, "the pool does not exist")
        for x in (a, b):
            if x is not None and x not in by_pool.get(pid, ()) and x != getattr(c.pools.get(pid), "mode", None):
                c.warn(w, f"mode {x!r} is not the mode of any row on {pid}")
        for g in s.claims:
            for q in g:
                if q not in c.pools:
                    c.error(w, f"claims pool {q!r} that does not exist")
    for pid, ms in by_pool.items():
        pool = c.pools.get(pid)
        if pool is None or len(ms) < 2:
            continue
        have = {k[1:] for k in c.m.setups if k[0] == pid}
        if not have:
            c.warn(f"pool {pid}", f"rows need the modes {sorted(ms)} but there is no setup row: changes take no time")
        elif (None, None) not in have:
            gaps = [(a, b) for a in ms for b in ms if a != b and (a, b) not in have]
            if gaps:
                c.warn(f"pool {pid}", f"no setup row for {len(gaps)} changes (e.g. {gaps[0][0]}>{gaps[0][1]}): they take no time")
        if pool.capacity > 1:
            c.warn(f"pool {pid}", f"capacity {pool.capacity} with modes: it changes over only when all units are empty")


def quantities(c: Context) -> None:
    """Material and room: shares between 0 and 1, consumed types exist, tokens fit into their places."""
    m = c.m
    made = set(m.products) | {t for o in m.options for t, _, _ in o.produces} | {s.product for s in m.stock}
    for o in m.options:
        w = c.name(o)
        if not 0 <= o.scrap <= 1:
            c.error(w, f"scrap share {o.scrap} is not between 0 and 1")
        if sum(p for p, _ in o.branch) > 1 + 1e-9:
            c.error(w, f"branch probabilities add up to {sum(p for p, _ in o.branch):.2f}")
        if o.then is not None and o.branch:
            c.warn(w, "has both 'then' and 'branch': 'then' wins")
        if o.transfer < 0:
            c.error(w, "negative transfer lot")
        for typ, n, *unit in o.consumes:
            if typ not in made and m.products:
                c.error(w, f"consumes {typ!r}, which no product, stock or row provides")
            if unit and unit[0] not in ("token", "piece", "each"):
                c.error(w, f"consumes {typ!r} per {unit[0]!r}; known: token, piece, each")
            if n <= 0:
                c.error(w, f"consumes {n} of {typ!r}")
        for typ, factor, route in o.produces:
            for op in route:
                if op not in c.rows:
                    c.error(w, f"produces {typ!r} with op {op!r} that no row can perform")
        for pid in o.release:
            if not any(pid in x.acquire for x in m.options):
                c.error(w, f"gives back {pid!r}, which no row ever keeps (acquire)")
    # pools that count something: do the tokens that claim them say how much?
    sized = {p.type: (p.size or {}) for p in m.products.values()}
    for place, pid in m.slots.items():
        pool = c.pools.get(pid)
        if pool is None or pool.unit in (None, "qty"):
            continue
        for p in m.products.values():
            if any(_at(c, o) == place for op in c.ops_of(p) for o in c.rows.get(op, ())):
                size = sized[p.type].get(pool.unit)
                if size is None:
                    c.warn(f"product {p.type}", f"has no size {pool.unit!r}: it takes no room in {pid}")
                elif size * p.qty > pool.capacity:
                    c.error(f"product {p.type}", f"needs {size * p.qty:g} {pool.unit} in {pid}, which has "
                                                 f"{pool.capacity:g}: it never gets in")


def _at(c: Context, o):
    if o.site == "primary":
        return c.pools[o.claims[0][0]].at if o.claims and o.claims[0] and o.claims[0][0] in c.pools else None
    return o.site


def flow(c: Context) -> None:
    """Paced lines, late binding, atomic work."""
    longest = {}
    for cal in c.m.calendars:
        for pid in cal.pools:
            longest[pid] = max(longest.get(pid, 0.0), max((b - a for a, b in cal.on), default=0.0))
    for op, rows in c.rows.items():
        pull = [o.pull for o in rows]
        if any(pull) and not all(pull) and len(rows) > 1:
            c.warn(f"op {op}", "some rows pull and some do not: the op binds early; "
                               "set pull on every row to give it to the first free pool")
    for o in c.m.options:
        w = c.name(o)
        if o.atomic:
            pids = [g[0] for g in o.claims if len(g) == 1]
            for pid in pids:
                if pid in longest and o.duration.expected() > longest[pid] + 1e-9:
                    c.error(w, f"atomic work of {o.duration.expected():g} never fits into a shift of "
                               f"{pid} ({longest[pid]:g})")
            if o.phases:
                c.warn(w, "atomic rows run as one 'process' phase: the phases are ignored")
        if o.transfer and o.consumes:
            c.warn(w, "transfer lots of an op that consumes: the material is staged once, for the whole lot")


def events(c: Context) -> None:
    """Sources, orders, stock, calendars, failures, services: they name what exists."""
    m = c.m
    for s in m.sources:
        if s.product not in m.products:
            c.error(f"source {s.product}", "the product does not exist")
        if s.at and s.at not in m.places:
            c.error(f"source {s.product}", f"place {s.at!r} does not exist")
    seen = set()
    for o in m.orders:
        if o.product not in m.products:
            c.error(f"order {o.id}", f"product {o.product!r} does not exist")
        if o.id in seen:
            c.error(f"order {o.id}", "the id is used twice")
        seen.add(o.id)
        if o.due is not None and o.due < o.release:
            c.warn(f"order {o.id}", "is due before it is released")
    for x in list(m.stock) + list(m.reorders):
        if x.product not in m.products:
            c.error(f"stock {x.product}", "the product does not exist")
    for cal in m.calendars:
        w = f"calendar {cal.reason} of {', '.join(cal.pools[:3])}"
        for pid in cal.pools:
            if pid not in c.pools:
                c.error(w, f"pool {pid!r} does not exist")
            elif cal.units and cal.units >= c.pools[pid].capacity:
                c.warn(w, f"{cal.units} units leave, {pid} has {c.pools[pid].capacity}: that is the whole pool")
        last = 0.0
        for a, b in sorted(cal.on):
            if a < last - 1e-9 or b <= a or b > cal.period + 1e-9:
                c.error(w, f"window ({a:g}, {b:g}) overlaps another one or lies outside the period {cal.period:g}")
            last = b
        if not cal.on:
            c.error(w, "no working window: the pools never work")
    for f in m.failures:
        if f.pool not in c.pools:
            c.error(f"failure {f.pool}", "the pool does not exist")
    for s in m.services:
        if s.pool not in c.pools:
            c.error(f"service {s.pool}", "the pool does not exist")
        if not (s.pieces or s.minutes):
            c.error(f"service {s.pool}", "neither pieces nor minutes: it is never due")


def rules(c: Context) -> None:
    """Rules are data: is every word a rule, every parameter one it takes?"""
    from .extensions import REGISTRY
    from .rules import KEYED_BY, families, problems, specs

    m = c.m
    known = families()
    types = set(m.products) | {t for o in m.options for t, _, _ in o.produces} | {s.type for s in m.services}
    for family, value in m.rules.items():
        if family not in known:
            c.error(f"rule {family}", f"unknown rule family; known: {', '.join(sorted(known))}")
            continue
        for key, spec in specs(value):
            w = f"rule {family}" + (f" {key}" if key else "")
            for text in problems(family, spec):
                c.error(w, text)
            if key and key != "*":
                if KEYED_BY.get(family, "pool") == "token type":
                    if key not in types:
                        c.warn(w, f"no token type {key!r}: the rule is never asked")
                elif key not in c.pools:
                    c.warn(w, f"no pool {key!r}: the rule is never asked")
            name, given = (spec, {}) if isinstance(spec, str) else (spec.get("rule"), spec)
            if family == "release" and name == "workload" and given.get("pool") not in c.pools:
                c.error(w, f"workload: pool {given.get('pool')!r} does not exist; name the pool whose work is counted")
            if family == "preempt" and name != "never" and key in c.pools:
                by = sorted({e.name for e in REGISTRY for kind, what in e.touches(c)
                             if (kind, what) == ("pool", key) or (kind == "row" and any(
                                 c.name(o) == what and c.primary(o) is c.pools[key] for o in m.options))})
                if by:
                    c.warn(w, f"work that an extension runs ({', '.join(by)}) is not interrupted")


def extensions(c: Context) -> None:
    """What the extensions find on their columns, and the settings of the model for them."""
    from .extensions import REGISTRY, TESTED, untested

    by_name = {e.name: e for e in REGISTRY}
    for name, settings in c.m.ext.items():
        ext = by_name.get(name)
        if ext is None:
            c.error(f"ext {name}", f"no such extension; known: {', '.join(sorted(by_name))}")
            continue
        for key in settings:
            if key not in ext.settings:
                c.error(f"ext {name}", f"no setting {key!r}; it has: {', '.join(ext.settings) or 'none'}")
    for ext in REGISTRY:
        ext.check(c)
    for kind, name, a, b in untested(c):
        c.error(name if kind == "row" else f"pool {name}",
                f"extensions {a} and {b} together are not tested: tested are "
                + (", ".join(sorted(" + ".join(sorted(pair)) for pair in TESTED)) or "none"))


def goal(c: Context) -> None:
    """The goal: does it name costs and targets that exist, for pools, types and activities that exist?"""
    from .goal import problems
    from .runtime import ACTIVITIES

    m = c.m
    activities = set(ACTIVITIES) | {a for o in m.options for a, *_ in o.phases}
    for where, text in problems(m.goal, set(c.pools), set(m.products), activities):
        c.error(where, text)


CHECKS = (pools, claims, times, routes, moves, modes, quantities, flow, events, rules, extensions, goal)


def check(model: Model) -> list[Finding]:
    """All findings, errors first."""
    c = Context(model)
    for fn in CHECKS:
        fn(c)
    seen, out = set(), []
    for f in c.out:
        if f not in seen:
            seen.add(f)
            out.append(f)
    return sorted(out, key=lambda f: f.level != "error")


def errors(model: Model) -> list[Finding]:
    return [f for f in check(model) if f.level == "error"]


def code_in(sim) -> list[str]:
    """What of a simulation is code and not data.  Empty: the run is portable - it is fully described
    by a model file, so it can be stored, compared, exported as a planning problem, or run by another
    kernel.  Rules as data are the normal case; code is the exception, and this names it."""
    from .extensions import REGISTRY
    from .rules import Rules

    out = []
    if type(sim.policy) is not Rules:
        out.append(f"the policy is code ({type(sim.policy).__name__}): use rules, or a rule family of an extension")
    for rows in sim.elig.values():
        out += [f"option {o.op} decides with code (then): use branch" for o in rows if o.then is not None]
    out += [f"extension {name} is not registered: a model file cannot switch it on"
            for name, ext in sim.extensions.items() if type(ext) not in REGISTRY]
    return out


def tables_of(sim) -> Model:
    """The static tables of a simulation that was built by hand (no products,
    sources or calendars: those were calls, not rows)."""
    return Model(pools=list(sim.pools.values()), options=[o for rows in sim.elig.values() for o in rows],
                 places=sim.places, setups=sim.setups, slots=sim.slots, out_slots=sim.out_slots,
                 links=[(a, b) for (a, t), b in sim.layout.hop.items() if b == t],
                 regions={r: (g, [p for p, z in sim.layout.zone.items() if z == r])
                          for r, g in sim.layout.gate.items()})
