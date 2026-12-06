"""The firing rule and what is derived from it."""

from conftest import rows, tok

from prodsys2 import Option, Pool, Setup, Time


def test_one_machine_works_fifo(build):
    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(5))],
                [tok(1, ["cut"]), tok(2, ["cut"])])
    sim.run()
    cut = rows(sim, "process")
    assert [(r["token"], r["t0"], r["t1"]) for r in cut] == [("p1", 0, 5), ("p2", 5, 10)]
    assert sim.finished["p"] == 2


def test_every_claim_group_needs_a_free_pool(build):
    """Two machines, one worker: the second job waits for the worker, not for a machine."""
    pools = [Pool("m1", at="a"), Pool("m2", at="b"), Pool("w")]
    options = [Option("cut", (("m1",), ("w",)), Time(5)), Option("drill", (("m2",), ("w",)), Time(5))]
    sim = build(pools, options, [tok(1, ["cut"]), tok(2, ["drill"], at="b")])
    sim.run()
    assert sorted((r["t0"], r["t1"]) for r in rows(sim, "process")) == [(0, 5), (5, 10)]


def test_a_group_is_alternatives(build):
    pools = [Pool("m1", at="a"), Pool("m2", at="b"), Pool("w1"), Pool("w2")]
    options = [Option("cut", (("m1",), ("w1", "w2")), Time(5)), Option("drill", (("m2",), ("w1", "w2")), Time(5))]
    sim = build(pools, options, [tok(1, ["cut"]), tok(2, ["drill"], at="b")])
    sim.run()
    assert [r["t1"] for r in rows(sim, "process")] == [5, 5]  # both at once, one worker each


def test_token_elsewhere_is_moved_and_the_mover_travels_first(build):
    pools = [Pool("m", at="b"), Pool("agv", at="in", speed=10.0)]
    options = [Option("cut", (("m",),), Time(5)), Option("move", (("agv",),))]
    sim = build(pools, options, [tok(1, ["cut"], at="a")])
    sim.run()
    acts = [(r["activity"], r["t0"], r["t1"]) for r in rows(sim) if r["activity"] != "release"]
    assert acts == [("travel", 0, 1), ("move", 1, 2), ("process", 2, 7)]  # in->a empty, a->b loaded


def test_wrong_mode_means_setup_first_with_its_own_claims(build):
    pools = [Pool("m", at="a"), Pool("setter")]
    options = [Option("red", (("m",),), Time(5), mode="red"), Option("blue", (("m",),), Time(5), mode="blue")]
    setups = {("m", None, None): Setup(Time(3), (("setter",),))}
    sim = build(pools, options, [tok(1, ["red"]), tok(2, ["blue"])], setups=setups)
    sim.run()
    assert [(r["activity"], r["t0"], r["t1"], r["pools"]) for r in rows(sim)
            if r["activity"] in ("setup", "process")] == [
        ("setup", 0, 3, ("m", "setter")), ("process", 3, 8, ("m",)),
        ("setup", 8, 11, ("m", "setter")), ("process", 11, 16, ("m",))]


def test_nothing_overtakes_at_a_changeover_and_setup_locks_all_units(build):
    """Capacity 2, queue red, blue, red: blue waits until the machine is empty,
    and the last red does not slip in before it or during its setup."""
    pools = [Pool("m", capacity=2, at="a", mode="red")]
    options = [Option("red", (("m",),), Time(5), mode="red"), Option("blue", (("m",),), Time(5), mode="blue")]
    setups = {("m", None, None): Setup(Time(3))}
    sim = build(pools, options, [tok(1, ["red"]), tok(2, ["blue"]), tok(3, ["red"])], setups=setups)
    sim.run()
    start = {r["token"]: r["t0"] for r in rows(sim, "process")}
    assert start == {"p1": 0, "p2": 8, "p3": 16}  # setup 5-8 for blue, 13-16 back to red
    assert sim.pools["m"].peak == 2  # both units were held during the setup


def test_buffer_slot_is_one_more_claim_of_the_move(build):
    """The buffer in front of m holds one token: the third stays where it is until a slot is free."""
    pools = [Pool("m", at="b"), Pool("buf", capacity=1), Pool("agv", at="a", speed=1000.0)]
    options = [Option("cut", (("m",),), Time(10)), Option("move", (("agv",),))]
    sim = build(pools, options, [tok(i, ["cut"]) for i in (1, 2, 3)], slots={"b": "buf"})
    sim.run()
    moved = {r["token"]: round(r["t0"]) for r in rows(sim, "move")}
    assert moved == {"p1": 0, "p2": 0, "p3": 10}  # p1 leaves the buffer at once, p3 waits for p2's slot
    assert sim.pools["buf"].peak == 1


def test_station_stays_blocked_until_its_output_buffer_takes_the_token(build):
    pools = [Pool("m", at="a"), Pool("n", at="b"), Pool("out_a"), Pool("in_b"), Pool("agv", at="a", speed=1000.0)]
    options = [Option("cut", (("m",),), Time(2)), Option("slow", (("n",),), Time(20)), Option("move", (("agv",),))]
    sim = build(pools, options, [tok(i, ["cut", "slow"]) for i in (1, 2, 3, 4)],
                out_slots={"a": "out_a"}, slots={"b": "in_b"})
    sim.run()
    blocked = rows(sim, "blocked")
    # p1 is in work at n, p2 in its input buffer, p3 in the output buffer of m: p4 blocks m
    assert [(r["token"], r["pools"], r["t0"]) for r in blocked] == [("p4", ("m",), 8)]
    assert sim.finished["p"] == 4


def test_priority_goes_first(build):
    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(5))],
                [tok(1, ["cut"]), tok(2, ["cut"]), tok(3, ["cut"], priority=5)])
    sim.run()
    assert [r["token"] for r in rows(sim, "process")] == ["p1", "p3", "p2"]


def test_units_of_the_primary(build):
    """A maintenance takes all units of the pool, a job one."""
    pools = [Pool("m", capacity=2, at="a")]
    options = [Option("cut", (("m",),), Time(5)), Option("service", (("m",),), Time(4), units=2)]
    sim = build(pools, options, [tok(1, ["cut"]), tok(2, ["service"], typ="s"), tok(3, ["cut"])])
    sim.run()
    t0 = {r["token"]: r["t0"] for r in rows(sim, "process")}
    assert t0 == {"p1": 0, "s2": 5, "p3": 9}  # HOLD: p3 does not overtake the waiting service


def test_kept_claims_limit_wip(build):
    """A token keeps a unit of the WIP pool from its first to its last op."""
    pools = [Pool("m", at="a"), Pool("n", at="a"), Pool("wip", capacity=1)]
    options = [Option("enter", acquire=("wip",), site="token"), Option("cut", (("m",),), Time(5)),
               Option("drill", (("n",),), Time(5), release=("wip",))]
    sim = build(pools, options, [tok(i, ["enter", "cut", "drill"]) for i in (1, 2)])
    sim.run()
    assert [r["t0"] for r in rows(sim, "process", op="cut")] == [0, 10]


def test_phases_share_the_primary_and_seize_their_own_helpers(build):
    pools = [Pool("m", at="a"), Pool("w")]
    phases = (("load", (("w",),), Time(1)), ("process", (), Time(10)), ("unload", (("w",),), Time(1)))
    sim = build(pools, [Option("cut", (("m",),), phases=phases)], [tok(1, ["cut"])])
    sim.run()
    assert [(r["activity"], r["pools"]) for r in rows(sim) if r["activity"] != "release"] == [
        ("load", ("m", "w")), ("process", ("m",)), ("unload", ("m", "w"))]


def test_same_seed_same_log_and_deterministic_runs_use_expected_values(build):
    def run(**kw):
        sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(5, dist="exponential"))],
                    [tok(i, ["cut"]) for i in range(20)], **kw)
        sim.run()
        return sim.log

    assert run(deterministic=False, seed=3) == run(deterministic=False, seed=3)
    assert run(deterministic=False, seed=3) != run(deterministic=False, seed=4)
    assert max(r[1] for r in run(deterministic=True)) == 100


def test_which_helper_is_taken_is_a_rule(build):
    """Two workers can help; the default takes the nearest, a rule spreads the work."""
    from prodsys2.rules import Rules

    def run(helper):
        pools = [Pool("m", at="a"), Pool("near", at="a"), Pool("far", at="c")]
        sim = build(pools, [Option("cut", (("m",), ("near", "far")), Time(10))],
                    [tok(i, ["cut"]) for i in range(4)], policy=Rules(helper=helper))
        sim.run()
        return [r["pools"][1] for r in rows(sim, "process")]

    assert run("nearest") == ["near"] * 4
    assert run("least_used") == ["near", "far", "near", "far"]


def test_campaigns_are_a_sequence_rule(build):
    """fifo sets up for every job; same_mode works off what fits the mode first."""
    from prodsys2.rules import Rules

    def setups(rule):
        options = [Option("red", (("m",),), Time(5), mode="red"), Option("blue", (("m",),), Time(5), mode="blue")]
        sim = build([Pool("m", at="a")], options,
                    [tok(i, ["red" if i % 2 == 0 else "blue"]) for i in range(6)],
                    setups={("m", None, None): Setup(Time(10))}, policy=Rules(sequence={"m": rule}))
        sim.run()
        return len(rows(sim, "setup"))

    assert setups("fifo") == 6 and setups("same_mode") == 2


def test_a_job_that_needs_two_of_a_group_takes_two(build):
    """Two claim groups that name the same workers: the job needs two of them, not one of them twice."""
    pools = [Pool("m", capacity=2, at="a"), Pool("w1", at="a"), Pool("w2", at="a"), Pool("crew", capacity=2, at="a")]
    options = [Option("lift", (("m",), ("w1", "w2"), ("w1", "w2")), Time(5)),
               Option("carry", (("m",), ("crew",), ("crew",)), Time(5))]
    sim = build(pools, options, [tok(i, ["lift"]) for i in range(2)] + [tok(i, ["carry"], typ="q") for i in range(2)])
    sim.run()
    lift = [(r["t0"], sorted(r["pools"])) for r in rows(sim, "process", op="lift")]
    assert lift == [(0, ["m", "w1", "w2"]), (5, ["m", "w1", "w2"])]
    assert [r["t0"] for r in rows(sim, "process", op="carry")] == [0, 5]  # two units of the crew each


def test_the_first_choice_of_a_group_does_not_block_the_next(build):
    """Anybody may hold the part, only w1 may weld: if the first group took w1, the job would wait for ever."""
    from prodsys2.rules import Rules

    pools = [Pool("m", at="a"), Pool("w1", at="a"), Pool("w2", at="a")]
    sim = build(pools, [Option("weld", (("m",), ("w1", "w2"), ("w1",)), Time(5))], [tok(1, ["weld"])],
                policy=Rules(helper="first"))
    sim.run()
    assert [(r["t0"], sorted(r["pools"])) for r in rows(sim, "process")] == [(0, ["m", "w1", "w2"])]
