"""The state of a plant as data: fork a run, read its state, start from a state, read a state from a log."""

import json

from conftest import rows, tok
from test_model import plant

from prodsys2 import Option, Pool, Sim, Time, Token, audit
from prodsys2.model import Calendar, Failure, Model, Order, Product, Source
from prodsys2.rules import Rules
from prodsys2.state import State, fork, snapshot, start, state_at


def shop(**over) -> Model:
    """Two machines in a row, an AGV, fixed times: the same every run."""
    base = dict(
        pools=[Pool("saw", at="saw"), Pool("mill", at="mill"), Pool("worker", at="mill"), Pool("agv", at="in", speed=10.0)],
        options=[Option("cut", (("saw",),), Time(7)), Option("mill", (("mill",), ("worker",)), Time(11)),
                 Option("ship", site="out"), Option("move", (("agv",),))],
        places={"in": (0, 0), "saw": (20, 0), "mill": (40, 0), "out": (60, 0)},
        products={"p": Product("p", ("cut", "mill", "ship"), at="in")},
        orders=[Order(f"o{i}", "p", release=5.0 * i) for i in range(12)])
    return Model(**{**base, **over})


# -- fork: from one state, several futures -----------------------------------------------------
def test_a_fork_goes_on_exactly_as_the_original_would_have():
    sim = plant().build(seed=3)  # shifts, breakdowns, material, scrap, rework: all drawn at random
    sim.run(until=700)
    twin = fork(sim)
    sim.run(until=3000)
    twin.run(until=3000)
    assert twin.log == sim.log and len(sim.log) > 2000 and twin.finished == sim.finished
    assert twin.pools["saw"] is not sim.pools["saw"]


def test_a_fork_of_a_run_with_extensions_and_fixed_shares_is_exact_too(build):
    """Tour, batch, paced line, scrap by fixed share: the state of the extensions is copied with the run."""
    pools = [Pool("oven", at="a"), Pool("line", capacity=2, at="b"), Pool("truck", at="a", speed=1.0, load={"tokens": 3})]
    options = [Option("bake", (("oven",),), Time(10), batch=(2, 4, "", 15), scrap=0.1),
               Option("body", (("line",),), takt=4.0, phases=(("s1", (), Time(3)), ("s2", (), Time(3)))),
               Option("ship", site="c"), Option("move", (("truck",),), Time(1))]
    sim = build(pools, options)
    for i in range(30):
        sim.release_at(3.0 * i, Token(f"p{i}", "p", "a", ["bake", "body", "ship"], qty=10))
    sim.run(until=47)
    twin = fork(sim)
    sim.run()
    twin.run()
    assert twin.log == sim.log and sim.finished["p"] == 30 and sim.scrapped == twin.scrapped


def test_from_one_state_two_rules_give_two_futures_and_the_original_is_untouched():
    """What-if from "now": the past is not simulated again."""
    def jobs():
        sim = Sim([Pool("m", at="a")], [Option("cut", (("m",),), Time(piece=1.0))], {"a": (0, 0)},
                  deterministic=True, policy=Rules(sequence={"m": "fifo"}))
        for i, qty in enumerate((9, 30, 2, 12, 5)):
            sim.release(Token(f"j{i}", "p", "a", ["cut"], qty=qty))
        return sim

    now = jobs()
    now.run(until=4)
    before = len(now.log)
    order = {}
    for rule in ("fifo", "spt", "lifo"):
        future = fork(now, keep_log=False)
        future.policy.set("sequence", {"m": rule})
        future.run()
        order[rule] = [r["token"] for r in rows(future, "process")]
    assert order == {"fifo": ["j0", "j1", "j2", "j3", "j4"], "spt": ["j0", "j2", "j4", "j3", "j1"],
                     "lifo": ["j0", "j4", "j3", "j2", "j1"]}
    assert len(now.log) == before and now.t == 4  # the original did not move


def test_a_listening_extension_listens_to_its_own_fork():
    from prodsys2 import Extension

    class Count(Extension):
        name = "count"

        def __init__(self):
            super().__init__()
            self.n = 0

        def happened(self, row):
            self.n += 1

    sim = Sim([Pool("m", at="a")], [Option("cut", (("m",),), Time(2))], {"a": (0, 0)}, extensions=[Count()],
              deterministic=True)
    for i in range(6):
        sim.release(Token(f"p{i}", "p", "a", ["cut"]))
    sim.run(until=5)
    twin = fork(sim)
    twin.run()
    assert sim.extensions["count"].n == 8 and twin.extensions["count"].n == 12 == len(twin.log)


# -- the state as data -----------------------------------------------------------------------
def test_a_snapshot_says_what_is_where_and_what_is_in_work():
    sim = shop().build(deterministic=True)
    sim.run(until=30)
    state = snapshot(sim)
    by = {t["id"]: t for t in state.tokens}
    assert state.t == 30 and state.wip() == {"p": 7} and state.released == {"p": 7}
    assert by["o1"]["route"] == ["mill", "ship"] and by["o1"]["doing"] == {
        "activity": "process", "op": "mill", "pools": ["mill", "worker"], "remaining": 4.0, "site": "mill"}
    assert by["o3"]["route"] == ["cut", "mill", "ship"] and by["o3"]["doing"]["remaining"] == 1.0
    assert by["o4"]["at"] == "saw" and by["o4"]["doing"]["waits_for"] == "cut"  # it lies before the saw
    assert by["o2"]["doing"] == {"waits_for": "move", "since": 24.0, "to": "mill"}  # cut, waits for the AGV
    assert by["o0"]["at"] == "mill" and by["o0"]["doing"] == {  # the AGV is on its way to fetch it
        "activity": "travel", "op": "move", "pools": ["agv"], "remaining": 1.0, "site": "out"}
    assert State.from_dict(json.loads(json.dumps(state.to_dict()))) == state  # it is data


def test_a_run_started_from_a_stored_state_ends_as_the_run_that_went_on(tmp_path):
    """Stop at 30, store the state, start a new simulation from the file: the same work is done at the
    same times as in the run that was never stopped."""
    whole = shop().build(deterministic=True)
    whole.run()
    first = shop().build(deterministic=True)
    first.run(until=30)
    snapshot(first).write(tmp_path / "now.json")
    state = State.read(tmp_path / "now.json")
    second = start(shop(), state, deterministic=True)
    assert second.approximations == []  # work and transports in progress go on with the time that is left
    assert second.t == 30 and second.open == 12  # seven in the plant, five orders still to come
    what = lambda s: sorted(({**r, "doing": {k: v for k, v in r["doing"].items() if k != "since"}} for r in s.tokens),
                            key=lambda r: r["id"])
    assert what(snapshot(second)) == what(state)  # the state of the new run is the state it began in
    second.run()
    work = lambda sim, t: sorted((r["token"], r["op"], r["t1"]) for r in rows(sim, "process") if r["t1"] > t)
    assert work(second, 30) == work(whole, 30) and second.finished["p"] == 12 == whole.finished["p"]
    assert max(r[1] for r in second.log) == max(r[1] for r in whole.log)


def test_shifts_breakdowns_and_sources_go_on_from_the_state():
    m = shop(orders=[], sources=[Source("p", Time(9))],
             calendars=[Calendar(("worker",), ((0, 60), (100, 160)), period=200)],
             failures=[Failure("saw", Time(50), Time(20))])
    whole = m.build(deterministic=True)
    whole.run(until=600)
    first = m.build(deterministic=True)
    first.run(until=130)  # the worker is in the second window of the first period
    mid = snapshot(first)
    second = start(m, mid, deterministic=True)
    second.run(until=600)
    assert second.finished["p"] == whole.finished["p"]
    downs = lambda sim, t: sorted((r["op"], r["pools"], r["t1"]) for r in rows(sim, "down") if r["t0"] >= t)
    assert [d for d in downs(second, 130) if d[0] == "off_shift"] == [d for d in downs(whole, 130) if d[0] == "off_shift"]
    first.run(until=197)  # the saw is in a breakdown: 20 of repair, 7 of it done
    broken = snapshot(first)
    left = broken.pools["saw"]["down"]["breakdown"]
    assert left == 13
    third = start(m, broken, deterministic=True)
    third.run(until=600)
    assert [r["t1"] for r in rows(third, "down") if r["op"] == "breakdown"][0] == 210
    assert len({r["token"] for r in rows(third, "release")} & {t["id"] for t in broken.tokens}) == 0  # new ids go on


# -- the state a log gives --------------------------------------------------------------------
def test_the_state_read_from_a_log_is_the_state_of_the_run():
    """A log of a simulation - or of the plant - says where everything was at a time."""
    m = shop()
    sim = m.build(deterministic=True)
    sim.run(until=30)
    live, read = snapshot(sim), state_at(m, sim.log + open_rows(sim), 30)
    key = lambda s: sorted((t["id"], t["at"], tuple(t["route"]), t["doing"].get("activity", ""),
                            round(t["doing"].get("remaining", 0), 6)) for t in s.tokens)
    assert key(read) == key(live) and read.released == live.released and read.pools["agv"]["at"] == "saw"
    full = m.build(deterministic=True)
    full.run()
    assert key(state_at(m, full.log, 30)) == key(live)  # the finished log, cut at 30, says the same
    end = state_at(m, full.log, 1e9)
    assert end.tokens == [] and end.finished == {"p": 12}


def test_a_simulation_starts_from_what_the_plant_reported():
    """Feedback of a real plant: finished intervals, one that is still open (t1 = None)."""
    m = shop(orders=[])
    log = [(0, 0, "release", "", "in", "a1", "p", None, (), 1, ""),
           (0, 0, "release", "", "in", "a2", "p", None, (), 1, ""),
           (2, 4, "move", "move", "saw", "a1", "p", None, ("agv",), 1, ""),
           (4, 11, "process", "cut", "saw", "a1", "p", None, ("saw",), 1, ""),
           (13, 15, "move", "move", "mill", "a1", "p", None, ("agv",), 1, ""),
           (15, None, "process", "mill", "mill", "a1", "p", None, ("mill", "worker"), 1, ""),
           (17, 19, "move", "move", "saw", "a2", "p", None, ("agv",), 1, ""),
           (19, None, "down", "breakdown", "saw", "", "", None, ("saw",), 0, "")]
    now = state_at(m, log, 20)
    by = {t["id"]: t for t in now.tokens}
    assert by["a1"]["doing"] == {"activity": "process", "op": "mill", "pools": ["mill", "worker"],
                                 "remaining": 6.0, "site": "mill"}  # 11 expected, 5 done
    assert by["a2"]["at"] == "saw" and by["a2"]["doing"]["waits_for"] == "cut"
    assert now.pools == {"agv": {"at": "saw"}, "saw": {"down": {"breakdown": None}}}
    sim = start(m, now, deterministic=True)
    sim.run(until=40)
    assert [(r["token"], r["op"], r["t0"], r["t1"]) for r in rows(sim, "process")][0] == ("a1", "mill", 20, 26)
    assert not rows(sim, op="cut")  # the saw is down, nobody said until when
    sim.set_up(sim.pools["saw"], "breakdown")
    sim.run()
    assert sim.finished["p"] == 2


def test_a_plant_with_shifts_material_scrap_and_rework_reads_the_same_from_its_log():
    """The plant of the model test: stock with a reorder point, pieces taken out of lots, scrap, rework,
    a worker who is off for the night in the middle of a cut."""
    whole = plant().build(seed=3)
    whole.run(until=3000)
    for t in (700, 1234.5, 1500):
        sim = plant().build(seed=3)
        sim.run(until=t)
        live, read = snapshot(sim), state_at(plant(), whole.log, t)
        key = lambda s: sorted((r["id"], r["at"], tuple(r["route"]), r["qty"], r["doing"].get("activity", ""))
                               for r in s.tokens)
        assert key(read) == key(live) and read.finished == live.finished and read.released == live.released
        assert sorted((r["id"], r["qty"]) for r in read.stock) == sorted((r["id"], r["qty"]) for r in live.stock)
        assert read.pools["saw"] == live.pools["saw"] and set(read.pools) == set(live.pools)
        for state in (live, read):
            again = start(plant(), State.from_dict(json.loads(json.dumps(state.to_dict()))), seed=3)
            assert again.approximations == []
            again.run(until=3000)
            assert 165 <= again.finished["bracket"] <= 205  # other random numbers, same plant: seeds give 170..202
            assert sum(again.opening.values()) > 0 and audit(again) == []  # its pieces add up from what was there
    twin = fork(whole, keep_log=False)  # the same for a copy whose log begins now
    twin.run(until=4000)
    assert twin.log and twin.log[0][1] >= 3000 and sum(twin.opening.values()) > 0 and audit(twin) == []
    night = state_at(plant(), whole.log, 700)
    cut = next(r["doing"] for r in night.tokens if r["doing"].get("paused"))
    assert cut["op"] == "cut" and 0 < cut["remaining"] < 4  # stopped at the end of the shift, the rest is left


def test_what_is_not_continued_is_said():
    """A batch in the oven is an extension's state: its tokens start their step again, and the run says so."""
    pools = [Pool("oven", at="a")]
    options = [Option("bake", (("oven",),), Time(10), batch=(2, 4, "", 0)), Option("ship", site="a")]
    m = Model(pools=pools, options=options, places={"a": (0, 0)}, products={"p": Product("p", ("bake", "ship"), at="a")},
              orders=[Order(f"o{i}", "p", release=0.0) for i in range(4)])
    sim = m.build(deterministic=True)
    sim.run(until=4)
    again = start(m, snapshot(sim), deterministic=True)
    assert len(again.approximations) == 2 and "process bake is not continued" in again.approximations[0]
    again.run()
    assert again.finished["p"] == 4 and [r["t0"] for r in rows(again, token="o0", op="bake")] == [4]  # baked again


def test_the_backlog_and_what_the_orders_say_are_part_of_the_state():
    """Orders that release control holds back are in the state; priority and due date come back from the model."""
    m = shop(rules={"release": {"p": {"rule": "conwip", "limit": 3}}, "sequence": {"*": "edd"}})
    for i, o in enumerate(m.orders):
        o.due, o.priority = 400.0 - 10 * i, float(i % 3)
    whole = m.build(deterministic=True)
    whole.run()
    first = m.build(deterministic=True)
    first.run(until=42)
    live, read = snapshot(first), state_at(m, whole.log, 42)
    held = lambda s: [r["id"] for r in s.tokens if r["doing"].get("backlog")]
    assert held(live) == held(read) and len(held(live)) >= 3
    said = lambda s: sorted((r["id"], r.get("due"), r.get("priority", 0)) for r in s.tokens)
    assert said(live) == said(read)
    for state in (live, read):
        again = start(m, state, deterministic=True)
        again.run()
        ends = lambda sim: sorted((r["token"], r["op"], r["t1"]) for r in rows(sim, "process") if r["t1"] > 42)
        assert ends(again) == ends(whole) and again.finished["p"] == 12


def test_buffer_places_are_part_of_the_state():
    """A token before a station lies in a place of its input buffer; a transport on its way has one kept."""
    m = shop(slots={"saw": "saw_in", "mill": "mill_in"})
    m.pools += [Pool("saw_in", capacity=2), Pool("mill_in", capacity=1)]
    whole = m.build(deterministic=True)
    whole.run()
    for t in (30, 41, 52.5, 77):
        first = m.build(deterministic=True)
        first.run(until=t)
        live, read = snapshot(first), state_at(m, whole.log, t)
        slots = lambda s: sorted((r["id"], r["slot"]) for r in s.tokens if "slot" in r)
        assert slots(live) == slots(read)
        second = start(m, live, deterministic=True)
        assert second.approximations == []
        second.run()
        ends = lambda sim: sorted((r["token"], r["op"], r["t1"]) for r in rows(sim, "process") if r["t1"] > t)
        assert ends(second) == ends(whole), t
    assert slots(live)  # some lie in a buffer at 77


def open_rows(sim) -> list:
    """What is in work right now, as rows without an end."""
    out = []
    for pool in sim.pools.values():
        for run in pool.runs:
            row = (run.t0, None, run.activity, run.d.opt.op, run.site or run.d.target or run.d.site,
                   run.d.token.id, run.d.token.type, run.d.token.order, run.ids, run.d.token.qty, "")
            if row not in out:
                out.append(row)
    return out
