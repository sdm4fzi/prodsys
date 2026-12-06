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

The families of the kernel are here.  An extension brings the families of
its own decisions (``Extension.rules``): a tour brings "bundle", "stops"
and "depart".  Anything that cannot be said this way is a ``Policy``
subclass.
"""

from __future__ import annotations

import functools
import inspect
import random

from .policy import Policy

INF = float("inf")


def rule(doc: str, fn):
    """A rule function with the sentence the catalog shows for it."""
    fn.__doc__ = doc
    return fn


def _opt(d, pool):
    return d.alts[pool.id] if d.alts else d.opt


def _due(d):
    return d.token.due if d.token.due is not None else INF


def _target_queue(sim, d):
    return len(sim.pools[d.target].queue) if d.target in sim.pools else 0


def _weighted(pool, ds, sim, priority: float = 0.0, due: float = 0.0, work: float = 0.0,
              waited: float = 0.0, setup: float = 0.0):
    def score(d):
        o = _opt(d, pool)
        return (work * o.duration.expected(d.token.qty) + (due * d.token.due if d.token.due is not None else 0.0)
                - priority * d.token.priority - waited * (sim.t - d.t)
                + (setup if o.mode not in (None, pool.mode) else 0.0))

    return sorted(ds, key=score)


# (options, sim, rng) -> the option that performs the next op of a token
ROUTE = {
    "first": rule("the first row, as declared", lambda options, sim, rng: options[0]),
    "random": rule("any row, at random", lambda options, sim, rng: rng.choice(options)),
    "least_work": rule("the row with the least work in front of it (waiting, in work, on the way)",
                       lambda options, sim, rng: min(options, key=sim.load)),
    "least_work_random_ties": rule("least work, ties broken at random (what v1 calls shortest_queue)",
                                   lambda options, sim, rng: min(rng.sample(options, len(options)), key=sim.load)),
}

# (pool, demands, sim) -> the demands in the order they are offered to the pool
SEQUENCE = {
    "fifo": rule("first come, first served", lambda pool, ds, sim: ds),
    "lifo": rule("last come, first served", lambda pool, ds, sim: ds[::-1]),
    "priority": rule("highest priority first, first come first served within one",
                     lambda pool, ds, sim: sorted(ds, key=lambda d: -d.token.priority)),
    "spt": rule("shortest work first",
                lambda pool, ds, sim: sorted(ds, key=lambda d: _opt(d, pool).duration.expected(d.token.qty))),
    "edd": rule("earliest due date first", lambda pool, ds, sim: sorted(ds, key=_due)),
    "same_mode": rule("campaign: what needs no changeover first",
                      lambda pool, ds, sim: sorted(ds, key=lambda d: _opt(d, pool).mode not in (None, pool.mode))),
    "weighted": rule("lowest score first: work x minutes + due x due date - priority x priority "
                     "- waited x minutes waiting + setup if it needs a changeover", _weighted),
    "shortest_trip": rule("mover: the shortest loaded trip first", lambda pool, ds, sim: sorted(
        ds, key=lambda d: sim.dist(d.site, d.target) if d.target else 0.0)),
    "nearest_origin": rule("mover: the nearest pick-up first",
                           lambda pool, ds, sim: sorted(ds, key=lambda d: sim.dist(pool.at, d.site))),
    "nearest_origin_shortest_target_queue": rule(
        "mover: the nearest pick-up first, then the target with the shortest queue",
        lambda pool, ds, sim: sorted(ds, key=lambda d: (sim.dist(pool.at, d.site), _target_queue(sim, d)))),
    "nearest_origin_longest_target_queue": rule(
        "mover: the nearest pick-up first, then the target with the longest queue",
        lambda pool, ds, sim: sorted(ds, key=lambda d: (sim.dist(pool.at, d.site), -_target_queue(sim, d)))),
}

# (pool, site, sim, times taken so far) -> the free pool of a claim group with the lowest value is taken
HELPER = {
    "nearest": rule("the nearest one", lambda p, site, sim, taken: sim.dist(p.at, site) if p.at else 0.0),
    "first": rule("as declared: the order of the group is a preference", lambda p, site, sim, taken: 0),
    "least_used": rule("the one that was taken least often: spreads the work",
                       lambda p, site, sim, taken: taken.get(p.id, 0)),
}

CORE = {"route": ROUTE, "sequence": SEQUENCE, "helper": HELPER}
KEYED_BY = {"route": "token type", "sequence": "pool", "helper": "", "bundle": "mover", "stops": "mover",
            "depart": "mover"}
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
    return functools.partial(families()[family][spec["rule"]], **{k: v for k, v in spec.items() if k != "rule"})


class Rules(Policy):
    """The policy a model file describes: ``Rules(seed=1, **model.rules)``."""

    def __init__(self, route=None, sequence=None, seed: int = 0, **more):
        self.config = {k: v for k, v in {"route": route, "sequence": sequence, **more}.items() if v is not None}
        for family, value in self.config.items():
            for _key, spec in specs(value):
                resolve(family, spec)  # fails early, with the names that exist
        self.rng = random.Random(seed)
        self.taken: dict[str, int] = {}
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

    def helper(self, free, site, token, sim):
        value = self.rule("helper")
        p = min(free, key=lambda p: value(p, site, sim, self.taken))
        self.taken[p.id] = self.taken.get(p.id, 0) + 1
        return p
