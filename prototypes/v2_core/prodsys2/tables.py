"""The tables of a model: Pool, Token, Option (+ Setup).

Routes are lists (or a precedence graph) on the token, places a dict
``id -> (x, y)``.  Each class has its columns first and, separated, the
state the simulation keeps on the row while it runs.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Callable, Optional

from .time import Time

# Columns whose value is a short list by position.  In a model file - and, if
# you like, in code - they are written with names:
#   batch = {"min": 3, "max": 5, "by": "order", "patience": 25}    instead of (3, 5, "order", 25)
# The kernel keeps the short form.  name -> default; None: the value is required.
NAMED = {
    "Pool.departs": {"every": None, "offset": 0.0},
    "Option.batch": {"min": None, "max": None, "by": "", "patience": 0},
    "Order.window": {"from": None, "to": None},
}
NAMED_ROWS = {  # columns that are a list of such values
    "Option.consumes": {"type": None, "n": 1, "per": "token"},
    "Option.produces": {"type": None, "factor": 1, "route": ()},
    "Option.phases": {"activity": None, "claims": (), "duration": None},
    "Option.branch": {"share": None, "then": ()},
    "Calendar.on": {"from": None, "to": None},
}


LEAST = {"Option.consumes": 2, "Option.produces": 3}  # fields the kernel reads by position: never left out


def _short(names: dict, value, least: int = 0):
    if not isinstance(value, dict):
        return tuple(value) if isinstance(value, list) else value
    unknown = [k for k in value if k not in names]
    if unknown:
        raise ValueError(f"no field {unknown[0]!r}; the fields are: {', '.join(names)}")
    keys = list(names)
    missing = [k for k in keys if names[k] is None and k not in value]
    if missing:
        raise ValueError(f"field {missing[0]!r} is missing")
    last = max(least - 1, *(keys.index(k) for k in value))
    return tuple(value.get(k, names[k]) for k in keys[: last + 1])


def positional(column: str, value):
    """The short form of a column: named fields -> values by position."""
    if column in NAMED and value:
        return _short(NAMED[column], value)
    if column in NAMED_ROWS and value:
        return tuple(_short(NAMED_ROWS[column], v, LEAST.get(column, 0)) for v in value)
    return value


def named(column: str, value):
    """The form of a model file: values by position -> named fields (optional ones only if they say something)."""
    def one(names: dict, v) -> dict:
        return {k: x for (k, default), x in zip(names.items(), v) if default is None or x != default}

    if column in NAMED and value:
        return one(NAMED[column], value)
    if column in NAMED_ROWS and value:
        return [one(NAMED_ROWS[column], v) for v in value]
    return value


@dataclass(slots=True, eq=False)
class Pool:
    """Anything countable that work holds for a while: machine, worker,
    vehicle, tool, buffer slots, a WIP limit, a cell."""

    id: str  # its name; rows claim it by this
    capacity: int = 1  # units that can be held at the same time
    at: Optional[str] = None  # place of the pool; movable pools change it
    speed: float = 0.0  # > 0: movable, travels to the site of the work
    reaction: float = 0.0  # fixed time added to every trip of a movable pool
    mode: Optional[str] = None  # current setup
    unit: Optional[str] = None  # what a claim counts: None = 1, "qty" = pieces, else token.size[unit] x pieces
    load: Optional[dict] = None  # mover: load capacity per size key -> several tokens on one tour (extensions.tour)
    conveyor: Optional[str] = None  # "accumulate" | "stop": tokens leave in order (extensions.conveyor)
    headway: float = 0.0  # conveyor: pitch / speed = shortest time between two tokens
    departs: tuple = ()  # mover with a load: (period[, offset]) - a tour starts only then (milk run)
    # -- state --
    free: float = field(init=False)
    peak: int = field(default=0, init=False)  # most units ever in use
    uses: int = field(default=0, init=False)  # pieces worked with this pool
    taken: int = field(default=0, init=False)  # times a unit of it was taken
    worked: float = field(default=0.0, init=False)  # minutes in runs (for charging / service by time)
    queue: list = field(default_factory=list, init=False)  # arrived demands, this pool is primary; in the order of its rule
    inbound: int = field(default=0, init=False)  # routed here, token still on its way
    waiters: dict = field(default_factory=dict, init=False)  # key -> callback, run on release
    settled: bool = field(default=False, init=False)  # the queue was offered and nothing could start
    order: object = field(default=None, init=False)  # (key, mode) the queue is sorted by; no key: the rule orders it
    lanes: dict = field(default_factory=dict, init=False)  # option -> its demands of the queue, in the same order
    runs: dict = field(default_factory=dict, init=False)  # running work that holds this pool, in the order it started
    down: dict = field(default_factory=dict, init=False)  # reason -> since
    part: dict = field(default_factory=dict, init=False)  # reason -> [since, units, taken free, parked runs]
    calendar: Optional[tuple] = field(default=None, init=False)  # (period, on windows)

    def __post_init__(self) -> None:
        self.free = self.capacity
        if isinstance(self.departs, dict):
            self.departs = positional("Pool.departs", self.departs)


@dataclass(frozen=True, slots=True)
class Option:
    """One row of the eligibility table: one way to perform ``op``.

    ``claims[0]`` is the primary pool (one id), further groups are
    alternatives of which one pool is seized."""

    op: str  # the op this row performs; "move", "move:<type>", "move@<region>" rows carry tokens
    claims: tuple = ()  # ((primary pool,), (helper | alternative helper, ...), ...): one pool of every group
    duration: Time = Time()  # of the op; of a move row: the handling time on top of the trip
    mode: Optional[str] = None  # mode the primary pool must be in
    site: str = "primary"  # "primary" | "token" | a place id
    units: int = 1  # units of the primary pool (a maintenance takes all of them)
    # ((token type, n[, "token" | "piece" | "each"]), ...) -> become children.
    # "token": n whole tokens (a kit, a tray);  "piece": n pieces, a rest stays
    # in stock;  "each": n pieces per piece of the consuming token
    consumes: tuple = ()
    produces: tuple = ()  # ((token type, qty factor, route), ...) -> new tokens
    split: bool = False  # children continue on their own routes
    # chain of phases on the same primary pool, each with its own helpers:
    # ((activity, claim groups, duration), ...).  Default: one "process" phase.
    # With phases, the helper groups in ``claims[1:]`` are held for the whole
    # op (a fixture that stays mounted while the worker comes and goes).
    phases: tuple = ()
    acquire: tuple = ()  # pools the token keeps after this op (WIP limit, cell)
    release: tuple = ()  # kept pools given back after this op
    expand: tuple = ()  # ops inserted into the route after this op (sub-route of a cell)
    then: Optional[Callable] = None  # (rng, token) -> ops inserted next (rework loop)
    branch: tuple = ()  # the same as data: ((probability, ops inserted next), ...)
    scrap: float = 0.0  # share of the pieces that is lost in this op
    transfer: int = 0  # pieces per transfer lot: finished parts leave while the rest is still worked
    takt: float = 0.0  # > 0: the phases are stations of a paced line (extensions.takt)
    # (min, max[, "order" | ""[, patience]]): tokens that wait for this row are worked together,
    # at least ``min`` (unless one has waited ``patience``) and at most ``max`` of them,
    # optionally only of one order (extensions.batch)
    batch: tuple = ()
    # the token waits where it is and is fetched when the primary takes it.
    # If every row of an op pulls, the op binds late: it waits at all of them.
    pull: bool = False
    atomic: bool = False  # must not be interrupted: starts only if it fits before the next shift end

    def __post_init__(self) -> None:
        for column in ("batch", "consumes", "produces", "phases", "branch"):
            value = getattr(self, column)
            if isinstance(value, dict) or (value and isinstance(value[0], dict)):
                object.__setattr__(self, column, positional(f"Option.{column}", value))


@dataclass(frozen=True, slots=True)
class Setup:
    """Changeover of a pool between two modes."""

    duration: Time  # of the changeover
    claims: tuple = ()  # e.g. (("setter",),) -- held for the setup only


@dataclass(slots=True, eq=False)
class Token:
    """Anything that flows: piece, lot, kit, container, a maintenance job.
    Tokens contain tokens and stand for a quantity."""

    id: str
    type: str
    at: str
    route: list  # ops still needed, in order (options may extend it)
    order: Optional[str] = None
    qty: int = 1  # identical pieces this token stands for (a lot is ONE token)
    priority: float = 0.0
    children: list = field(default_factory=list)
    i: int = 0  # next route index
    slot: Optional[Pool] = None  # buffer slot the token occupies
    holds: list = field(default_factory=list)  # pools kept across ops
    size: Optional[dict] = None  # per piece: {"area": 15.0, "pallets": 1, "kg": 420}
    # instead of ``route``: precedence graph, node -> nodes that must be done
    # before.  A node is an op, "op#2" repeats an op.
    graph: Optional[dict] = None
    width: int = 1  # ops of the graph that may run on the token at the same time
    done: set = field(default_factory=set)
    busy: set = field(default_factory=set)
    scrap: float = 0  # pieces lost so far
    slot_n: float = 1  # units of the slot pool the token occupies
    held_n: dict = field(default_factory=dict)  # kept pool -> units
    # a tour delivers it between ``window[0]`` and ``window[1]``
    window: Optional[tuple] = None
    due: Optional[float] = None  # for rules (earliest due date) and for the on-time share

    def lot(self, id: str, qty: int) -> "Token":
        """A lot of this token as a token of its own, before the token has begun its route."""
        new = copy.copy(self)
        new.id, new.qty, new.order = id, qty, self.order or self.id
        new.route, new.graph = list(self.route), dict(self.graph) if self.graph is not None else None
        new.children, new.holds, new.done, new.busy, new.held_n = [], [], set(), set(), {}
        return new
