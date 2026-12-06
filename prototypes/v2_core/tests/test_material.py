"""Quantities and material."""

from conftest import rows, tok

from prodsys2 import Option, Pool, Time, Token


def test_time_per_piece_and_batch():
    assert Time(2, piece=0.5).expected(10) == 7
    assert Time(piece=1.0, batch=4).expected(10) == 3  # three shots of a 4-cavity mould


def test_consumed_tokens_become_children(build):
    """Assembly waits for both parts and stages them at the site."""
    pools = [Pool("m", at="b"), Pool("agv", at="a", speed=10.0)]
    options = [Option("make", site="token"), Option("move", (("agv",),)),
               Option("join", (("m",),), Time(5), consumes=(("part", 2),))]
    sim = build(pools, options, [tok(1, ["join"], at="b", typ="unit")])
    sim.release_at(10, Token("x1", "part", "a", ["make"]))
    sim.release_at(20, Token("x2", "part", "a", ["make"]))
    sim.run()
    join = rows(sim, "process", op="join")[0]
    assert join["t0"] > 20
    unit = sim.stock["unit"][0]
    assert sorted(c.id for c in unit.children) == ["x1", "x2"]
    assert [r["info"] for r in rows(sim, "consume")] == ["unit1", "unit1"]  # genealogy: who took it


def test_pieces_are_taken_out_of_a_stock_token_and_the_rest_stays(build):
    sim = build([Pool("m", at="a")],
                [Option("stock", site="token"), Option("label", (("m",),), Time(1), consumes=(("labels", 1, "each"),))],
                [Token("roll", "labels", "a", ["stock"], qty=500), tok(1, ["label"], qty=120)])
    sim.run()
    assert [t.qty for t in sim.stock["labels"]] == [380]
    assert sim.stock["p"][0].children[0].qty == 120


def test_transfer_lots_leave_while_the_rest_is_in_work(build):
    pools = [Pool("m", at="a"), Pool("n", at="a")]
    options = [Option("cut", (("m",),), Time(piece=1.0), transfer=10), Option("wash", (("n",),), Time(piece=0.1))]
    sim = build(pools, options, [tok(1, ["cut", "wash"], qty=30)])
    sim.run()
    wash = rows(sim, "process", op="wash")
    assert [(r["t0"], r["qty"]) for r in wash] == [(10, 10), (20, 10), (30, 10)]
    assert sum(t.qty for t in sim.stock["p"]) == 30


def test_scrap_is_exact_in_a_deterministic_run(build):
    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(1), scrap=0.25)],
                [tok(i, ["cut"], qty=10) for i in range(4)])
    sim.run()
    assert sum(t.qty for t in sim.stock["p"]) == 30
    assert sum(r["qty"] for r in rows(sim, "scrap")) == 10


def test_a_token_that_is_all_scrap_leaves_the_system(build):
    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(1), scrap=1.0), Option("pack", (("m",),), Time(1))],
                [tok(1, ["cut", "pack"])])
    sim.run()
    assert sim.finished["p"] == 0 and sim.scrapped["p"] == 1 and sim.open == 0


def test_pools_can_count_area(build):
    """6 m² of floor: two containers of 2.5 m² fit, the third waits."""
    pools = [Pool("floor", capacity=6, unit="area"), Pool("m", at="b"), Pool("agv", at="a", speed=1000.0)]
    options = [Option("build", (("m",),), Time(10)), Option("move", (("agv",),))]
    sim = build(pools, options, [tok(i, ["build"], size={"area": 2.5}) for i in (1, 2, 3, 4)],
                slots={"b": "floor"})
    sim.run()
    assert sim.pools["floor"].peak == 5.0
    assert sim.finished["p"] == 4


def test_reorder_point_releases_new_stock(build):
    sim = build([Pool("m", at="a")],
                [Option("deliver", site="token", duration=Time(5)),
                 Option("use", (("m",),), Time(1), consumes=(("screw", 10, "piece"),))],
                [tok(i, ["use"]) for i in range(5)])
    sim.reorder("screw", point=10, qty=30, make=lambda k, q: Token(f"box{k}", "screw", "a", ["deliver"], qty=q))
    sim.run()
    assert len(rows(sim, "release", op="")) - 5 >= 2  # at least two boxes were ordered
    assert sim.finished["p"] == 5


def test_split_gives_the_children_their_own_routes(build):
    sim = build([Pool("m", at="a")],
                [Option("unpack", (("m",),), Time(1), split=True), Option("test", (("m",),), Time(1))],
                [])
    tray = Token("tray", "tray", "a", ["unpack"])
    tray.children = [Token(f"c{i}", "piece", "a", ["test"]) for i in range(3)]
    sim.release(tray)
    sim.run()
    assert sim.finished == {"piece": 3, "tray": 1}
