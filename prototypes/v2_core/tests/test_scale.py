"""What a run costs, and that it is the same run every time (N13, N16 begin here)."""

import dataclasses
import random
import subprocess
import sys
import time

import pytest
from conftest import PLACES, ROOT, rows, tok

from prodsys2 import Option, Policy, Pool, Setup, Sim, Time, Token
from prodsys2.rules import Rules


def stuck(n: int) -> Sim:
    """A free machine whose tool is broken, and ``n`` tokens that arrive one after the other."""
    sim = Sim([Pool("m", at="a"), Pool("tool", at="a")], [Option("cut", (("m",), ("tool",)), Time(1))], PLACES,
              deterministic=True)
    sim.set_down(sim.pools["tool"], "breakdown")
    for i in range(n):
        sim.release_at(i * 0.1, Token(f"t{i}", "p", "a", ["cut"]))
    return sim


def counted(monkeypatch) -> list:
    """Count how often the rule is asked."""
    tries, rule = [0], Sim.try_start

    def try_start(self, d, primary):
        tries[0] += 1
        return rule(self, d, primary)

    monkeypatch.setattr(Sim, "try_start", try_start)
    return tries


def test_a_long_queue_costs_one_try_per_arrival(monkeypatch):
    """3 000 tokens wait at a machine that cannot start: every arrival is offered
    once, not the whole queue again (that was 4.5 million tries and two seconds)."""
    tries, n = counted(monkeypatch), 3000
    sim = stuck(n)
    t = time.perf_counter()
    sim.run(until=400)
    assert len(sim.pools["m"].queue) == n and sim.pools["m"].settled
    assert tries[0] <= 2 * n
    assert time.perf_counter() - t < 0.5
    sim.set_up(sim.pools["tool"], "breakdown")  # the tool is back: the queue runs off in its order
    sim.run()
    cuts = rows(sim, "process")
    assert [r["token"] for r in cuts] == [f"t{i}" for i in range(n)]
    assert tries[0] <= 5 * n


@pytest.mark.parametrize("word", ["priority", "edd", "spt", "same_mode", {"rule": "weighted", "due": 1, "waited": 0.1}])
def test_a_long_queue_runs_off_with_one_look_per_start(word, monkeypatch):
    """The queue is kept in the order of its rule: a start looks at its head and does not
    sort 3 000 waiting demands again (that was 0.1 to 0.8 s for 3 000, 1 to 9 s for 10 000)."""
    tries, n = counted(monkeypatch), 3000
    sim = Sim([Pool("m", at="a"), Pool("tool", at="a")], [Option("cut", (("m",), ("tool",)), Time(1))], PLACES,
              deterministic=True, policy=Rules(sequence=word))
    sim.set_down(sim.pools["tool"], "breakdown")
    for i in range(n):
        sim.release_at(i * 0.1, Token(f"t{i}", "p", "a", ["cut"], due=float((i * 7919) % n)))
    sim.run(until=400)
    sim.set_up(sim.pools["tool"], "breakdown")
    asked, sim.policy.sequence = [], lambda pool, ds, sim: asked.append(pool.id) or ds
    t = time.perf_counter()
    sim.run()
    assert time.perf_counter() - t < 0.3 and tries[0] <= 4 * n and not asked
    cuts = [r["token"] for r in rows(sim, "process")]
    if word in ("edd", "spt", "priority"):  # ... and it is the order of the rule
        key = {"edd": lambda i: ((i * 7919) % n, i), "spt": lambda i: i, "priority": lambda i: i}[word]
        assert cuts == [f"t{i}" for i in sorted(range(n), key=key)]


def test_a_pass_ends_when_everybody_left_lacks_the_same_pools(monkeypatch):
    """Two machines, one worker, a long queue: the second in the queue finds no worker and so would
    everybody behind it (10 000 tokens took 28 s).  The same with two jobs and two workers at three
    machines: a lane that lacks its worker is passed over, the other is asked."""
    tries, n = counted(monkeypatch), 3000
    sim = Sim([Pool("m", capacity=2, at="a"), Pool("w", at="a")], [Option("cut", (("m",), ("w",)), Time(1))], PLACES,
              deterministic=True)
    for i in range(n):
        sim.release_at(i * 0.01, Token(f"t{i}", "p", "a", ["cut"]))
    sim.run()
    assert sim.finished["p"] == n and tries[0] <= 4 * n
    tries[0] = 0
    pools = [Pool("m", capacity=3, at="a"), Pool("w1", at="a"), Pool("w2", at="a")]
    options = [Option("cut", (("m",), ("w1",)), Time(1)), Option("drill", (("m",), ("w2",)), Time(1.5))]
    sim = Sim(pools, options, PLACES, deterministic=True, policy=Rules(sequence="edd"))
    for i in range(n):
        sim.release_at(i * 0.01, Token(f"t{i}", "p", "a", ["cut" if i % 3 else "drill"], due=float((i * 7919) % n)))
    sim.run()
    assert sim.finished["p"] == n and tries[0] <= 6 * n


def test_another_rule_from_now_on_puts_the_queue_in_order(build):
    """A what-if from a state: the rule of a pool changes while tokens wait."""
    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(10))],
                [tok(i, ["cut"], due=due) for i, due in enumerate((50, 40, 30, 30, 20))], policy=Rules(sequence="fifo"))
    sim.run(until=5)
    assert [d.token.id for d in sim.pools["m"].queue] == ["p1", "p2", "p3", "p4"]
    sim.policy.set("sequence", "edd")
    sim.run()
    assert [r["token"] for r in rows(sim, "process")] == ["p0", "p4", "p2", "p3", "p1"]  # p2 came before p3


def test_a_waiting_token_that_is_changed_takes_its_new_place(build):
    """The queue is sorted when a demand joins it.  Who changes a waiting token says so: ``resort``."""
    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(10))], [tok(i, ["cut"]) for i in range(4)])
    sim.run(until=5)
    sim.tokens["p3"].priority = 5
    sim.resort()
    sim.run()
    assert [r["token"] for r in rows(sim, "process")] == ["p0", "p3", "p1", "p2"]


def test_the_key_of_weighted_orders_like_its_sentence():
    """"- waited x minutes waiting" at any moment orders like "+ waited x since when it waits":
    the score of the rule needs no clock, so the queue can be kept in its order."""
    from prodsys2.rules import SEQUENCE
    from prodsys2.runtime import Demand

    rng, pool = random.Random(3), Pool("m", at="a")
    pool.mode = "red"
    weights = dict(priority=3.0, due=1.0, work=2.0, waited=0.5, setup=4.0)
    for _ in range(50):
        ds = []
        for i in range(30):
            token = Token(f"t{i}", "p", "a", ["cut"], due=rng.choice((None, float(rng.randint(0, 99)))), priority=rng.randint(0, 3))
            opt = Option("cut", (("m",),), Time(rng.randint(1, 9)), mode=rng.choice((None, "red", "blue")))
            ds.append(Demand(token, opt, "a", t=float(rng.randint(0, 50)), no=i + 1))
        now = 60.0

        def score(d):  # the sentence of the rule, with the clock
            return (2.0 * d.opt.duration.expected(1) + (d.token.due or 0.0) * (d.token.due is not None)
                    - 3.0 * d.token.priority - 0.5 * (now - d.t) + (4.0 if d.opt.mode not in (None, "red") else 0.0))

        kept = sorted(ds, key=lambda d: (SEQUENCE["weighted"].key(pool, d, None, **weights), d.no))
        assert kept == sorted(ds, key=score) == SEQUENCE["weighted"](pool, ds, None, **weights)


def test_what_starts_does_not_depend_on_the_shortcut(monkeypatch):
    """Offering an arrival alone is a saving, not a decision: every example gives
    the same log, row for row, when each arrival offers the whole queue again."""
    import contextlib
    import io

    from examples import scenarios, scenarios2, stages

    def logs() -> list:
        built, init = [], Sim.__init__

        def remember(self, *args, **kw):
            init(self, *args, **kw)
            built.append(self)

        with pytest.MonkeyPatch.context() as mp, contextlib.redirect_stdout(io.StringIO()):
            mp.setattr(Sim, "__init__", remember)
            mp.setattr(sys, "argv", ["x"])
            for module in (scenarios, scenarios2, stages):
                module.main()
        return [s.log for s in built]

    short = logs()
    monkeypatch.setattr(Sim, "shortcuts", False)
    assert logs() == short and sum(map(len, short)) > 50_000


def plant(seed: int, pieces: bool = False) -> Sim:
    """A plant drawn at random: machine groups with several units at two places, a mover and buffer
    places between them, workers and tools that are shared and fail, machines that fail, jobs that need
    two units, modes with changeovers, material, priorities, due dates, rush orders, release control,
    any rule.  ``pieces``: the same plant with quantities - orders of several pieces in lots, scrap,
    transfer lots, by-products, material by the piece, kits that are unpacked again."""
    rng, q = random.Random(seed), random.Random(-seed - 1)
    machines = [Pool(f"m{i}", capacity=rng.randint(1, 3), at=rng.choice("ab")) for i in range(rng.randint(1, 3))]
    helpers = [Pool(f"w{i}", capacity=rng.choice((1, 1, 2)), at="a") for i in range(rng.randint(1, 3))]
    movers = [Pool(f"agv{i}", at="a", speed=rng.choice((20.0, 1000.0))) for i in range(rng.randint(1, 2))]
    buffers = [Pool("in_b", capacity=rng.randint(1, 4))] if rng.random() < 0.5 else []
    options, setups = [Option("stock", site="token"), Option("move", tuple((m.id,) for m in movers[:1]), Time(0.2))], {}
    if len(movers) > 1:
        options.append(Option("move", ((movers[1].id,),), Time(0.1)))
    for i in range(rng.randint(2, 5)):
        m = rng.choice(machines)
        groups = []
        for _ in range(rng.choice((0, 1, 1, 2))):  # one worker or tool of every group
            groups.append(tuple(h.id for h in rng.sample(helpers, rng.randint(1, len(helpers)))))
        mode = rng.choice((None, None, "red", "blue"))
        if mode:
            setups[(m.id, None, None)] = Setup(Time(rng.choice((2, 5))), ((rng.choice(helpers).id,),) * rng.randint(0, 1))
        options.append(Option(f"op{i}", ((m.id,), *groups), Time(rng.choice((1, 2, 3, 5))), mode=mode,
                              units=2 if m.capacity > 1 and rng.random() < 0.15 else 1,
                              consumes=(("screw", 1),) if rng.random() < 0.2 else ()))
    ops = [o.op for o in options if o.op.startswith("op")]
    word = rng.choice(("fifo", "lifo", "priority", "spt", "edd", "same_mode", "nearest_origin",
                       {"rule": "weighted", "due": 1.0, "waited": 0.5, "setup": 4.0, "priority": 3.0}))
    rules = {"sequence": word, "helper": rng.choice(("nearest", "first", "least_used"))}
    for k, o in enumerate(options[2:] if pieces else (), 2):
        change = {"scrap": q.choice((0.1, 0.3))} if q.random() < 0.3 else {}
        if q.random() < 0.25:
            change["transfer"] = q.randint(1, 4)
        if q.random() < 0.2:
            change["produces"] = (("by", q.choice((0.5, 2)), q.choice(((), ("stock",)))),)
        if o.consumes:
            change["consumes"] = (("screw", q.randint(1, 3), q.choice(("token", "piece", "each"))),)
        options[k] = dataclasses.replace(o, split=q.random() < 0.15, **change)
    if pieces and q.random() < 0.4:
        rules["lot"] = {"p": q.choice(({"rule": "parts", "lots": 3}, {"rule": "split", "size": 4}))}
    if rng.random() < 0.3:
        rules["preempt"] = "priority"
    if rng.random() < 0.2:
        rules["release"] = {"p": {"rule": "conwip", "limit": rng.randint(3, 30)}}
    sim = Sim(machines + helpers + movers + buffers, options, PLACES, setups=setups, deterministic=True, seed=seed,
              slots={"b": "in_b"} if buffers else None, policy=Rules(seed=seed, **rules))
    for i in range(30):
        sim.release_at(rng.random() * 30, Token(f"s{i}", "screw", "a", ["stock"], qty=q.randint(1, 20) if pieces else 1))
    for i in range(rng.randint(40, 120)):
        route = [rng.choice(ops) for _ in range(rng.randint(1, 3))]
        sim.release_at(round(rng.random() * 40, 1), Token(f"t{i}", "p", "a", route, due=rng.choice((None, rng.random() * 200)),
                                                           priority=rng.choice((0, 0, 0, 1, 5)),
                                                           qty=q.randint(1, 12) if pieces else 1))
    for h in rng.sample(helpers + machines, rng.randint(0, len(helpers) + 1)):  # away for a while, perhaps one of two
        t = rng.random() * 60
        sim.after(t, sim.set_down, h, "break", rng.randint(0, 1) if h.capacity > 1 else 0)
        sim.after(t + rng.random() * 40, sim.set_up, h, "break")
    return sim


@pytest.mark.parametrize("block", range(6))
def test_the_shortcuts_change_no_log_in_plants_drawn_at_random(block, monkeypatch):
    """Offering an arrival alone, keeping the queue in order and passing over a lane that lacks its
    pools are savings, not decisions: with ``shortcuts`` off every pass asks every waiting demand,
    and every plant gives the same log, row for row."""
    seeds, short, rows_ = range(block * 25, block * 25 + 25), [], 0
    for seed in seeds:
        sim = plant(seed)
        sim.run(until=2000)
        short.append(sim.log)
        rows_ += len(sim.log)
    monkeypatch.setattr(Sim, "shortcuts", False)
    for seed, log in zip(seeds, short):
        sim = plant(seed)
        sim.run(until=2000)
        assert sim.log == log, f"plant {seed}"
    assert rows_ > 3000


def test_a_policy_that_holds_work_back_is_asked_at_every_arrival(build):
    """``sequence`` may leave demands out - the line that waits for the next body in
    sequence, the plan that is followed.  A policy with a sequence of its own is
    therefore asked at every arrival, also at a pool whose queue could not start."""

    class Hold(Policy):  # p1 is not offered before it is let go
        held = True

        def sequence(self, pool, demands, sim):
            return [d for d in demands if not (self.held and d.token.id == "p1")]

    def let_go(sim):
        sim.policy.held = False
        sim.dispatch(sim.pools["m"])

    assert Hold.holds_back and not Policy.holds_back
    pools = [Pool("m", capacity=2, at="a"), Pool("tool", at="a")]
    options = [Option("cut", (("m",), ("tool",)), Time(5)), Option("pack", (("m",),), Time(5))]
    sim = build(pools, options, policy=Hold())
    sim.set_down(sim.pools["tool"], "breakdown")
    sim.after(20, sim.set_up, sim.pools["tool"], "breakdown")
    sim.after(30, let_go, sim)
    sim.release_at(0, tok(0, ["cut"]))  # waits for the tool: the queue is offered, nothing starts
    sim.release_at(5, tok(1, ["pack"]))  # could start at once - but the policy holds it back
    sim.run()
    assert [(r["token"], r["t0"]) for r in rows(sim, "process")] == [("p0", 20), ("p1", 30)]


def test_a_policy_that_says_it_only_orders_must_not_leave_work_out(build):
    class Wrong(Policy):
        holds_back = False

        def sequence(self, pool, demands, sim):
            return demands[:1]

    sim = build([Pool("m", at="a"), Pool("w", at="a")], [Option("cut", (("m",), ("w",)), Time(5))], policy=Wrong())
    sim.set_down(sim.pools["w"], "break")
    sim.release_at(0, tok(0, ["cut"]))
    sim.release_at(1, tok(1, ["cut"]))
    sim.after(2, sim.set_up, sim.pools["w"], "break")
    with pytest.raises(ValueError, match="holds_back"):
        sim.run()


def test_an_extension_that_waits_for_arrivals_is_asked_at_every_arrival(build):
    """A batch waits until it is full: the arrival is what it waits for, so the
    queue is not settled and the pool looks at all of it again."""
    sim = build([Pool("oven", at="a")], [Option("bake", (("oven",),), Time(10), batch=(3, 3))])
    for i, t in enumerate((0, 1, 2)):
        sim.release_at(t, tok(i, ["bake"]))
    sim.run(until=1.5)
    assert len(sim.pools["oven"].queue) == 2 and not sim.pools["oven"].settled
    sim.run()
    assert {r["t0"] for r in rows(sim, "process")} == {2}


def test_the_same_run_in_another_process_gives_the_same_log():
    """Nothing depends on where an object lies in memory or how a word hashes:
    three presses, two leave at the same moment - which jobs stop is decided, not drawn."""
    code = (
        "import hashlib, sys; sys.path.insert(0, '.')\n"
        "from prodsys2 import Option, Pool, Sim, Time, Token\n"
        "sim = Sim([Pool('m', capacity=3, at='a')], [Option('cut', (('m',),), Time(100))], {'a': (0, 0)}, deterministic=True)\n"
        "for i in range(3): sim.release(Token(f'p{i}', 'p', 'a', ['cut']))\n"
        "sim.after(50, sim.set_down, sim.pools['m'], 'night', 2)\n"
        "sim.after(150, sim.set_up, sim.pools['m'], 'night')\n"
        "sim.run()\n"
        "print(sorted((r[5], r[0], r[1]) for r in sim.log if r[2] == 'process'))\n"
    )
    out = {subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={"PYTHONHASHSEED": seed}, capture_output=True,
                          text=True, check=True).stdout for seed in ("1", "2", "3")}
    assert len(out) == 1
    # the two that started last stop at 50; the unit that stays finishes its job and then takes them
    assert "('p0', 0.0, 100.0)" in out.pop()


@pytest.mark.parametrize("block", range(3))
def test_no_piece_is_lost_in_plants_drawn_at_random(block, monkeypatch):
    """The same plants with quantities: orders of several pieces in lots, scrap, transfer lots,
    by-products, material by the piece, kits that are unpacked.  In every one the pieces add up
    (what came - what was consumed or lost = what the plant holds), and the shortcuts change no log."""
    from prodsys2 import audit

    seeds, logs, seen = range(block * 20, block * 20 + 20), [], set()
    for seed in seeds:
        sim = plant(seed, pieces=True)
        sim.run(until=2000)
        assert audit(sim) == [], f"plant {seed}"
        logs.append(sim.log)
        seen |= {r[2] for r in sim.log}
    assert {"scrap", "produce", "consume"} <= seen
    monkeypatch.setattr(Sim, "shortcuts", False)
    for seed, log in zip(seeds, logs):
        sim = plant(seed, pieces=True)
        sim.run(until=2000)
        assert sim.log == log, f"plant {seed}"


@pytest.mark.parametrize("seed", [514, 8044, 9908])
def test_plants_that_once_broke_an_invariant(seed):
    """What the audit found in plants with quantities, and what stays fixed: transfer lots of two ops
    with one name (8044: the plant kept one of the two; 514: one token at two places), and a row
    'waiting' that began at an earlier wait of the same lot (9908: more runs than units)."""
    from prodsys2 import audit

    sim = plant(seed, pieces=True)
    sim.run(until=2000)
    assert audit(sim) == []
    names = [r[5] for r in sim.log if r[2] in ("release", "produce")]
    assert len(names) == len(set(names))


def test_a_changeover_sorts_the_queue_again_only_if_the_rule_looks_at_the_mode():
    """A machine that changes over at every job, 400 jobs waiting: a rule whose value does not depend on
    the mode (fifo, priority, due date) leaves the queue as it is; found in a v1 example that ran a week
    in 2.7 s instead of 0.7 s.  Both ways give the same log."""
    def run(by_mode: bool):
        asked = [0]

        def key(pool, d, sim):
            asked[0] += 1
            return -d.token.priority

        key.by_mode = by_mode

        class Ordered(Policy):
            def key(self, pool):
                return key

        sim = Sim([Pool("m", at="a")], [Option("red", (("m",),), Time(1), mode="red"),
                                         Option("blue", (("m",),), Time(1), mode="blue")],
                  PLACES, setups={("m", None, None): Setup(Time(1))}, deterministic=True, policy=Ordered())
        for i in range(400):
            sim.release(Token(f"t{i}", "p", "a", ["red" if i % 2 else "blue"], priority=i % 3))
        sim.run()
        return asked[0], sim.log

    steady, log = run(False)
    again, same = run(True)
    assert log == same and steady < 400 * 25 < again
