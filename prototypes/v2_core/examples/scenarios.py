"""Shop floors on the same kernel.  Run: python -m examples.scenarios [letters | bench]

  A  job shop         2 machines with changeover, 1 AGV       (= examples/most_trivial_example.py)
  B  injection hall   orders as lots, machine x article times, shared moulds, family mould,
                      setter on early shift only, breakdown in a lot, mould maintenance by counter
  C  tray line        order-pure trays of 34, tray places in buffers, manual + automatic phase,
                      optics modules married in from a second line
  D  container build  bay kept for the whole build, floor / walls / roof prefabricated in
                      parallel and joined, trades walk to the container, one shift per day,
                      paint must not be interrupted, a container already in work, a late part
  E  electronics      SMT line on conveyors: blocking, output buffers, WIP limit at release,
                      sequence-dependent changeover, breakdowns, AOI rework loop, depaneling
  F  automotive       colour batches in paint, painted body store, resequencing at the line,
                      paced trim line as phases, seats just in sequence, line stops
  G  cell             two cells (robot + machines, WIP limit) as systems, one worker for both
  N  network          supplier, two plants, hub, customers, trucks: the same tables one level up
  R  follow a plan    a log is a plan: replay it, replay it under a breakdown
"""

from __future__ import annotations

import math
import random
import sys
import time

from prodsys2 import (Option, Policy, Pool, Replay, Setup, Sim, Time, Token, accounts, mine_eligibility,
                    mine_flow, mine_routes)


def normal(mu, sd):
    return Time(mu, dist="normal", sd=sd)


def const(x):
    return Time(x)


def per_piece(x):
    return Time(piece=x)


def expo(mean):
    return Time(mean, dist="exponential")


def fixed(x):
    return Time(x)


def share(acc: dict) -> str:
    return "  ".join(f"{k} {v:.0%}" for k, v in sorted(acc.items(), key=lambda kv: -kv[1]))


def gantt(log, activities=None, limit=40, token=None) -> None:
    rows = [r for r in log if r[2] != "release" and (activities is None or r[2] in activities)
            and (token is None or r[5] == token)]
    for t0, t1, act, op, site, tok, _typ, _order, pools, qty, info in sorted(rows, key=lambda r: r[:2])[:limit]:
        print(f"  {t0:8.1f} -> {t1:8.1f}  {act:8} {op:15} {tok:15} @{site:9} {'+'.join(pools):20} "
              f"qty={qty:<6} {info}")


# ---------------------------------------------------------------- A: job shop
def job_shop(horizon=5000.0, arrivals=(1.0, 2.0), seed=0) -> Sim:
    machines = ("machine", "machine2")
    pools = [Pool("machine", 2, "machine"), Pool("machine2", 2, "machine2"),
             Pool("transport", 1, "depot", speed=180.0, reaction=0.1)]
    options = [Option("move", (("transport",),)), Option("sink1", site="sink1"), Option("sink2", site="sink2")]
    for m in machines:
        options += [Option("p1", ((m,),), normal(1, 0.1), mode="p1"),
                    Option("p2", ((m,),), normal(2, 0.2), mode="p2")]
    places = {"source_1": (0, 0), "source_2": (0, 0), "machine": (5, 0), "machine2": (7, 0),
              "sink1": (10, 0), "sink2": (10, 0), "depot": (2, 0)}
    setups = {(m, None, None): Setup(expo(0.5)) for m in machines}
    sim = Sim(pools, options, places, setups, seed=seed)
    sim.source(expo(arrivals[0]), lambda i: Token(f"product1_{i}", "product1", "source_1", ["p1", "p2", "sink1"]))
    sim.source(expo(arrivals[1]), lambda i: Token(f"product2_{i}", "product2", "source_2", ["p2", "p1", "sink2"]))
    sim.run(horizon)
    return sim


def report_a() -> None:
    print("A  job shop")
    sim = job_shop(500.0)
    table = mine_eligibility(sim.log)
    declared = {(o.op, "process", tuple(g[0] for g in o.claims))
                for os in sim.elig.values() for o in os if o.claims and o.op != "move"}
    print(f"  finished {dict(sim.finished)}")
    print(f"  mined eligibility rows == declared rows: {set(table) == declared}")
    for k, (n, mean) in sorted(table.items()):
        print(f"    {k[0]:4} on {k[2][0]:9} n={n:4} mean={mean:.2f}")


# ---------------------------------------------------------- B: injection hall
def injection_hall(disturbed=True, seed=1) -> Sim:
    """An order is ONE token with a quantity.  Each row of the table is
    "this machine makes this article with this mould": own cycle time, own
    cavities.  The mould is a pool of capacity 1, so it cannot be on two
    machines.  The mode of a machine is the mounted mould: two articles on
    one mould need no changeover.  Setup needs a setter, production does not."""
    #        article  mould  machine  cycle [s]  cavities
    rows = [("A100", "WZ1", "M21", 27.0, 4), ("A100", "WZ1", "M22", 31.0, 4),
            ("A200", "WZ1", "M21", 27.0, 4),                       # same mould, other article
            ("B300", "WZ2", "M22", 175.0, 2), ("B300", "WZ2", "M23", 160.0, 2),
            ("C400", "WZ3", "M23", 45.0, 8)]
    machines = ("M21", "M22", "M23")
    pools = [Pool(m, 1, "hall") for m in machines]
    pools += [Pool(w, 1, "hall") for w in ("WZ1", "WZ2", "WZ3")]
    pools += [Pool("setter", 2, "hall"), Pool("toolmaker", 1, "hall")]
    options = [
        Option(f"mould:{art}", ((m,), (wz,)), mode=wz,
               duration=Time(piece=cycle / 60.0, batch=cav),
               # family mould: every shot of A100 also yields one A150
               produces=(("A150", 0.25, ()),) if art == "A100" else ())
        for art, wz, m, cycle, cav in rows
    ]
    options.append(Option("maintain:WZ1", (("WZ1",), ("toolmaker",)), const(120.0)))
    setups = {(m, None, None): Setup(fixed(45.0), (("setter",),)) for m in machines}
    sim = Sim(pools, options, {"hall": (0, 0)}, setups, seed=seed)
    if disturbed:
        sim.shifts(["setter"], on=[(0, 480)])  # setups in the early shift only
        sim.after(200, sim.set_down, sim.pools["M22"], "breakdown")
        sim.after(290, sim.set_up, sim.pools["M22"], "breakdown")
        sim.every("WZ1", 5000, lambda k: Token(f"PM_WZ1_{k}", "maintenance", "hall", ["maintain:WZ1"], priority=5))
    orders = [("A100", 2000), ("B300", 600), ("A200", 4000), ("C400", 12000), ("A100", 1000), ("B300", 300)]
    for i, (art, qty) in enumerate(orders):
        sim.release(Token(f"BA{76300 + i}", art, "hall", [f"mould:{art}"], order=f"BA{76300 + i}", qty=qty))
    sim.run()
    return sim


def report_b() -> None:
    print("\nB  injection hall: 6 orders, 20 900 pieces, 6 order tokens")
    sim = injection_hall()
    gantt(sim.log, {"setup", "process", "down"}, 30)
    print(f"  kernel events {sim.fired}; family parts in stock: "
          f"{sum(t.qty for t in sim.stock['A150'])} x A150")
    print(f"  M22: {share(accounts(sim.log, 'M22', sim.t))}")
    print(f"  mined rows: " + ", ".join(f"{k[0][6:]}@{k[2][0]} {v[1] / 60:.1f}h" for k, v in
                                        sorted(mine_eligibility(sim.log).items()) if k[0].startswith("mould")))


# --------------------------------------------------------------- C: tray line
def tray_line(n_orders=12, policy=None, speed=1.0, disturb=None, seed=2) -> Sim:
    """A tray is one token for an order's 34 pieces.  Buffers count trays
    because trays are what sits in them.  The align job has a manual phase
    (worker) and an automatic phase (no worker) on the same station, without
    leaving it.  Final assembly marries an optics tray of the same order."""
    pools = [Pool("glue", 1, "glue"), Pool("align1", 1, "align1"), Pool("align2", 1, "align2"),
             Pool("final", 1, "final"), Pool("optics", 1, "optics"),
             Pool("w1", 1, "glue", speed=60.0), Pool("w2", 1, "final", speed=60.0)]
    for place, trays in (("glue", 2), ("align1", 1), ("align2", 1), ("final", 2), ("optics", 2)):
        pools.append(Pool(f"in:{place}", trays))
    workers = ("w1", "w2")
    options = [
        Option("move", (("w1",),)), Option("move", (("w2",),)),   # a worker carries the tray
        Option("glue", (("glue",), workers), per_piece(0.4 * speed)),
        Option("optics", (("optics",),), per_piece(0.5 * speed)),
        Option("final", (("final",), workers), per_piece(0.6 * speed), consumes=(("optics_tray", 1),)),
        Option("pack", site="shipping"),
    ]
    for a in ("align1", "align2"):
        options.append(Option("align", ((a,),), phases=(
            ("manual", (workers,), per_piece(0.2 * speed)), ("auto", (), per_piece(0.9 * speed)))))
    places = {"glue": (0, 0), "align1": (4, 0), "align2": (4, 3), "final": (8, 0), "optics": (8, 6),
              "release": (0, 3), "shipping": (12, 0)}
    slots = {p: f"in:{p}" for p in ("glue", "align1", "align2", "final", "optics")}
    sim = Sim(pools, options, places, slots=slots, policy=policy, seed=seed)
    if disturb:
        disturb(sim)
    for i in range(n_orders):
        wr = f"WR{i:03d}"
        sim.release(Token(f"tray_{wr}", "tray", "release", ["glue", "align", "final", "pack"], order=wr, qty=34))
        sim.release(Token(f"optics_{wr}", "optics_tray", "release", ["optics"], order=wr, qty=34))
    sim.run()
    return sim


def report_c() -> None:
    print("\nC  tray line: 12 orders x 34 pieces, order-pure trays")
    sim = tray_line()
    moves = sum(1 for r in sim.log if r[2] == "move")
    married = all(c.order == t.order for t in sim.stock["tray"] for c in t.children)
    print(f"  finished trays {sim.finished['tray']} at t={sim.t:.0f}, tray moves {moves} "
          f"(piece-wise {moves * 34}), kernel events {sim.fired}")
    print(f"  every tray married the optics tray of its own order: {married}")
    print(f"  tray places used at most: " + ", ".join(
        f"{p.id} {p.peak}/{p.capacity}" for p in sim.pools.values() if p.id.startswith("in:")))
    print(f"  align1: {share(accounts(sim.log, 'align1', sim.t))}")
    print(f"  w1:     {share(accounts(sim.log, 'w1', sim.t))}")


# -------------------------------------------------------- D: container build
def container_build(n=4, seed=3) -> Sim:
    """Site assembly and flow in one model.  Floor, walls and roof are
    prefabricated in parallel on their own stations (flow).  The container
    takes a bay and keeps it; kits and trades come to it (site="token").
    The crane then shifts it to the paint booth, which frees the bay.
    Everybody works one 8 h shift; work pauses over night instead of being
    cut into day steps.  Painting is atomic: it starts only if it fits."""
    pools = [Pool("laser", 1, "laser"), Pool("floor_line", 1, "floor_line"),
             Pool("wall_line", 2, "wall_line"), Pool("roof_line", 1, "roof_line"),
             Pool("crane", 1, "bay1", speed=20.0, reaction=10.0),
             Pool("forklift", 1, "yard", speed=100.0, reaction=2.0),
             Pool("fitter1", 1, "bay1", speed=60.0), Pool("fitter2", 1, "bay2", speed=60.0),
             Pool("electrician", 1, "bay1", speed=60.0), Pool("painter", 1, "booth", speed=60.0),
             Pool("slot:bay1", 1), Pool("slot:bay2", 1), Pool("slot:booth", 1)]
    h = 60.0
    options = [
        Option("move:container", (("crane",),)), Option("move", (("forklift",),)),
        Option("cut", (("laser",),), const(2 * h)),
        Option("floor", (("floor_line",),), const(6 * h)),
        Option("walls", (("wall_line",),), const(10 * h)),
        Option("roof", (("roof_line",),), const(5 * h)),
        Option("take_bay", site="bay1"), Option("take_bay", site="bay2"),
        Option("kit", site="token", consumes=(("floor", 1), ("walls", 1), ("roof", 1))),
        Option("to_booth", site="booth"),
        Option("paint", (("painter",),), const(6.5 * h), site="token", atomic=True),
        Option("ship", site="yard"),
        Option("wiring", (("electrician",),), const(12 * h), site="token"),
    ]
    for f in ("fitter1", "fitter2"):
        options.append(Option("assemble", ((f,), ("crane",)), const(9 * h), site="token"))
    places = {"laser": (0, 0), "floor_line": (10, 0), "wall_line": (10, 10), "roof_line": (10, 20),
              "bay1": (30, 0), "bay2": (30, 15), "booth": (50, 5), "yard": (70, 5)}
    slots = {"bay1": "slot:bay1", "bay2": "slot:bay2", "booth": "slot:booth"}
    sim = Sim(pools, options, places, slots=slots, seed=seed)
    sim.shifts([p.id for p in pools if not p.id.startswith("slot:")], on=[(0, 480)])
    route = ["take_bay", "kit", "assemble", "wiring", "to_booth", "paint", "ship"]
    # a container that is already on bay 2, assembled, waiting for wiring
    wip = Token("container_K0", "container", "bay2", list(route), order="K0", i=3)
    sim.place(wip)
    sim.release(wip)
    for i in range(1, n + 1):
        o = f"K{i}"
        for part in ("floor", "walls", "roof"):
            tok = Token(f"{part}_{o}", part, "laser", ["cut", part], order=o)
            if (part, o) == ("roof", "K2"):  # supplier part: arrives on day 6
                sim.release_at(5 * 1440 + 60, tok)
                continue
            sim.release(tok)
        sim.release(Token(f"container_{o}", "container", "yard", list(route), order=o))
    sim.run()
    return sim


def report_d() -> None:
    print("\nD  container build: 4 new containers + 1 in work, one 8 h shift, late roof for K2")
    sim = container_build()
    days = sim.t / 1440
    stays = all(len({r[4] for r in sim.log if r[5] == f"container_K{i}" and r[3] in ("kit", "assemble", "wiring")}) == 1
                for i in range(0, 5))
    night = [r for r in sim.log if r[2] in ("process", "move", "travel") and r[8]
             and (r[0] % 1440 > 480 + 1e-6 or (r[1] - 1e-6) % 1440 > 480)]
    cut: dict = {}
    for r in sim.log:
        if r[10] == "interrupted":
            cut[r[3]] = cut.get(r[3], 0) + 1
    print(f"  finished containers {sim.finished['container']} after {days:.1f} days; "
          f"each stayed on one bay for the whole build: {stays}")
    print(f"  work logged outside the shift: {len(night)} intervals; interrupted over night: {cut}")
    print(f"  paint interrupted: {cut.get('paint', 0)} (atomic)")
    for bay in ("bay1", "bay2"):
        work = sum(r[1] - r[0] for r in sim.log if r[4] == bay and r[2] == "process")
        print(f"  {bay}: {work / 60:.0f} h of work on it in {days:.1f} days")
    print("  container K2 (waits on its bay for the late roof):")
    gantt(sim.log, {"process", "move"}, 12, token="container_K2")
    print(f"  mined routes: { {k: dict(v) for k, v in mine_routes(sim.log).items() if k == 'container'} }")


# --------------------------------------------------------------- E: electronics
def smt_line(seed=4) -> Sim:
    """A panel flows printer > pick&place > reflow oven > AOI > depaneling on
    conveyors.  A conveyor is a place with a few slots and a link option; a
    station that cannot hand over stays blocked.  Release is limited by a WIP
    pool.  AOI fails send the panel to a repair station and back."""
    stations = ("printer", "pnp", "oven", "aoi", "depanel")
    chain = ["printer", "c1", "pnp", "c2", "oven", "c3", "aoi", "c4", "depanel"]
    pools = [Pool("printer", 1, "printer"), Pool("pnp", 1, "pnp"), Pool("oven", 6, "oven"),
             Pool("aoi", 1, "aoi"), Pool("depanel", 1, "depanel"),
             Pool("handler", 1, "release", speed=60.0), Pool("repair_op", 1, "repair"),
             Pool("conveyor", 99), Pool("wip", 10)]
    cap = {"printer": 2, "c1": 2, "pnp": 1, "c2": 2, "oven": 1, "c3": 2, "aoi": 1, "c4": 2,
           "depanel": 2, "repair": 6}
    pools += [Pool(f"in:{p}", n) for p, n in cap.items()]
    pools += [Pool(f"out:{p}", 1) for p in stations[:-1]]
    options = [
        Option("move", (("handler",),)),
        Option("release", site="token", acquire=("wip",)),
        Option("reflow", (("oven",),), const(6.0)),
        Option("aoi", (("aoi",),), const(0.4),
               branch=((0.08, ("repair", "aoi")),)),
        Option("repair", (("repair_op",),), Time(6.0, dist="uniform", sd=2.0), site="repair"),
        Option("depanel", (("depanel",),), const(0.3), release=("wip",),
               produces=(("board", 8, ("ship",)),)),
        Option("ship", site="store"),
    ]
    for fam in ("X", "Y"):
        options += [Option(f"print:{fam}", (("printer",),), normal(0.5, 0.05), mode=fam),
                    Option(f"place:{fam}", (("pnp",),), normal(1.3, 0.1), mode=fam)]
    links = list(zip(chain, chain[1:]))
    for a, b in links:
        options.append(Option(f"move:{a}>{b}", (("conveyor",),), const(0.2 if b.startswith("c") else 0.0)))
    setups = {("printer", None, None): Setup(fixed(8.0), (("handler",),)),
              ("pnp", None, None): Setup(fixed(20.0), (("handler",),)),
              ("pnp", "X", "Y"): Setup(fixed(25.0), (("handler",),)),   # sequence-dependent
              ("pnp", "Y", "X"): Setup(fixed(15.0), (("handler",),))}
    places = {p: (2.0 * i, 0.0) for i, p in enumerate(["release"] + chain + ["store"])}
    places["repair"] = (14.0, 3.0)
    sim = Sim(pools, options, places, setups, slots={p: f"in:{p}" for p in cap},
              out_slots={p: f"out:{p}" for p in stations[:-1]}, links=links, seed=seed)
    sim.breakdowns("pnp", expo(90.0), expo(6.0))
    sim.shifts(["repair_op"], on=[(0, 120), (180, 1440)])  # one hour away
    for lot, (fam, n) in enumerate((("X", 40), ("Y", 30), ("X", 40))):
        for i in range(n):
            sim.release(Token(f"panel_{lot}_{i}", "panel", "release",
                              ["release", f"print:{fam}", f"place:{fam}", "reflow", "aoi", "depanel"],
                              order=f"LOT{lot}"))
    sim.run()
    return sim


def report_e() -> None:
    print("\nE  electronics: 110 panels in 3 lots on a conveyor line")
    sim = smt_line()
    boards = sum(t.qty for t in sim.stock["board"])
    print(f"  finished panels {sim.finished['panel']}, boards in store {boards}, t={sim.t:.0f} min, "
          f"kernel events {sim.fired}")
    print(f"  WIP limit 10: at most {sim.pools['wip'].peak} panels released at once; conveyor places at most "
          + ", ".join(f"{c} {sim.pools['in:' + c].peak}/2" for c in ("c1", "c2", "c3", "c4")))
    for p in ("printer", "pnp", "oven", "repair_op"):
        print(f"  {p:9} {share(accounts(sim.log, p, sim.t, sim.pools[p].capacity))}")
    flow = mine_flow(sim.log)["panel"]
    loops = flow[("aoi", "repair")]
    print(f"  mined flow: aoi>repair {loops}, repair>aoi {flow[('repair', 'aoi')]}, aoi>depanel {flow[('aoi', 'depanel')]} "
          f"(rework rate {loops / (loops + flow[('aoi', 'depanel')]):.1%})")
    setups = [r for r in sim.log if r[2] == "setup" and r[8][0] == "pnp"]
    print(f"  pnp changeovers: {sum(r[10] != 'interrupted' for r in setups)}, "
          f"{sum(r[1] - r[0] for r in setups):.0f} min in total (first 20, X>Y 25, Y>X 15)")


# --------------------------------------------------------------- F: automotive
class CarPlantPolicy(Policy):
    """Paint: stay on the colour as long as bodies of that colour wait.
    Line (when resequencing): take the body that is next in the order
    sequence; if it is not in the store yet, wait until the store holds
    ``window`` bodies, then take the earliest one."""

    holds_back = True  # the line waits for the next body in sequence

    def __init__(self, resequence: bool, total: int, window: int = 8):
        self.resequence, self.total, self.window = resequence, total, window
        self.seen: set = set()
        self.next = 0

    def sequence(self, pool, demands, sim):
        if pool.id == "paint_booth":
            same = [d for d in demands if d.opt.mode == pool.mode]
            return same + [d for d in demands if d.opt.mode != pool.mode]
        if pool.id == "line" and self.resequence and demands:
            self.seen.update(d.token.id for d in demands)
            first = min(demands, key=lambda d: d.token.priority)
            if first.token.priority == self.next or len(demands) >= self.window or len(self.seen) == self.total:
                return [first]
            return []
        return demands

    def started(self, pool, d, sim):
        if pool is not None and pool.id == "line":
            self.next = max(self.next, d.token.priority + 1)


def car_plant(resequence=True, n=60, seed=5) -> Sim:
    """Bodies arrive in order sequence.  Paint batches colours, which
    scrambles the sequence.  The painted body store holds the bodies; the
    trim line PULLS the next one (lowest sequence number first when
    resequencing).  The paced line is one pool with four positions; a car
    runs four phases of one takt each with the crew of the station.  A line
    stop takes the pool down: every car on it pauses together.  The seat set
    of the same order is consumed (just in sequence)."""
    takt = 1.8
    pools = [Pool("paint_booth", 1, "paint"), Pool("line", 4, "line"),
             Pool("skid", 99), Pool("forklift", 1, "dock", speed=100.0), Pool("in:pbs", 25)]
    pools += [Pool(f"crew{k}", 1, "line") for k in (1, 2, 3, 4)]
    colours = ("white", "black", "red")
    options = [
        Option("move", (("skid",),), const(0.3)), Option("move:seat", (("forklift",),)),
        Option("store", site="pbs"), Option("ship", site="yard"),
        Option("trim", (("line",),), pull=True, consumes=(("seat", 1),),
               phases=tuple((f"st{k}", ((f"crew{k}",),), const(takt)) for k in (1, 2, 3, 4))),
    ]
    options += [Option(f"paint:{c}", (("paint_booth",),), const(1.7), mode=c) for c in colours]
    places = {"body": (0, 0), "paint": (10, 0), "pbs": (20, 0), "line": (30, 0), "dock": (30, 10), "yard": (50, 0)}
    sim = Sim(pools, options, places, {("paint_booth", None, None): Setup(fixed(4.0))},
              slots={"pbs": "in:pbs"}, policy=CarPlantPolicy(resequence, n), seed=seed)
    sim.breakdowns("line", expo(25.0), expo(2.0), reason="andon")
    for i in range(n):
        colour = sim.rng.choice(colours)
        car = Token(f"car_{i:02d}", "car", "body", [f"paint:{colour}", "store", "trim", "ship"],
                    order=f"car{i:02d}", priority=i)  # priority = position in the order sequence
        sim.release_at(2.2 * i, car)
        sim.release(Token(f"seat_{i:02d}", "seat", "dock", [], order=f"car{i:02d}"))
    sim.run()
    return sim


def line_entry_order(sim: Sim) -> list[int]:
    starts = sorted((r[0], r[5]) for r in sim.log if r[2] == "st1" and r[10] != "interrupted")
    seen, order = set(), []
    for _t, tok in starts:
        if tok not in seen:
            seen.add(tok)
            order.append(int(tok[4:]))
    return order


def report_f() -> None:
    print("\nF  automotive: 60 bodies, colour batches in paint, body store, paced trim line")
    for reseq in (False, True):
        sim = car_plant(reseq)
        order = line_entry_order(sim)
        late = sum(1 for a, b in zip(order, order[1:]) if b < a)
        changes = sum(1 for r in sim.log if r[2] == "setup")
        print(f"  line takes bodies {'in sequence' if reseq else 'as they come':13}: {sim.finished['car']} cars built, "
              f"{changes} colour changes, sequence breaks at the line {late}, store peak {sim.pools['in:pbs'].peak}/25")
    stops = [(r[0], r[1]) for r in sim.log if r[2] == "down" and r[3] == "andon"]
    during = [r for r in sim.log if r[2].startswith("st") and any(a + 1e-9 < r[1] and r[0] < b - 1e-9 for a, b in stops)]
    cut = sum(1 for r in sim.log if r[2].startswith("st") and r[10] == "interrupted")
    seats = all(c.order == car.order for car in sim.stock["car"] for c in car.children)
    print(f"  line stops {len(stops)} ({sum(b - a for a, b in stops):.0f} min); station work logged during a stop: "
          f"{len(during)}; station intervals cut by a stop: {cut}")
    print(f"  every car got the seat set of its own order: {seats}")
    print(f"  line:  {share(accounts(sim.log, 'line', sim.t, 4))}   (4 positions)")
    print(f"  crew3: {share(accounts(sim.log, 'crew3', sim.t))}")


# --------------------------------------------------------------------- G: cell
def cells(n=80, seed=6) -> Sim:
    """A cell is a system: its own pools, a WIP limit, a sub-route.  Entering
    the cell is an op that takes one unit of the cell pool and extends the
    route by the cell's steps; leaving gives the unit back.  Inside, a robot
    loads and unloads, and a worker shared by both cells measures the part."""
    pools = [Pool("a1", 1, "cellA"), Pool("a2", 1, "cellA"), Pool("b1", 1, "cellB"),
             Pool("robotA", 1, "cellA"), Pool("robotB", 1, "cellB"),
             Pool("worker", 1, "cellA", speed=30.0), Pool("agv", 1, "in", speed=120.0, reaction=0.1),
             Pool("cellA", 3), Pool("cellB", 2)]
    options = [Option("move", (("agv",),)), Option("ship", site="out")]
    for cell, machines in (("A", ("a1", "a2")), ("B", ("b1",))):
        c = f"cell{cell}"
        options.append(Option("machining", site="token", acquire=(c,), expand=(f"{c}/cnc", f"{c}/exit")))
        options.append(Option(f"{c}/exit", site="token", release=(c,)))
        for m in machines:
            options.append(Option(f"{c}/cnc", ((m,),), phases=(
                ("load", ((f"robot{cell}",),), const(0.3)),
                ("process", (), normal(4.0, 0.3)),
                ("measure", (("worker",),), const(0.5)),
                ("unload", ((f"robot{cell}",),), const(0.3)))))
    places = {"in": (0, 0), "cellA": (5, 0), "cellB": (5, 6), "out": (10, 0)}
    sim = Sim(pools, options, places, seed=seed)
    for i in range(n):
        sim.release_at(1.9 * i, Token(f"part_{i}", "part", "in", ["machining", "ship"]))
    sim.run()
    return sim


def report_g() -> None:
    print("\nG  cells: robot + machines + WIP limit as a system, one worker for both cells")
    sim = cells()
    per_cell = {c: sum(1 for r in sim.log if r[3] == f"{c}/cnc" and r[2] == "unload") for c in ("cellA", "cellB")}
    print(f"  finished parts {sim.finished['part']}, per cell {per_cell}; WIP in cell at most "
          f"A {sim.pools['cellA'].peak}/3, B {sim.pools['cellB'].peak}/2")
    for p in ("a1", "b1", "robotA", "worker"):
        print(f"  {p:7} {share(accounts(sim.log, p, sim.t))}")
    print(f"  mined routes: { {k: dict(v) for k, v in mine_routes(sim.log).items()} }")


# ------------------------------------------------------------------ N: network
class Nearest(Policy):
    """Offer a transport to the nearest free truck first."""

    def movers(self, token, pools, sim):
        return sorted(pools, key=lambda p: sim.dist(p.at, token.at))


def network(n=14, seed=8) -> Sim:
    """The same tables one level up.  A plant is a pool (its lines), an order
    is a token for a number of pallets, a truck is a movable pool, the hub is
    a place with dock places and a crew.  The order itself travels to the
    plant as information ("edi", no time); goods travel by truck over real
    distances (1 unit = 1 km, 1 km = 1 min).  Raw material is consumed at the
    plant and therefore brought from the supplier first.  Product P1 can be
    made in both plants, P2 only in plant B.  Plant B loses a day."""
    trucks = ("truck1", "truck2", "truck3", "truck4")
    pools = [Pool("plantA", 2, "plantA"), Pool("plantB", 1, "plantB"), Pool("hubcrew", 2, "hub"),
             Pool("dock:hub", 3), Pool("edi", 99, "office")]
    pools += [Pool(t, 1, at, speed=1.0) for t, at in zip(trucks, ("supplier", "plantA", "plantB", "hub"))]
    options = [Option("move", ((t,),), const(30.0)) for t in trucks]  # 30 min loading and unloading
    options += [Option(f"move:office>{p}", (("edi",),)) for p in ("plantA", "plantB")]
    options += [
        Option("make:P1", (("plantA",),), per_piece(20.0), consumes=(("raw", 1),)),
        Option("make:P1", (("plantB",),), per_piece(26.0), consumes=(("raw", 1),)),
        Option("make:P2", (("plantB",),), per_piece(30.0), consumes=(("raw", 1),)),
        Option("crossdock", (("hubcrew",),), const(45.0)),
        Option("deliver:N", site="custN"), Option("deliver:S", site="custS"),
    ]
    places = {"office": (200, 100), "supplier": (0, 100), "plantA": (200, 0), "plantB": (200, 200),
              "hub": (400, 100), "custN": (600, 0), "custS": (600, 200)}
    sim = Sim(pools, options, places, slots={"hub": "dock:hub"}, policy=Nearest(), seed=seed)
    sim.shifts(["plantA", "plantB", "hubcrew"], on=[(360, 1320)])   # 6:00 - 22:00
    sim.shifts(list(trucks), on=[(300, 1260)])                       # 5:00 - 21:00
    sim.after(1440 + 420, sim.set_down, sim.pools["plantB"], "line_down")
    sim.after(2 * 1440 + 420, sim.set_up, sim.pools["plantB"], "line_down")
    for k in range(n):
        sim.release(Token(f"raw_{k}", "raw", "supplier", []))  # raw material on stock at the supplier
    rng = random.Random(seed)
    for i in range(n):
        product = "P2" if i % 4 == 3 else "P1"
        region = "N" if i % 2 == 0 else "S"
        sim.release_at(360 + 300.0 * i, Token(f"SO{i + 1:02d}", product, "office",
                                              [f"make:{product}", "crossdock", f"deliver:{region}"],
                                              order=f"SO{i + 1:02d}", qty=rng.choice((10, 16, 22, 30))))
    sim.run()
    return sim


def report_n() -> None:
    print("\nN  network: supplier, two plants, hub, two customer regions, four trucks")
    sim = network()
    lead = {}
    for r in sim.log:
        if r[5].startswith("SO"):
            a, b = lead.get(r[5], (r[0], r[1]))
            lead[r[5]] = (min(a, r[0]), max(b, r[1]))
    days = [(b - a) / 1440 for a, b in lead.values()]
    made = {p: sum(1 for r in sim.log if r[3].startswith("make") and r[8] and r[8][0] == p and r[10] != "interrupted")
            for p in ("plantA", "plantB")}
    loaded = sum(r[1] - r[0] for r in sim.log if r[2] == "move" and r[8][0].startswith("truck"))
    empty = sum(r[1] - r[0] for r in sim.log if r[2] == "travel" and r[8][0].startswith("truck"))
    print(f"  delivered {sum(sim.finished[p] for p in ('P1', 'P2'))} orders in {sim.t / 1440:.1f} days; lead time "
          f"mean {sum(days) / len(days):.1f} d, max {max(days):.1f} d; made in plant A {made['plantA']}, plant B {made['plantB']}")
    print(f"  trucks: {loaded / 60:.0f} h loaded, {empty / 60:.0f} h empty ({empty / (loaded + empty):.0%} empty); "
          f"hub docks used at most {sim.pools['dock:hub'].peak}/3")
    for p in ("plantA", "plantB", "truck1"):
        print(f"  {p:7} {share(accounts(sim.log, p, sim.t, sim.pools[p].capacity))}")
    print(f"  mined routes: { {k: dict(v) for k, v in mine_routes(sim.log).items() if k in ('P1', 'P2')} }")


# ------------------------------------------------------------ R: follow a plan
def work_rows(log) -> list:
    return sorted((round(r[0], 6), round(r[1], 6), r[2], r[3], r[4], r[5], r[8])
                  for r in log if r[2] not in ("release", "down", "waiting", "blocked") and r[5])


def pool_order(log) -> dict:
    order: dict = {}
    for r in sorted(log, key=lambda r: r[:2]):
        if r[2] in ("process", "manual") and r[8] and r[10] != "interrupted":
            order.setdefault(r[8][0], []).append(r[5])
    return order


def report_r() -> None:
    print("\nR  follow a plan (tray line): the log of one run is the plan of the next")
    free = tray_line()
    again = tray_line(policy=Replay(free.log))
    print(f"  replay reproduces the run exactly: {work_rows(free.log) == work_rows(again.log)} "
          f"({len(work_rows(free.log))} intervals, makespan {free.t:.1f})")

    def stop_final(sim: Sim) -> None:
        sim.after(60, sim.set_down, sim.pools["final"], "breakdown")
        sim.after(150, sim.set_up, sim.pools["final"], "breakdown")

    hit = tray_line(policy=Replay(free.log), disturb=stop_final)
    print(f"  replay with 90 min breakdown of final assembly: same order on every station: "
          f"{pool_order(free.log) == pool_order(hit.log)}, makespan {free.t:.1f} -> {hit.t:.1f}")
    fast = tray_line(policy=Replay(free.log, strict=True), speed=0.8)
    early = sum(1 for a, b in zip(
        sorted((r[5], r[3], r[0]) for r in free.log if r[2] in ("process", "manual") and r[8]),
        sorted((r[5], r[3], r[0]) for r in fast.log if r[2] in ("process", "manual") and r[8])) if b[2] < a[2] - 1e-6)
    print(f"  strict replay with 20 % shorter process times: jobs started before their planned start: {early}, "
          f"makespan {fast.t:.1f}")
    other = tray_line(speed=0.8)
    print(f"  (free run with the shorter times: makespan {other.t:.1f})")


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "bench":
        arrivals = (float(sys.argv[2]), float(sys.argv[3])) if len(sys.argv) > 3 else (1.0, 2.0)
        t0 = time.perf_counter()
        sim = job_shop(5000.0, arrivals)
        dt = time.perf_counter() - t0
        done = sim.finished["product1"] + sim.finished["product2"]
        print(f"A job shop, 5000 min, arrivals {arrivals}: {dt:.3f}s wall, {sim.fired} kernel events, "
              f"{len(sim.log)} log intervals, {done} finished "
              f"({sim.fired / max(done, 1):.1f} events and {len(sim.log) / max(done, 1):.1f} intervals per product)")
        return
    which = sys.argv[1].upper() if len(sys.argv) > 1 else "ABCDEFGR"
    reports = {"A": report_a, "B": report_b, "C": report_c, "D": report_d, "E": report_e,
               "F": report_f, "G": report_g, "N": report_n, "R": report_r}
    for letter in which:
        reports[letter]()


if __name__ == "__main__":
    main()
