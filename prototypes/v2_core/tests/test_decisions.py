"""The decisions of planning and control: release, lots, interruption - as rules, i.e. as data."""

from conftest import rows

from prodsys2 import Option, Pool, Sim, Time, Token, audit
from prodsys2.model import Model, Order, Product
from prodsys2.rules import Rules
from prodsys2.validate import check

PLACES = {"a": (0, 0)}


def line(policy, n=6, **token):
    sim = Sim([Pool("m", at="a"), Pool("n", at="a")],
              [Option("cut", (("m",),), Time(10)), Option("pack", (("n",),), Time(4))], PLACES,
              deterministic=True, policy=policy)
    for i in range(n):
        sim.release(Token(f"j{i}", "p", "a", ["cut", "pack"], **token))
    return sim


# -- release ----------------------------------------------------------------------------------
def test_without_a_rule_an_order_enters_at_once():
    sim = line(Rules())
    sim.run()
    assert [r["t0"] for r in rows(sim, "release")] == [0] * 6 and not rows(sim, "backlog")


def test_conwip_lets_an_order_in_when_one_has_left():
    sim = line(Rules(release={"p": {"rule": "conwip", "limit": 2}}))
    sim.run()
    assert [r["t0"] for r in rows(sim, "release")] == [0, 0, 14, 24, 34, 44]  # one out, one in
    assert [r["token"] for r in rows(sim, "backlog")] == ["j2", "j3", "j4", "j5"] and sim.finished["p"] == 6
    assert max(len(sim.pools["m"].queue) for _ in [0]) == 0 and sim.backlog == []


def test_workload_control_looks_at_the_bottleneck_only():
    """Not more than two released orders with work at m; what waits behind m does not count."""
    sim = line(Rules(release={"*": {"rule": "workload", "pool": "m", "limit": 2}}))
    sim.run()
    assert [r["t0"] for r in rows(sim, "release")] == [0, 0, 10, 20, 30, 40]  # as soon as m has done one


def test_an_order_is_released_a_lead_time_before_it_is_due():
    sim = Sim([Pool("m", at="a")], [Option("cut", (("m",),), Time(10))], PLACES, deterministic=True,
              policy=Rules(release={"p": {"rule": "before_due", "lead": 30}}))
    for i, due in enumerate((100, 50, None)):
        sim.release(Token(f"j{i}", "p", "a", ["cut"], due=due))
    sim.run()
    assert {r["token"]: r["t0"] for r in rows(sim, "release")} == {"j0": 70, "j1": 20, "j2": 0}
    assert sim.fired < 20  # one wake-up per time, not one per order and event


# -- lots -------------------------------------------------------------------------------------
def test_an_order_runs_in_lots_of_a_size():
    sim = Sim([Pool("m", at="a")], [Option("cut", (("m",),), Time(piece=1.0))], PLACES, deterministic=True,
              policy=Rules(lot={"p": {"rule": "split", "size": 40}}))
    sim.release(Token("o1", "p", "a", ["cut"], qty=100, due=500, priority=2))
    sim.run()
    cut = rows(sim, "process")
    assert [(r["token"], r["qty"], r["t1"], r["order"]) for r in cut] == [
        ("o1.1", 40, 40, "o1"), ("o1.2", 40, 80, "o1"), ("o1.3", 20, 100, "o1")]
    assert sim.finished["p"] == 3 and sim.open == 0


def test_lots_and_release_control_work_together():
    sim = Sim([Pool("m", at="a")], [Option("cut", (("m",),), Time(piece=1.0))], PLACES, deterministic=True,
              policy=Rules(lot={"*": {"rule": "parts", "lots": 4}}, release={"*": {"rule": "conwip", "limit": 1}}))
    sim.release(Token("o1", "p", "a", ["cut"], qty=20))
    sim.run()
    assert [(r["token"], r["t0"]) for r in rows(sim, "release")] == [("o1.1", 0), ("o1.2", 5), ("o1.3", 10), ("o1.4", 15)]


# -- interruption -----------------------------------------------------------------------------
def rush(policy, helper=False):
    claims = (("m",), ("w",)) if helper else (("m",),)
    sim = Sim([Pool("m", at="a"), Pool("w", at="a")], [Option("cut", claims, Time(100))], PLACES,
              deterministic=True, policy=policy)
    sim.release(Token("normal", "p", "a", ["cut"]))
    sim.release_at(5, Token("rush", "p", "a", ["cut"], priority=9))
    sim.release_at(6, Token("late", "p", "a", ["cut"]))
    sim.run()
    return [(r["token"], r["t0"], r["t1"], r["info"]) for r in rows(sim, "process")]


def test_a_rush_order_waits_unless_a_rule_lets_it_interrupt():
    assert rush(Rules())[:2] == [("normal", 0, 100, ""), ("rush", 100, 200, "")]


def test_a_rush_order_interrupts_and_the_job_goes_on_with_what_is_left():
    for helper in (False, True):  # the interrupted job gives its worker back too
        assert rush(Rules(preempt={"m": "priority"}), helper) == [
            ("normal", 0, 5, "interrupted"), ("rush", 5, 105, ""), ("normal", 105, 200, ""), ("late", 200, 300, "")]


def test_only_a_clearly_higher_priority_interrupts():
    assert rush(Rules(preempt={"m": {"rule": "priority", "by": 10}}))[0] == ("normal", 0, 100, "")


def test_an_interrupted_job_can_be_interrupted_again_and_the_log_stays_sound():
    sim = Sim([Pool("m", at="a")], [Option("cut", (("m",),), Time(50))], PLACES, deterministic=True,
              policy=Rules(preempt={"*": "priority"}))
    for t, prio in ((0, 0), (10, 1), (20, 2), (25, 0)):
        sim.release_at(t, Token(f"p{prio}@{t}", "p", "a", ["cut"], priority=prio))
    sim.run()
    work = [(r["token"], r["t0"], r["t1"]) for r in rows(sim, "process")]
    assert work == [("p0@0", 0, 10), ("p1@10", 10, 20), ("p2@20", 20, 70), ("p1@10", 70, 110), ("p0@0", 110, 150),
                    ("p0@25", 150, 200)]
    assert audit(sim) == [] and sim.open == 0


# -- the list of decisions ----------------------------------------------------------------------
def test_every_rule_family_and_every_decision_column_belongs_to_a_decision():
    from prodsys2.catalog import catalog
    from prodsys2.decisions import DECISIONS, of, unassigned

    assert unassigned() == []
    assert of("depart") == "tour" and of("options.transfer") == "lot" and of("calendars.on") == "capacity"
    assert set(catalog()["decisions"]) == set(DECISIONS) and catalog()["decisions"]["release"]["plan"] is True


def test_the_decision_space_of_a_model_is_a_list_of_paths_that_can_be_changed():
    from test_model import plant

    from prodsys2.decisions import space
    from prodsys2.scenario import apply, diff

    m = plant()
    choices = space(m)
    by_path = {e["path"]: e for e in choices}
    assert by_path["rules.sequence[saw]"]["now"] == "edd" and "spt" in by_path["rules.sequence[saw]"]["choices"]
    assert by_path["rules.release[bracket]"] == {"decision": "release", "path": "rules.release[bracket]",
                                                 "now": "at_once", "choices": ["at_once", "before_due", "conwip", "workload"]}
    assert by_path["pools[worker].capacity"]["now"] == 1 and by_path["reorders[insert].point"]["decision"] == "stock"
    assert "options[move@agv].transfer" not in by_path and "pools[saw].departs" not in by_path
    assert {e["decision"] for e in choices} >= {"release", "lot", "sequence", "preempt", "helper", "capacity", "stock"}
    for e in choices:  # every choice is a change the model takes
        if "choices" in e:
            to = next(x for x in e["choices"] if x != e["now"])
        elif isinstance(e["now"], bool):
            to = not e["now"]
        elif isinstance(e["now"], (int, float)):
            to = e["now"] + 1
        else:
            continue
        variant = apply(m, [{"set": e["path"], "to": to}])
        found = diff(m, variant)  # one change, said back in the words of a change
        assert len(found) == 1 and apply(m, found).to_dict() == variant.to_dict(), e["path"]


# -- as data, checked ---------------------------------------------------------------------------
def test_the_new_decisions_are_rules_of_a_model_file(tmp_path):
    m = Model(pools=[Pool("m", at="a")], options=[Option("cut", (("m",),), Time(piece=1.0))], places=PLACES,
              products={"p": Product("p", ("cut",), at="a")},
              orders=[Order("o1", "p", release=0, qty=30, due=60), Order("o2", "p", release=1, qty=10, priority=5)],
              rules={"lot": {"p": {"rule": "split", "size": 15}}, "preempt": {"m": "priority"},
                     "release": {"p": {"rule": "conwip", "limit": 3}}})
    assert [f for f in check(m) if f.level == "error"] == []
    m.write(tmp_path / "m.json")
    sim = Model.read(tmp_path / "m.json").build(deterministic=True)
    sim.run()
    assert [(r["token"], r["t0"], r["t1"]) for r in rows(sim, "process")] == [
        ("o1.1", 0, 1), ("o2", 1, 11), ("o1.1", 11, 25), ("o1.2", 25, 40)]


def test_the_checker_knows_the_new_families():
    m = Model(pools=[Pool("m", at="a")], options=[Option("cut", (("m",),), Time(1))], places=PLACES,
              products={"p": Product("p", ("cut",), at="a")},
              rules={"release": {"p": {"rule": "workload", "pool": "oven"}}, "preempt": {"m": "always"},
                     "lot": {"q": "whole"}})
    found = [str(f) for f in check(m)]
    assert any("workload" in f and "oven" in f for f in found)
    assert any("unknown rule 'always'; known: never, priority" in f for f in found)
    assert any("no token type 'q'" in f for f in found)


def test_work_is_interrupted_only_for_a_demand_that_can_take_over():
    """The rush order needs a setter who is busy elsewhere: interrupting the long job would stop the
    machine for nothing.  (It used to interrupt, and with a helper in the game it never came back.)"""
    pools = [Pool("m", at="a"), Pool("n", at="a"), Pool("setter", at="a")]
    options = [Option("cut", (("m",),), Time(100)), Option("fine", (("m",), ("setter",)), Time(10)),
               Option("else", (("n",), ("setter",)), Time(50))]
    sim = Sim(pools, options, {"a": (0, 0)}, deterministic=True, policy=Rules(preempt={"m": "priority"}))
    sim.release(Token("normal", "p", "a", ["cut"]))
    sim.release(Token("other", "p", "a", ["else"]))
    sim.release_at(5, Token("rush", "p", "a", ["fine"], priority=9))
    sim.release_at(60, Token("rush2", "p", "a", ["fine"], priority=9))
    sim.run()
    work = [(r[5], r[0], r[1], r[10]) for r in sim.log if r[2] == "process" and r[5] != "other"]
    # at 5 the setter is away: the job goes on.  At 50 he is back, and the rush order interrupts
    assert work == [("normal", 0, 50, "interrupted"), ("rush", 50, 60, ""), ("rush2", 60, 70, ""), ("normal", 70, 120, "")]
