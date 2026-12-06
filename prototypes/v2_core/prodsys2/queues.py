"""The queue of a pool: in which order it is offered its waiting demands.

A pool is offered its queue when something changed for it: a unit got free,
a helper came back, material arrived, a demand arrived (``dispatch``).  The
order is the policy's.

If the rule is a sort by a value that does not change while a demand waits
(priority, due date, shortest work, what needs no changeover: ``Policy.key``),
the queue is kept in that order and a pass takes it as it is - a start looks
at the head of the queue, however long it is.  If the order depends on more
of the state (the nearest pick-up of a mover), the rule is asked at every pass.

A pass asks no more than it must.  Demands of the same option are a lane, kept
in the same order.  If one of them lacks a pool that any token of the option
would lack, the others of its lane are passed over (two machines, one worker:
the second in the queue finds no worker, and so would everybody behind it),
and the pass ends when everybody left is in such a lane.
``Sim.shortcuts = False`` asks everybody, always: the logs are the same.

Part of ``Sim`` (mixin).  Uses from the kernel: ``try_start``, ``policy``;
from availability: ``preempt``.
"""

from __future__ import annotations

import bisect
from typing import Callable, Iterable, Optional

from .runtime import HOLD, Demand
from .tables import Pool


def walk(queue: list) -> Iterable:
    """A queue from its head, as it is - also while demands leave it."""
    i = 0
    while i < len(queue):
        d = queue[i]
        yield d
        if i < len(queue) and queue[i] is d:
            i += 1


class Queues:
    shortcuts = True  # False: every pass asks every waiting demand (to check that the shortcuts change nothing)

    def rank(self, pool: Pool) -> Callable:
        """What the queue of a pool is sorted by: the key of its rule, then first come first served."""
        key = self.policy.key(pool)
        by = (lambda d: d.no) if key is None else (lambda d: (key(pool, d, self), d.no))
        state = (key, pool.mode if getattr(key, "by_mode", key is not None) else None)
        if state != pool.order:  # another rule from now on (a what-if), a mode the key looks at, or ``resort``
            pool.order = state
            for queue in (pool.queue, *pool.lanes.values()):
                queue.sort(key=by)
        return by

    @staticmethod
    def lane(d: Demand):
        """What a waiting demand shares with others: its option, if the option alone decides whether it
        can start - no late binding, no move, no material to bring.  None: it is asked for itself."""
        return None if d.alts or d.move or d.opt.consumes else id(d.opt)

    def enqueue(self, pool: Pool, d: Demand, first: bool = False) -> None:
        """A demand joins the queue of a pool at its place.  ``first``: before
        everything that is as urgent (interrupted work goes on first)."""
        if first or not d.no:  # a late-bound demand joins several queues with one number
            n = next(self.joined) + 1
            d.no = -n if first else n
        by = self.rank(pool)
        bisect.insort(pool.queue, d, key=by)
        bisect.insort(pool.lanes.setdefault(self.lane(d), []), d, key=by)

    def dequeue(self, pool: Pool, d: Demand) -> None:
        """A demand leaves the queue of a pool: it starts, or it was bound to another pool."""
        pool.queue.remove(d)
        lane = self.lane(d)
        pool.lanes[lane].remove(d)
        if not pool.lanes[lane]:
            del pool.lanes[lane]

    def resort(self) -> None:
        """A waiting token was changed from outside (its priority, its due date): every queue is put in order again."""
        for pool in self.pools.values():
            pool.order, pool.settled = None, False

    def waiting(self, pool: Pool) -> Iterable:
        """The queue in the order it is offered: as it is kept, or as the rule orders it now."""
        self.rank(pool)
        return walk(pool.queue) if pool.order[0] is not None else self.policy.sequence(pool, list(pool.queue), self)

    def dispatch(self, pool: Pool, new: Optional[Demand] = None) -> None:
        """Offer a pool that has something free its waiting demands, in the order of the policy.

        ``new`` just arrived.  If the pool is ``settled`` - all of its queue was
        offered, and each demand waits for something that tells the pool when it
        changes - only the new one is offered: a long queue costs one try per
        arrival, not one per waiting demand."""
        if pool.free <= 0 or pool.down or not pool.queue:
            if pool.queue and not pool.down:
                self.preempt(pool)  # urgent work may interrupt running work, if a rule says so
            return
        if self.shortcuts and new is not None and pool.settled and not self.policy.holds_back:
            answer = self.try_start(new, pool)
            pool.settled = answer is False
            if answer is not True or pool.free <= 0 or not pool.queue:
                return  # otherwise something started: the pool looks at all of its queue again
        n = len(pool.queue)
        by = self.rank(pool)
        if self.shortcuts and pool.order[0] is not None and not self.hooks["may_start"]:
            quiet = self.by_lanes(pool, by)
        else:  # an extension may decide by more than the option; a rule may order by the state
            order = self.waiting(pool)
            quiet = pool.order[0] is not None or len(order) == n
            if not quiet and not self.policy.holds_back:
                raise ValueError(f"{type(self.policy).__name__}.sequence left demands out: "
                                 f"it must say holds_back = True")
            for d in order:
                if pool.free <= 0:
                    quiet = False
                    break
                answer = d.started or self.try_start(d, pool)
                if answer is not False:  # started, or it waits for what an extension knows (an arrival, a time)
                    quiet = False
                    if answer is HOLD:
                        break
        pool.settled = quiet and len(pool.queue) == n

    def by_lanes(self, pool: Pool, by: Callable) -> bool:
        """A pass over a queue that is kept in order: the same demands start as if everybody were asked
        in the order of the queue, but a lane that lacks its pools is passed over.  True: nothing started."""
        lanes, at = pool.lanes, {}  # lane -> how many of its demands were asked or passed over
        lack: dict = {}  # lane -> the claim group it lacks
        quiet, sure, free, last = True, True, pool.free, None  # sure: nothing happened since the lacks were found
        while True:
            if pool.free <= 0:
                return False
            if lack and not sure:  # a try in between may have brought a pool back or taken a unit
                back = [lane for lane, group in lack.items() if pool.free != free
                        or not all(pool.id in self.pools[p].waiters for p in group)]
                self.pass_over(pool, by, at, back, last)
                lack, sure = {lane: group for lane, group in lack.items() if lane not in back}, True
            heads = [(by(q[at.get(lane, 0)]), lane) for lane, q in lanes.items()
                     if lane not in lack and at.get(lane, 0) < len(q)]
            if not heads:  # whoever was not asked lacks the pools of its lane, and is offered when one is back
                return quiet
            last, lane = min(heads)
            i = at.get(lane, 0)
            d, self.lacking = lanes[lane][i], None
            answer = self.try_start(d, pool)
            q = lanes.get(lane, ())
            if i < len(q) and q[i] is d:  # it still waits
                at[lane] = i + 1
            if answer is not False:
                if answer is HOLD:
                    return False
                quiet = False  # after a start, what could not start may be able to (the pool has its mode now)
                self.pass_over(pool, by, at, lack, last)
                lack, sure, free = {}, True, pool.free
            elif lane is not None and self.lacking:
                lack[lane] = self.lacking  # every demand of this option lacks these pools
            else:
                sure = False  # more than an option was asked: it may have set things in motion

    @staticmethod
    def pass_over(pool: Pool, by: Callable, at: dict, lanes, last) -> None:
        """Lanes that are asked again go on behind the demand that was asked last: what
        lies before it in the queue has had its turn."""
        for lane in lanes:
            if lane in pool.lanes:
                at[lane] = max(at.get(lane, 0), bisect.bisect_right(pool.lanes[lane], last, key=by))
