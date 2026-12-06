"""A model as one object / one file, and the checks on it."""

import contextlib
import io
import json
import sys

import pytest

from prodsys2 import Option, Pool, Setup, Sim, Time
from prodsys2.model import Calendar, Failure, Model, Order, Product, Reorder, Service, Source, Stock
from prodsys2.validate import check, errors, tables_of


def plant() -> Model:
    """Two machines, a worker, an AGV, a shift, breakdowns, material with a reorder point."""
    return Model(
        name="test plant",
        pools=[Pool("saw", at="saw", mode="steel"), Pool("mill", capacity=2, at="mill"), Pool("worker"),
               Pool("agv", at="in", speed=60.0), Pool("buf_mill", capacity=4)],
        options=[
            Option("cut", (("saw",), ("worker",)), Time(4, dist="normal", sd=0.5), mode="steel"),
            Option("mill", (("mill",),), Time(piece=6.0), consumes=(("insert", 1, "piece"),), scrap=0.02,
                   branch=((0.1, ("deburr",)),)),
            Option("deburr", (("worker",),), Time(2), site="mill"),
            Option("ship", site="out"),
            Option("deliver", site="token", duration=Time(30)),
            Option("grease", (("mill",),), Time(15), units=2),
            Option("move", (("agv",),), Time(0.5)),
        ],
        places={"in": (0, 0), "saw": (10, 0), "mill": (20, 5), "out": (30, 0)},
        setups={("saw", None, None): Setup(Time(12), (("worker",),))},
        slots={"mill": "buf_mill"},
        products={"bracket": Product("bracket", ("cut", "mill", "ship"), at="in"),
                  "insert": Product("insert", ("deliver",), at="mill", qty=50)},
        sources=[Source("bracket", Time(8, dist="exponential"))],
        orders=[Order("rush1", "bracket", release=100.0, priority=5, due=200.0)],
        stock=[Stock("insert", qty=20)],
        reorders=[Reorder("insert", point=10, qty=50)],
        calendars=[Calendar(("worker",), ((0, 480),))],
        failures=[Failure("saw", Time(600, dist="exponential"), Time(30, dist="exponential"))],
        services=[Service("mill", ("grease",), pieces=100)],
        rules={"sequence": {"saw": "edd"}},
    )


def test_a_model_runs():
    sim = plant().build(seed=1)
    sim.run(until=3 * 1440)
    assert sim.finished["bracket"] > 100
    assert {r[2] for r in sim.log} >= {"process", "move", "down", "consume", "scrap"}


def test_a_model_is_a_file_and_the_file_gives_the_same_run(tmp_path):
    model = plant()
    path = tmp_path / "plant.json"
    model.write(path)
    data = json.loads(path.read_text())
    assert data["schema"] == "prodsys2/1"
    assert data["options"][0] == {"op": "cut", "claims": [["saw"], ["worker"]],
                                  "duration": {"mean": 4, "dist": "normal", "sd": 0.5}, "mode": "steel"}
    again = Model.read(path)
    assert again.to_dict() == model.to_dict()
    a, b = model.build(seed=7), again.build(seed=7)
    a.run(until=1440)
    b.run(until=1440)
    assert a.log == b.log and len(a.log) > 200


def test_code_cannot_go_into_a_file():
    model = plant()
    model.options.append(Option("test", (("mill",),), then=lambda rng, token: ()))
    with pytest.raises(TypeError, match="branch"):
        model.to_dict()


def test_a_sound_model_has_no_findings():
    assert [str(f) for f in check(plant())] == []


def broken(change) -> list[str]:
    model = plant()
    change(model)
    return [str(f) for f in check(model)]


CASES = {
    "claims pool 'welder' that does not exist":
        lambda m: m.options.append(Option("weld", (("welder",),))),
    "no row can perform it (needed by bracket)":
        lambda m: m.products.__setitem__("bracket", Product("bracket", ("cut", "paint", "ship"), at="in")),
    "the precedence graph has a cycle":
        lambda m: m.products.__setitem__("bracket", Product("bracket", graph={"cut": ("mill",), "mill": ("cut",)}, at="in")),
    "waits for 'drill', which is not a node":
        lambda m: m.products.__setitem__("bracket", Product("bracket", graph={"cut": (), "mill": ("drill",)}, at="in")),
    "no move row can carry it":
        lambda m: m.options.pop(),
    "branch probabilities add up to 1.20":
        lambda m: m.options.append(Option("mill", (("mill",),), branch=((0.7, ("deburr",)), (0.5, ("deburr",))))),
    "consumes 'coolant', which no product, stock or row provides":
        lambda m: m.options.append(Option("mill", (("mill",),), consumes=(("coolant", 1),))),
    "takes 3 units of mill, which has 2":
        lambda m: m.options.append(Option("grease", (("mill",),), units=3)),
    "expected (min, max[, 'order' or ''[, patience]])":
        lambda m: m.options.append(Option("mill", (("mill",),), batch=(5, 2))),
    "the last tokens of a run wait for ever":
        lambda m: m.options.append(Option("mill", (("mill",),), batch=(4, 8))),
    "unknown rule 'cheapest'":
        lambda m: m.rules.__setitem__("helper", "cheapest"),
    "capacity must be at least the number of stations":
        lambda m: m.options.append(Option("cut", (("saw",),), takt=1.0, phases=(("s1", (), Time(1)), ("s2", (), Time(1))))),
    "the line stops at every index":
        lambda m: (m.pools.append(Pool("line", capacity=2, at="saw")),
                   m.options.append(Option("cut", (("line",),), takt=1.0,
                                           phases=(("s1", (), Time(1)), ("s2", (), Time(1.4)))))),
    "conveyor without headway":
        lambda m: (m.pools.append(Pool("belt", capacity=5, conveyor="accumulate")),
                   m.options.append(Option("move", (("belt",),), Time(3)))),
    "it can only be the primary of move rows":
        lambda m: (m.pools.append(Pool("belt", capacity=5, at="saw", conveyor="stop", headway=1.0)),
                   m.options.append(Option("cut", (("belt",),), Time(3)))),
    "expected (period[, offset]) on a mover with a load capacity":
        lambda m: m.pools.__setitem__(3, Pool("agv", at="in", speed=60.0, departs=(60,))),
    "only movable pools drive tours":
        lambda m: m.pools.append(Pool("rack", at="in", load={"pallets": 4})),
    "is larger than the load capacity of every mover":
        lambda m: (m.pools.__setitem__(3, Pool("agv", at="in", speed=60.0, load={"kg": 100})),
                   m.products.__setitem__("bracket", Product("bracket", ("cut", "mill", "ship"), at="in", size={"kg": 250}))),
    "it never gets in":
        lambda m: (m.pools.__setitem__(4, Pool("buf_mill", capacity=4, unit="area")),
                   m.products.__setitem__("bracket", Product("bracket", ("cut", "mill", "ship"), at="in", size={"area": 6}))),
    "has no size 'area': it takes no room":
        lambda m: m.pools.__setitem__(4, Pool("buf_mill", capacity=4, unit="area")),
    "nothing moves tokens inside the region":
        lambda m: (m.regions.__setitem__("hall2", ("mill", ["mill"])), m.options.pop()),
    "gate 'door' is not a place":
        lambda m: m.regions.__setitem__("hall2", ("door", ["mill"])),
    "some rows pull and some do not":
        lambda m: m.options.append(Option("mill", (("mill",),), pull=True)),
    "atomic work of 600 never fits into a shift of worker (480)":
        lambda m: m.options.append(Option("deburr", (("worker",),), Time(600), site="mill", atomic=True)),
    "no setup row: changes take no time":
        lambda m: (m.setups.clear(), m.options.append(Option("cut", (("saw",), ("worker",)), Time(4), mode="alu"))),
    "unknown distribution 'gamma'":
        lambda m: m.options.append(Option("cut", (("saw",),), Time(4, dist="gamma"))),
    "half width larger than the mean":
        lambda m: m.options.append(Option("cut", (("saw",),), Time(4, dist="uniform", sd=5))),
    "overlaps another one or lies outside the period":
        lambda m: m.calendars.append(Calendar(("worker",), ((0, 480), (400, 900)))),
    "unknown rule 'magic'":
        lambda m: m.rules.__setitem__("route", {"*": "magic"}),
    "is due before it is released":
        lambda m: m.orders.append(Order("x", "bracket", release=50, due=10)),
    "gives back 'wip', which no row ever keeps":
        lambda m: (m.pools.append(Pool("wip", capacity=3)), m.options.append(Option("ship", site="out", release=("wip",)))),
    "no row claims it":
        lambda m: m.pools.append(Pool("spare", at="in")),
    "the primary claim must be one pool":
        lambda m: m.options.append(Option("cut", (("saw", "mill"),), Time(4))),
    "site 'roof' is neither":
        lambda m: m.options.append(Option("ship", site="roof")),
}


@pytest.mark.parametrize("text", list(CASES))
def test_the_check_names_what_is_wrong(text):
    found = broken(CASES[text])
    assert any(text in f for f in found), found


def test_the_tables_of_every_example_pass(monkeypatch):
    """No false alarms: the checks find no error in any model the examples build."""
    from examples import scenarios, scenarios2, stages

    found, count, run = [], [0], Sim.run

    def checked(self, *a, **kw):
        if not getattr(self, "_checked", False):
            self._checked = True
            count[0] += 1
            found.extend(str(f) for f in errors(tables_of(self)))
        return run(self, *a, **kw)

    monkeypatch.setattr(Sim, "run", checked)
    for module in (scenarios, scenarios2, stages):
        monkeypatch.setattr(sys, "argv", ["x"])
        with contextlib.redirect_stdout(io.StringIO()):
            module.main()
    assert count[0] > 40
    assert sorted(set(found)) == [], sorted(set(found))


def test_explain_says_what_a_token_waits_for():
    from prodsys2 import Token
    from prodsys2.explain import summary, waiting

    pools = [Pool("m", at="a"), Pool("w"), Pool("agv", at="a", speed=10.0), Pool("buf")]
    options = [Option("cut", (("m",), ("w",)), Time(50)), Option("join", (("m",),), Time(5), consumes=(("kit", 1),)),
               Option("move", (("agv",),))]
    sim = Sim(pools, options, {"a": (0, 0), "b": (10, 0)}, slots={"a": "buf"}, deterministic=True)
    for i, route in enumerate((["cut"], ["cut"], ["join"])):
        sim.release(Token(f"t{i}", "p", "b" if i else "a", route))
    sim.after(10, sim.set_down, sim.pools["w"], "off_shift")
    sim.run(until=20)
    why = {w["token"]: w["why"] for w in waiting(sim)}
    assert "t0" not in why  # in work (paused), not waiting for its start
    assert why["t1"] == ["m is busy (1 of 1, with t0)", "no w free (w down)"]
    assert why["t2"] == ["no room at a (buf: 1 of 1)"]  # still at b: the buffer in front of m is full
    assert summary(sim)["no w free (w down)"] == 1
    sim.set_up(sim.pools["w"], "off_shift")
    sim.run(until=80)
    why = {w["token"]: w["why"] for w in waiting(sim)}
    assert list(why) == ["t2"]  # t1 is in work now, t2 has moved up
    assert why["t2"] == ["m is busy (1 of 1, with t1)", "material kit: 0 of 1 in stock"]


def test_a_row_whose_optional_fields_are_left_out_reads_back_whole(tmp_path):
    """``consumes`` with one token and ``produces`` without a route are written without their
    defaults; read back they have every field the kernel reads.  Found by running translated
    v1 assembly models from their files."""
    model = Model(pools=[Pool("m", at="a")],
                  options=[Option("stock", site="token"),
                           Option("join", (("m",),), Time(1), consumes=(("part", 1),), produces=(("rest", 1, ()),))],
                  places={"a": (0, 0)},
                  products={"unit": Product("unit", ("join",), at="a"), "part": Product("part", ("stock",), at="a")},
                  orders=[Order("p1", "part"), Order("u1", "unit", release=1.0)])
    path = tmp_path / "m.json"
    model.write(path)
    assert json.loads(path.read_text())["options"][1]["consumes"] == [{"type": "part"}]
    again = Model.read(path)
    assert again.options[1].consumes == (("part", 1),) and again.options[1].produces == (("rest", 1, ()),)
    sim = again.build()
    sim.run()
    assert sim.finished == {"part": 1, "unit": 1, "rest": 1}
