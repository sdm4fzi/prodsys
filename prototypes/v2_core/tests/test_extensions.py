"""Paced line, conveyor, tour -- and a new flow logic written as an extension."""

from conftest import rows, tok

import pytest

from prodsys2.rules import Rules
from prodsys2 import HOLD, Extension, Option, Policy, Pool, Sim, Time, Token
from prodsys2.extensions.conveyor import Conveyor
from prodsys2.extensions.takt import Takt
from prodsys2.extensions.tour import Tour


def test_only_the_extensions_a_model_asks_for_are_active(build):
    plain = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(1))])
    assert plain.extensions == {} and all(not h for h in plain.hooks.values())
    paced = build([Pool("line", at="a")], [Option("cut", (("line",),), takt=1.0, phases=(("s1", (), Time(1)),))])
    assert set(paced.extensions) == {"takt"}


def line(build, station_times, n=5, takt=1.0, **kw):
    phases = tuple((f"st{i + 1}", (), Time(t)) for i, t in enumerate(station_times))
    pools = [Pool("line", capacity=len(station_times), at="a")]
    return build(pools, [Option("body", (("line",),), phases=phases, takt=takt)],
                 [tok(i, ["body"]) for i in range(n)], **kw)


def test_paced_line_gives_one_piece_per_takt(build):
    sim = line(build, [0.8, 0.9, 0.7])
    sim.run()
    done = sorted(r["t1"] for r in rows(sim) if r["activity"] == "st3")
    assert [round(b - a, 6) for a, b in zip(done, done[1:])] == [1.0] * 4
    assert not rows(sim, "down")


def test_a_late_station_stops_the_whole_line(build):
    sim = line(build, [0.8, 1.3, 0.7])
    sim.run()
    stops = rows(sim, "down")
    assert stops and {r["op"] for r in stops} == {"line_stop"} and {r["info"] for r in stops} == {"st2"}
    done = sorted(r["t1"] for r in rows(sim) if r["activity"] == "st3")
    assert all(b - a >= 1.3 - 1e-9 for a, b in zip(done, done[1:]))


def belt(build, kind, n=4):
    pools = [Pool("belt", capacity=10, conveyor=kind, headway=1.0), Pool("m", at="b"), Pool("in_b", capacity=1)]
    options = [Option("move", (("belt",),), Time(5)), Option("slow", (("m",),), Time(4))]
    return build(pools, options, [tok(i, ["slow"]) for i in range(n)], slots={"b": "in_b"})


def test_conveyor_keeps_the_order_and_the_headway(build):
    sim = belt(build, "accumulate")
    sim.run()
    enter = [r["t0"] for r in rows(sim, "move")]
    assert enter == [0, 1, 2, 3]
    assert [r["token"] for r in rows(sim, "process")] == ["p0", "p1", "p2", "p3"]
    assert rows(sim, "blocked")  # the buffer at the end holds one: tokens queue on the belt


def test_a_conveyor_that_cannot_accumulate_stands(build):
    sim = belt(build, "stop")
    sim.run()
    assert {(r["op"], r["pools"]) for r in rows(sim, "down")} == {("blocked", ("belt",))}
    assert sim.finished["p"] == 4


NET = {"plant": (0, 0), "hub": (100, 0), "c1": (200, 0), "c2": (200, 50)}


def trucks(policy=None, window=None, n=4):
    pools = [Pool("truck", at="plant", speed=1.0, load={"pallets": 3})]
    options = [Option("move", (("truck",),), Time(piece=2.0)), Option("ship", site="c1"), Option("ship2", site="c2")]
    sim = Sim(pools, options, NET, policy=policy, deterministic=True)
    for i in range(n):
        sim.release(Token(f"o{i}", "order", "plant", ["ship" if i % 2 == 0 else "ship2"],
                          size={"pallets": 1}, window=window if i == 0 else None))
    return sim


def test_a_tour_takes_what_fits_and_visits_the_stops_once():
    sim = trucks()
    sim.run()
    tours = {r["info"] for r in rows(sim, "move")}
    # the first order leaves alone (nothing else waits yet); the other three fit on one tour
    assert tours == {"tour truck#1", "tour truck#2"}
    second = [r for r in rows(sim, "move") if r["info"] == "tour truck#2"]
    assert {r["token"] for r in second} == {"o1", "o2", "o3"}
    legs = sorted({(r["t0"], r["t1"], r["site"]) for r in second if r["t1"] - r["t0"] > 10})
    assert [site for _, _, site in legs] == ["c1", "c2"]  # each place once
    assert sim.finished["order"] == 4


def test_time_window_the_truck_waits_or_the_delivery_is_late():
    early = trucks(window=(400, 500), n=1)
    early.run()
    wait = rows(early, "waiting")
    assert [(r["t0"], r["t1"]) for r in wait] == [(200, 400)]
    assert not rows(early, "late")
    late = trucks(window=(0, 150), n=1)
    late.run()
    assert [(r["t0"], r["token"]) for r in rows(late, "late")] == [(150, "o0")]
    assert late.extensions["tour"].late[0][2] == 52  # arrives 200, unloaded 202


def test_stop_rule_delivers_where_the_window_closes_first():
    def run(stops):
        sim = Sim([Pool("truck", at="hub", speed=1.0, load={"pallets": 3})],
                  [Option("move", (("truck",),), Time(piece=2.0)), Option("ship", site="c1"),
                   Option("ship2", site="c2")], NET, policy=Rules(stops=stops), deterministic=True)
        sim.release(Token("far", "order", "plant", ["ship"], size={"pallets": 3}))  # keeps the truck busy
        sim.release(Token("o1", "order", "plant", ["ship"], size={"pallets": 1}))
        sim.release(Token("o2", "order", "plant", ["ship2"], size={"pallets": 1}, window=(0, 1000)))
        sim.run()
        tour = [r for r in rows(sim, "move") if r["info"] == "tour truck#2" and r["t1"] - r["t0"] > 10]
        return [r["site"] for r in sorted(tour, key=lambda r: r["t0"])], sim

    nearest, _ = run("nearest")
    by_window, sim = run("closing_window")
    assert list(dict.fromkeys(nearest)) == ["c1", "c2"]
    assert list(dict.fromkeys(by_window)) == ["c2", "c1"]
    assert not sim.extensions["tour"].late


def test_a_milk_run_leaves_by_the_timetable():
    pools = [Pool("truck", at="plant", speed=1.0, load={"tokens": 10}, departs=(300,))]
    sim = Sim(pools, [Option("move", (("truck",),)), Option("ship", site="hub")], NET, deterministic=True)
    for i in range(5):
        sim.release_at(20 + 100 * i, Token(f"o{i}", "order", "plant", ["ship"]))
    sim.run()
    tours = {}
    for r in sim.log:
        if r[10].startswith("tour"):
            tours.setdefault(r[10], [r[0], set()])[1].add(r[5])
    # three orders had gathered for the first run, two for the second (which first drives back empty)
    assert sorted((t0, len(tokens)) for t0, tokens in tours.values()) == [(300, 3), (600, 2)]
    assert sim.finished["order"] == 5


def test_tour_rules_are_the_policy():
    class OneByOne(Policy):
        def rule(self, family, key=None):
            return (lambda pool, d, waiting, sim: []) if family == "bundle" else None

    sim = trucks(OneByOne())
    sim.run()
    assert len({r["info"] for r in rows(sim, "move")}) == 4


def test_a_new_flow_logic_is_an_extension_not_a_kernel_change(build):
    """Curfew: the oven takes nothing new after minute 20.  Written here, the kernel is untouched."""

    class Curfew(Extension):
        name = "curfew"

        def may_start(self, d, opt, primary):
            if primary.id == "oven" and self.sim.t >= 20:
                return HOLD
            return None

    sim = build([Pool("oven", at="a")], [Option("bake", (("oven",),), Time(8))],
                [tok(i, ["bake"]) for i in range(5)], extensions=[Curfew()])
    sim.run(until=100)
    assert [r["t0"] for r in rows(sim, "process")] == [0, 8, 16]
    assert len(sim.hooks["may_start"]) == 1 and not sim.hooks["phase_done"]
    assert {Takt.name, Conveyor.name, Tour.name} == {"takt", "conveyor", "tour"}


def oven(build, batch, n=7, **kw):
    pools = [Pool("oven", at="a")]
    return build(pools, [Option("bake", (("oven",),), Time(10), batch=batch)],
                 [tok(i, ["bake"], **kw) for i in range(n)])


def test_a_batch_takes_what_waits_up_to_its_size(build):
    sim = oven(build, (1, 3))
    sim.run()
    runs = sorted({(r["t0"], r["t1"]) for r in rows(sim, "process")})
    sizes = [sum(1 for r in rows(sim, "process") if r["t0"] == t0) for t0, _ in runs]
    assert sizes == [1, 3, 3]  # the first token starts alone, the others had to wait and fill the oven
    assert sim.finished["p"] == 7 and sim.pools["oven"].peak == 1


def test_a_batch_waits_until_it_is_full_enough(build):
    sim = oven(build, (3, 3))
    sim.run(until=100)
    assert sim.finished["p"] == 6  # two full batches; the seventh token waits for two more
    assert {r["t0"] for r in rows(sim, "process")} == {0, 10}


def test_a_batch_that_is_not_full_starts_when_its_patience_ends(build):
    sim = oven(build, (3, 3, "", 25))
    sim.run(until=100)
    assert sim.finished["p"] == 7
    starts = sorted({r["t0"] for r in rows(sim, "process")})
    assert starts[:2] == [0, 10] and starts[2] == pytest.approx(25)  # the seventh waited 25, then went alone


def test_a_batch_does_not_mix_orders(build):
    pools = [Pool("oven", at="a")]
    sim = build(pools, [Option("bake", (("oven",),), Time(10), batch=(1, 5, "order"))],
                [tok(i, ["bake"], order="A" if i < 3 else "B") for i in range(1, 6)] )
    sim.run()
    by_start = {}
    for r in rows(sim, "process"):
        by_start.setdefault(r["t0"], set()).add(r["order"])
    assert all(len(orders) == 1 for orders in by_start.values())


def test_distances_can_be_a_table(build):
    """Road distance instead of the straight line."""
    pools = [Pool("m", at="b"), Pool("agv", at="a", speed=1.0)]
    options = [Option("cut", (("m",),), Time(1)), Option("move", (("agv",),))]
    sim = build(pools, options, [tok(1, ["cut"])], distances={("a", "b"): 35.0})
    sim.run()
    assert [(r["t0"], r["t1"]) for r in rows(sim, "move")] == [(0, 35)]
