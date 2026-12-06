"""Conveyor: tokens leave in the order they entered.

Switched on by ``Pool.conveyor``.  Tokens enter one ``headway`` (pitch /
speed) apart.  The place at the end is claimed when a token gets there, not
at the start:

  "accumulate"   tokens queue up at the end; ("blocked", ...) is logged
  "stop"         the whole belt stands while its head cannot leave:
                 the belt is down with reason "blocked"
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from ..runtime import EPS, HOLD
from . import Extension, register


@dataclass(slots=True, eq=False)
class Belt:
    on: deque = field(default_factory=deque)  # demands in order of entry
    next_entry: float = 0.0
    next_exit: float = 0.0
    wake_at: float = -1.0
    blocked: Optional[float] = None  # since when the head waits for its place


@register
class Conveyor(Extension):
    name = "conveyor"
    about = "conveyor: tokens leave in the order they entered, one headway apart"
    columns = {"Pool": ("conveyor", "headway")}
    activities = {"blocked": "the head of the belt waits for its place (activity, or reason of a down row "
                             "when the whole belt stands)"}

    def __init__(self) -> None:
        super().__init__()
        self.belts: dict[str, Belt] = {}

    @classmethod
    def wanted(cls, pools, options, settings=None) -> bool:
        return any(p.conveyor for p in pools)  # a headway alone switches nothing on

    @classmethod
    def check(cls, c) -> None:
        for p in c.m.pools:
            if not p.conveyor:
                continue
            w = f"pool {p.id}"
            if p.conveyor not in ("accumulate", "stop"):
                c.error(w, f"conveyor is {p.conveyor!r}; known: 'accumulate', 'stop'")
            if p.headway <= 0:
                c.warn(w, "conveyor without headway (pitch / speed): tokens enter with no gap")
            if p.speed > 0 or p.load:
                c.error(w, "is a conveyor and a vehicle at once (speed / load)")
        for o in c.m.options:
            primary = c.primary(o)
            if primary is not None and primary.conveyor and not c.is_move(o.op):
                c.error(c.name(o), f"{primary.id} is a conveyor: it can only be the primary of move rows")

    def belt(self, pool) -> Belt:
        belt = self.belts.get(pool.id)
        if belt is None:
            belt = self.belts[pool.id] = Belt()
        return belt

    def may_start(self, d, opt, primary):
        if d.move and primary.conveyor:
            belt = self.belt(primary)
            if self.sim.t < belt.next_entry - EPS:  # the pitch behind the last token is not free yet
                if belt.wake_at != belt.next_entry:
                    belt.wake_at = belt.next_entry
                    self.sim.after(belt.next_entry - self.sim.t, self.sim.dispatch, primary)
                return HOLD
        return None

    def why(self, d, opt, primary):
        if d.move and primary.conveyor and self.sim.t < self.belt(primary).next_entry - EPS:
            return f"the pitch behind the last token on {primary.id} is not free yet"
        return None

    def late_slot(self, d, opt, primary) -> bool:
        return bool(primary.conveyor)

    def started(self, d, opt, primary, picked) -> bool:
        if d.move and primary.conveyor:
            belt = self.belt(primary)
            belt.next_entry = self.sim.t + primary.headway
            belt.on.append(d)
        return False

    def move_done(self, d) -> bool:
        pool = d.held[0]
        if not pool.conveyor:
            return False
        d.ready = True  # at the end of the belt: leaves when it is first and the place is free
        self.leave(pool)
        return True

    def leave(self, pool) -> None:
        sim, belt = self.sim, self.belt(pool)
        if not belt.on:
            return
        d = belt.on[0]
        if not d.ready:
            return
        if sim.t < belt.next_exit - EPS:  # still closing the gap to the token before it
            sim.after(belt.next_exit - sim.t, self.leave, pool)
            return
        slot = sim.slots.get(d.target) if d.slot else None
        if slot is not None:
            place = sim.pools[slot]
            n = sim.need(place, d.token)
            if place.down or place.free < n:
                place.waiters[("belt", pool.id)] = lambda: self.leave(pool)
                if belt.blocked is None:
                    belt.blocked = sim.t
                    if pool.conveyor == "stop":  # no accumulation: the whole belt stands
                        sim.set_down(pool, "blocked")
                return
            sim.seize(place, n)
            d.new_slot, d.slot_n = place, n
        if belt.blocked is not None:
            if "blocked" in pool.down:
                sim.set_up(pool, "blocked")
            else:
                sim.note(belt.blocked, "blocked", d, d.held)
            belt.blocked = None
        belt.on.popleft()
        belt.next_exit = sim.t + pool.headway
        sim.landed(d)
        if belt.on:
            sim.after(pool.headway, self.leave, pool)
