"""The seams to the world outside: how long (duration), which way (path), what happened (tap).

Paths with traffic are the built-in user of the path seam; a path finder, a
robot simulation and a PLC are stand-ins written here in a few lines each.
"""

from conftest import rows

from prodsys2 import HOLD, Extension, Option, Pool, Sim, Time, Token
from prodsys2.model import Model, Order, Product
from prodsys2.validate import check, errors

#   a ---- x ---- y ---- b        c hangs below x
HALL = {"a": (0, 0), "x": (10, 0), "y": (20, 0), "b": (30, 0), "c": (10, 10)}
AISLES = [["a", "x"], ["x", "y"], ["y", "b"], ["x", "c"]]


def hall(n_agv=1, tokens=(("p0", "a", "b"),), wait=0.0, **paths):
    pools = [Pool(f"agv{i}", at="a", speed=1.0, reaction=wait) for i in range(n_agv)]
    options = [Option("move", ((p.id,),)) for p in pools] + [Option(f"at_{x}", site=x) for x in HALL]
    sim = Sim(pools, options, HALL, deterministic=True, ext={"paths": {"edges": AISLES, **paths}})
    for tid, at, to in tokens:
        sim.release(Token(tid, "p", at, [f"at_{to}"]))
    return sim


def test_a_move_along_aisles_is_one_row_per_leg():
    sim = hall()
    sim.run()
    legs = rows(sim, "move")
    assert [(r["t0"], r["t1"], r["site"], r["info"]) for r in legs] == [
        (0, 10, "x", "a>x 1/3"), (10, 20, "y", "x>y 2/3"), (20, 30, "b", "y>b 3/3")]
    assert sim.pools["agv0"].at == "b"


def test_the_legs_are_the_transport_steps_of_the_v1_event_table():
    from prodsys2.v1 import to_events

    sim = hall()
    sim.run()
    steps = [e for e in to_events(sim.log) if e["State Type"] == "Transport" and e["Activity"] == "start state"]
    assert [(e["Origin location"], e["Target location"], e["Initial Transport Step"], e["Last Transport Step"])
            for e in steps] == [("a", "x", True, False), ("x", "y", False, False), ("y", "b", False, True)]


def test_a_mover_of_a_network_takes_no_move_that_has_no_way_there():
    """Two networks that meet at y: a token from a to b changes the mover at y - if a row says it stops there."""
    pools = [Pool("west", at="a", speed=1.0), Pool("east", at="b", speed=1.0)]
    options = [Option("move", (("west",),)), Option("move", (("east",),)),
               Option("turn", site="y"), Option("at_b", site="b")]
    nets = {"networks": [{"edges": [["a", "x"], ["x", "y"]], "movers": ["west"]},
                         {"edges": [["y", "b"]], "movers": ["east"]}]}
    sim = Sim(pools, options, HALL, deterministic=True, ext={"paths": nets})
    sim.release(Token("p0", "p", "a", ["turn", "at_b"]))
    sim.run()
    assert [(r["pools"][0], r["site"]) for r in rows(sim, "move")] == [("west", "x"), ("west", "y"), ("east", "b")]
    stuck = Sim(pools := [Pool("west", at="a", speed=1.0)], [Option("move", (("west",),)), Option("at_b", site="b")],
                HALL, deterministic=True, ext={"paths": nets["networks"][0]})
    stuck.release(Token("p1", "p", "a", ["at_b"]))
    stuck.run(until=100)
    from prodsys2.explain import waiting

    assert waiting(stuck)[0]["why"] == ["west has no way from a to b on its network"]


def test_the_empty_way_to_the_pick_up_is_driven_leg_by_leg_too():
    sim = hall(tokens=(("p0", "c", "b"),))
    sim.run()
    assert [(r["site"], r["t1"]) for r in rows(sim, "travel")] == [("x", 10), ("c", 20)]
    assert [(r["site"], r["t1"]) for r in rows(sim, "move")] == [("x", 30), ("y", 40), ("b", 50)]


def test_the_ways_along_the_aisles_are_the_distances_the_rules_see():
    sim = hall()
    assert sim.dist("c", "b") == 30 and sim.dist("a", "c") == 20  # not the straight 30 / 20 by chance: via x
    assert sim.layout.straight("c", "b") == 30


def test_reaction_time_once_per_trip_or_on_every_leg():
    def arrival(reaction):
        sim = hall(wait=2.0, reaction=reaction)
        sim.run()
        return rows(sim, "move")[-1]["t1"]

    assert arrival("trip") == 32 and arrival("leg") == 36


def test_an_aisle_with_capacity_one_makes_the_second_mover_wait():
    sim = hall(2, tokens=(("p0", "a", "b"), ("p1", "a", "b")), capacity=1)
    sim.run()
    waits = [r for r in rows(sim, "waiting") if r["info"].startswith("for aisle")]
    # it waits once, at the start: afterwards it follows one aisle behind
    assert [(r["t0"], r["t1"], r["site"], r["info"]) for r in waits] == [(0, 10, "a", "for aisle:a-x")]
    assert sorted(r["t1"] for r in rows(sim, "move") if r["site"] == "b") == [30, 40]
    assert "aisle:a-x" in rows(sim, "move")[0]["pools"]  # who was on which aisle is in the log


def test_without_capacity_there_is_no_traffic():
    sim = hall(2, tokens=(("p0", "a", "b"), ("p1", "a", "b")))
    sim.run()
    assert sorted(r["t1"] for r in rows(sim, "move") if r["site"] == "b") == [30, 30]
    assert not any(p.startswith("aisle:") for p in sim.pools)


def test_a_single_lane_is_held_from_its_first_to_its_last_leg_and_head_on_traffic_gets_through():
    pools = [Pool("east", at="a", speed=1.0), Pool("west", at="b", speed=1.0)]
    options = [Option("move:e", (("east",),)), Option("move:w", (("west",),)),
               Option("at_a", site="a"), Option("at_b", site="b")]
    sim = Sim(pools, options, HALL, deterministic=True,
              ext={"paths": {"edges": AISLES, "stretches": {"lane": [["a", "x"], ["x", "y"], ["y", "b"]]}}})
    sim.release(Token("e0", "e", "a", ["at_b"]))
    sim.release(Token("w0", "w", "b", ["at_a"]))
    sim.run()
    assert sim.finished == {"e": 1, "w": 1}
    first, second = sorted(rows(sim, "move"), key=lambda r: r["t0"])[::3]
    assert (first["t0"], second["t0"]) == (0, 30)  # the second enters when the first has left the lane
    assert sim.pools["stretch:lane"].peak == 1


def test_paths_are_data_of_the_model_and_checked():
    m = Model(pools=[Pool("agv", at="a", speed=1.0)],
              options=[Option("move", (("agv",),)), Option("ship", site="b")], places=HALL,
              products={"p": Product("p", ("ship",), at="a")}, orders=[Order("o1", "p")],
              ext={"paths": {"edges": AISLES, "capacity": 1}})
    assert not errors(m)
    again = Model.from_dict(m.to_dict())
    sim = again.build()
    sim.run()
    assert len(rows(sim, "move")) == 3

    m.ext = {"paths": {"edges": AISLES + [["b", "nowhere"]], "lanes": 2, "reaction": "often",
                       "stretches": {"s": [["a", "b"]]}, "movers": ["agw"]}}
    found = "\n".join(str(f) for f in check(m))
    for text in ("place 'nowhere' does not exist", "no setting 'lanes'", "reaction is 'often'",
                 "stretch s: a-b is not an edge", "mover 'agw' does not exist"):
        assert text in found
    m.ext = {"pahts": {}}
    assert "no such extension; known: batch, conveyor, paths, takt, tour" in str(errors(m)[0])


def test_a_path_finder_from_outside_answers_the_same_question():
    """A fleet manager / path finder: its answer for the way replaces the distance."""

    class Fleet(Extension):
        name = "fleet"
        asked: list = []

        def path(self, pool, a, b):
            self.asked.append((pool.id, a, b))
            return [("y", 7.0, None), (b, 4.5, None)]  # what the other system says

    sim = Sim([Pool("agv", at="a", speed=1.0)], [Option("move", (("agv",),)), Option("ship", site="b")],
              HALL, deterministic=True, extensions=[Fleet()])
    sim.release(Token("p0", "p", "a", ["ship"]))
    sim.run()
    assert [(r["site"], r["t1"]) for r in rows(sim, "move")] == [("y", 7.0), ("b", 11.5)]
    assert Fleet.asked == [("agv", "a", "b")]


def test_a_robot_simulation_gives_the_time_of_a_phase():
    """The duration seam: a joint-space simulation knows how long the robot needs for this part."""

    class RobotSim(Extension):
        name = "robot_sim"
        cycle = {"small": 3.5, "large": 9.0}

        def duration(self, d, activity, pools, minutes):
            if activity == "process" and pools[0].id == "robot":
                return self.cycle[d.token.type]
            return None

    sim = Sim([Pool("robot", at="a"), Pool("saw", at="a")],
              [Option("weld", (("robot",),), Time(5)), Option("cut", (("saw",),), Time(2))],
              HALL, deterministic=True, extensions=[RobotSim()])
    sim.release(Token("s", "small", "a", ["weld", "cut"]))
    sim.release(Token("l", "large", "a", ["weld"]))
    sim.run()
    assert [(r["token"], r["op"], r["t1"] - r["t0"]) for r in rows(sim, "process")] == [
        ("s", "weld", 3.5), ("s", "cut", 2), ("l", "weld", 9.0)]


def test_a_plc_listens_to_the_log_and_interlocks_a_station():
    """The tap: a controller hears every row and answers whether a station may start."""

    class Plc(Extension):
        name = "plc"

        def __init__(self):
            super().__init__()
            self.heard, self.door_closed = [], False

        def happened(self, row):
            self.heard.append(row[2])
            if row[2] == "process" and row[3] == "close_door":
                self.door_closed = True

        def may_start(self, d, opt, primary):
            return HOLD if opt.op == "press" and not self.door_closed else None

    plc = Plc()
    sim = Sim([Pool("press", at="a"), Pool("worker", at="a")],
              [Option("press", (("press",),), Time(4)), Option("close_door", (("worker",),), Time(6))],
              HALL, deterministic=True, extensions=[plc])
    sim.release(Token("part", "p", "a", ["press"]))
    sim.release(Token("door", "job", "a", ["close_door"]))
    sim.run(until=5)
    assert not rows(sim, "process")  # the press waits for the door
    sim.after(0, sim.dispatch, sim.pools["press"])
    sim.run(until=6)
    sim.dispatch(sim.pools["press"])  # the controller would wake the station; here the test does
    sim.run()
    assert [(r["op"], r["t0"]) for r in rows(sim, "process")] == [("close_door", 0), ("press", 6)]
    assert plc.heard.count("process") == 2 and "release" in plc.heard


def test_a_tour_drives_along_the_aisles():
    """Tour and paths on one mover: the legs of a tour take the time of the way along the aisles."""
    def model(**paths):
        return Model(pools=[Pool("truck", at="a", speed=1.0, load={"tokens": 3})],
                     options=[Option("move", (("truck",),)), Option("ship", site="b")], places=HALL,
                     products={"p": Product("p", ("ship",), at="c")}, orders=[Order(f"o{i}", "p") for i in range(3)],
                     ext={"paths": {"edges": AISLES, **paths}})

    assert not errors(model())
    sim = model().build(deterministic=True)
    sim.run()
    loaded = [r for r in rows(sim, "move") if r["token"] == "o1"]
    assert sim.finished["p"] == 3 and len({r["info"] for r in rows(sim, "move")}) == 2  # o0 alone, then two together
    assert [(r["site"], r["t1"] - r["t0"]) for r in loaded] == [("b", 30)]  # c > x > y > b along the aisles: 30
    # with traffic the combination is not proven: the validator refuses it and says so
    assert "truck drives tours: a tour holds no aisle, traffic with tours is not tested" in str(errors(model(capacity=1))[0])


def test_two_extensions_on_one_row_are_tested_or_refused():
    line = Option("body", (("line",),), takt=1.0, phases=(("s1", (), Time(1)),), batch=(1, 2))
    m = Model(pools=[Pool("line", at="a")], options=[line], places=HALL, products={"p": Product("p", ("body",), at="a")})
    found = [str(f) for f in errors(m)]
    assert found == ["error   option body: extensions takt and batch together are not tested: tested are paths + tour"]
    for column, text in (({"transfer": 2}, "takt together with transfer / pull / atomic is not tested"),
                         ({"takt": 0.0, "batch": (1, 2), "consumes": (("x", 1),)}, "batch together with consumes")):
        import dataclasses

        m.options = [dataclasses.replace(line, **{"batch": (), **column})]
        assert any(text in str(f) for f in errors(m))
