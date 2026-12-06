"""Batch: tokens that wait for the same row are worked together.

Switched on by ``Option.batch = (min, max[, "order" | ""[, patience]])``: an
oven that takes up to 96 pieces, a tray of 34 that is only started when it
is full, lots that must not mix orders.  The first token that starts takes
up to ``max - 1`` further waiting ones along; nothing starts before ``min``
are there - unless the oldest of them has asked for the op ``patience`` ago.  They share the run (one duration, one unit of the primary pool) and
go on separately afterwards.

The duration is that of the leading token (``Time.mean`` = per batch).
Riders bring no material and keep no pools: use it for rows without
``consumes`` / ``acquire``.
"""

from __future__ import annotations

from ..runtime import EPS, WAIT
from . import Extension, register


@register
class Batch(Extension):
    name = "batch"
    about = "batch: tokens that wait for the same row are worked together (oven, tray)"
    columns = {"Option": ("batch",)}

    def __init__(self) -> None:
        super().__init__()
        self.wake: dict = {}  # pool -> when the patience of its oldest demand ends

    @classmethod
    def check(cls, c) -> None:
        for o in c.m.options:
            if not o.batch:
                continue
            w, b = c.name(o), o.batch
            if not (2 <= len(b) <= 4 and 1 <= b[0] <= b[1]):
                c.error(w, f"batch {b!r}: expected (min, max[, 'order' or ''[, patience]]) with 1 <= min <= max")
            elif (len(b) > 2 and b[2] not in ("", "order")) or (len(b) > 3 and b[3] < 0):
                c.error(w, f"batch {b!r}: the third value is 'order' or '', the patience is not negative")
            else:
                if c.primary(o) is None:
                    c.error(w, "batch needs a primary pool (the oven, the tray place)")
                if b[0] > 1 and not (len(b) > 3 and b[3]):
                    c.warn(w, f"a batch starts only with {b[0]} tokens and has no patience: "
                              f"the last tokens of a run wait for ever")
                if o.consumes or o.acquire or o.transfer:
                    c.error(w, "batch together with consumes / acquire / transfer is not tested: only the "
                               "leading token would bring material and keep pools")

    def mates(self, d, opt, primary) -> list:
        """Demands that wait at the pool for the same row (and the same order)."""
        pure = len(opt.batch) > 2 and opt.batch[2] == "order"
        return sorted((e for e in primary.queue
                       if e is not d and not e.started and not e.move
                       and (e.alts[primary.id] if e.alts else e.opt) is opt
                       and (not pure or e.token.order == d.token.order)), key=lambda e: e.no)  # as they came

    def may_start(self, d, opt, primary):
        if not opt.batch or d.move:
            return None
        mates = self.mates(d, opt, primary)
        if 1 + len(mates) >= opt.batch[0]:
            return None
        patience = opt.batch[3] if len(opt.batch) > 3 else 0
        if patience:
            sim = self.sim
            due = min(e.t for e in [d, *mates]) + patience
            if sim.t >= due - EPS:
                return None  # waited long enough: the batch starts as it is
            if self.wake.get(primary.id) != due:
                self.wake[primary.id] = due
                sim.after(due - sim.t, sim.dispatch, primary)
        return WAIT  # the batch is not full enough yet

    def why(self, d, opt, primary):
        if opt.batch and not d.move:
            have = 1 + len(self.mates(d, opt, primary))
            if have < opt.batch[0]:
                return f"the batch on {primary.id} has {have} of at least {opt.batch[0]} tokens"
        return None

    def started(self, d, opt, primary, picked) -> bool:
        if not opt.batch or d.move:
            return False
        sim = self.sim
        riders = self.mates(d, opt, primary)[: opt.batch[1] - 1]
        for e in riders:
            e.started, e.n = True, e.token.qty
            if e.alts:
                for pid in e.alts:
                    sim.dequeue(sim.pools[pid], e)
                e.opt, e.alts = opt, None
            else:
                sim.dequeue(primary, e)
            if opt.site == "primary":
                sim.drop_slot(e.token)
            sim.policy.started(primary, e, sim)
        d.also = tuple(riders)
        return False

    def phase_done(self, d, activity) -> bool:
        if d.also and not d.move and d.k == len(d.phases) - 1:
            riders, d.also = d.also, ()
            for e in riders:  # the riders are done with the op; the leader follows
                self.sim.used(d.held[0], e.n)
                self.sim.complete(e)
        return False
