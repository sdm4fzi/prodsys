"""What the review asked for, each on the same kernel.  Run: python -m examples.scenarios2 [letters]

  T  time models      durations are data: one model, run at its means or with its distributions
  Q  quantities       transfer lots (overlapped production), scrap in the lot, rest quantities
                      in stock, a buffer that counts floor area
  B  binding          the same two machines, bound early (at release) or late (first free takes it)
  V  availability     one of three units fails, a colleague takes over at shift end, a smaller
                      night crew, an AGV that charges, warm-up after a breakdown, one process fails
  L  paced line       five stations that index together, robots, line stops, an accumulating
                      conveyor with pitch and speed behind it
  M  multi-level      a sensor: three component lines with their own routes, a second BOM level,
                      final assembly as a precedence graph, rework inserted into the graph;
                      and trades that work on one container at the same time
  X  logistics        tours with a load capacity, stock with a reorder point, a plant of the
                      network replaced by its detail model
"""

from __future__ import annotations

import random
import sys
from collections import Counter, defaultdict

from prodsys2 import (Option, Policy, Pool, Setup, Sim, Time, Token, accounts, mine_precedence,
                    mine_routes)
from .scenarios import Nearest, share


def lead_times(sim: Sim, prefix: str = "") -> dict:
    span: dict = {}
    for t0, t1, _act, _op, _site, token, *_ in sim.log:
        if token and token.startswith(prefix):
            a, b = span.get(token, (t0, t1))
            span[token] = (min(a, t0), max(b, t1))
    return {k: b - a for k, (a, b) in span.items()}


def mean(xs) -> float:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


# ------------------------------------------------------------------ T: time models
def flow_line(seed=0, deterministic=False, horizon=2000.0) -> Sim:
    """Three stations.  Every duration is a row of data: a mean, a spread, a
    distribution, or measured samples.  The same model runs deterministic."""
    pools = [Pool(m, 1, "shop") for m in ("turn", "mill", "test")]
    options = [
        Option("turn", (("turn",),), Time(4.0, dist="lognormal", cv=0.35)),
        Option("mill", (("mill",),), Time(0.5, piece=0.9, dist="normal", cv=0.1)),  # 0.5 + 0.9 per piece
        Option("test", (("test",),), Time(dist="empirical", samples=(3.1, 3.4, 3.2, 5.9, 3.3, 3.0, 4.4))),
    ]
    sim = Sim(pools, options, {"shop": (0, 0)}, seed=seed, deterministic=deterministic)
    sim.breakdowns("mill", Time(300.0, dist="exponential"), Time(20.0, dist="lognormal", cv=0.5))
    sim.source(Time(5.0, dist="exponential"),
               lambda i: Token(f"job_{i}", "job", "shop", ["turn", "mill", "test"], qty=4))
    sim.run(until=horizon)
    return sim


def report_t() -> None:
    print("\nT  time models: one model, deterministic or stochastic")
    det = flow_line(deterministic=True)
    lt = lead_times(det, "job")
    done = {r[5] for r in det.log if r[3] == "test" and r[2] == "process"}
    print(f"  deterministic: {len(done)} jobs, lead time {mean(lt[j] for j in done):.1f} min "
          f"(same result for every seed: {flow_line(seed=5, deterministic=True).log == det.log})")
    runs = []
    for seed in range(20):
        sim = flow_line(seed=seed)
        lt = lead_times(sim, "job")
        done = {r[5] for r in sim.log if r[3] == "test" and r[2] == "process"}
        runs.append((len(done), mean(lt[j] for j in done)))
    lts = sorted(r[1] for r in runs)
    print(f"  stochastic, 20 seeds: {mean(r[0] for r in runs):.0f} jobs, lead time mean {mean(lts):.1f} min, "
          f"range {lts[0]:.1f} to {lts[-1]:.1f}")
    print("  the difference is waiting caused by variability and breakdowns; the model data is the same")


# ------------------------------------------------------------------ Q: quantities
def lot_shop(transfer=100, seed=3) -> Sim:
    """One order of 400 pieces.  The mill hands on transfer lots of 100 while
    it works on the rest; 3 % of the milled pieces are scrap; every good piece
    gets a label from a roll of 250 (a rest stays in stock); finished goods
    lie on 6 m2 of floor."""
    pools = [Pool(m, 1, m) for m in ("saw", "mill", "wash", "pack")]
    pools += [Pool("cart", 1, "saw", speed=40.0), Pool("fg_area", 6.0, unit="area")]
    options = [
        Option("move", (("cart",),), Time(0.5)),
        Option("saw", (("saw",),), Time(piece=0.10)),
        Option("mill", (("mill",),), Time(piece=0.45), transfer=transfer, scrap=0.03),
        Option("wash", (("wash",),), Time(6.0, piece=0.05)),
        Option("pack", (("pack",),), Time(piece=0.08), consumes=(("label", 1, "each"),)),
        Option("store", site="fg"),
    ]
    places = {"saw": (0, 0), "mill": (10, 0), "wash": (20, 0), "pack": (30, 0), "fg": (40, 0), "stock": (30, 5)}
    sim = Sim(pools, options, places, slots={"fg": "fg_area"}, seed=seed)
    for k in range(2):
        sim.release(Token(f"roll_{k}", "label", "pack", [], qty=250))
    sim.release(Token("L1", "housing", "saw", ["saw", "mill", "wash", "pack", "store"], order="FA-1",
                      qty=400, size={"area": 0.012}))
    sim.run()
    return sim


def report_q() -> None:
    print("\nQ  quantities: transfer lots, scrap, rest quantities, floor area")
    whole, sim = lot_shop(transfer=0), lot_shop()
    stored = [(r[1], r[5], r[9]) for r in sim.log if r[2] == "move" and r[4] == "fg"]
    good = sum(t.qty for t in sim.stock["housing"])
    scrap = sum(r[9] for r in sim.log if r[2] == "scrap")
    first = lambda s, op: min(r[0] for r in s.log if r[3] == op and r[2] == "process")
    print(f"  as one lot: wash starts at {first(whole, 'wash'):.0f} min, order finished at {whole.t:.0f} min")
    print(f"  transfer lots of 100: wash starts at {first(sim, 'wash'):.0f} min (the mill is still working), "
          f"finished at {sim.t:.0f} min")
    print(f"  parts stored: {[(round(t), tok, q) for t, tok, q in stored]}")
    print(f"  400 started = {good:.0f} good + {scrap:.0f} scrap; labels left in stock "
          f"{[t.qty for t in sim.stock['label']]} of 2 x 250")
    print(f"  floor area used at most {sim.pools['fg_area'].peak:.2f} of 6 m2")


# ------------------------------------------------------------------ B: binding
def two_machines(late: bool, seed=0, n=600) -> Sim:
    """A fast and a slow machine for the same step.  Early: the job is given
    to a machine when it arrives.  Late: it waits in the common buffer and the
    first machine that gets free takes it."""
    pools = [Pool("fast", 1, "shop"), Pool("slow", 1, "shop")]
    options = [Option("cut", (("fast",),), Time(4.0, dist="lognormal", cv=0.6), pull=late),
               Option("cut", (("slow",),), Time(7.0, dist="lognormal", cv=0.6), pull=late)]
    sim = Sim(pools, options, {"shop": (0, 0)}, seed=seed)
    rng = random.Random(seed + 100)
    t = 0.0
    for i in range(n):
        t += rng.expovariate(1 / 3.0)
        sim.release_at(t, Token(f"j{i}", "job", "shop", ["cut"]))
    sim.run()
    return sim


def report_b() -> None:
    print("\nB  binding: resource chosen at release (early) or by the first free machine (late)")
    for late in (False, True):
        lts, split = [], Counter()
        for seed in range(10):
            sim = two_machines(late, seed)
            lts += lead_times(sim).values()
            split.update(r[8][0] for r in sim.log if r[2] == "process")
        print(f"  {'late ' if late else 'early'}: mean flow time {mean(lts):5.1f} min, "
              f"share on the fast machine {split['fast'] / sum(split.values()):.0%}")


# ------------------------------------------------------------------ V: availability
def presses(per_unit: bool, seed=1, horizon=4000.0) -> Sim:
    pools = [Pool("press", 3, "shop")]
    sim = Sim(pools, [Option("press", (("press",),), Time(6.0))], {"shop": (0, 0)}, seed=seed)
    if per_unit:  # every unit fails on its own
        for u in range(3):
            sim.breakdowns("press", Time(240.0, dist="exponential"), Time(45.0), f"breakdown#{u + 1}", units=1)
    else:  # the whole pool fails three times as often
        sim.breakdowns("press", Time(80.0, dist="exponential"), Time(45.0))
    sim.source(Time(2.6), lambda i: Token(f"p{i}", "part", "shop", ["press"]))
    sim.run(until=horizon)
    return sim


def oven(handover: bool) -> Sim:
    """A 10 h job that needs an operator all the time; early and late shift."""
    pools = [Pool("oven", 1, "shop"), Pool("op_early", 1, "shop"), Pool("op_late", 1, "shop")]
    options = [Option("anneal", (("oven",), ("op_early", "op_late")), Time(600.0))]
    sim = Sim(pools, options, {"shop": (0, 0)}, handover=("off_shift",) if handover else ())
    sim.shifts(["op_early"], on=[(360, 840)])
    sim.shifts(["op_late"], on=[(840, 1320)])
    sim.release_at(400.0, Token("charge_1", "charge", "shop", ["anneal"]))
    sim.run()
    return sim


def night_crew(horizon=2880.0) -> Sim:
    """Three operators by day, one at night: two units of the pool leave."""
    pools = [Pool("operators", 3, "shop")]
    sim = Sim(pools, [Option("check", (("operators",),), Time(30.0))], {"shop": (0, 0)})
    sim.shifts(["operators"], on=[(360, 1320)], reason="night", units=2)
    sim.source(Time(12.0), lambda i: Token(f"c{i}", "check", "shop", ["check"]))
    sim.run(until=horizon)
    return sim


def agv_charging(horizon=1440.0) -> Sim:
    """The AGV goes to the charger after every 120 min of driving."""
    pools = [Pool("agv", 1, "a", speed=30.0), Pool("charger", 1, "dock")]
    options = [Option("move", (("agv",),), Time(0.5)), Option("drop", site="b"),
               Option("charge", (("agv",),), site="dock",
                      phases=(("charging", (("charger",),), Time(25.0)),))]
    sim = Sim(pools, options, {"a": (0, 0), "b": (60, 0), "dock": (30, 20)})
    sim.every("agv", 0, lambda k: Token(f"charge_{k}", "service", "dock", ["charge"], priority=9), minutes=120.0)
    sim.source(Time(6.0), lambda i: Token(f"box{i}", "box", "a", ["drop"]))
    sim.run(until=horizon)
    return sim


def warm_up(horizon=3000.0) -> Sim:
    """After a breakdown the extruder is cold: it needs its start-up again."""
    pools = [Pool("extruder", 1, "shop")]
    options = [Option("extrude", (("extruder",),), Time(8.0), mode="hot")]
    sim = Sim(pools, options, {"shop": (0, 0)}, setups={("extruder", None, None): Setup(Time(35.0))}, seed=2)
    sim.breakdowns("extruder", Time(400.0, dist="exponential"), Time(30.0), cold=True)
    sim.source(Time(10.0), lambda i: Token(f"e{i}", "profile", "shop", ["extrude"]))
    sim.run(until=horizon)
    return sim


def process_breakdown(horizon=2000.0) -> Sim:
    """Only the grinding head fails; the machine keeps drilling."""
    pools = [Pool("machine", 1, "shop"), Pool("machine.grind", 1, "shop")]
    options = [Option("drill", (("machine",),), Time(3.0)),
               Option("grind", (("machine",), ("machine.grind",)), Time(3.0))]
    sim = Sim(pools, options, {"shop": (0, 0)}, seed=4)
    sim.breakdowns("machine.grind", Time(200.0, dist="exponential"), Time(120.0))
    sim.source(Time(8.0), lambda i: Token(f"d{i}", "drilled", "shop", ["drill"]))
    sim.source(Time(8.0), lambda i: Token(f"g{i}", "ground", "shop", ["grind"]))
    sim.run(until=horizon)
    return sim


def report_v() -> None:
    print("\nV  availability and resource states")
    for per_unit in (False, True):
        sim = presses(per_unit)
        acc = accounts(sim.log, "press", sim.t, 3)
        down = sum(v for k, v in acc.items() if k.startswith("down"))
        print(f"  three presses, {'one unit fails at a time' if per_unit else 'all fail together   '}: "
              f"{sim.finished['part']} parts, down {down:.0%}, working {acc.get('process', 0):.0%}")
    for handover in (False, True):
        sim = oven(handover)
        who = [(r[8][1], round(r[0]), round(r[1]), r[10]) for r in sim.log if r[2] == "process"]
        print(f"  10 h job over the shift change, {'with' if handover else 'without'} handover: done at "
              f"{sim.t / 60:.1f} h  {who}")
    sim = night_crew()
    done = [r[1] % 1440 for r in sim.log if r[2] == "process" and r[10] != "interrupted"]
    day = sum(1 for t in done if 360 <= t < 1320)
    print(f"  crew of 3, only 1 at night: checks per hour by day {day / 32:.1f}, at night "
          f"{(len(done) - day) / 16:.1f}; in use at most {sim.pools['operators'].peak}")
    sim = agv_charging()
    print(f"  AGV with charging: {share(accounts(sim.log, 'agv', sim.t))}; "
          f"charges {sum(1 for r in sim.log if r[2] == 'charging')}")
    sim = warm_up()
    n_down = sum(1 for r in sim.log if r[2] == "down")
    n_setup = sum(1 for r in sim.log if r[2] == "setup" and r[10] != "interrupted")
    print(f"  extruder: {n_down} breakdowns, {n_setup} start-ups (1 at the beginning + 1 after each breakdown); "
          f"{share(accounts(sim.log, 'extruder', sim.t))}")
    sim = process_breakdown()
    print(f"  grinding head down {accounts(sim.log, 'machine.grind', sim.t).get('down:breakdown', 0):.0%} of the time: "
          f"drilled {sim.finished['drilled']}, ground {sim.finished['ground']}")


# ------------------------------------------------------------------ L: paced line and conveyor
STATIONS = ("st1 load", "st2 weld", "st3 weld", "st4 check", "st5 unload")


def body_line(n=240, finish=0.9, belt="accumulate", seed=5) -> Sim:
    """A paced line: all five stations index together every 60 s.  A station
    that is not done, a robot that is down or a full hand-over place stops the
    whole line.  Behind it an accumulating conveyor (12 m, 6 m/min, one body
    per 1.5 m) feeds the finishing station."""
    pools = [Pool("line", 5, "line"), Pool("r1", 1, "line"), Pool("r2a", 1, "line"), Pool("r2b", 1, "line"),
             Pool("r3", 1, "line"), Pool("inspector", 1, "line"), Pool("line_out", 1),
             Pool("belt", 8, conveyor=belt, headway=1.5 / 6.0), Pool("fin_in", 2), Pool("finish", 1, "fin")]
    options = [
        Option("body", (("line",),), takt=1.0, phases=(
            (STATIONS[0], (("r1",),), Time(0.6)),
            (STATIONS[1], (("r2a", "r2b"),), Time(0.8, dist="normal", sd=0.05)),
            (STATIONS[2], (("r3",),), Time(0.85, dist="normal", sd=0.08)),
            (STATIONS[3], (("inspector",),), Time(0.7, dist="normal", sd=0.1)),
            (STATIONS[4], (), Time(0.3)))),
        Option("move:line>fin", (("belt",),), Time(12.0 / 6.0)),
        Option("finish", (("finish",),), Time(finish, dist="normal", sd=0.2)),
    ]
    sim = Sim(pools, options, {"line": (0, 0), "fin": (12, 0)}, slots={"fin": "fin_in"},
              out_slots={"line": "line_out"}, seed=seed)
    sim.breakdowns("r3", Time(60.0, dist="exponential"), Time(4.0, dist="exponential"))
    for i in range(n):
        sim.release(Token(f"body_{i:03d}", "body", "line", ["body", "finish"]))
    sim.run()
    return sim


def report_l() -> None:
    print("\nL  paced line with robots, conveyor with pitch and speed")
    for finish, belt in ((0.9, "accumulate"), (1.08, "accumulate"), (1.08, "stop")):
        sim = body_line(finish=finish, belt=belt)
        stops = defaultdict(lambda: [0, 0.0])
        for r in sim.log:
            if r[2] == "down" and r[3] == "line_stop":
                stops[r[10]][0] += 1
                stops[r[10]][1] += r[1] - r[0]
        entries = sorted(r[0] for r in sim.log if r[2] == STATIONS[0])
        gaps = [b - a for a, b in zip(entries, entries[1:])]
        print(f"  finishing {finish:.2f} min, conveyor '{belt}': {len(entries)} bodies in {sim.t:.0f} min "
              f"({len(entries) / sim.t * 60:.1f} per hour, ideal 60); shortest entry gap {min(gaps):.2f} min")
        print(f"    line stops: " + ", ".join(f"{k}: {n} x, {m:.0f} min" for k, (n, m) in sorted(stops.items()))
              + f"; conveyor holds at most {sim.pools['belt'].peak}/8")
    order_in = [r[5] for r in sorted(sim.log, key=lambda r: r[0]) if r[2] == STATIONS[0]]
    order_out = [r[5] for r in sorted(sim.log, key=lambda r: r[1]) if r[2] == "move" and r[10] != "interrupted"]
    print(f"    bodies leave the conveyor in the order they entered the line: {order_in == order_out}")


# ------------------------------------------------------------------ M: multi-level assembly
SENSOR_GRAPH = {
    "base": (), "mount_pcb": ("base",), "mount_optics": ("base",), "wire": ("mount_pcb",),
    "adjust": ("mount_pcb", "mount_optics"), "seal": ("wire", "adjust"), "test": ("seal",),
    "pack": ("test",), "ship": ("pack",),
}


def sensor(n=24, seed=11) -> Sim:
    """A sensor with three component lines and a final assembly whose steps
    form a precedence graph.

      housing  casting delivered in batches -> mill -> wash -> supermarket
      pcb      smt -> in-circuit test (3 % scrap) -> supermarket
      optics   glue (needs a lens and a holder: second BOM level) -> supermarket
      cable    bought, 2 per sensor, reorder point
      sensor   base -> mount pcb | mount optics (any order) -> wire, adjust -> seal -> test
               -> pack -> ship;  a failed test inserts reseal + test into the graph
    """
    stations = ("mill", "wash", "smt", "ict", "glue", "asm1", "asm2", "bench", "tester", "pack")
    pools = [Pool(s, 1, s) for s in stations]
    pools += [Pool("agv", 2, "market", speed=60.0, reaction=0.2), Pool("kanban", 80)]
    options = [
        Option("move", (("agv",),)),
        Option("mill", (("mill",),), Time(3.0, dist="normal", sd=0.3)),
        Option("wash", (("wash",),), Time(1.0)),
        Option("smt", (("smt",),), Time(1.5)),
        Option("ict", (("ict",),), Time(0.8), scrap=0.03),
        Option("glue", (("glue",),), Time(2.5, dist="lognormal", cv=0.2),
               consumes=(("lens", 1, "piece"), ("holder", 1, "piece"))),
        Option("store", site="market"),
        Option("base", site="market", consumes=(("housing", 1),)),
        Option("mount_pcb", (("asm1",),), Time(1.2), consumes=(("pcb", 1),)),
        Option("mount_optics", (("asm1",),), Time(1.6), consumes=(("optics", 1),)),
        Option("mount_optics", (("asm2",),), Time(1.4), consumes=(("optics", 1),)),
        Option("wire", (("asm1",),), Time(1.0), consumes=(("cable", 2, "piece"),)),
        Option("wire", (("asm2",),), Time(1.1), consumes=(("cable", 2, "piece"),)),
        Option("adjust", (("bench",),), Time(2.0, dist="normal", sd=0.4)),
        Option("adjust", (("asm2",),), Time(2.6)),
        Option("seal", (("bench",),), Time(0.8)),
        Option("test", (("tester",),), Time(1.5), branch=((0.1, ("reseal", "test")),)),
        Option("reseal", (("bench",),), Time(1.2)),
        Option("pack", (("pack",),), Time(0.5)),
        Option("ship", site="dock"),
    ]
    places = {"inbound": (0, 4), "mill": (4, 0), "wash": (8, 0), "smt": (4, 4), "ict": (8, 4), "glue": (6, 8),
              "market": (12, 4), "asm1": (16, 2), "asm2": (16, 6), "bench": (20, 4), "tester": (24, 4),
              "pack": (28, 4), "dock": (32, 4)}
    sim = Sim(pools, options, places, slots={"market": "kanban"}, seed=seed)
    for typ in ("lens", "holder"):
        lot = Token(f"{typ}_lot", typ, "market", [], qty=n + 6)
        sim.place(lot)
        sim.release(lot)
    sim.reorder("cable", 10, 20, lambda k, q: Token(f"cable_{k}", "cable", "inbound", ["store"], qty=q))
    for i in range(n):
        sim.release_at(30.0 * (i // 8), Token(f"cast_{i}", "housing", "inbound", ["mill", "wash", "store"]))
        sim.release_at(2.0 * i, Token(f"opt_{i}", "optics", "market", ["glue", "store"]))
    for i in range(n + 3):  # a few more boards than sensors: some are scrapped at the test
        sim.release_at(1.5 * i, Token(f"pcb_{i}", "pcb", "inbound", ["smt", "ict", "store"]))
    for i in range(n):
        sim.release_at(10.0 + 3.0 * i, Token(f"S{i + 1:02d}", "sensor", "market", [], order=None,
                                             graph=dict(SENSOR_GRAPH)))
    sim.run()
    return sim


def container_trades(width: int, n=3) -> Sim:
    """Electrician and plumber work on the same container, one after the
    other (width 1) or at the same time (width 2)."""
    trades = ("carpenter", "electrician", "plumber")
    pools = [Pool(t, 1, "shop", speed=50.0) for t in trades]
    options = [Option("floor", (("carpenter",),), Time(180.0), site="token"),
               Option("electric", (("electrician",),), Time(240.0), site="token"),
               Option("plumbing", (("plumber",),), Time(200.0), site="token"),
               Option("close", (("carpenter",),), Time(120.0), site="token")]
    places = {"shop": (0, 0), **{f"bay{i}": (20 + 10 * i, 0) for i in range(n)}}
    sim = Sim(pools, options, places)
    graph = {"floor": (), "electric": ("floor",), "plumbing": ("floor",), "close": ("electric", "plumbing")}
    for i in range(n):
        sim.release(Token(f"K{i + 1}", "container", f"bay{i}", [], graph=dict(graph), width=width))
    sim.run()
    return sim


def report_m() -> None:
    print("\nM  multi-level assembly with a precedence graph")
    sim = sensor()
    orders = Counter(tuple(op for op in ops if op in SENSOR_GRAPH or op == "reseal")
                     for ops in mine_routes(sim.log)["sensor"].elements())
    mined = mine_precedence([r for r in sim.log if r[6] == "sensor" and r[3] != "reseal"])["sensor"]
    diff = {n: sorted(set(mined[n]) ^ set(pre)) for n, pre in SENSOR_GRAPH.items() if set(mined[n]) != set(pre)}
    reworks = sum(1 for r in sim.log if r[3] == "reseal" and r[2] == "process")
    scrap = sum(r[9] for r in sim.log if r[2] == "scrap")
    print(f"  {sim.finished['sensor']} sensors in {sim.t:.0f} min; assembly orders seen: {len(orders)}")
    for seq, k in orders.most_common(3):
        print(f"    {k:2} x {' > '.join(seq)}")
    print(f"  precedence graph mined from the log: {len(SENSOR_GRAPH) - len(diff)} of {len(SENSOR_GRAPH)} nodes as "
          f"modelled; stricter than the model at {diff} (an order that was allowed but never chosen)")
    print(f"  reworks inserted into the graph: {reworks}; boards scrapped at the test: {scrap:.0f}; "
          f"cable reorders: {sim.reorders['cable'][4]}; lens rest in stock: {sim.stock['lens'][0].qty}")
    print(f"  supermarket holds at most {sim.pools['kanban'].peak:.0f} kanban places; where sensors were adjusted: "
          f"{dict(Counter(r[8][0] for r in sim.log if r[3] == 'adjust' and r[2] == 'process'))}")
    for width in (1, 2):
        s = container_trades(width)
        print(f"  three containers, trades in the precedence graph, at most {width} at a time per container: "
              f"{s.t / 60:.1f} h")


# ------------------------------------------------------------------ X: logistics
class Consolidate(Nearest):
    """Departure rule of the trucks: goods wait at their origin until a
    load of ``fill`` pallets is there or the oldest has waited ``wait`` minutes."""

    holds_back = True  # goods wait for a full load

    def __init__(self, fill=24, wait=600.0):
        self.fill, self.wait, self.wakes = fill, wait, {}

    def sequence(self, pool, demands, sim):
        if not pool.load:
            return super().sequence(pool, demands, sim)
        by = defaultdict(list)
        for d in demands:
            by[d.site].append(d)
        out = []
        for site, ds in by.items():
            oldest = min(d.t for d in ds)
            if sum(d.token.qty for d in ds) >= self.fill or sim.t - oldest >= self.wait - 1e-9:
                out += ds
            elif self.wakes.get((pool.id, site)) != oldest:
                self.wakes[(pool.id, site)] = oldest
                sim.after(oldest + self.wait - sim.t, sim.dispatch, pool)
        return sorted(out, key=lambda d: d.t)


def network2(n=14, seed=8, tours=True, zoom=False, policy=None) -> Sim:
    """The network of scenario N with what logistics needs.

      tours     a truck has a load capacity (33 pallets) and takes several
                orders on one trip, with one stop per pick-up and drop
      stock     each plant keeps raw material; when stock plus open orders
                falls to the reorder point, the supplier ships a lot
      zoom      plant A is no longer one pool but its detail model: two
                moulding machines, an assembly, a forklift.  The network
                outside does not change: the plant is a region with a gate.
    """
    trucks = ("truck1", "truck2", "truck3", "truck4")
    load = {"pallets": 33} if tours else None
    pools = [Pool("plantB", 1, "plantB"), Pool("hubcrew", 2, "hub"), Pool("dock:hub", 4), Pool("edi", 99, "office")]
    pools += [Pool(t, 1, at, speed=1.0, load=load) for t, at in zip(trucks, ("supplier", "plantA", "plantB", "hub"))]
    options = [Option("move", ((t,),), Time(30.0)) for t in trucks]  # 30 min unloading per order
    options += [Option(f"move:office>{p}", (("edi",),)) for p in ("plantA", "plantB")]
    options += [
        Option("make:P1", (("plantB",),), Time(piece=26.0), consumes=(("rawB", 1, "each"),)),
        Option("make:P2", (("plantB",),), Time(piece=30.0), consumes=(("rawB", 1, "each"),)),
        Option("crossdock", (("hubcrew",),), Time(45.0)),
        Option("deliver:N", site="custN"), Option("deliver:S", site="custS"),
        Option("inbound:A", site="plantA"), Option("inbound:B", site="plantB"),
    ]
    places = {"office": (200, 100), "supplier": (0, 100), "plantA": (200, 0), "plantB": (200, 200),
              "hub": (400, 100), "custN": (600, 0), "custS": (600, 200)}
    regions = None
    inner = ["plantB"]
    if zoom:
        pools += [Pool("plantA", 3), Pool("a.mould1", 1, "a.mould"), Pool("a.mould2", 1, "a.mould"),
                  Pool("a.asm", 1, "a.asm"), Pool("a.fork", 1, "plantA", speed=0.1)]
        options += [
            Option("make:P1", site="plantA", acquire=("plantA",), consumes=(("rawA", 1, "each"),),
                   expand=("A/mould", "A/asm", "A/exit")),
            Option("A/mould", (("a.mould1",),), Time(piece=12.0)), Option("A/mould", (("a.mould2",),), Time(piece=12.0)),
            Option("A/asm", (("a.asm",),), Time(piece=7.0)),
            Option("A/exit", site="plantA", release=("plantA",)),
            Option("move@plantA", (("a.fork",),), Time(2.0)),
        ]
        places.update({"a.mould": (200.2, 0.1), "a.asm": (200.4, 0.1)})
        regions = {"plantA": ("plantA", ["a.mould", "a.asm"])}
        inner += ["a.mould1", "a.mould2", "a.asm", "a.fork"]
    else:
        pools.append(Pool("plantA", 2, "plantA"))
        options.append(Option("make:P1", (("plantA",),), Time(piece=20.0), consumes=(("rawA", 1, "each"),)))
        inner.append("plantA")
    sim = Sim(pools, options, places, slots={"hub": "dock:hub"}, policy=policy or Nearest(), seed=seed,
              regions=regions)
    sim.shifts(inner + ["hubcrew"], on=[(360, 1320)])   # 6:00 - 22:00
    sim.shifts(list(trucks), on=[(300, 1260)])          # 5:00 - 21:00
    for plant in "AB":
        sim.release(Token(f"raw{plant}_0", f"raw{plant}", f"plant{plant}", [], qty=45, size={"pallets": 1}))
        sim.reorder(f"raw{plant}", 30, 30, lambda k, q, plant=plant: Token(
            f"raw{plant}_{k}", f"raw{plant}", "supplier", [f"inbound:{plant}"], qty=q, size={"pallets": 1}))
    rng = random.Random(seed)
    for i in range(n):
        product = "P2" if i % 4 == 3 else "P1"
        region = "N" if i % 2 == 0 else "S"
        sim.release_at(360 + 300.0 * i, Token(f"SO{i + 1:02d}", product, "office",
                                              [f"make:{product}", "crossdock", f"deliver:{region}"],
                                              order=f"SO{i + 1:02d}", qty=rng.choice((10, 16, 22, 30)),
                                              size={"pallets": 1}))
    sim.run()
    return sim


def truck_hours(sim: Sim) -> tuple[float, float]:
    legs = {(r[0], r[1], r[2], r[8]) for r in sim.log if r[2] in ("move", "travel") and r[8][0].startswith("truck")}
    return (sum(b - a for a, b, act, _ in legs if act == "move") / 60,
            sum(b - a for a, b, act, _ in legs if act == "travel") / 60)


def report_x() -> None:
    print("\nX  logistics: tours with load capacity, reorder point, a plant in detail")
    for name, tours, policy in (("one order per trip           ", False, None),
                                ("tours, leave at once         ", True, None),
                                ("tours, wait for 24 pallets   ", True, Consolidate())):
        sim = network2(tours=tours, policy=policy)
        days = [v / 1440 for v in lead_times(sim, "SO").values()]
        loaded, empty = truck_hours(sim)
        line = (f"  {name}: {sim.t / 1440:.1f} days, "
                f"lead time mean {mean(days):.1f} d; trucks {loaded:.0f} h loaded + {empty:.0f} h empty")
        if tours:
            on_tour = defaultdict(set)
            for r in sim.log:
                if r[10].startswith("tour") and r[2] == "move":
                    on_tour[r[10]].add((r[5], r[9]))
            multi = [v for v in on_tour.values() if len(v) > 1]
            line += (f"; {len(multi)} of {len(on_tour)} tours carry several loads, "
                     f"fullest {max(sum(q for _, q in v) for v in on_tour.values()):.0f} pallets")
        print(line)
    lots = sorted({r[5] for r in sim.log if r[6].startswith("raw") and r[2] == "release" and not r[5].endswith("_0")})
    print(f"  raw material lots ordered at the reorder point: {lots}; "
          f"left in stock A {sum(t.qty for t in sim.stock['rawA']):.0f}, B {sum(t.qty for t in sim.stock['rawB']):.0f}")
    zoom = network2(zoom=True)
    days = [v / 1440 for v in lead_times(zoom, "SO").values()]
    inside = Counter(r[8][0] for r in zoom.log if r[3].startswith("A/") and r[2] == "process" and r[8]
                     and r[10] != "interrupted")
    print(f"  plant A as detail model: {zoom.t / 1440:.1f} days, lead time mean {mean(days):.1f} d; "
          f"work inside the plant {dict(inside)}, orders in the plant at most {zoom.pools['plantA'].peak}/3")
    print(f"    forklift {share(accounts(zoom.log, 'a.fork', zoom.t))}")
    print(f"    mined route of P1: {dict(mine_routes(zoom.log)['P1'])}")


REPORTS = {"T": report_t, "Q": report_q, "B": report_b, "V": report_v, "L": report_l, "M": report_m, "X": report_x}


def main() -> None:
    for letter in (sys.argv[1].upper() if len(sys.argv) > 1 else "TQBVLMX"):
        REPORTS[letter]()


if __name__ == "__main__":
    main()
