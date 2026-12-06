"""The decisions of a production system.

The kernel asks, the policy answers.  Replace it to plug in a dispatching
rule, an agent, or a plan that is followed (``Replay``).
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Optional

from .runtime import EPS, Demand
from .tables import Option, Pool, Token


def by_priority(pool, d, sim):
    return -d.token.priority


by_priority.by_mode = False  # the value of a key that does not depend on the mode of the pool: see rules.by


class Policy:
    # True: ``sequence`` may leave demands out (hold them back until something the policy knows).
    # The kernel then asks at every arrival; otherwise a new arrival at a pool whose queue
    # could not start is offered alone, without asking for the order of the whole queue.
    # A policy with a ``sequence`` of its own holds back unless it says that it only orders.
    holds_back = False

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if "sequence" in vars(cls) and "holds_back" not in vars(cls):
            cls.holds_back = True
        if "sequence" in vars(cls) and "key" not in vars(cls):
            cls.key = lambda self, pool: None  # an own sequence is asked at every pass unless it gives its key

    def route(self, token: Token, options: list, sim) -> Option:
        """Which of several rows does the next op (default: least work in front)."""
        return min(options, key=lambda o: sim.load(o))

    def sequence(self, pool: Pool, demands: list, sim) -> list:
        """Order in which a pool is offered its waiting demands (default: priority, then FIFO)."""
        if any(d.token.priority for d in demands):
            return sorted(demands, key=lambda d: -d.token.priority)  # stable: FIFO within a priority
        return demands

    def key(self, pool: Pool):
        """If ``sequence`` is a sort by a value of the demand that does not change while it waits
        and the pool stays in its mode: that value, as ``(pool, demand, sim) -> value`` (lowest first,
        first come first served within one).  The pool then keeps its queue in this order - it sorts
        again when its mode changes - and does not ask for ``sequence``.
        None: the order depends on more of the state, ``sequence`` is asked at every pass."""
        return by_priority

    def started(self, pool: Optional[Pool], d: Demand, sim) -> None:
        pass

    def movers(self, token: Token, pools: list, sim) -> list:
        """Order in which free movers are offered a move (default: as declared)."""
        return pools

    def helper(self, free: list, site: str, token: Optional[Token], sim) -> Pool:
        """Which of several free pools of a claim group is taken: which worker,
        which tool, which buffer place (default: the nearest)."""
        return min(free, key=lambda p: sim.dist(p.at, site) if p.at else 0.0)

    def rule(self, family: str, key=None):
        """The rule of a family an extension asks for ("bundle" of a mover, ...);
        None: the extension takes its default.  ``Rules`` answers from data."""
        return None


class Replay(Policy):
    """Follow a plan.  A plan has the format of the log: which token does
    which op where with which pools, and when.  Routing takes the planned
    pool; each pool takes its work in the planned order and (``strict``)
    not before the planned start."""

    holds_back = True  # the next planned job only, and not before its time

    SKIP = {"release", "backlog", "travel", "setup", "down", "waiting", "blocked", "consume", "scrap", "produce"}

    def __init__(self, plan: list[tuple], strict: bool = False):
        self.strict = strict
        self.assign: dict[str, deque] = defaultdict(deque)  # token -> (op, primary, site)
        self.order: dict[str, deque] = defaultdict(deque)  # primary -> (t0, token, op, site)
        self.wake: dict[str, float] = {}
        last: dict[str, tuple] = {}
        for t0, _t1, act, op, site, token, _typ, _order, pools, _qty, _info in sorted(plan, key=lambda r: r[:2]):
            if act in self.SKIP or not token:
                continue
            key = (op, site, pools[:1])
            if last.get(token) == key:  # later phase or resumed part of the same demand
                continue
            last[token] = key
            if act != "move":
                self.assign[token].append((op, pools[0] if pools else None, site))
            if pools:
                self.order[pools[0]].append((t0, token, op, site))

    def route(self, token, options, sim):
        plan = self.assign.get(token.id)
        while plan:
            op, primary, site = plan.popleft()
            for o in options:
                if o.op == op and (o.claims[0][0] == primary if o.claims else o.site == site):
                    return o
        return super().route(token, options, sim)

    def sequence(self, pool, demands, sim):
        plan = self.order.get(pool.id)
        if not plan:
            return super().sequence(pool, demands, sim)
        t0, token, op, site = plan[0]
        for d in demands:
            o = d.alts[pool.id] if d.alts else d.opt
            if d.token.id == token and o.op == op and (d.target or d.site) == site:
                if self.strict and sim.t < t0 - EPS:
                    if self.wake.get(pool.id) != t0:
                        self.wake[pool.id] = t0
                        sim.after(t0 - sim.t, sim.dispatch, pool)
                    return []
                return [d]
        return []  # the next planned job is not here yet: wait, do not overtake

    def started(self, pool, d, sim):
        plan = self.order.get(pool.id) if pool is not None else None
        if plan:
            plan.popleft()
