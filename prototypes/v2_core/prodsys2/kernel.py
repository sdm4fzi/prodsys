"""The kernel: tables in, log out.  One firing rule.

Rule: a demand (token x option) starts when the token is at the site and
every claim group has a free, available pool.  Everything else is derived:

  token not at the site            -> a "move" demand (same rule, mover pools)
  claimed movable pool elsewhere   -> it travels to the site first
  pool in the wrong mode           -> setup first (own claims, e.g. a setter)
  target place has buffer slots    -> a slot is one more claim of the move
  station has an output buffer     -> the station stays held until a slot is free

The kernel knows no machines, workers, lots, schedules or manufacturing
principles.  Those are rows in the tables and the answers of the policy.

How to read this file (top to bottom is the life of a demand):

  engine        event heap, durations, chances
  pools         seize / free / wake
  runs          one activity in progress, written to the log when it ends
  token life    demand -> arrive -> finish
  move          the derived move
  the rule      try_start -> phase -> complete -> step

Beside it (mixins of ``Sim``, one topic each):

  availability.py   down / up, shifts, breakdowns, handover
  material.py       consumed material, transfer lots, scrap, reorder point
  routing.py        next op of a token: sequence or precedence graph
  arrivals.py       release, sources, service by use
  queues.py         the queue of a pool: its order, and what is offered when (dispatch)

Everything that is more than the rule (paced line, conveyor, tour, batch,
paths with traffic, ...) is an extension: see ``extensions/__init__.py`` for
the closed list of questions the kernel asks them.
"""

from __future__ import annotations

import heapq
import math
import random
from collections import defaultdict
from typing import Callable, Optional

from .arrivals import Arrivals
from .availability import Availability
from .extensions import HOOKS, Extension, needed
from .layout import Layout
from .material import Material
from .policy import Policy
from .queues import Queues
from .routing import Routing
from .runtime import EPS, HOLD, WAIT, Count, Demand, Log, Run
from .tables import Option, Pool, Setup, Token
from .time import Time


class Sim(Availability, Material, Routing, Arrivals, Queues):
    def __init__(self, pools, options, places, setups=None, slots=None, out_slots=None,
                 links=(), policy=None, seed=0, deterministic=False, regions=None,
                 handover=("off_shift",), extensions=None, distances=None, metric="manhattan", ext=None):
        # -- the tables --
        self.pools: dict[str, Pool] = {p.id: p for p in pools}
        self.elig: dict[str, list[Option]] = defaultdict(list)  # op -> its rows
        for o in options:
            self.elig[o.op].append(o)
        self.setups: dict[tuple, Setup] = setups or {}  # (pool, from, to); (pool, None, None) = any
        self.slots: dict[str, str] = slots or {}  # place -> pool of its input / buffer slots
        self.out_slots: dict[str, str] = out_slots or {}  # place -> pool of its output slots
        self.layout = Layout(places, links, regions, distances, metric)
        self.places = places
        self.dist = self.layout.dist
        self.policy = policy or Policy()
        # -- how to run --
        self.deterministic = deterministic  # every duration at its expected value
        self.rng = random.Random(seed)
        self.det: dict[int, float] = defaultdict(float)  # deterministic runs: carried shares of chances
        self.handover = set(handover)  # reasons at which a colleague of the same group takes over
        self.cold: set = set()  # reasons after which a pool has lost its setup
        self.back: dict[tuple, float] = {}  # (pool, reason) -> when it comes back, where that is known
        # -- state --
        self.t = 0.0
        self.heap: list = []
        self.n = Count()  # tie-break of the heap: first scheduled, first fired
        self.ids = Count()
        self.fired = 0
        self.open = 0  # released tokens that have not finished their route
        self.tokens: dict[str, Token] = {}  # ... and which they are
        self.backlog: list[Token] = []  # orders that release control holds back
        self.joined = Count()  # demands that joined a queue: first come, first served
        self.lacking = None  # claim group the last try lacked, if any token would lack it (queues.py)
        self.preempting = False  # running work is being interrupted (availability.py)
        self.admit_at: set = set()  # times at which it is asked again
        self.stock: dict[str, list[Token]] = defaultdict(list)  # finished tokens by type
        self.stock_waiters: dict[str, dict] = defaultdict(dict)
        self.finished: dict[str, int] = defaultdict(int)
        self.scrapped: dict[str, float] = defaultdict(float)
        self.reorders: dict[str, list] = {}
        self.triggers: dict[str, Callable] = {}  # pool -> check after each use (service by use)
        self.log: list[tuple] = []  # see runtime.LOG_COLUMNS
        # -- extensions: only those the tables or the settings ask for --
        self.settings: dict = ext or {}  # extension name -> its settings
        self.extensions: dict[str, Extension] = {}
        self.hooks: dict[str, list] = {h: [] for h in HOOKS}
        for e in (needed(pools, options, self.settings) if extensions is None else extensions):
            self.use(e)

    def use(self, ext: Extension) -> None:
        """Plug in a flow logic.  Only the hooks it overrides are called."""
        ext.attach(self)
        self.extensions[ext.name] = ext
        for h in HOOKS:
            if getattr(type(ext), h) is not getattr(Extension, h):
                self.hooks[h].append(getattr(ext, h))
        if self.hooks["happened"] and type(self.log) is list:
            self.log = Log(self.log, self.hooks["happened"])  # every row is told as it is written

    # -- engine ------------------------------------------------------------------
    def after(self, delay: float, fn: Callable, *args) -> None:
        heapq.heappush(self.heap, (self.t + max(delay, 0.0), next(self.n), fn, args))

    def run(self, until: Optional[float] = None, limit: float = 1e7) -> None:
        """Run to ``until``, or (default) until every released token is done."""
        heap = self.heap
        end = limit if until is None else until
        while heap and heap[0][0] <= end and (until is not None or self.open > 0):
            self.t, _, fn, args = heapq.heappop(heap)
            self.fired += 1
            fn(*args)
        if until is not None:
            self.t = until

    def dur(self, time, n: float = 1) -> float:
        if isinstance(time, Time):
            return time.expected(n) if self.deterministic else time.draw(self.rng, n)
        return float(time)

    def chance(self, p: float, key: int) -> bool:
        """An event of probability ``p``; deterministic runs hit every 1/p-th time."""
        if not self.deterministic:
            return self.rng.random() < p
        self.det[key] += p
        if self.det[key] >= 1.0 - EPS:
            self.det[key] -= 1.0
            return True
        return False

    def bad(self, n: float, p: float, key: int) -> float:
        """Scrapped pieces out of ``n``."""
        if n <= 1:
            return 1 if self.chance(p, key) else 0
        if self.deterministic:
            self.det[key] += n * p
            out = math.floor(self.det[key] + EPS)
            self.det[key] -= out
            return out
        if n > 200:  # normal approximation of the binomial
            return min(n, max(0, round(self.rng.gauss(n * p, math.sqrt(n * p * (1 - p))))))
        return sum(self.rng.random() < p for _ in range(int(n)))

    # -- pools -------------------------------------------------------------------
    def need(self, pool: Pool, token: Optional[Token]) -> float:
        """Units of ``pool`` one claim of ``token`` takes."""
        if pool.unit is None or token is None:
            return 1
        if pool.unit == "qty":
            return token.qty
        return (token.size or {}).get(pool.unit, 0.0) * token.qty

    def trip(self, pool: Pool, a: str, b: str) -> float:
        if a == b or pool.speed <= 0:
            return 0.0
        legs = self.path(pool, a, b)
        return self.dist(a, b) / pool.speed + pool.reaction if legs is None else sum(m for _, m, _ in legs)

    def path(self, pool: Pool, a: str, b: str) -> Optional[list]:
        """The way of a mover as legs [(place, minutes, pool to hold or None), ...],
        if an extension knows one; None: straight, by the distance."""
        for path in self.hooks["path"]:
            legs = path(pool, a, b)
            if legs is not None:
                return legs
        return None

    def load(self, opt: Option) -> float:
        """Work in front of an option: used by the default routing policy."""
        if opt.claims:
            p = self.pools[opt.claims[0][0]]
            return len(p.queue) + p.inbound + p.capacity - p.free
        if opt.acquire:
            p = self.pools[opt.acquire[0]]
            return (p.capacity - p.free + len(p.waiters)) / p.capacity
        slot = self.slots.get(opt.site)
        return -self.pools[slot].free if slot else 0.0

    def seize(self, pool: Pool, n: float = 1) -> None:
        pool.free -= n
        pool.taken, pool.settled = pool.taken + 1, False  # with fewer units, what waited may now hold the pool
        used = pool.capacity - pool.free
        if used > pool.peak:
            pool.peak = used

    def free(self, pool: Pool, n: float = 1) -> None:
        if pool.part:  # a unit that is out still holds interrupted work: it takes the freed unit
            n = self.unpark(pool, n)
            if n <= 0:
                return
        pool.free += n
        self.wake(pool)

    def wake(self, pool: Pool) -> None:
        self.dispatch(pool)  # own queue first (e.g. its maintenance), then whoever waits for it
        waiters, pool.waiters = pool.waiters, {}
        for cb in waiters.values():
            cb()

    def used(self, pool: Pool, pieces: float) -> None:
        pool.uses += pieces
        trigger = self.triggers.get(pool.id)
        if trigger:
            trigger(pool)

    def drop_slot(self, token: Token) -> None:
        if token.slot is not None:
            slot, token.slot = token.slot, None
            self.free(slot, token.slot_n)

    def give_back(self, token: Token) -> None:
        """Pools the token kept across ops (WIP limit, bay, cell)."""
        for p in token.holds:
            self.free(p, token.held_n.get(p.id, 1))
        token.holds = []

    # -- runs --------------------------------------------------------------------
    def start_run(self, d: Demand, activity: str, pools: list, duration: float, done: Callable,
                  info: str = "", also: tuple = (), site: Optional[str] = None,
                  origin: Optional[dict] = None, swap: Optional[Callable] = None) -> None:
        run = Run(d, activity, pools, tuple(p.id for p in pools), duration, done, info,
                  also=also, site=site, origin=origin, swap=swap)
        for p in pools:
            p.runs[run] = None
        run.paused = sum(1 for p in pools if p.down)
        if run.paused == 0:
            self.go(run)

    def go(self, run: Run) -> None:
        run.t0 = self.t
        run.gen += 1
        self.after(run.remaining, self.end_run, run, run.gen)

    def end_run(self, run: Run, gen: int) -> None:
        if gen != run.gen:
            return  # interrupted meanwhile
        self.record(run, run.info)
        for p in run.pools:
            p.runs.pop(run, None)
        run.done()
        if self.triggers:
            for p in run.pools:
                trigger = self.triggers.get(p.id)
                if trigger:
                    trigger(p)

    def record(self, run: Run, info: str) -> None:
        idle = run.activity in ("travel", "waiting", "blocked")
        for d in (run.d, *run.also):
            tok = d.token
            self.log.append((run.t0, self.t, run.activity, d.opt.op, run.site or d.target or d.site,
                             tok.id, tok.type, tok.order, run.ids, 0 if idle else d.n or tok.qty, info))
        if self.triggers:
            for p in run.pools:
                p.worked += self.t - run.t0

    def note(self, t0: float, activity: str, d: Demand, pools: list) -> None:
        """An interval without a run: the demand waited or was blocked."""
        if self.t > t0:
            tok = d.token
            self.log.append((t0, self.t, activity, d.opt.op, d.site, tok.id, tok.type, tok.order,
                             tuple(p.id for p in pools), 0, ""))

    def drive(self, d: Demand, activity: str, pools: list, mover: Pool, legs: list, done: Callable,
              **run) -> None:
        """Run the legs of a path one after the other.  Each leg is a row of the
        log at the place it ends.  A leg that names a pool (a stretch of aisle)
        holds it for the leg; the mover waits where it stands until it is free,
        and holds nothing meanwhile - so two movers cannot block each other."""
        todo, held, n = list(legs), [None], len(legs)

        def go(since: Optional[float] = None) -> None:
            want = self.pools[todo[0][2]] if todo and todo[0][2] else None
            if want is not held[0]:
                if held[0] is not None:
                    stretch, held[0] = held[0], None
                    self.free(stretch)
                if want is not None:
                    if want.down or want.free <= 0:
                        t0 = self.t if since is None else since
                        want.waiters[("drive", id(d))] = lambda: go(t0)
                        return
                    self.seize(want)
                    held[0] = want
                    if since is not None and self.t > since:
                        tok = d.token
                        self.log.append((since, self.t, "waiting", d.opt.op, mover.at, tok.id, tok.type,
                                         tok.order, (mover.id,), 0, f"for {want.id}"))
            if not todo:
                done()
                return
            place, minutes, _ = todo.pop(0)

            def there() -> None:
                mover.at = place
                go()

            self.start_run(d, activity, pools + ([held[0]] if held[0] else []), minutes, there,
                           f"{mover.at}>{place} {n - len(todo)}/{n}", site=place, **run)

        go()

    # -- token life ----------------------------------------------------------------
    def site_of(self, token: Token, opt: Option) -> str:
        if opt.site == "token":
            return token.at
        if opt.site == "primary":
            return self.pools[opt.claims[0][0]].at
        return opt.site

    def demand(self, token: Token, opt: Option, node: Optional[str] = None,
               alts: Optional[dict] = None) -> None:
        d = Demand(token, opt, self.site_of(token, opt), node=node, t=self.t)
        if alts:  # late binding: waits at every pool that could do it, the first free one takes it
            d.arrived, d.alts = True, alts
            for pid in alts:
                self.enqueue(self.pools[pid], d)
            for pid in alts:
                if not d.started:
                    self.dispatch(self.pools[pid], d)
            return
        if opt.pull:  # stays where it is until the primary takes it
            d.arrived = True
            primary = self.pools[opt.claims[0][0]]
            self.enqueue(primary, d)
            self.dispatch(primary, d)
            return
        if opt.claims:  # visible to routing while the token is still on its way
            self.pools[opt.claims[0][0]].inbound += 1
        self.move(token, d.site, lambda: self.arrive(d))

    def arrive(self, d: Demand) -> None:
        d.arrived = True
        if d.opt.claims:
            primary = self.pools[d.opt.claims[0][0]]
            primary.inbound -= 1
            self.enqueue(primary, d)
            self.dispatch(primary, d)
        else:
            self.try_start(d, None)

    def finish(self, token: Token) -> None:
        self.open -= 1
        self.tokens.pop(token.id, None)
        self.finished[token.type] += 1
        if self.backlog:
            self.after(0.0, self.readmit)
        self.give_back(token)
        self.stock[token.type].append(token)
        rec = self.reorders.get(token.type)
        if rec:
            rec[3].pop(token.id, None)
        waiters, self.stock_waiters[token.type] = self.stock_waiters[token.type], {}
        for cb in waiters.values():
            cb()

    # -- the derived move ----------------------------------------------------------
    def move(self, token: Token, target: str, then: Callable, slot: bool = True) -> None:
        at = token.at
        if at == target:
            then()
            return
        nxt = self.layout.via(at, target)
        if nxt is not None:  # along the link / through the gate, hop by hop
            self.move(token, nxt, lambda: self.move(token, target, then, slot))
            return
        # late binding: the move waits at every mover that could do it,
        # the first one that can fire takes it
        options = self.elig.get(f"move:{at}>{target}") or self.elig.get("move:" + token.type)
        if not options:
            region = self.layout.region(at, target)
            options = (self.elig.get(f"move@{region}") if region else None) or self.elig["move"]
        d = Demand(token, options[0], at, target=target, then=then, arrived=True, slot=slot,
                   alts={o.claims[0][0]: o for o in options}, t=self.t)
        for pid in d.alts:
            self.enqueue(self.pools[pid], d)
        for pool in self.policy.movers(token, [self.pools[pid] for pid in d.alts], self):
            if not d.started:
                self.dispatch(pool, d)

    def landed(self, d: Demand) -> None:
        """A move is done: the token is at its target."""
        token = d.token
        token.at = d.target
        token.slot, token.slot_n = d.new_slot, d.slot_n
        for p in d.held:
            if p.speed > 0:
                p.at = d.target
            self.free(p)
        d.then()

    # -- the firing rule -------------------------------------------------------------
    def pick(self, groups, site: str, key, retry: Callable, token: Optional[Token] = None):
        """One free, available pool per group, or None after registering ``retry``.
        ``self.lacking``: the group that has none, if every other token had got the same answer."""
        picked, chose = [], False
        for i, group in enumerate(groups):
            free = [p for p in map(self.pools.__getitem__, group)  # a pool counts once per group it is picked for
                    if not p.down and p.free > picked.count(p) and (
                        p.unit is None or p.free >= self.need(p, token) * (1 + picked.count(p)) - EPS)]
            if not free:
                found = self.match(groups, token) if picked else None  # an earlier group may have taken its pool
                if found:
                    return found
                for pid in (pid for g in groups for pid in g) if picked else group:
                    self.pools[pid].waiters[key] = retry
                if not chose and all(self.pools[pid].unit is None for g in groups[: i + 1] for pid in g):
                    self.lacking = group  # nothing counted in pieces or area, no choice among several
                return None
            chose = chose or len(free) > 1
            picked.append(free[0] if len(free) == 1 else self.policy.helper(free, site, token, self))
        return picked

    def match(self, groups, token: Optional[Token], picked: tuple = ()) -> Optional[list]:
        """One pool per group, none more often than it has units free - in the declared order,
        when the first choice of a group took what a later group needs."""
        if len(picked) == len(groups):
            return list(picked)
        for p in map(self.pools.__getitem__, groups[len(picked)]):
            if not p.down and p.free >= max(self.need(p, token), 1) * (1 + picked.count(p)) - EPS:
                found = self.match(groups, token, picked + (p,))
                if found:
                    return found
        return None

    def try_start(self, d: Demand, primary: Optional[Pool]):
        """The rule.  Returns True (started), False (waits, a retry is
        registered), WAIT (an extension lets it wait and offers it again) or
        HOLD (waits, and the primary must not start anything else meanwhile)."""
        if d.started:
            return False  # a retry that was registered at several pools
        token = d.token
        opt = d.alts[primary.id] if d.alts else d.opt
        move = d.target is not None
        # 1. the primary pool: enough units, the extensions agree, the right mode
        setup = None
        if primary is not None:  # one retry per waiting primary, not per demand
            key, retry = primary.id, lambda: self.dispatch(primary)
            if primary.free < opt.units:
                return HOLD
            for may_start in self.hooks["may_start"]:
                answer = may_start(d, opt, primary)
                if answer is HOLD or answer is WAIT:
                    return answer
            if d.alts and not move:  # a late-bound step: this pool would do it here
                d.site = self.site_of(token, opt)
            if opt.mode is not None and primary.mode != opt.mode:
                if primary.free < primary.capacity:  # change over only when empty
                    return HOLD  # the order of the queue is the policy's: nothing overtakes
                setup = self.setups.get((primary.id, primary.mode, opt.mode)) or self.setups.get(
                    (primary.id, None, None))
        else:
            key, retry = id(d), lambda: self.try_start(d, None)
        # 2. material lies at the site
        if opt.consumes and not d.staged and not self.stage(d, opt, primary, key, retry):
            return False
        # 3. claims of the first phase + kept pools + slot at the target: all or nothing
        whole = opt.claims[1:] if opt.phases and not move else ()  # held over all phases
        if setup:
            first = setup.claims
        elif opt.phases and not move:
            first = tuple(whole) + tuple(opt.phases[0][1])
        else:
            first = opt.claims[1:]
        takes_slot = (move and d.slot and d.target in self.slots
                      and not any(late(d, opt, primary) for late in self.hooks["late_slot"]))
        groups = list(first) + [(pid,) for pid in opt.acquire]
        if takes_slot:
            groups.append((self.slots[d.target],))
        picked = self.pick(groups, d.site, key, retry, token)
        if picked is None:
            return False
        n = d.n = min(token.qty, opt.transfer) if opt.transfer and not move else token.qty
        if opt.atomic and not self.fits(d, opt, n, picked + ([primary] if primary else []), key, retry):
            return False
        # -- it starts --
        d.started = True
        if d.alts:
            d.opt = opt
            for pid in d.alts:
                self.dequeue(self.pools[pid], d)
        elif primary is not None:
            self.dequeue(primary, d)
        if primary is not None:
            self.seize(primary, opt.units)
            d.held.append(primary)
        for p in picked:
            self.seize(p, self.need(p, token))
        if takes_slot:
            d.new_slot = picked.pop()
            d.slot_n = self.need(d.new_slot, token)
        if opt.acquire:
            for p in picked[len(first):]:
                token.holds.append(p)
                token.held_n[p.id] = self.need(p, token)
            picked = picked[: len(first)]
        self.plan(d, opt, primary, setup, whole, n)
        for t in d.material:  # material that lay at the site leaves its place
            self.drop_slot(t)
        # work inside a station takes the token out of the station's input
        # buffer; work "at the token" (a bay, a build position) keeps the place
        if token.slot is not None and not move and opt.site == "primary" and not opt.pull:
            self.drop_slot(token)
        self.policy.started(primary, d, self)
        taken = False
        for started in self.hooks["started"]:
            taken = started(d, opt, primary, picked) or taken
        if taken:  # an extension runs the demand itself (a tour)
            return True
        if opt.pull and token.at != d.site:  # fetch the token; the primary is already held
            def fetched() -> None:
                self.drop_slot(token)
                self.phase(d, picked)

            self.move(token, d.site, fetched, slot=False)
        else:
            self.phase(d, picked)
        return True

    def fits(self, d: Demand, opt: Option, n: float, involved: list, key, retry: Callable) -> bool:
        """An atomic op must fit before the next shift end of everything it holds."""
        if d.sample is None:
            d.sample = self.dur(opt.duration, n)
        if self.t + d.sample > min(self.shift_end(p) for p in involved) + EPS:
            for p in involved:
                if p.calendar:
                    p.waiters[key] = retry  # tried again when the next shift starts
            return False
        return True

    def plan(self, d: Demand, opt: Option, primary: Optional[Pool], setup: Optional[Setup],
             whole: tuple, n: float) -> None:
        """The phases of a started demand: (activity, claim groups, duration(), helpers kept)."""
        if d.target is not None:
            run = lambda: self.trip(primary, d.site, d.target) + self.dur(opt.duration, n)
            d.phases = [("move", opt.claims[1:], run, 0)]
            return
        chain = opt.phases or (("process", opt.claims[1:], opt.duration),)
        d.chain = [(a, g, (lambda f=f: self.dur(f, d.n)), 0) for a, g, f in chain]
        d.phases = list(d.chain)
        if whole:  # the first phase also seizes the helpers of the whole op and keeps them
            a, g, f, _ = d.phases[0]
            d.phases[0] = (a, tuple(whole) + tuple(g), f, len(whole))
        if d.sample is not None:
            d.phases = [("process", opt.claims[1:], lambda: d.sample, 0)]
        if setup:
            d.phases.insert(0, ("setup", setup.claims, lambda: self.dur(setup.duration), 0))
            d.locked = primary.free  # a pool that is set up does no other work meanwhile
            self.seize(primary, d.locked)
        if opt.mode is not None:
            primary.mode = opt.mode  # also when the change takes no time

    def phase(self, d: Demand, picked: Optional[list], waiting_since: Optional[float] = None) -> None:
        """Run phase ``d.k``; ``picked`` are its already seized helper pools."""
        if d.k == len(d.phases):
            self.complete(d)
            return
        activity, groups, duration, keep = d.phases[d.k]
        token = d.token
        if picked is None:  # later phases seize their helpers when they start
            since = self.t if waiting_since is None else waiting_since
            k = d.k
            picked = self.pick(groups, d.site, id(d),
                               lambda: d.waiting == k and self.phase(d, None, since), token)
            if picked is None:
                d.waiting = k
                return
            d.waiting = -1
            self.note(since, "waiting", d, d.held)
            for p in picked:
                self.seize(p, self.need(p, token))
        opt = d.opt
        info = ""
        if d.k == len(d.phases) - 1 and d.target is None and (opt.then is not None or opt.branch):
            d.extra = self.outcome(opt, token)
            info = "nok" if d.extra else "ok"
        origin = {p.id: g for p, g in zip(picked, groups) if len(g) > 1}
        movers = [p for p in picked + (d.held if d.k == 0 else []) if p.speed > 0 and p.at != d.site]
        way = self.path(movers[0], movers[0].at, d.site) if len(movers) == 1 else None  # one mover: leg by leg
        gather = 0.0 if way else max((self.trip(p, p.at, d.site) for p in movers), default=0.0)
        if not way:
            for p in movers:
                p.at = d.site
        d.held += picked[:keep]  # helpers of the whole op stay until it completes
        picked = picked[keep:]
        pools = d.held + picked

        def swap(old: Pool, new: Pool) -> None:
            for lst in (picked, d.held):
                if old in lst:
                    lst[lst.index(old)] = new

        def end() -> None:
            for p in picked:
                if activity != "move":
                    self.used(p, d.n)
                self.free(p, self.need(p, token))
            if activity == "setup" and d.locked:
                locked, d.locked = d.locked, 0
                self.free(d.held[0], locked)
            for phase_done in self.hooks["phase_done"]:
                if phase_done(d, activity):
                    return  # an extension goes on with the demand (a paced line indexes)
            d.k += 1
            self.phase(d, None)

        def work() -> None:
            if d.target is not None:  # picked up: origin slot is free
                self.drop_slot(token)
                legs = self.path(d.held[0], d.site, d.target)
                if legs:  # the handling time of the move row goes to the last leg
                    legs = legs[:-1] + [(legs[-1][0], legs[-1][1] + self.dur(opt.duration, d.n), legs[-1][2])]
                    self.drive(d, activity, pools, d.held[0], legs, end, origin=origin, swap=swap)
                    return
            minutes = duration()
            for ask in self.hooks["duration"]:  # a time from outside: a robot or process simulation
                answer = ask(d, activity, pools, minutes)
                if answer is not None:
                    minutes = answer
            self.start_run(d, activity, pools, minutes, end, info, origin=origin, swap=swap,
                           also=d.also if activity != "setup" else ())

        if way:
            self.drive(d, "travel", pools, movers[0], way, work, origin=origin, swap=swap)
        elif gather > 0:
            self.start_run(d, "travel", pools, gather, work, origin=origin, swap=swap)
        else:
            work()

    def outcome(self, opt: Option, token: Token) -> tuple:
        """Ops the result of an op adds to the route (rework, a second test)."""
        if opt.then is not None:
            return tuple(opt.then(self.rng, token))
        if self.deterministic:
            return tuple(opt.branch[0][1]) if self.chance(sum(p for p, _ in opt.branch), id(opt)) else ()
        u, acc = self.rng.random(), 0.0
        for p, ops in opt.branch:
            acc += p
            if u < acc:
                return tuple(ops)
        return ()

    def complete(self, d: Demand, blocked_since: Optional[float] = None) -> None:
        """All phases are done: hand the token over and give the pools back."""
        token, opt = d.token, d.opt
        if d.target is not None:  # a move
            for move_done in self.hooks["move_done"]:
                if move_done(d):
                    return  # an extension lands the token (the end of a conveyor)
            self.landed(d)
            return
        # a transfer lot leaves, the rest stays in work
        leaving = self.transfer_lot(d) if opt.transfer and token.qty > d.n else token
        out = self.out_slots.get(d.site) if opt.site == "primary" else None
        if out is not None:  # the station is blocked until its output buffer takes the token
            since = self.t if blocked_since is None else blocked_since
            got = self.pick([(out,)], d.site, id(d), lambda: self.complete(d, since), leaving)
            if got is None:
                return
            self.note(since, "blocked", d, d.held)
            leaving.slot, leaving.slot_n = got[0], self.need(got[0], leaving)
            self.seize(got[0], leaving.slot_n)
        if leaving is not token:
            token.qty -= d.n
            d.part = None
            self.used(d.held[0], d.n)
            self.open += 1
            self.step(d, leaving)
            d.n = min(token.qty, opt.transfer)
            d.phases, d.k = list(d.chain), 0
            self.phase(d, None)
            return
        for j, p in enumerate(d.held):
            self.used(p, d.n)
            self.free(p, opt.units if j == 0 and opt.claims else self.need(p, token))
        for pid in opt.release:
            pool = self.pools[pid]
            token.holds.remove(pool)
            self.free(pool, token.held_n.pop(pid, 1))
        token.children += d.material
        self.step(d, token)

    def step(self, d: Demand, token: Token) -> None:
        """The op is done for ``token``: scrap, next entry of the route, new tokens."""
        opt = d.opt
        if opt.scrap and self.scrap(d, token):
            return
        self.routed(token, d.node, list(opt.expand) + list(d.extra))
        for typ, factor, route in opt.produces:
            self.open += 1
            self.advance(Token(f"{token.id}.{typ}", typ, token.at, list(route), token.order,
                               qty=int(token.qty * factor)))
        if opt.split:
            children, token.children = token.children, []
            self.open += len(children)
            for c in children:
                c.at = token.at
                self.advance(c)
        self.advance(token)
