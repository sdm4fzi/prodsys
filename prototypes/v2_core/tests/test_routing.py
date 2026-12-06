"""Routes: sequence, late binding, rework, precedence graph; replay and mining."""

from conftest import rows, tok

from prodsys2 import Option, Policy, Pool, Replay, Time, Token, accounts, mine_eligibility, mine_precedence, mine_routes


def test_the_policy_routes_to_the_row_with_least_work(build):
    pools = [Pool("m1", at="a"), Pool("m2", at="a")]
    options = [Option("cut", (("m1",),), Time(10)), Option("cut", (("m2",),), Time(10))]
    sim = build(pools, options, [tok(i, ["cut"]) for i in range(4)])
    sim.run()
    assert sorted(r["pools"][0] for r in rows(sim, "process")) == ["m1", "m1", "m2", "m2"]


def test_early_binding_waits_at_the_chosen_pool_late_binding_takes_the_first_free(build):
    """m1 is slow.  Bound early, every second job queues there; bound late, m2 takes what it can."""

    def run(pull):
        pools = [Pool("m1", at="a"), Pool("m2", at="a")]
        options = [Option("cut", (("m1",),), Time(30), pull=pull), Option("cut", (("m2",),), Time(5), pull=pull)]
        sim = build(pools, options, [tok(i, ["cut"]) for i in range(6)])
        sim.run()
        return max(r["t1"] for r in rows(sim, "process"))

    assert run(pull=True) < run(pull=False)


def test_branch_inserts_rework_into_the_route(build):
    pools = [Pool("m", at="a")]
    options = [Option("test", (("m",),), Time(1), branch=((0.5, ("fix",)),)), Option("fix", (("m",),), Time(3))]
    sim = build(pools, options, [tok(i, ["test"]) for i in range(4)])
    sim.run()
    assert len(rows(sim, "process", op="fix")) == 2  # deterministic: every second test fails
    assert sim.finished["p"] == 4


def test_then_is_the_same_as_code(build):
    seen = []
    then = lambda rng, token: seen.append(token.id) or (("fix",) if token.id == "p1" else ())
    options = [Option("test", (("m",),), Time(1), then=then), Option("fix", (("m",),), Time(3))]
    sim = build([Pool("m", at="a")], options, [tok(1, ["test"]), tok(2, ["test"])])
    sim.run()
    assert [r["token"] for r in rows(sim, "process", op="fix")] == ["p1"]


GRAPH = {"frame": (), "paint": ("frame",), "wire": ("frame",), "close": ("paint", "wire")}


def graph_sim(build, width=1, n=1):
    pools = [Pool(p, at="a") for p in ("welder", "painter", "electrician")]
    options = [Option("frame", (("welder",),), Time(10), site="token"),
               Option("paint", (("painter",),), Time(6), site="token"),
               Option("wire", (("electrician",),), Time(4), site="token"),
               Option("close", (("welder",),), Time(2), site="token")]
    tokens = [Token(f"c{i}", "box", "a", [], graph=dict(GRAPH), width=width) for i in range(n)]
    return build(pools, options, tokens)


def test_graph_respects_precedence(build):
    sim = graph_sim(build)
    sim.run()
    t = {r["op"]: (r["t0"], r["t1"]) for r in rows(sim, "process")}
    assert t["frame"][1] <= min(t["paint"][0], t["wire"][0])
    assert max(t["paint"][1], t["wire"][1]) <= t["close"][0]
    assert t["close"][1] == 22  # one op at a time


def test_graph_width_lets_independent_ops_overlap(build):
    sim = graph_sim(build, width=2)
    sim.run()
    assert max(r["t1"] for r in rows(sim, "process")) == 18  # paint and wire side by side


def test_rework_goes_between_a_node_and_its_successors(build):
    pools = [Pool("m", at="a")]
    options = [Option("a", (("m",),), Time(1), branch=((1.0, ("fix",)),)), Option("fix", (("m",),), Time(1)),
               Option("b", (("m",),), Time(1))]
    sim = build(pools, options, [Token("g", "g", "a", [], graph={"a": (), "b": ("a",)})])
    sim.run()
    assert [r["op"] for r in rows(sim, "process")] == ["a", "fix", "b"]


def test_the_log_gives_the_tables_back(build):
    sim = graph_sim(build, n=6)
    sim.run()
    elig = mine_eligibility(sim.log)
    assert elig[("paint", "process", ("painter",))] == (6, 6.0)
    assert set(mine_routes(sim.log)["box"]) <= {("frame", "paint", "wire", "close"), ("frame", "wire", "paint", "close")}
    mined = mine_precedence(sim.log)["box"]
    assert mined["frame"] == () and set(mined["close"]) <= {"paint", "wire"}


def test_time_account_of_a_pool_adds_up(build):
    sim = graph_sim(build, n=3)
    sim.run()
    acc = accounts(sim.log, "welder", sim.t)
    assert abs(sum(acc.values()) - 1.0) < 1e-9 and acc["process"] > 0


def test_replay_follows_a_plan(build):
    """A run under a different rule is the plan; the replay does the same again."""

    class Lifo(Policy):
        def sequence(self, pool, demands, sim):
            return demands[::-1]

    def run(policy):
        pools = [Pool("m1", at="a"), Pool("m2", at="a")]
        options = [Option("cut", (("m1",),), Time(4)), Option("cut", (("m2",),), Time(7)),
                   Option("pack", (("m1",),), Time(2))]
        sim = build(pools, options, [tok(i, ["cut", "pack"]) for i in range(8)], policy=policy)
        sim.run()
        return [r for r in sim.log if r[2] == "process"]

    plan = run(Lifo())
    assert run(Replay(plan)) == plan
    assert run(Policy()) != plan
