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


def test_no_piece_is_lost_and_none_comes_from_nowhere(build):
    """Every piece is accounted for: what was there + released + produced - consumed - scrapped is what
    the plant holds, per token type.  The audit asks this of every simulation; ``balance`` is the table."""
    from prodsys2 import audit, balance
    from prodsys2.rules import Rules

    pools = [Pool("saw", at="a"), Pool("press", at="a"), Pool("bench", at="a")]
    options = [Option("stock", site="token"),
               Option("saw", (("saw",),), Time(piece=1.0), transfer=10, produces=(("offcut", 0.5, ()),)),
               Option("press", (("press",),), Time(piece=0.5), scrap=0.2),
               Option("fit", (("bench",),), Time(1), consumes=(("screw", 2, "each"),))]
    sim = build(pools, options, [Token("box", "screw", "a", ["stock"], qty=500),
                                 Token("A", "housing", "a", ["saw", "press", "fit"], qty=60)],
                policy=Rules(lot={"housing": {"rule": "parts", "lots": 2}}))
    sim.store(Token("old", "screw", "a", [], qty=40))  # lay in stock before the log begins
    sim.run()
    assert balance(sim.log, sim.opening) == {
        "screw": {"opening": 40, "release": 500, "produce": 0, "consume": 96, "scrap": 0, "left": 444},
        "housing": {"opening": 0, "release": 60, "produce": 0, "consume": 0, "scrap": 12, "left": 48},
        "offcut": {"opening": 0, "release": 0, "produce": 30, "consume": 0, "scrap": 0, "left": 30}}
    assert sum(t.qty for t in sim.stock["housing"]) == 48 and sum(t.qty for t in sim.stock["screw"]) == 444
    assert [(r["token"], r["qty"], r["info"]) for r in rows(sim, "produce")][:2] == [
        ("A.1/0.offcut", 5, "A.1/0"), ("A.1/1.offcut", 5, "A.1/1")]  # a new token has a row: where it came from
    assert audit(sim) == []


def test_what_comes_out_of_a_token_again_has_a_row(build):
    sim = build([Pool("m", at="a")], [Option("stock", site="token"),
                                      Option("kit", (("m",),), Time(1), consumes=(("part", 3),)),
                                      Option("unpack", (("m",),), Time(1), split=True)],
                [Token(f"x{i}", "part", "a", ["stock"]) for i in range(3)] + [tok(1, ["kit", "unpack"], typ="tray")])
    sim.run()
    from prodsys2 import balance

    assert [(r["token"], r["info"]) for r in rows(sim, "produce")] == [("x0", "tray1"), ("x1", "tray1"), ("x2", "tray1")]
    assert balance(sim.log)["part"] == {"opening": 0, "release": 3, "produce": 3, "consume": 3, "scrap": 0, "left": 3}
    assert len(sim.stock["part"]) == 3 and sim.stock["tray"][0].children == []


def test_a_lot_rule_must_give_the_pieces_of_the_order(build):
    import pytest

    from prodsys2 import Policy

    class Short(Policy):
        def rule(self, family, key):
            return (lambda token, sim: [4, 4]) if family == "lot" else None

    with pytest.raises(ValueError, match="makes 8 pieces of p1, which has 10"):
        build([Pool("m", at="a")], [Option("cut", (("m",),), Time(1))], [tok(1, ["cut"], qty=10)], policy=Short())


def test_a_by_product_that_is_made_again_is_another_token(build):
    """An op that a token passes twice (rework) makes its by-product twice: two tokens, two names.
    Found by the balance of pieces: with one name the first was lost from the books of the plant."""
    from prodsys2 import audit, snapshot

    sim = build([Pool("m", at="a"), Pool("n", at="a")],
                [Option("cut", (("m",),), Time(1), produces=(("rest", 1, ("wash",)),)), Option("wash", (("n",),), Time(10))],
                [tok(1, ["cut", "cut"])])
    sim.run(until=5)
    assert sorted(t["id"] for t in snapshot(sim).tokens) == ["p1", "p1.rest", "p1.rest#2"][1:]
    assert audit(sim) == []
    sim.run()
    assert [t.id for t in sim.stock["rest"]] == ["p1.rest", "p1.rest#2"]


def test_transfer_lots_of_a_token_are_numbered_through_all_its_ops(build):
    """A lot that leaves in transfer lots at two ops: the lots of the second op do not take the names
    of the first.  Found by the balance of pieces in a plant drawn at random: with two tokens of one
    name the plant kept one of them only."""
    from prodsys2 import audit

    pools = [Pool("m", at="a"), Pool("n", at="a"), Pool("o", at="a")]
    options = [Option("cut", (("m",),), Time(piece=1.0), transfer=2), Option("drill", (("n",),), Time(piece=1.0), transfer=1),
               Option("wash", (("o",),), Time(piece=10.0))]
    sim = build(pools, options, [tok(1, ["cut", "drill", "wash"], qty=6)])
    sim.run(until=9)
    assert audit(sim) == []
    names = [r["token"] for r in rows(sim, "process", op="wash")] + sorted(sim.tokens)
    assert len(set(names)) == len(names)
    sim.run()
    assert audit(sim) == [] and sorted(t.id for t in sim.stock["p"]) == sorted({t.id for t in sim.stock["p"]})
    assert sum(t.qty for t in sim.stock["p"]) == 6
