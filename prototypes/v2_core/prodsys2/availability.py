"""Availability: a pool can be down.

Work that holds a pool pauses while the pool is down and resumes with its
remaining time; nothing new starts on it.  Shifts, breakdowns, line stops
and blocked conveyors are all the same thing with a different ``reason``.

Part of ``Sim`` (mixin).  Uses from the kernel: ``after``, ``go``,
``record``, ``seize``, ``free``, ``wake``, ``trip``, ``dur``, ``log``.
"""

from __future__ import annotations

from .runtime import EPS, INF, Demand, Run
from .tables import Pool
from .time import Time


class Availability:
    # -- one pool goes down / comes back ---------------------------------------
    def pause(self, run: Run) -> bool:
        if run.paused == 0:
            if run.t0 + run.remaining <= self.t + EPS:
                return False  # ends at this very moment: let it finish
            if self.t > run.t0:
                self.record(run, "interrupted")
            run.remaining -= self.t - run.t0
            run.gen += 1  # cancels the scheduled end
        run.paused += 1
        return True

    def resume(self, run: Run) -> None:
        run.paused -= 1
        if run.paused == 0:
            self.go(run)

    def set_down(self, pool: Pool, reason: str, units: int = 0) -> None:
        """All of the pool is down, or (``units``) only some of its units."""
        if units and units < pool.capacity:
            self._units_down(pool, reason, units)
            return
        first = not pool.down
        pool.down[reason] = self.t
        if first:
            for run in list(pool.runs):
                if reason in self.handover and run.origin and self.substitute(run, pool):
                    continue  # a colleague took over, the work goes on
                if self.pause(run) and reason in self.handover and run.origin and pool.id in run.origin:
                    for pid in run.origin[pool.id]:  # the first colleague who gets free takes over
                        self.pools[pid].waiters[("swap", id(run))] = (
                            lambda run=run, pool=pool: self.substitute(run, pool))

    def preempt(self, pool: Pool) -> None:
        """Urgent work takes the place of running work (rule family "preempt"): the run stops, its
        demand goes back to the head of the queue with the time that is left, and the urgent demand
        starts on what the run gave back."""
        rule = self.policy.rule("preempt", pool.id)
        if rule is None or pool.part or self.preempting:
            return
        runs = [r for r in pool.runs if r.paused == 0 and r.activity == "process" and not r.also
                and r.d.held[:1] == [pool] and not r.d.move and r.d.k == len(r.d.phases) - 1
                and not (r.d.opt.phases or r.d.opt.transfer or r.d.opt.acquire)]
        urgent = next((d for d in self.waiting(pool) if not d.started), None)
        run = rule(pool, urgent, runs, self) if runs and urgent is not None else None
        if run is None or not self.takes_over(urgent, pool, run) or not self.pause(run):
            return
        d = run.d
        for p in run.pools:  # given back without waking anybody: the urgent demand is first
            p.runs.pop(run, None)
            p.free += d.opt.units if p is pool else self.need(p, d.token)
        d.sample, d.started, d.held, d.phases, d.k, d.alts, d.waiting = run.remaining, False, [], [], 0, None, -1
        self.enqueue(pool, d, first=True)
        self.preempting = True  # one interruption at a time: what follows from it interrupts nothing
        try:
            if self.try_start(urgent, pool) is not True:
                self.try_start(d, pool)  # it could not take over after all: the work goes on
            for p in run.pools:
                self.wake(p)
        finally:
            self.preempting = False

    def takes_over(self, urgent: Demand, pool: Pool, run: Run) -> bool:
        """Could the waiting demand start on what the run gives back?  Work is interrupted only for
        a demand that needs nothing else: units of the pool, one pool of every claim group (none twice)."""
        opt = urgent.alts[pool.id] if urgent.alts else urgent.opt
        if (opt.phases or opt.acquire or opt.atomic or opt.mode not in (None, pool.mode)
                or (opt.consumes and not urgent.staged) or opt.units > pool.free + run.d.opt.units):
            return False
        took: dict = {}
        for group in opt.claims[1:]:
            for p in map(self.pools.__getitem__, group):
                back = self.need(p, run.d.token) if p in run.pools and p is not pool else 0
                if not p.down and p.free + back - took.get(p.id, 0) >= self.need(p, urgent.token):
                    took[p.id] = took.get(p.id, 0) + self.need(p, urgent.token)
                    break
            else:  # asked again when one of them is back
                for pid in group:
                    self.pools[pid].waiters[pool.id] = lambda: self.dispatch(pool)
                return False
        return True

    def _units_down(self, pool: Pool, reason: str, units: int) -> None:
        take = int(min(units, pool.free))
        parked = []
        if take < units:  # the missing units are in use: their work is interrupted
            # the work that started last stops (of several that started together: the last one)
            parked = sorted((r for r in reversed(pool.runs) if r.paused == 0), key=lambda r: -r.t0)[: units - take]
            if any(r.t0 + r.remaining <= self.t + EPS for r in parked):
                self.after(0.0, self.set_down, pool, reason, units)  # a unit gets free right now: after that
                return
            for r in parked:
                self.pause(r)
        pool.free -= take
        pool.settled = False  # with fewer units, what waited may now hold the pool
        pool.part[reason] = [self.t, units, take, parked]

    def set_up(self, pool: Pool, reason: str) -> None:
        if reason in pool.part:
            t0, units, take, parked = pool.part.pop(reason)
            self.log.append((t0, self.t, "down", reason, pool.at or "", "", "", None, (pool.id,), units, reason))
            for run in parked:
                self.resume(run)
            if take:
                self.free(pool, take)
            return
        t0 = pool.down.pop(reason)
        self.log.append((t0, self.t, "down", reason, pool.at or "", "", "", None, (pool.id,), 0, reason))
        if reason in self.cold:
            pool.mode = None  # needs its setup again (warm-up)
        if not pool.down:
            for run in list(pool.runs):
                self.resume(run)
            self.wake(pool)

    def unpark(self, pool: Pool, n: float) -> float:
        """Freed units of a pool with units out go to interrupted work first.
        Returns the units that are left."""
        for rec in pool.part.values():
            while rec[3] and n >= 1:
                run = rec[3].pop()
                rec[2] += 1
                n -= 1
                self.resume(run)
        return n

    # -- handover: a colleague of the same claim group takes over ------------------
    def substitute(self, run: Run, pool: Pool) -> bool:
        """Another pool of the same claim group takes the place of ``pool`` in a run."""
        if run not in pool.runs or not pool.down:
            return False
        group = (run.origin or {}).get(pool.id)
        new = next((p for p in map(self.pools.__getitem__, group or ())
                    if p is not pool and p.free >= 1 and not p.down), None)
        if new is None:
            return False
        running = pool in run.pools and run.paused == 0
        if running:
            if run.t0 + run.remaining <= self.t + EPS:
                return True
            if self.t > run.t0:
                self.record(run, "handover")
            run.remaining -= self.t - run.t0
            run.gen += 1
        else:
            run.paused -= 1
        site = run.site or run.d.site
        if new.speed > 0 and new.at != site:
            run.remaining += self.trip(new, new.at, site)
            new.at = site
        self.seize(new)
        pool.runs.pop(run, None)
        new.runs[run] = None
        run.pools[run.pools.index(pool)] = new
        run.ids = tuple(p.id for p in run.pools)
        run.origin[new.id] = run.origin.pop(pool.id)
        run.swap(pool, new)
        if run.paused == 0:
            self.go(run)
        self.free(pool)
        return True

    # -- where the reasons come from ---------------------------------------------
    def shifts(self, pool_ids, on, period: float = 1440.0, reason: str = "off_shift",
               units: int = 0) -> None:
        """The pools work in the ``on`` windows of every period.  With ``units``
        only that many units leave outside the windows (a smaller night crew)."""
        on = sorted(on)
        now = self.t  # 0, or the time of the state the run starts from
        first = (now // period) * period

        def schedule(base: float) -> None:
            for pid in pool_ids:
                pool = self.pools[pid]
                for start, end in on:
                    if base + start > now + EPS:
                        self.after(base + start - self.t, self.set_up, pool, reason)
                    if base + end > now + EPS:
                        self.after(base + end - self.t, self.set_down, pool, reason, units)
            self.after(base + period - self.t, schedule, base + period)

        for pid in pool_ids:
            if not units:
                self.pools[pid].calendar = (period, on)
            if not any(start - EPS <= now - first < end - EPS for start, end in on):
                self.set_down(self.pools[pid], reason, units)
        schedule(first)

    def breakdowns(self, pool_id: str, ttf: Time, ttr: Time, reason: str = "breakdown",
                   units: int = 0, cold: bool = False, down_for: float | None = None) -> None:
        """Failures of a pool (``units``: of that many of its units).  ``cold``:
        the pool has lost its setup when it comes back.  ``down_for``: it is
        down right now and comes back after that time (a run that starts from a state)."""
        pool = self.pools[pool_id]
        if cold:
            self.cold.add(reason)

        def fail(ttr_left: float | None = None) -> None:
            self.set_down(pool, reason, units)
            repair_in = self.dur(ttr) if ttr_left is None else ttr_left
            self.back[(pool_id, reason)] = self.t + repair_in
            self.after(repair_in, repair)

        def repair() -> None:
            self.set_up(pool, reason)
            self.after(self.dur(ttf), fail)

        if down_for is None:
            self.after(self.dur(ttf), fail)
        else:
            fail(down_for)

    def shift_end(self, pool: Pool) -> float:
        if pool.calendar is None:
            return INF
        period, on = pool.calendar
        base = (self.t // period) * period
        for _start, end in on:
            if base + end > self.t:
                return base + end
        return base + period + on[0][1]
