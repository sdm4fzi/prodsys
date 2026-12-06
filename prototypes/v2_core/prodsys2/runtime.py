"""What exists only while a simulation runs: a demand and its runs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from .tables import Option, Pool, Token

INF = float("inf")
HOLD = "hold"  # answer of the rule: the pool must wait for this demand, start nothing else
WAIT = "wait"  # answer of an extension: this demand waits, the pool may start others
EPS = 1e-9

# the log: one tuple per interval
#   (t0, t1, activity, op, site, token, token type, order, pools, qty, info)
LOG_COLUMNS = ("t0", "t1", "activity", "op", "site", "token", "type", "order", "pools", "qty", "info")

# the activities the kernel writes.  A phase of a row has the activity the row gives it
# ("process" if it gives none); an extension declares the ones it adds.
ACTIVITIES = {
    "release": "a token enters the system (an instant)",
    "backlog": "an order is there but release control holds it back (an instant; its release row follows)",
    "process": "work on a token: the phase of a row that has no name of its own",
    "setup": "changeover of the primary pool to the mode of the row",
    "move": "a token is carried to the site of its next op; info: the leg of the way, or the tour",
    "travel": "a movable pool goes to the site of the work, without a token",
    "waiting": "started work stands still: it waits for a helper of its next phase (info: what for)",
    "blocked": "work is done but the token cannot leave: no room behind the station",
    "down": "a pool is not available; op: the reason (off_shift, breakdown, ...), qty: the units",
    "consume": "material becomes part of a token (an instant); info: the consumed token",
    "scrap": "pieces are lost in an op; qty: how many",
    "produce": "a token comes out of an op: made by it, or taken out of a token again (an instant); "
               "info: the token it came from",
}


@dataclass(slots=True, eq=False)
class Demand:
    """A token that wants one op (or one move): token x option."""

    token: Token
    opt: Option
    site: str
    target: Optional[str] = None  # set for moves
    slot: bool = True  # a move takes a buffer slot at the target (not when staged into a token)
    then: Optional[Callable] = None  # continuation of a move
    arrived: bool = False
    started: bool = False
    staged: bool = False  # consumed material is at the site
    alts: Optional[dict] = None  # late binding: primary pool id -> option, bound when one of them starts
    phases: list = field(default_factory=list)  # (activity, claim groups, duration(), helpers kept)
    k: int = 0  # phase in work
    held: list = field(default_factory=list)  # pools held for the whole demand, primary first
    material: list = field(default_factory=list)  # consumed tokens
    extra: tuple = ()  # ops the outcome of the last phase adds to the route
    new_slot: Optional[Pool] = None  # slot at the target of a move
    slot_n: float = 1
    sample: Optional[float] = None  # duration drawn in advance (atomic ops)
    waiting: object = -1  # (phase, since) while it waits for the helpers of a phase: a retry is valid for that wait only
    node: Optional[str] = None  # node of the token's graph
    n: float = 0  # pieces in work (a transfer lot of the token)
    t: float = 0.0  # since when the demand exists
    no: int = 0  # joined its queue as the no-th demand (negative: interrupted work, first again)
    ready: bool = False  # an extension holds the demand: done, waits for its turn
    chain: list = field(default_factory=list)  # phases of one transfer lot
    part: Optional[Token] = None  # transfer lot that waits to leave
    locked: float = 0  # further units of the primary held while it is set up
    also: tuple = ()  # demands that are worked together with this one (a batch)

    @property
    def move(self) -> bool:
        return self.target is not None


@dataclass(slots=True, eq=False)
class Run:
    """One activity in progress.  Pauses while any of its pools is down."""

    d: Demand
    activity: str
    pools: list
    ids: tuple
    remaining: float
    done: Callable
    info: str = ""
    t0: float = 0.0
    paused: int = 0
    gen: int = 0  # raised when the scheduled end is no longer valid
    also: tuple = ()  # further demands the run works for (tokens on the same tour)
    site: Optional[str] = None
    origin: Optional[dict] = None  # helper pool -> the claim group it was picked from
    swap: Optional[Callable] = None  # (old, new): a colleague takes over


class Count:
    """0, 1, 2, ...  A counter that is copied with the run it belongs to (``state.fork``)."""

    __slots__ = ("n",)

    def __init__(self) -> None:
        self.n = 0

    def __next__(self) -> int:
        self.n += 1
        return self.n - 1


class Log(list):
    """The log of a simulation an extension listens to: every row is told to
    the taps as it is written (``Extension.happened``)."""

    def __init__(self, rows=(), taps=()):
        super().__init__(rows)
        self.taps = taps

    def append(self, row) -> None:
        list.append(self, row)
        for tap in self.taps:
            tap(row)
