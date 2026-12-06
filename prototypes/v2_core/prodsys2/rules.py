"""Decisions as data: a policy that is configured, not programmed.

    rules = {"route":    {"*": "least_work", "housing": "random"},      # per token type
             "sequence": {"*": "fifo", "saw": "spt",                     # per pool
                          "paint": {"rule": "weighted", "due": 1.0, "setup": 30.0}},
             "helper":   "least_used",                                   # one for all
             "depart":   {"truck": {"rule": "min_load", "unit": "pallets", "min": 24}}}

A rule is a word, or a word with parameters.  A family of rules is given as
one rule for everything, or per key with "*" as the default.  A model file
names its rules this way, so a person, an optimiser or an agent changes the
control of a plant by changing a word or a number.

The families of the kernel are here: which row does an op ("route"), what a
pool takes next ("sequence"), which helper ("helper"), when an order enters
the plant ("release"), in how many lots ("lot"), whether urgent work
interrupts running work ("preempt").  An extension brings the families of
its own decisions (``Extension.rules``): a tour brings "bundle", "stops"
and "depart".  Anything that cannot be said this way is a ``Policy``
subclass.
"""

from __future__ import annotations

import functools
import inspect
import random

from .policy import Policy, by_priority

INF = float("inf")


def rule(doc: str, fn):
    """A rule function with the sentence the catalog shows for it."""
    fn.__doc__ = doc
    return fn


def by(doc: str, key, mode: bool = False):
    """A sequence rule that sorts by a value of the waiting demand which does not change while it
    waits: ``(pool, demand, sim, **parameters) -> value``.  The pool keeps its queue in this order
    (``Policy.key``).  ``mode``: the value depends on the mode the pool is in - the queue is put in
    order again when the pool has changed over."""
    key.by_mode = mode

    def fn(pool, ds, sim, **params):
        return sorted(ds, key=lambda d: key(pool, d, sim, **params))

    fn.__doc__, fn.key, fn.__signature__ = doc, key, inspect.signature(key)  # the parameters are the key's
    return fn


def _opt(d, pool):
    return d.alts[pool.id] if d.alts else d.opt


def _due(d):
    return d.token.due if d.token.due is not None else INF


def _target_queue(sim, d):
    return len(sim.pools[d.target].queue) if d.target in sim.pools else 0


def _weighted(pool, d, sim, priority: float = 0.0, due: float = 0.0, work: float = 0.0,
              waited: float = 0.0, setup: float = 0.0):
    o = _opt(d, pool)  # who waits longer exists longer: "- waited x minutes waiting" orders like "+ waited x since"
    return (work * o.duration.expected(d.token.qty) + (due * d.token.due if d.token.due is not None else 0.0)
            - priority * d.token.priority + waited * d.t
            + (setup if o.mode not in (None, pool.mode) else 0.0))


# (options, sim, rng) -> the option that performs the next op of a token
ROUTE = {
    "first": rule("the first row, as declared", lambda options, sim, rng: options[0]),
    "random": rule("any row, at random", lambda options, sim, rng: rng.choice(options)),
    "least_work": rule("the row with the least work in front of it (waiting, in work, on the way)",
                       lambda options, sim, rng: min(options, key=sim.load)),
    "least_work_random_ties": rule("least work, ties broken at random (what v1 calls shortest_queue)",
                                   lambda options, sim, rng: min(rng.sample(options, len(options)), key=sim.load)),
}

# (pool, demands, sim) -> the demands in the order they are offered to the pool.  ``by``: the order is a
# sort by a value that stays as it is while a demand waits; ``rule``: the order depends on the state
SEQUENCE = {
    "fifo": by("first come, first served", lambda pool, d, sim: 0),
    "lifo": by("last come, first served", lambda pool, d, sim: -d.no),
    "priority": by("highest priority first, first come first served within one", by_priority),
    "spt": by("shortest work first", lambda pool, d, sim: _opt(d, pool).duration.expected(d.token.qty)),
    "edd": by("earliest due date first", lambda pool, d, sim: _due(d)),
    "same_mode": by("campaign: what needs no changeover first",
                    lambda pool, d, sim: _opt(d, pool).mode not in (None, pool.mode), mode=True),
    "weighted": by("lowest score first: work x minutes + due x due date - priority x priority "
                   "- waited x minutes waiting + setup if it needs a changeover", _weighted, mode=True),
    "shortest_trip": by("mover: the shortest loaded trip first",
                        lambda pool, d, sim: sim.dist(d.site, d.target) if d.target else 0.0),
    "nearest_origin": rule("mover: the nearest pick-up first",
                           lambda pool, ds, sim: sorted(ds, key=lambda d: sim.dist(pool.at, d.site))),
    "nearest_origin_shortest_target_queue": rule(
        "mover: the nearest pick-up first, then the target with the shortest queue",
        lambda pool, ds, sim: sorted(ds, key=lambda d: (sim.dist(pool.at, d.site), _target_queue(sim, d)))),
    "nearest_origin_longest_target_queue": rule(
        "mover: the nearest pick-up first, then the target with the longest queue",
        lambda pool, ds, sim: sorted(ds, key=lambda d: (sim.dist(pool.at, d.site), -_target_queue(sim, d)))),
}

# (pool, site, sim, times it was taken so far) -> the free pool of a claim group with the lowest value is taken
HELPER = {
    "nearest": rule("the nearest one", lambda p, site, sim, taken: sim.dist(p.at, site) if p.at else 0.0),
    "first": rule("as declared: the order of the group is a preference", lambda p, site, sim, taken: 0),
    "least_used": rule("the one that was taken least often: spreads the work",
                       lambda p, site, sim, taken: taken),  # what was taken, not what was only asked for
}



def _ahead(sim, pool: str) -> int:
    """Released tokens that still have work at the pool."""
    ops = {o.op for options in sim.elig.values() for o in options if o.claims and o.claims[0][0] == pool}
    return sum(1 for t in sim.tokens.values()
               if any(n.split("#")[0] in ops for n in (t.route[t.i:] if t.graph is None else set(t.graph) - t.done)))


def _conwip(token, sim, limit: int = 10, own_type: bool = False):
    return (sum(1 for t in sim.tokens.values() if t.type == token.type) if own_type else len(sim.tokens)) < limit


def _workload(token, sim, pool: str = "", limit: int = 5):
    if _ahead(sim, pool) < limit:
        return True
    sim.pools[pool].waiters["release"] = lambda: sim.after(0.0, sim.readmit)  # asked again when it has done one
    return False


def _before_due(token, sim, lead: float = 0.0):
    start = sim.t if token.due is None else token.due - lead
    return True if sim.t >= start - 1e-9 else start


def _split(token, sim, size: int = 1):
    full, rest = divmod(token.qty, max(size, 1))
    return [size] * int(full) + ([rest] if rest else [])


def _parts(token, sim, lots: int = 2):
    lots = max(1, min(int(lots), int(token.qty)))
    return [token.qty // lots + (1 if k < token.qty % lots else 0) for k in range(lots)]


def _by_priority(pool, d, runs, sim, by: float = 1.0):
    low = min(runs, key=lambda r: (r.d.token.priority, -r.t0))
    return low if d.token.priority >= low.d.token.priority + by else None


# (token, sim) -> True: it enters the plant now; False: it waits in the backlog and is asked again when
# a token leaves the plant; a time: asked again then
RELEASE = {
    "at_once": rule("as soon as the order is there", lambda token, sim: True),
    "conwip": rule("only while fewer than 'limit' tokens are in the plant (own_type: of its own type)", _conwip),
    "workload": rule("only while fewer than 'limit' released tokens still have work at 'pool' (the bottleneck)",
                     _workload),
    "before_due": rule("'lead' minutes before its due date, not earlier", _before_due),
}

# (token, sim) -> the quantities of the lots an order runs in, or None: as one token
LOT = {
    "whole": rule("the order runs as one token", lambda token, sim: None),
    "split": rule("lots of 'size' pieces, the rest as a smaller one", _split),
    "parts": rule("'lots' lots of equal size", _parts),
}

# (pool, urgent demand, runs that can be interrupted, sim) -> the run to interrupt, or None
PREEMPT = {
    "never": rule("running work is finished first", lambda pool, d, runs, sim: None),
    "priority": rule("the first waiting demand interrupts the running work of lowest priority, if its own "
                     "priority is at least 'by' higher; the interrupted work goes on later with what is left",
                     _by_priority),
}

CORE = {"route": ROUTE, "sequence": SEQUENCE, "helper": HELPER, "release": RELEASE, "lot": LOT, "preempt": PREEMPT}
KEYED_BY = {"route": "token type", "sequence": "pool", "helper": "", "bundle": "mover", "stops": "mover",
            "depart": "mover", "release": "token type", "lot": "token type", "preempt": "pool"}
DEFAULT = {"route": "least_work", "sequence": "priority", "helper": "nearest"}


def families() -> dict:
    """Every rule family: those of the kernel and those of the extensions."""
    from .extensions import families as of_extensions

    return {**CORE, **of_extensions()}


def is_spec(value) -> bool:
    """One rule (a word, or a word with parameters) - not a mapping key -> rule."""
    return isinstance(value, str) or (isinstance(value, dict) and "rule" in value)


def specs(value) -> list[tuple]:
    """(key, rule) pairs of what a model says for one family."""
    return [("", value)] if is_spec(value) else list((value or {}).items())


def problems(family: str, spec) -> list[str]:
    """What is wrong with one rule of a family; [] if it is fine."""
    known = families().get(family)
    if known is None:
        return [f"unknown rule family {family!r}; known: {', '.join(sorted(families()))}"]
    name, params = (spec, {}) if isinstance(spec, str) else (spec.get("rule"), {k: v for k, v in spec.items() if k != "rule"})
    if name not in known:
        return [f"unknown rule {name!r}; known: {', '.join(sorted(known))}"]
    takes = parameters(known[name])
    return [f"rule {name!r} has no parameter {k!r}" + (f"; it has: {', '.join(takes)}" if takes else "; it has none")
            for k in params if k not in takes]


def parameters(fn) -> dict:
    """The parameters of a rule and their defaults."""
    return {p.name: p.default for p in inspect.signature(fn).parameters.values()
            if p.default is not inspect.Parameter.empty}


def resolve(family: str, spec):
    """The function of a rule, with its parameters filled in."""
    found = problems(family, spec)
    if found:
        raise ValueError(f"{family}: {found[0]}")
    if isinstance(spec, str):
        return families()[family][spec]
    base, params = families()[family][spec["rule"]], {k: v for k, v in spec.items() if k != "rule"}
    fn = functools.partial(base, **params)
    if getattr(base, "key", None) is not None:
        fn.key = functools.partial(base.key, **params)
        fn.key.by_mode = base.key.by_mode
    return fn


class Rules(Policy):
    """The policy a model file describes: ``Rules(seed=1, **model.rules)``."""

    holds_back = False  # a sequence rule orders the queue, it leaves nothing out

    def __init__(self, route=None, sequence=None, seed: int = 0, **more):
        self.config = {k: v for k, v in {"route": route, "sequence": sequence, **more}.items() if v is not None}
        for family, value in self.config.items():
            for _key, spec in specs(value):
                resolve(family, spec)  # fails early, with the names that exist
        self.rng = random.Random(seed)
        self.cache: dict = {}

    def set(self, family: str, value) -> None:
        """Another rule from now on: for a what-if from a state (``state.fork``)."""
        for _key, spec in specs(value):
            resolve(family, spec)
        self.config[family] = value
        self.cache = {k: v for k, v in self.cache.items() if k[0] != family}

    def rule(self, family: str, key=None):
        fn = self.cache.get((family, key), self)
        if fn is self:
            value = self.config.get(family)
            if value is None or is_spec(value):
                spec = value
            else:
                spec = value.get(key, value.get("*"))
            if spec is None:
                spec = DEFAULT.get(family)  # of the kernel's families; an extension has its own default
            fn = self.cache[(family, key)] = resolve(family, spec) if spec is not None else None
        return fn

    def route(self, token, options, sim):
        return self.rule("route", token.type)(options, sim, self.rng)

    def sequence(self, pool, demands, sim):
        return self.rule("sequence", pool.id)(pool, demands, sim)

    def key(self, pool):
        return getattr(self.rule("sequence", pool.id), "key", None)

    def helper(self, free, site, token, sim):
        value = self.rule("helper")
        return min(free, key=lambda p: value(p, site, sim, p.taken))
