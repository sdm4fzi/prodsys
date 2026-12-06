"""The shape of the code, as tests: what must stay true when use cases are added.

v1 grew by adding a class, a handler and a branch per use case.  These tests
fail when v2 starts to do the same: when the kernel learns the name of an
extension, a table gets a column without a decision, the list of hooks grows,
or a new flow logic needs more than its own file.
"""

import ast
import dataclasses
import inspect
from pathlib import Path

import pytest
from conftest import rows, tok

import prodsys2
from prodsys2 import HOLD, Extension, Option, Policy, Pool, Time
from prodsys2.catalog import catalog, conforms, schema
from prodsys2.extensions import FLOW, HOOKS, PROVIDERS, REGISTRY, TAP, register, unregister
from prodsys2.kernel import Sim
from prodsys2.model import Model, Order, Product
from prodsys2.runtime import ACTIVITIES
from prodsys2.validate import check, errors

PKG = Path(prodsys2.__file__).parent
# the part every model runs through: it must not know what an extension is about
CORE = ("kernel", "availability", "material", "routing", "arrivals", "queues", "layout", "policy", "rules", "runtime",
        "time", "tables", "explain", "analysis", "validate", "scenario", "state")
OWNED = {col for e in REGISTRY for cols in e.columns.values() for col in cols}


def tree(name: str) -> ast.Module:
    return ast.parse((PKG / f"{name}.py").read_text())


# -- the kernel and the extensions ---------------------------------------------------------
def test_the_list_of_hooks_is_closed():
    """Eight questions.  A ninth is a change of the architecture, not of a file: decide it here."""
    assert FLOW == ("may_start", "late_slot", "started", "phase_done", "move_done")
    assert PROVIDERS == ("duration", "path") and TAP == ("happened",)
    asked = {n.slice.value for n in ast.walk(tree("kernel")) if isinstance(n, ast.Subscript)
             and isinstance(n.value, ast.Attribute) and n.value.attr == "hooks" and isinstance(n.slice, ast.Constant)}
    assert asked == set(HOOKS)  # every hook is asked somewhere, and nothing else is


@pytest.mark.parametrize("name", CORE)
def test_the_core_knows_no_extension(name):
    """No core file imports an extension or reads a column that belongs to one."""
    if not (PKG / f"{name}.py").exists():
        pytest.skip("not there yet")
    names = {e.__module__.rsplit(".", 1)[1] for e in REGISTRY}
    for node in ast.walk(tree(name)):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[-1] not in names, f"{name}.py imports the extension {node.module}"
            if node.module.endswith("extensions"):
                assert not {a.name for a in node.names} & names, f"{name}.py imports an extension"
        own = isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ("self", "sim")
        if isinstance(node, ast.Attribute) and node.attr in OWNED and not own and name != "tables":
            raise AssertionError(f"{name}.py line {node.lineno} reads .{node.attr}, a column of an extension")


def test_the_kernel_stays_small():
    """Budgets, not goals.  If one is hit: move something out, do not raise the number."""
    lines = (PKG / "kernel.py").read_text().count("\n")
    assert lines <= 720, f"kernel.py has {lines} lines"
    rule = len(inspect.getsource(Sim.try_start).splitlines())
    assert rule <= 100, f"the rule (try_start) has {rule} lines"
    assert sum(1 for n in ast.walk(tree("kernel")) if isinstance(n, ast.ClassDef)) == 1  # Sim, nothing else


def test_a_new_column_is_a_decision():
    """The columns of the tables.  Before adding one: can it be a setting of an extension (``Model.ext``),
    a rule with a parameter, or a row of a table that exists?"""
    cols = lambda cls: {f.name for f in dataclasses.fields(cls) if f.init}
    assert cols(Pool) == {"id", "capacity", "at", "speed", "reaction", "mode", "unit", "load", "conveyor",
                          "headway", "departs"}
    assert cols(Option) == {"op", "claims", "duration", "mode", "site", "units", "consumes", "produces", "split",
                            "phases", "acquire", "release", "expand", "then", "branch", "scrap", "transfer",
                            "takt", "batch", "pull", "atomic"}
    assert {f.name for f in dataclasses.fields(Model)} == {
        "pools", "options", "places", "setups", "slots", "out_slots", "links", "regions", "distances", "metric",
        "products", "sources", "orders", "stock", "calendars", "failures", "services", "reorders", "rules",
        "goal", "ext", "handover", "name", "time_unit"}


def test_the_policy_has_no_method_per_extension():
    """A decision of an extension is a rule family (``Policy.rule``), not a new method of every policy."""
    assert {n for n, v in vars(Policy).items() if callable(v)} == {"route", "sequence", "key", "started",
                                                                    "movers", "helper", "rule"}


@pytest.mark.parametrize("ext", REGISTRY, ids=lambda e: e.name)
def test_an_extension_says_what_it_adds(ext):
    assert ext.name and ext.about
    assert ext.columns or ext.settings, "nothing switches it on"
    assert ext.check is not Extension.check, "it has columns or settings but does not check them"
    assert any(getattr(ext, h) is not getattr(Extension, h) for h in HOOKS), "it answers no question"
    known = set(ACTIVITIES) | set(ext.activities)
    module = ast.parse(inspect.getsource(inspect.getmodule(ext)))
    for call in (n for n in ast.walk(module) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)):
        written = None
        if call.func.attr in ("start_run", "note") and len(call.args) > 1:
            written = call.args[1]
        elif call.func.attr == "set_down" and len(call.args) > 1:
            written = call.args[1]
        elif call.func.attr == "append" and call.args and isinstance(call.args[0], ast.Tuple) and len(call.args[0].elts) == 11:
            row = call.args[0].elts
            written = row[3] if isinstance(row[2], ast.Constant) and row[2].value == "down" else row[2]
        if isinstance(written, ast.Constant) and isinstance(written.value, str):
            assert written.value in known, f"{ext.name} writes {written.value!r} to the log but does not declare it"


def test_a_combination_of_extensions_is_tested_or_refused():
    """``TESTED`` names the test that proves a pair on one pool / row; the test must exist.  Every other
    pair is an error of the validator (tests/test_seams.py shows one)."""
    from prodsys2.extensions import TESTED

    names = {e.name for e in REGISTRY}
    for pair, test in TESTED.items():
        assert pair <= names and len(pair) == 2
        file, _, fn = test.partition("::")
        assert f"def {fn}(" in (Path(__file__).parent / file).read_text(), f"{test} does not exist"


# -- a new use case is one file ---------------------------------------------------------------
def test_a_new_flow_logic_is_one_file():
    """Curfew: some pools take nothing new in a window of the day.  Everything it needs is in this
    class: its settings, its check, its rule family, its log entry, its answer to 'why'.  No table,
    no kernel, no validator and no catalog was touched - and all of them know it."""

    def strict(pool, sim, start, end):
        """nothing starts in the window"""
        return start <= sim.t % 1440 < end

    def lenient(pool, sim, start, end, grace: float = 5.0):
        """as strict, but what could start within ``grace`` of the window's begin still does"""
        return start + grace <= sim.t % 1440 < end

    @register
    class Curfew(Extension):
        name = "curfew"
        about = "curfew: pools that take no new work in a window of the day"
        settings = {"pools": "pool -> [from, to), minutes of the day"}
        activities = {"curfew": "a pool turned work away (an instant, once per window)"}
        rules = {"curfew": {"strict": strict, "lenient": lenient}}

        def attach(self, sim):
            super().attach(sim)
            self.told = set()

        @classmethod
        def check(cls, c):
            for pid, window in c.m.ext.get(cls.name, {}).get("pools", {}).items():
                if pid not in c.pools:
                    c.error(f"ext curfew {pid}", "the pool does not exist")
                elif not (len(window) == 2 and 0 <= window[0] < window[1] <= 1440):
                    c.error(f"ext curfew {pid}", f"window {window!r}: expected [from, to) within a day")

        def closed(self, primary):
            window = self.config.get("pools", {}).get(primary.id)
            return window and self.rule("curfew", primary.id)(primary, self.sim, *window)

        def may_start(self, d, opt, primary):
            if not self.closed(primary):
                return None
            window = self.config["pools"][primary.id]
            if primary.id not in self.told:
                self.told.add(primary.id)
                self.sim.log.append((self.sim.t, self.sim.t, "curfew", opt.op, primary.at or "", d.token.id,
                                     d.token.type, d.token.order, (primary.id,), 0, ""))
                self.sim.after(window[1] - self.sim.t % 1440, self.sim.dispatch, primary)
            return HOLD

        def why(self, d, opt, primary):
            return f"{primary.id} takes nothing new until {self.config['pools'][primary.id][1]}" \
                if self.closed(primary) else None

    try:
        model = Model(pools=[Pool("oven", at="a")], options=[Option("bake", (("oven",),), Time(8)), ],
                      places={"a": (0, 0)}, products={"p": Product("p", ("bake",), at="a")},
                      orders=[Order(f"o{i}", "p") for i in range(5)],
                      ext={"curfew": {"pools": {"oven": [20, 60]}}})
        # the model file, the schema and the catalog know it
        assert not errors(model) and conforms(model.to_dict(), schema()) == []
        cat = catalog()
        assert cat["extensions"]["curfew"]["settings"] == {"pools": "pool -> [from, to), minutes of the day"}
        assert cat["rules"]["curfew"]["rules"]["lenient"]["parameters"] == {"grace": 5.0}
        assert "curfew" in cat["log"]["activities"]
        # it is switched on by its settings, and it works
        sim = Model.from_dict(model.to_dict()).build(deterministic=True)
        assert set(sim.extensions) == {"curfew"}
        sim.run(until=30)
        from prodsys2.explain import waiting

        assert waiting(sim)[0]["why"] == ["oven takes nothing new until 60"]
        sim.run()
        assert [r["t0"] for r in rows(sim, "process")] == [0, 8, 16, 60, 68] and len(rows(sim, "curfew")) == 1
        # its rule is data like every other rule
        model.rules = {"curfew": {"oven": {"rule": "lenient", "grace": 5.0}}}
        assert not errors(model)
        sim = model.build(deterministic=True)
        sim.run()
        assert [r["t0"] for r in rows(sim, "process")] == [0, 8, 16, 24, 60]
        # and the validator speaks for it
        model.rules = {"curfew": {"oven": {"rule": "lenient", "grce": 5}}}
        model.ext = {"curfew": {"pools": {"ofen": [20, 60], "oven": [60, 20]}, "poools": {}}}
        found = "\n".join(str(f) for f in check(model))
        for text in ("rule 'lenient' has no parameter 'grce'", "ext curfew ofen: the pool does not exist",
                     "ext curfew oven: window [60, 20]", "ext curfew: no setting 'poools'; it has: pools"):
            assert text in found
    finally:
        unregister(Curfew)
    assert "curfew" not in catalog()["extensions"]


def test_only_what_a_model_asks_for_costs_anything(build):
    """A plain model runs with no extension and no hook: the kernel pays for nothing it does not use."""
    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(1))], [tok(0, ["cut"])])
    assert sim.extensions == {} and not any(sim.hooks.values()) and type(sim.log) is list


def test_the_audit_finds_what_must_never_be_in_a_log(build):
    """It runs on every simulation of every test (conftest); here it is shown what it catches."""
    from prodsys2.audit import audit, audit_log

    sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(5))], [tok(i, ["cut"]) for i in range(3)])
    sim.run()
    assert audit(sim) == []
    row = lambda t0, t1, site, token, pools: (t0, t1, "process", "cut", site, token, "p", None, pools, 1, "")
    twice = [row(0, 5, "a", "p0", ("m",)), row(3, 8, "a", "p1", ("m",))]
    assert audit_log(twice, {"m": 1}) == ["pool m: 2 runs at once at 3, it has 1 units"]
    assert audit_log(twice, {"m": 2}) == []
    assert audit_log([row(0, 5, "a", "p0", ("m",)), row(4, 6, "b", "p0", ("n",))], {"m": 1, "n": 1}) == [
        "token p0: process cut at a until 5 and process cut at b from 4: two places at once"]
    assert "does not lie in the run" in audit_log([row(5, 3, "a", "p0", ("m",))], {"m": 1})[0]
    sim.pools["m"].free = 2
    assert audit(sim) == ["pool m: 2 units free of 1"]
    sim.pools["m"].free = 1
    # pieces: none is lost, none comes from nowhere, no row works more than its token has
    piece = lambda t, activity, token, qty: (t, t, activity, "cut", "a", token, "p", None, (), qty, "")
    big = (2, 4, "process", "cut", "a", "p0", "p", None, ("m",), 9, "")
    assert audit_log([piece(0, "release", "p0", 10), piece(1, "scrap", "p0", 3), big], {"m": 1}) == [
        "token p0: process cut on 9 pieces at 2, it has 7"]
    assert audit_log([piece(0, "release", "p0", 2), piece(1, "consume", "p0.1", 3)], {}, opening={}) == [
        "type p: consume of 3 pieces at 1 (cut), 2 were there"]
    assert audit_log([piece(0, "release", "p0", 2), piece(1, "consume", "p0.1", 3)], {}, opening={"p": 1}) == []
    assert audit_log([piece(0, "release", "p0", 2), piece(1, "consume", "p0.1", 3)], {}) == []  # not known what was there
    gone = sim.stock["p"].pop()
    assert audit(sim) == ["type p: the log leaves 3 pieces, the plant holds 2"]
    sim.stock["p"] += [gone, gone]
    assert audit(sim) == ["type p: the log leaves 3 pieces, the plant holds 4"]
    sim.stock["p"].pop()


def test_only_queues_changes_a_queue():
    """A queue is kept in the order of its rule, with a lane per option beside it: whoever lets a
    demand join or leave goes through ``enqueue`` / ``dequeue`` (extensions too)."""
    changing = {"append", "insert", "remove", "pop", "sort", "clear", "extend"}
    for path in sorted(PKG.rglob("*.py")):
        if path.name == "queues.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Attribute) and node.attr in changing and isinstance(node.value, ast.Attribute)
                    and node.value.attr in ("queue", "lanes")):
                raise AssertionError(f"{path.name} line {node.lineno} changes a queue directly")
