"""Tour: a mover with a load capacity takes several tokens on one trip.

Switched on by ``Pool.load`` (e.g. ``{"pallets": 33}``; "tokens" counts
tokens, "qty" pieces).  When the mover takes a move, three rules decide:

  bundle   which further waiting moves ride along
  depart   may the mover leave with this load now, or does it wait for more?
  stops    in which order the places are visited

Every leg is logged with info "tour {mover}#{n}".

Timetable: a mover with ``Pool.departs = (period[, offset])`` starts a tour
only at these times and takes what has gathered until then (a milk run).

Time windows: a token with ``window = (earliest, latest)`` is not unloaded
before ``earliest`` (the mover waits at the ramp); a delivery after
``latest`` is logged as ("late", ...) with the delay as qty.
"""

from __future__ import annotations

import math

from ..runtime import EPS, HOLD, INF, WAIT
from . import Extension, register


def units(token, key: str) -> float:
    """What a token takes of a load capacity: "tokens" counts 1, "qty" its
    pieces, any other key its size times its pieces."""
    if key == "tokens":
        return 1
    if key == "qty":
        return token.qty
    return (token.size or {}).get(key, 0.0) * token.qty


# -- the rules of a tour ---------------------------------------------------------------
def _nearest_first(places: set, pos: str, sim) -> list:
    out, left = [], set(places)
    while left:
        pos = min(left, key=lambda p: (sim.dist(pos, p), p))
        left.remove(pos)
        out.append(pos)
    return out


def _nearest(pool, riders, sim) -> list:
    """the nearest pick-up first, then the nearest drop"""
    picks = _nearest_first({e.site for e in riders}, pool.at, sim)
    return picks + _nearest_first({e.target for e in riders}, picks[-1] if picks else pool.at, sim)


def _closing_first(pool, riders, sim) -> list:
    """pick up nearest first; deliver where a time window closes first, places without a window after them"""
    picks = _nearest_first({e.site for e in riders}, pool.at, sim)
    closes: dict = {}
    for e in riders:
        if e.token.window:
            closes[e.target] = min(closes.get(e.target, INF), e.token.window[1])
    timed = sorted(closes, key=lambda p: (closes[p], p))
    free = {e.target for e in riders} - set(timed)
    return picks + timed + _nearest_first(free, (timed or picks)[-1], sim)


def _same_origin(pool, d, waiting, sim) -> list:
    """everything that waits at the same place, as far as it fits"""
    return [e for e in waiting if e.site == d.site]


def _same_order(pool, d, waiting, sim) -> list:
    """same way and same order: a tray holds one order"""
    return [e for e in waiting if e.site == d.site and e.target == d.target and e.token.order == d.token.order]


def _alone(pool, d, waiting, sim) -> list:
    """nothing rides along"""
    return []


def _at_once(pool, riders, sim) -> float:
    """leave as soon as there is something to carry"""
    return 0.0


def _min_load(pool, riders, sim, unit: str = "tokens", min: float = 1, patience: float = 0.0) -> float:
    """leave with at least ``min`` of ``unit`` on board - or when the oldest move has waited ``patience``"""
    if sum(units(e.token, unit) for e in riders) >= min - EPS:
        return 0.0
    return sorted(e.t for e in riders)[0] + patience if patience else INF


@register
class Tour(Extension):
    name = "tour"
    about = "tour: a mover with a load capacity takes several tokens on one trip"
    columns = {"Pool": ("load", "departs"), "Token": ("window",)}
    activities = {"waiting": "the mover is too early for a delivery window",
                  "late": "a delivery after its window; from the end of the window to the delivery"}
    rules = {
        # (mover, first move, waiting moves, sim) -> the waiting moves that may ride along
        "bundle": {"same_origin": _same_origin, "same_order": _same_order, "none": _alone},
        # (mover, moves on board, sim) -> the time from which the mover may leave (INF: not with this load)
        "depart": {"at_once": _at_once, "min_load": _min_load},
        # (mover, moves on board, sim) -> the places in the order they are visited
        "stops": {"nearest": _nearest, "closing_window": _closing_first},
    }

    def __init__(self) -> None:
        super().__init__()
        self.count = 0
        self.late: list[tuple] = []  # (token, place, minutes late)
        self.wake: dict = {}  # mover -> the next time it is asked again

    @classmethod
    def wanted(cls, pools, options, settings=None) -> bool:
        return any(p.load for p in pools)

    @classmethod
    def check(cls, c) -> None:
        m = c.m
        for p in m.pools:
            w = f"pool {p.id}"
            if p.departs and not (p.load and 1 <= len(p.departs) <= 2 and p.departs[0] > 0):
                c.error(w, f"departs {p.departs!r}: expected (period[, offset]) on a mover with a load capacity")
            if p.load:
                if p.speed <= 0:
                    c.error(w, "has a load capacity but no speed: only movable pools drive tours")
                if any(v <= 0 for v in p.load.values()):
                    c.error(w, f"load capacity {p.load} must be positive")
        for o in m.orders:
            if o.window and o.window[0] > o.window[1]:
                c.error(f"order {o.id}", "the delivery window closes before it opens")
        movers = [p for p in (c.primary(o) for o in m.options if c.is_move(o.op)) if p is not None]
        trucks = [p for p in movers if p.load]
        if trucks and all(p.load for p in movers):
            for p in m.products.values():
                if not (p.route or p.graph):
                    continue
                if not any(all((p.size or {}).get(k, 0) * p.qty <= v for k, v in t.load.items()) for t in trucks):
                    c.error(f"product {p.type}", "is larger than the load capacity of every mover")
                if not any(k in (p.size or {}) for t in trucks for k in t.load):
                    c.warn(f"product {p.type}", "has none of the sizes the movers count: any number fits on one tour")

    def ask_again(self, pool, due: float) -> None:
        if self.wake.get(pool.id) != due:
            self.wake[pool.id] = due
            self.sim.after(due - self.sim.t, self.sim.dispatch, pool)

    def may_start(self, d, opt, primary):
        if not (d.move and primary.load):
            return None
        sim = self.sim
        if primary.departs:
            period, offset = primary.departs[0], (primary.departs[1] if len(primary.departs) > 1 else 0.0)
            due = offset + math.ceil((sim.t - offset - EPS) / period) * period
            if due > sim.t + EPS:
                self.ask_again(primary, due)
                return HOLD  # the mover waits for its departure time
        depart = self.rule("depart", primary.id)
        if depart is not _at_once:
            due = depart(primary, self.riders(d, primary), sim)
            if due > sim.t + EPS:
                if due < INF:
                    self.ask_again(primary, due)
                return WAIT  # not with this load: the mover may take another one
        return None

    def why(self, d, opt, primary):
        if not (d.move and primary.load):
            return None
        if self.wake.get(primary.id, 0.0) > self.sim.t + EPS and primary.departs:
            return f"{primary.id} leaves at {self.wake[primary.id]:g}, by its timetable"
        depart = self.rule("depart", primary.id)
        if depart is not _at_once and depart(primary, self.riders(d, primary), self.sim) > self.sim.t + EPS:
            return f"{primary.id} does not leave with this load yet (rule depart)"
        return None

    def riders(self, d, truck) -> list:
        """The move and what would ride along with it, as far as it fits."""
        size = lambda e: {k: units(e.token, k) for k in truck.load}
        on, out = size(d), [d]
        waiting = sorted((e for e in truck.queue if e is not d and e.target is not None and not e.started),
                         key=lambda e: e.no)  # as they came
        for e in self.rule("bundle", truck.id)(truck, d, waiting, self.sim):
            s = size(e)
            if e.started or any(on[k] + s[k] > truck.load[k] + 1e-9 for k in on):
                continue
            for k in on:
                on[k] += s[k]
            out.append(e)
        return out

    def started(self, d, opt, primary, picked) -> bool:
        if d.move and primary.load:
            self.tour(d, primary, picked)
            return True
        return False

    def tour(self, d, truck, helpers: list) -> None:
        sim = self.sim
        riders = [d]
        for e in self.riders(d, truck)[1:]:
            if e.slot and e.target in sim.slots:  # its place at the target, as for every move
                pool = sim.pools[sim.slots[e.target]]
                n = sim.need(pool, e.token)
                if pool.down or pool.free < n:
                    continue
                sim.seize(pool, n)
                e.new_slot, e.slot_n = pool, n
            e.started, e.opt, e.n = True, e.alts[truck.id], e.token.qty
            for pid in e.alts:
                sim.dequeue(sim.pools[pid], e)
            riders.append(e)
            sim.policy.started(truck, e, sim)
        self.count += 1
        tag = f"tour {truck.id}#{self.count}"
        stops = self.rule("stops", truck.id)(truck, riders, sim)
        todo, loaded, i = list(riders), [], [0]

        def leg() -> None:
            if i[0] == len(stops):
                for p in helpers:
                    sim.free(p, sim.need(p, d.token))
                sim.free(truck)
                return
            place = stops[i[0]]
            i[0] += 1

            def there() -> None:
                truck.at = place
                drop = [e for e in loaded if e.target == place]
                opens = max((e.token.window[0] for e in drop if e.token.window), default=0.0)
                if opens > sim.t + 1e-9:  # too early: the mover waits for the window
                    sim.start_run(drop[0], "waiting", [truck], opens - sim.t, lambda: unload(drop), tag,
                                  also=tuple(drop[1:]), site=place)
                else:
                    unload(drop)

            def unload(drop: list) -> None:
                def done() -> None:
                    for e in drop:
                        loaded.remove(e)
                        e.token.at = place
                        e.token.slot, e.token.slot_n = e.new_slot, e.slot_n
                        w = e.token.window
                        if w and sim.t > w[1] + 1e-9:
                            self.late.append((e.token.id, place, sim.t - w[1]))
                            sim.log.append((w[1], sim.t, "late", e.opt.op, place, e.token.id, e.token.type,
                                            e.token.order, (truck.id,), 0, tag))
                    for e in [e for e in todo if e.site == place]:
                        todo.remove(e)
                        sim.drop_slot(e.token)
                        loaded.append(e)
                    for e in drop:
                        e.then()
                    leg()

                handling = sum(sim.dur(e.opt.duration, e.token.qty) for e in drop)
                if handling > 0:
                    sim.start_run(drop[0], "move", [truck], handling, done, tag, also=tuple(drop[1:]),
                                  site=place)
                else:
                    done()

            dt = sim.trip(truck, truck.at, place)
            if dt > 0 and loaded:
                sim.start_run(loaded[0], "move", [truck], dt, there, tag, also=tuple(loaded[1:]), site=place)
            elif dt > 0:
                sim.start_run(d, "travel", [truck], dt, there, tag, site=place)
            else:
                there()

        leg()
