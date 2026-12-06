"""The goal as data: costs and targets, measured the same way on a run, a plan and the shop floor."""

import pytest

from prodsys2 import Option, Pool, Replay, Time, fork
from prodsys2.goal import evaluate, kpis, rank
from prodsys2.model import Calendar, Model, Order, Product
from prodsys2.validate import check

GOAL = {"cost": {"late": 2.0, "late_order": 50.0, "wip": 0.1, "setup": 30.0, "minute": {"setup": 1.0},
                 "pool": {"worker": 0.5}},
        "targets": {"on_time": 0.75, "output": {"p": 4}, "lead": {"p": 60}}}


def shop(**over) -> Model:
    """One machine with two modes, a worker for the changeover, four orders with due dates."""
    base = dict(
        pools=[Pool("m", at="a"), Pool("worker", at="a")],
        options=[Option("red", (("m",),), Time(10), mode="red"), Option("blue", (("m",),), Time(10), mode="blue")],
        setups={("m", None, None): __import__("prodsys2").Setup(Time(5), (("worker",),))},
        places={"a": (0, 0)},
        products={"p": Product("p", ("red",), at="a"), "q": Product("q", ("blue",), at="a")},
        orders=[Order("o1", "p", release=0, due=20), Order("o2", "q", release=0, due=45),
                Order("o3", "p", release=0, due=40), Order("o4", "q", release=0, due=80)],
        rules={"sequence": {"m": "fifo"}}, goal=GOAL)
    return Model(**{**base, **over})


def test_the_numbers_of_a_log():
    m = shop()
    sim = m.build(deterministic=True)
    sim.run()
    k = kpis(m, sim.log)
    # fifo: setup 0-5, o1 5-15, setup, o2 20-30, setup, o3 35-45, setup, o4 50-60
    assert k["horizon"] == 60 and k["output"] == {"p": 2, "q": 2} and k["setups"] == 4
    assert k["lead"] == {"p": 30.0, "q": 45.0} and k["lead_max"] == {"p": 45.0, "q": 60.0}
    assert k["orders"] == {"due": 4, "on_time": 3, "late": 1, "late_minutes": 5.0} and k["on_time"] == 0.75
    assert k["wip"]["piece_minutes"] == 15 + 30 + 45 + 60 and k["wip"]["tokens"] == 2.5
    assert k["minutes"] == {"setup": 20.0, "process": 40.0}
    assert k["pools"]["m"] == {"available": 60.0, "held": 60.0, "share": 1.0} and k["pools"]["worker"]["held"] == 20


def test_the_goal_prices_the_numbers_and_checks_the_targets():
    m = shop()
    sim = m.build(deterministic=True)
    sim.run()
    e = evaluate(m, sim.log)
    assert e["cost"] == {"late": 10.0, "late_order": 50.0, "wip": 15.0, "setup": 120.0, "minute.setup": 20.0,
                         "pool.worker": 30.0}
    assert e["total"] == 245.0
    assert [(t["target"], t["is"], t["met"]) for t in e["targets"]] == [
        ("on_time", 0.75, True), ("output.p", 2, False), ("lead.p", 30.0, True)]
    assert e["met"] is False
    assert evaluate(m, sim.log, goal={"cost": {"setup": 1}})["total"] == 4  # another goal, the same log


def test_rules_are_ranked_by_the_goal_from_one_state():
    """Three rules from the same state: what they cost says which one to take."""
    m = shop(goal={"cost": GOAL["cost"]})
    m.orders[1].due = 22  # the first blue order is urgent
    now = m.build(deterministic=True)
    now.run(until=1)
    logs = {}
    for rule in ("fifo", "same_mode", "edd"):
        future = fork(now)
        future.policy.set("sequence", {"m": rule})
        future.run()
        logs[rule] = future.log
    best = rank(m, logs)
    assert [(r["name"], r["total"], r["kpis"]["setups"]) for r in best] == [
        ("same_mode", 194.0, 2), ("fifo", 311.0, 4), ("edd", 311.0, 4)]
    assert best[0]["kpis"]["orders"]["late_minutes"] == 18.0  # fewer changeovers, one order later: still cheaper
    assert best[2]["kpis"]["orders"]["late_minutes"] == 13.0  # by due date: least lateness, most changeovers


def test_a_plan_and_the_run_that_follows_it_have_the_same_numbers():
    m = shop()
    plan = m.build(deterministic=True)
    plan.run()
    run = m.build(deterministic=True, policy=Replay(plan.log))
    run.run()
    assert evaluate(m, run.log) == evaluate(m, plan.log) and run.log is not plan.log


def test_a_running_simulation_and_feedback_with_open_intervals_are_measured_too():
    m = shop(calendars=[Calendar(("worker",), ((0, 18),), period=1000)])
    sim = m.build(deterministic=True)
    sim.run(until=32)  # the worker left at 18: the second changeover 15-20 was cut, nothing goes on
    e = evaluate(m, sim)
    assert e["kpis"]["horizon"] == 32 and e["kpis"]["output"] == {"p": 1}
    assert e["kpis"]["orders"] == {"due": 1, "on_time": 1, "late": 0, "late_minutes": 0.0}  # only o1 was due
    assert e["kpis"]["pools"]["worker"]["available"] == 18  # off since 18: an open interval
    assert e["cost"]["pool.worker"] == 9.0
    later = evaluate(m, sim, horizon=50)["kpis"]["orders"]  # the same feedback, looked at from 50
    assert later == {"due": 3, "on_time": 1, "late": 2, "late_minutes": 5.0 + 10.0}


def test_an_order_in_lots_is_finished_when_its_last_lot_is():
    m = Model(pools=[Pool("m", at="a")], options=[Option("cut", (("m",),), Time(piece=1.0))], places={"a": (0, 0)},
              products={"p": Product("p", ("cut",), at="a")},
              orders=[Order("o1", "p", release=0, qty=30, due=25), Order("o2", "p", release=0, qty=10, due=45)],
              rules={"lot": {"p": {"rule": "split", "size": 15}}}, goal={"cost": {"late": 1.0}})
    sim = m.build(deterministic=True)
    sim.run()
    e = evaluate(m, sim.log)
    assert e["kpis"]["orders"] == {"due": 2, "on_time": 1, "late": 1, "late_minutes": 5.0} and e["total"] == 5.0
    assert e["kpis"]["output"] == {"p": 3}


def test_the_goal_is_checked_and_is_part_of_the_model_file(tmp_path):
    m = shop()
    assert [f for f in check(m) if f.level == "error"] == []
    m.write(tmp_path / "m.json")
    assert Model.read(tmp_path / "m.json").goal == GOAL
    bad = shop(goal={"cost": {"lateness": 1, "pool": {"wroker": 1}, "wip": -1}, "targets": {"on_time": 95}, "aim": 1})
    found = sorted(str(f) for f in check(bad) if f.where.startswith("goal"))
    assert len(found) == 5 and any("unknown; known: late, late_order, wip" in f for f in found)
    assert any("wroker" in f and "known: m, worker" in f for f in found)
    assert any("a share between 0 and 1" in f for f in found)


def test_the_goal_is_in_the_catalog_and_the_schema():
    from prodsys2.catalog import catalog, conforms, schema

    assert set(catalog()["goal"]["cost"]) == {"late", "late_order", "wip", "setup", "scrap", "minute", "pool"}
    assert conforms(shop().to_dict(), schema()) == []
    assert conforms({**shop().to_dict(), "goal": {"cost": {"lateness": 1}}}, schema()) != []
