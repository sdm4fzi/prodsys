"""Scenarios the core is challenged with.  Run: python -m examples.challenge

Each probe builds the smallest plant that shows the case, runs it and
measures what happened.  The verdict is one of

  works     a column or a rule does it
  detour    it can be modelled, but not the way one would say it
  missing   the core cannot do it yet (the measured run shows what happens instead)
  slow      it runs, but not at a speed one can work with

A probe that turns to "works" becomes a test in tests/.
"""

from __future__ import annotations

import time

from prodsys2 import Option, Pool, Sim, Time, Token
from prodsys2.rules import Rules

PLACES = {"a": (0, 0), "b": (30, 0), "c": (60, 0), "d": (90, 0)}


def work(sim: Sim, activity: str = "process") -> list:
    return [(r[5], r[0], r[1], r[8]) for r in sim.log if r[2] == activity and r[8]]


def rush_order() -> tuple:
    """A rush order arrives while a long job runs: does it interrupt the job?"""
    sim = Sim([Pool("m", at="a")], [Option("cut", (("m",),), Time(100))], PLACES, deterministic=True,
              policy=Rules(preempt={"m": "priority"}))
    sim.release(Token("normal", "p", "a", ["cut"]))
    sim.release_at(5, Token("rush", "p", "a", ["cut"], priority=9))
    sim.run()
    start = next(t0 for tok, t0, _, _ in work(sim) if tok == "rush")
    rest = [(t0, t1) for tok, t0, t1, _ in work(sim) if tok == "normal"]
    return ("missing" if start >= 100 else "works",
            f"rush order released at 5 starts at {start:g}; the long job runs {rest}: the rule 'preempt' of the "
            f"machine lets the more urgent job interrupt, the interrupted one goes on with what is left")


def queue_time_limit() -> tuple:
    """Glue must be pressed within 20 minutes after it was applied."""
    options = [Option("glue", (("g",),), Time(5)), Option("press", (("p",),), Time(30))]
    sim = Sim([Pool("g", at="a"), Pool("p", at="a")], options, PLACES, deterministic=True)
    for i in range(4):
        sim.release(Token(f"t{i}", "p", "a", ["glue", "press"]))
    sim.run()
    glued = {tok: t1 for tok, _, t1, pools in work(sim) if pools == ("g",)}
    waits = [t0 - glued[tok] for tok, t0, _, pools in work(sim) if pools == ("p",)]
    return ("missing", f"waits between glue and press: {[round(w) for w in waits]} - nothing limits them; "
                       f"the violation can only be read from the log afterwards")


def worker_speed() -> tuple:
    """The expert needs 6 minutes, the trainee 10."""
    options = [Option("fit", (("bench",), ("expert",)), Time(6)), Option("fit", (("bench2",), ("trainee",)), Time(10))]
    pools = [Pool("bench", at="a"), Pool("bench2", at="a"), Pool("expert", at="a"), Pool("trainee", at="a")]
    sim = Sim(pools, options, PLACES, deterministic=True)
    for i in range(6):
        sim.release(Token(f"t{i}", "p", "a", ["fit"]))
    sim.run()
    spans = sorted({(pools[1], t1 - t0) for _, t0, t1, pools in work(sim)})
    return ("detour", f"{spans}: a time is a column of the row, not of the helper - one row (and one place) "
                      f"per worker; at one shared bench the row cannot tell who came")


def alternative_plans() -> tuple:
    """A part is made on the 5-axis machine in one step, or on mill and drill in two."""
    options = [Option("make", (("five_axis",),), Time(12)),
               Option("make", (("mill",),), Time(8), expand=("drill",)),
               Option("drill", (("drill",),), Time(6))]
    pools = [Pool("five_axis", at="a"), Pool("mill", at="b"), Pool("drill", at="b")]
    sim = Sim(pools, options, PLACES, deterministic=True, policy=Rules(route={"*": "least_work"}))
    for i in range(6):
        sim.release(Token(f"t{i}", "p", "a" if i % 2 == 0 else "b", ["make"]))
    sim.run()
    used = sorted({pools[0] for _, _, _, pools in work(sim)})
    return ("detour" if len(used) == 3 else "missing",
            f"pools used: {used} - an alternative plan is a second row whose 'expand' adds its further steps; "
            f"routing chooses by the first step only, it does not compare whole plans")


def traffic() -> tuple:
    """Two AGVs use the same single-lane aisle in opposite directions."""
    options = [Option("move", (("agv1",),)), Option("move", (("agv2",),)),
               Option("east", site="d"), Option("west", site="a")]
    aisles = [["a", "b"], ["b", "c"], ["c", "d"]]
    sim = Sim([Pool("agv1", at="a", speed=1.0), Pool("agv2", at="d", speed=1.0)], options, PLACES,
              deterministic=True, ext={"paths": {"edges": aisles, "stretches": {"lane": aisles}}})
    sim.release(Token("x", "p", "a", ["east"]))
    sim.release(Token("y", "p", "d", ["west"]))
    sim.run()
    legs = [(pools[0], t0, t1) for _, t0, t1, pools in work(sim, "move")]
    both = [(a, b) for a in legs for b in legs
            if a[0] == "agv1" and b[0] == "agv2" and min(a[2], b[2]) > max(a[1], b[1])]
    waited = sum(r[1] - r[0] for r in sim.log if r[2] == "waiting")
    return ("missing" if both else "works",
            f"agv1 and agv2 are in the lane at the same time in {len(both)} legs; one waits {waited:g} min at its "
            f"end: the lane is a stretch of the paths extension = one pool, a leg holds it")


def batch_time_by_content() -> tuple:
    """An oven run lasts as long as its longest recipe."""
    options = [Option("bake", (("oven",),), Time(30), batch=(1, 4)), Option("cure", (("oven",),), Time(90), batch=(1, 4))]
    sim = Sim([Pool("oven", at="a")], options, PLACES, deterministic=True)
    sim.release(Token("blocker", "p", "a", ["bake"]))
    for i, op in enumerate(("bake", "cure", "bake")):
        sim.release(Token(f"t{i}", "p", "a", [op]))
    sim.run()
    runs = sorted({(t0, t1) for _, t0, t1, _ in work(sim)})
    return ("missing", f"oven runs {runs}: a batch is formed per row, recipes are not mixed and the "
                       f"duration is the one of the leading token")


def long_queue() -> tuple:
    """A tool is missing and thousands of tokens pile up in front of the machine."""
    sim = Sim([Pool("m", at="a"), Pool("tool", at="a")], [Option("cut", (("m",), ("tool",)), Time(1))], PLACES,
              deterministic=True)
    sim.set_down(sim.pools["tool"], "breakdown")
    n = 3000
    for i in range(n):
        sim.release_at(i * 0.1, Token(f"t{i}", "p", "a", ["cut"]))
    t = time.perf_counter()
    sim.run(until=1000)
    wall = time.perf_counter() - t
    sim.set_up(sim.pools["tool"], "breakdown")
    t = time.perf_counter()
    sim.run()
    off = time.perf_counter() - t
    return ("works" if wall < 0.5 else "slow",
            f"{n} tokens arrive and wait: {wall:.2f} s - an arrival at a queue that cannot start is offered alone. "
            f"The tool comes back and the queue runs off in {off:.2f} s: every start still asks the rule for the "
            f"order of the whole queue (quadratic, noticeable from about 10 000 waiting at one machine)")


PROBES = (rush_order, queue_time_limit, worker_speed, alternative_plans, traffic, batch_time_by_content, long_queue)


def main() -> None:
    for probe in PROBES:
        verdict, evidence = probe()
        print(f"{verdict:8} {probe.__doc__.strip()}\n         {evidence}")


if __name__ == "__main__":
    main()
