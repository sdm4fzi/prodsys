"""A model as one object and one file.

``Sim`` takes the tables and is then driven by calls (shifts, breakdowns,
sources).  A ``Model`` holds the same as rows, so that a model can be
stored, compared, checked (``validate.check``) and changed row by row:

    model = Model.read("plant.json")
    for finding in check(model): print(finding)
    sim = model.build(seed=1)
    sim.run(until=7 * 1440)

In the file, values that are short lists in code have names
(``"batch": {"min": 3, "max": 5}``, see ``tables.NAMED``); the reader takes
both forms.

Everything here is data.  The one thing a model file cannot hold is code:
``Option.then`` (use ``branch``) and a hand-written ``Policy`` (use
``rules``, or pass ``policy=`` to ``build``).
"""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .kernel import Sim
from .rules import Rules
from .tables import Option, Pool, Setup, Token, named, positional
from .time import Time

SCHEMA = "prodsys2/1"


@dataclass(slots=True)
class Product:
    """A token type: what one token of it needs."""

    type: str  # its name; tokens of it are of this type
    route: tuple = ()  # ops in order ...
    graph: Optional[dict] = None  # ... or a precedence graph: node -> predecessors
    width: int = 1  # ops of the graph that may run on one token at the same time
    at: str = ""  # where a new token appears
    qty: int = 1  # identical pieces one token stands for (a lot is one token)
    size: Optional[dict] = None  # per piece, what pools with a unit count: {"area": 15.0, "pallets": 1}
    priority: float = 0.0  # higher goes first where the sequence rule looks at it


@dataclass(slots=True)
class Source:
    """Tokens of a product, one inter-arrival time apart."""

    product: str  # the product whose tokens arrive
    every: Time  # time between two arrivals
    at: Optional[str] = None  # instead of product.at
    limit: int = 0  # CONWIP: an arrival is skipped while this many tokens are open


@dataclass(slots=True)
class Order:
    """One planned token."""

    id: str  # id of the token
    product: str  # what is ordered
    release: float = 0.0  # when the token enters the system
    qty: Optional[int] = None  # pieces, instead of product.qty
    order: Optional[str] = None  # customer order it belongs to (material of the same order first)
    priority: float = 0.0  # instead of product.priority
    due: Optional[float] = None  # due date: for rules and the on-time share
    window: Optional[tuple] = None  # delivery window of a tour
    at: Optional[str] = None  # where it appears, instead of product.at


@dataclass(slots=True)
class Calendar:
    pools: tuple  # the pools that work by this calendar
    on: tuple  # ((start, end), ...) within one period
    period: float = 1440.0  # after this time the windows repeat
    reason: str = "off_shift"  # what the log calls the time outside the windows
    units: int = 0  # only that many units leave


@dataclass(slots=True)
class Failure:
    pool: str  # the pool that fails
    ttf: Time  # time to failure, counted while it is not down for this reason
    ttr: Time  # time to repair
    reason: str = "breakdown"  # what the log calls it
    units: int = 0  # only that many units fail; 0: the whole pool
    cold: bool = False  # the pool has lost its setup afterwards


@dataclass(slots=True)
class Service:
    """A service token (maintenance, charging) each time the pool has worked
    ``pieces`` pieces or ``minutes`` minutes."""

    pool: str  # the pool whose use is counted
    route: tuple  # the ops of the service token
    pieces: float = 0.0  # due after that many pieces
    minutes: float = 0.0  # due after that many minutes of work
    priority: float = 9.0  # of the service token
    type: str = "service"  # token type of the service


@dataclass(slots=True)
class Reorder:
    product: str  # the material
    point: float  # stock plus open orders at or below this: order
    qty: int  # pieces per order


@dataclass(slots=True)
class Stock:
    """Tokens that lie in stock at the start."""

    product: str  # what lies there
    qty: int = 1  # pieces per token
    tokens: int = 1  # how many tokens
    at: Optional[str] = None  # where, instead of product.at


@dataclass
class Model:
    pools: list = field(default_factory=list)  # everything countable that work holds
    options: list = field(default_factory=list)  # the eligibility table: one row per way to perform an op
    places: dict = field(default_factory=dict)  # id -> (x, y)
    setups: dict = field(default_factory=dict)  # (pool, from, to) -> Setup
    slots: dict = field(default_factory=dict)  # place -> pool of its input slots
    out_slots: dict = field(default_factory=dict)  # place -> pool of its output slots
    links: list = field(default_factory=list)  # (place, next place)
    regions: dict = field(default_factory=dict)  # region -> (gate, places inside)
    distances: dict = field(default_factory=dict)  # (place, place) -> distance, where not the straight one
    metric: str = ""  # straight distance: "" = manhattan, or "euclidean"
    products: dict = field(default_factory=dict)  # type -> Product
    sources: list = field(default_factory=list)  # tokens that arrive one inter-arrival time apart
    orders: list = field(default_factory=list)  # planned tokens with a release time
    stock: list = field(default_factory=list)  # tokens that lie in stock at the start
    calendars: list = field(default_factory=list)  # shifts: when pools work
    failures: list = field(default_factory=list)  # random breakdowns of pools
    services: list = field(default_factory=list)  # maintenance, charging: a token each time a pool was used so much
    reorders: list = field(default_factory=list)  # material that is ordered at a reorder point
    rules: dict = field(default_factory=dict)  # family -> rule, or family -> {key: rule}; see rules.py
    goal: dict = field(default_factory=dict)  # what is good: costs and targets a log is measured by; see goal.py
    ext: dict = field(default_factory=dict)  # extension -> its settings; see extensions/
    handover: tuple = ("off_shift",)  # reasons at which a colleague of the same claim group takes over running work
    name: str = ""  # of the model
    time_unit: str = "min"  # what one unit of time means; the kernel does not care

    # -- model -> simulation -------------------------------------------------------
    def token(self, product: str, id: str, **over) -> Token:
        p = self.products[product]
        at = over.pop("at", None) or p.at
        qty = over.pop("qty", None) or p.qty
        return Token(id, p.type, at, list(p.route), qty=qty, size=p.size,
                     graph=dict(p.graph) if p.graph is not None else None, width=p.width,
                     **{"priority": p.priority, **over})

    def build(self, seed: int = 0, deterministic: bool = False, policy=None, extensions=None, state=None) -> Sim:
        """The simulation of the model.  ``state``: it begins at the time of that state and without
        what lies before it - use ``state.start(model, state)``, which also puts the tokens in."""
        init = [f.name for f in dataclasses.fields(Pool) if f.init]
        pools = [Pool(**{k: getattr(p, k) for k in init}) for p in self.pools]  # fresh state
        policy = policy or Rules(seed=seed, **self.rules)
        sim = Sim(pools, self.options, self.places, setups=self.setups, slots=self.slots,
                  out_slots=self.out_slots, links=self.links, regions=self.regions, policy=policy,
                  distances=self.distances, metric=self.metric or "manhattan",
                  seed=seed, deterministic=deterministic, handover=self.handover, extensions=extensions,
                  ext=self.ext)
        now = sim.t = state.t if state is not None else 0.0
        known = {r["id"] for r in state.tokens + state.stock} if state is not None else set()
        for c in self.calendars:
            sim.shifts(list(c.pools), [tuple(w) for w in c.on], c.period, c.reason, c.units)
        for f in self.failures:
            down = state.pools.get(f.pool, {}).get("down", {}) if state is not None else {}
            left = (down[f.reason] if down[f.reason] is not None else sim.dur(f.ttr)) if f.reason in down else None
            sim.breakdowns(f.pool, f.ttf, f.ttr, f.reason, f.units, f.cold, down_for=left)
        for s in self.services:
            sim.every(s.pool, s.pieces, lambda k, s=s: Token(
                f"{s.type}_{s.pool}_{k}", s.type, sim.pools[s.pool].at, list(s.route), priority=s.priority),
                minutes=s.minutes)
        for i, st in enumerate(self.stock if state is None else ()):  # a state says what lies in stock
            for k in range(st.tokens):
                t = self.token(st.product, f"{st.product}.stock{i}.{k}", qty=st.qty, at=st.at)
                t.route, t.graph = [], None
                sim.place(t)
                sim.stock[t.type].append(t)
        for r in self.reorders:
            sim.reorder(r.product, r.point, r.qty,
                        lambda k, qty, r=r: self.token(r.product, f"{r.product}.re{k}", qty=qty))
        for n, s in enumerate(self.sources):
            self._source(sim, s, n, state.released.get(s.product, 0) if state is not None else 0)
        for o in self.orders:
            if o.id in known or o.release < now:
                continue  # in the state, or done before it
            sim.release_at(o.release, self.token(o.product, o.id, qty=o.qty, at=o.at, order=o.order,
                                                 priority=o.priority, due=o.due,
                                                 window=tuple(o.window) if o.window else None))
        return sim

    def _source(self, sim: Sim, s: Source, n: int, first: int = 0) -> None:
        count = [first]
        tag = f"{s.product}_" if sum(x.product == s.product for x in self.sources) == 1 else f"{s.product}_s{n}_"

        def arrive() -> None:
            if not s.limit or sim.open < s.limit:  # CONWIP: the arrival is skipped, not queued
                sim.release(self.token(s.product, f"{tag}{count[0]}", at=s.at))
                count[0] += 1
            sim.after(sim.dur(s.every), arrive)

        sim.after(sim.dur(s.every), arrive)

    # -- model <-> file ---------------------------------------------------------------
    def to_dict(self) -> dict:
        out = {"schema": SCHEMA}
        for f in dataclasses.fields(self):
            value = getattr(self, f.name)
            if f.name == "setups":
                value = [{"pool": k[0], "from": k[1], "to": k[2], **_enc(v)} for k, v in value.items()]
            elif f.name == "distances":
                value = [[a, b, v] for (a, b), v in value.items()]
            elif f.name == "products":
                value = [_enc(p) for p in value.values()]
            else:
                value = _enc(value)
            if value not in ({}, [], "", None) or f.name in ("pools", "options", "places"):
                out[f.name] = value
        return out

    @classmethod
    def from_dict(cls, d: dict) -> "Model":
        if d.get("schema", SCHEMA) != SCHEMA:
            raise ValueError(f"model file has schema {d.get('schema')!r}, this reader knows {SCHEMA!r}")
        return cls(
            pools=[Pool(**p) for p in d.get("pools", [])],
            options=[_option(o) for o in d.get("options", [])],
            places={k: tuple(v) for k, v in d.get("places", {}).items()},
            setups={(s["pool"], s.get("from"), s.get("to")): Setup(_time(s.get("duration")), _tup(s.get("claims", ())))
                    for s in d.get("setups", [])},
            slots=dict(d.get("slots", {})),
            out_slots=dict(d.get("out_slots", {})),
            links=[tuple(x) for x in d.get("links", [])],
            regions={k: (v[0], list(v[1])) for k, v in d.get("regions", {}).items()},
            distances={(a, b): v for a, b, v in d.get("distances", [])},
            products={p["type"]: Product(**{**p, "route": tuple(p.get("route", ())),
                                            "graph": ({k: tuple(v) for k, v in p["graph"].items()}
                                                      if p.get("graph") is not None else None)})
                      for p in d.get("products", [])},
            sources=[Source(**{**s, "every": _time(s.get("every"))}) for s in d.get("sources", [])],
            orders=[Order(**{**o, "window": positional("Order.window", o.get("window")) or None})
                    for o in d.get("orders", [])],
            stock=[Stock(**s) for s in d.get("stock", [])],
            calendars=[Calendar(**{**c, "pools": tuple(c["pools"]), "on": _tup(positional("Calendar.on", c["on"]))})
                       for c in d.get("calendars", [])],
            failures=[Failure(**{**f, "ttf": _time(f.get("ttf")), "ttr": _time(f.get("ttr"))})
                      for f in d.get("failures", [])],
            services=[Service(**{**s, "route": tuple(s["route"])}) for s in d.get("services", [])],
            reorders=[Reorder(**r) for r in d.get("reorders", [])],
            rules=dict(d.get("rules", {})),
            goal=dict(d.get("goal", {})),
            ext=dict(d.get("ext", {})),
            handover=tuple(d.get("handover", ("off_shift",))),
            metric=d.get("metric", ""),
            name=d.get("name", ""),
            time_unit=d.get("time_unit", "min"),
        )

    def write(self, path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=1))

    @classmethod
    def read(cls, path) -> "Model":
        return cls.from_dict(json.loads(Path(path).read_text()))


# -- encoding: only what differs from the default, so files stay readable ----------------
def _enc(x):
    if dataclasses.is_dataclass(x) and not isinstance(x, type):
        out = {}
        for f in dataclasses.fields(x):
            if not f.init:
                continue  # state, not a column
            value = getattr(x, f.name)
            default = (f.default if f.default is not dataclasses.MISSING
                       else f.default_factory() if f.default_factory is not dataclasses.MISSING else dataclasses.MISSING)
            if default is dataclasses.MISSING or value != default:
                out[f.name] = _enc(named(f"{type(x).__name__}.{f.name}", value))
        return out
    if isinstance(x, dict):
        return {str(k): _enc(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [_enc(v) for v in x]
    if callable(x):
        raise TypeError("a model file cannot hold code (Option.then): use Option.branch")
    return x


def _tup(x):
    return tuple(_tup(v) for v in x) if isinstance(x, (list, tuple)) else x


def _time(d) -> Time:
    if d is None:
        return Time()
    if isinstance(d, (int, float)):
        return Time(float(d))
    return Time(**{**d, "samples": tuple(d.get("samples", ()))})


def _option(d: dict) -> Option:
    d = {k: positional(f"Option.{k}", v) for k, v in d.items()}
    if "duration" in d:
        d["duration"] = _time(d["duration"])
    if "phases" in d:
        d["phases"] = tuple((a, _tup(g), _time(t)) for a, g, t in d["phases"])
    for key in ("claims", "consumes", "produces", "acquire", "release", "expand", "branch"):
        if key in d:
            d[key] = _tup(d[key])
    return Option(**d)
