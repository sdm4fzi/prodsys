"""What a run costs, and that it is the same run every time (N13, N16 begin here)."""

import subprocess
import sys
import time

import pytest
from conftest import PLACES, ROOT, rows, tok

from prodsys2 import Option, Policy, Pool, Sim, Time, Token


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
    whole = Sim.dispatch
    monkeypatch.setattr(Sim, "dispatch", lambda self, pool, new=None: whole(self, pool))
    assert logs() == short and sum(map(len, short)) > 50_000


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
