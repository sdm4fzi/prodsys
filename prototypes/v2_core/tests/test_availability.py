"""Down and up: work pauses and resumes, nothing new starts."""

from conftest import rows, tok

from prodsys2 import Option, Pool, Setup, Time, accounts


def test_work_pauses_and_resumes_with_its_remaining_time(build):
    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(10))], [tok(1, ["cut"])])
    m = sim.pools["m"]
    sim.after(4, sim.set_down, m, "breakdown")
    sim.after(7, sim.set_up, m, "breakdown")
    sim.run()
    cut = [(r["t0"], r["t1"], r["info"]) for r in rows(sim, "process")]
    assert cut == [(0, 4, "interrupted"), (7, 13, "")]
    assert [(r["t0"], r["t1"], r["op"]) for r in rows(sim, "down")] == [(4, 7, "breakdown")]


def test_two_reasons_overlap(build):
    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(10))], [tok(1, ["cut"])])
    m = sim.pools["m"]
    for t, fn, reason in ((2, sim.set_down, "breakdown"), (3, sim.set_down, "off_shift"),
                          (5, sim.set_up, "breakdown"), (8, sim.set_up, "off_shift")):
        sim.after(t, fn, m, reason)
    sim.run()
    assert max(r["t1"] for r in rows(sim, "process")) == 16  # down from 2 to 8


def test_shift_calendar(build):
    """8 h on, 16 h off: a 10 h job takes one night."""
    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(600))], [tok(1, ["cut"])])
    sim.shifts(["m"], [(0, 480)])
    sim.run()
    assert max(r["t1"] for r in rows(sim, "process")) == 1440 + 120
    share = accounts(sim.log, "m", 1560)
    assert round(share["process"], 3) == round(600 / 1560, 3)


def test_atomic_work_starts_only_if_it_fits_before_the_shift_end(build):
    sim = build([Pool("m", at="a")],
                [Option("cut", (("m",),), Time(300)), Option("bake", (("m",),), Time(300), atomic=True)],
                [tok(1, ["cut"]), tok(2, ["bake"])])
    sim.shifts(["m"], [(0, 480)])
    sim.run()
    bake = rows(sim, "process", op="bake")
    assert [(r["t0"], r["t1"]) for r in bake] == [(1440, 1740)]  # 180 min were left: not enough


def test_some_units_of_a_pool_go(build):
    """Three presses, two leave for the night: the press that stays goes on
    with its job and then takes the interrupted ones, one after the other."""
    sim = build([Pool("m", capacity=3, at="a")], [Option("cut", (("m",),), Time(100))],
                [tok(i, ["cut"]) for i in (1, 2, 3)])
    m = sim.pools["m"]
    sim.after(50, sim.set_down, m, "night", 2)
    sim.after(150, sim.set_up, m, "night")
    sim.run()
    ends = sorted(r["t1"] for r in rows(sim, "process") if r["info"] != "interrupted")
    assert ends == [100, 150, 200]


def test_a_colleague_of_the_group_takes_over(build):
    pools = [Pool("m", at="a"), Pool("w1"), Pool("w2")]
    sim = build(pools, [Option("cut", (("m",), ("w1", "w2")), Time(10))], [tok(1, ["cut"])])
    sim.after(4, sim.set_down, sim.pools["w1"], "off_shift")
    sim.run()
    cut = [(r["t0"], r["t1"], r["pools"], r["info"]) for r in rows(sim, "process")]
    assert cut == [(0, 4, ("m", "w1"), "handover"), (4, 10, ("m", "w2"), "")]


def test_without_handover_the_work_waits_for_its_worker(build):
    pools = [Pool("m", at="a"), Pool("w1"), Pool("w2")]
    sim = build(pools, [Option("cut", (("m",), ("w1", "w2")), Time(10))], [tok(1, ["cut"])], handover=())
    sim.after(4, sim.set_down, sim.pools["w1"], "off_shift")
    sim.after(9, sim.set_up, sim.pools["w1"], "off_shift")
    sim.run()
    assert max(r["t1"] for r in rows(sim, "process")) == 15


def test_cold_restart_needs_the_setup_again(build):
    sim = build([Pool("m", at="a", mode="hot")], [Option("cut", (("m",),), Time(5), mode="hot")],
                [tok(1, ["cut"])], setups={("m", None, None): Setup(Time(30))})
    sim.cold.add("breakdown")
    m = sim.pools["m"]
    sim.after(10, sim.set_down, m, "breakdown")
    sim.after(20, sim.set_up, m, "breakdown")
    sim.release_at(25, tok(2, ["cut"]))
    sim.run()
    assert [(r["t0"], r["t1"]) for r in rows(sim, "setup")] == [(25, 55)]


def test_service_by_use(build):
    """Every 3 pieces a service job takes the machine."""
    from prodsys2 import Token

    sim = build([Pool("m", at="a")],
                [Option("cut", (("m",),), Time(1)), Option("service", (("m",),), Time(5))],
                [tok(i, ["cut"]) for i in range(6)])
    sim.every("m", 3, lambda k: Token(f"svc{k}", "service", "a", ["service"], priority=9))
    sim.run()
    order = [r["op"] for r in rows(sim, "process")]
    assert order[:4] == ["cut"] * 3 + ["service"]
    assert order.count("service") == 2  # the service itself counts as a use of the pool
