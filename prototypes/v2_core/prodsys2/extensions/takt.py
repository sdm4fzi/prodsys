"""Paced line: the phases of a row are stations, all stations index together.

Switched on by ``Option.takt``.  A token enters the first station when the
line indexes; every takt all tokens move one station on.  If a station is
not done at the tick (or the line cannot hand over its last token), the
whole line stops: logged as ("down", "line_stop", ..., info = cause).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..runtime import EPS, HOLD
from ..time import Time
from . import Extension, register


@dataclass(slots=True, eq=False)
class Line:
    takt: float
    on: list = field(default_factory=list)  # demands on the line
    tick: Optional[float] = None  # next index
    open: bool = False  # the first station may be entered now
    stop: Optional[float] = None  # since when the line waits for a station
    cause: str = ""


@register
class Takt(Extension):
    name = "takt"
    about = "paced line: the phases of a row are stations that index together"
    columns = {"Option": ("takt",)}
    activities = {"line_stop": "reason of a down row: the line waits for a station (info) or cannot hand over"}

    def __init__(self) -> None:
        super().__init__()
        self.lines: dict[str, Line] = {}  # primary pool -> its line

    @classmethod
    def check(cls, c) -> None:
        for o in c.m.options:
            if not o.takt:
                continue
            w, primary = c.name(o), c.primary(o)
            if not o.phases:
                c.error(w, "takt without phases: the phases are the stations of the line")
            if primary is None:
                c.error(w, "takt needs a primary pool (the line)")
            elif primary.capacity < len(o.phases):
                c.error(w, f"the line {primary.id} has {primary.capacity} places for {len(o.phases)} stations: "
                           f"capacity must be at least the number of stations")
            for a, _, t in o.phases:
                if isinstance(t, Time) and t.expected() > o.takt + 1e-9:
                    c.warn(w, f"station {a} takes {t.expected():g} on average, the takt is {o.takt:g}: "
                              f"the line stops at every index")
            if o.transfer or o.pull or o.atomic:
                c.error(w, "takt together with transfer / pull / atomic is not tested: a station of a paced "
                           "line works whole tokens, bound early, and may be interrupted")

    def may_start(self, d, opt, primary):
        if opt.takt and not d.move:  # a paced line is entered when it indexes
            line = self.lines.get(primary.id)
            if line is None:
                line = self.lines[primary.id] = Line(opt.takt)
            if line.on and not line.open:
                return HOLD
        return None

    def why(self, d, opt, primary):
        line = self.lines.get(primary.id) if opt.takt and not d.move else None
        if line and line.on and not line.open:
            return f"the line {primary.id} takes the next token when it indexes"
        return None

    def started(self, d, opt, primary, picked) -> bool:
        if opt.takt and not d.move:
            line = self.lines[primary.id]
            line.on.append(d)
            line.open = False
            if line.tick is None:
                line.tick = self.sim.t + line.takt
                self.sim.after(line.takt, self.index, primary)
        return False

    def phase_done(self, d, activity) -> bool:
        if d.opt.takt and not d.move and activity != "setup":
            d.ready = True  # the station is done: wait for the line to index
            self.index(d.held[0])
            return True
        return False

    def index(self, pool) -> None:
        sim, line = self.sim, self.lines[pool.id]
        if line.tick is None or sim.t < line.tick - EPS:
            return
        if pool.down:
            pool.waiters[("line", pool.id)] = lambda: self.index(pool)
            return
        late = [d for d in line.on if not d.ready]
        cause = late[0].phases[late[0].k][0] if late else ""
        last = [d for d in line.on if d.k == len(d.phases) - 1]
        out = sim.out_slots.get(last[0].site) if last and not late else None
        if out is not None:
            o = sim.pools[out]
            if o.down or o.free < sim.need(o, last[0].token):
                o.waiters[("line", pool.id)] = lambda: self.index(pool)
                cause = "blocked"
        if cause:  # line stop: one station is not done, or the line cannot hand over
            if line.stop is None:
                line.stop, line.cause = sim.t, cause
            return
        if line.stop is not None:
            if sim.t > line.stop:
                sim.log.append((line.stop, sim.t, "down", "line_stop", pool.at or "", "", "", None,
                                (pool.id,), 0, line.cause))
            line.stop = None
        line.tick = None
        for d in list(line.on):
            d.ready = False
            d.k += 1
            if d.k == len(d.phases):
                line.on.remove(d)
                sim.complete(d)
            else:
                sim.phase(d, None)
        line.open = True
        sim.dispatch(pool)
        line.open = False
        if line.on and line.tick is None:
            line.tick = sim.t + line.takt
            sim.after(line.takt, self.index, pool)
