"""What an agent (or a form, or an optimiser) works with instead of the code:
the vocabulary as data, rules with parameters, variants as lists of changes,
and answers to "why"."""

import json
from pathlib import Path

import pytest
from conftest import rows, tok
from test_model import plant

from prodsys2 import Option, Pool, Sim, Time, Token
from prodsys2.catalog import catalog, conforms, schema
from prodsys2.explain import bottleneck
from prodsys2.rules import Rules, families, problems
from prodsys2.scenario import ChangeError, Scenario, apply, describe, diff
from prodsys2.validate import check, errors

SCHEMA_DIR = Path(__file__).resolve().parents[1] / "schema"


# -- the vocabulary ------------------------------------------------------------------------
def test_the_schema_and_the_catalog_are_files_and_they_are_up_to_date():
    """python -m prodsys2.catalog writes them; a change of a table without it fails here."""
    for name, content in (("model.schema.json", schema()), ("catalog.json", catalog())):
        assert json.loads((SCHEMA_DIR / name).read_text()) == json.loads(json.dumps(content, default=str)), \
            f"{name} is stale: run  python -m prodsys2.catalog"


def test_every_column_setting_rule_and_check_has_a_sentence():
    cat = catalog()
    silent = [f"{t}.{c}" for t, table in cat["tables"].items() for c, col in table["columns"].items() if not col["doc"]]
    silent += [f"model.{k}" for k, v in cat["model"].items() if not v]
    silent += [f"rule {f}.{r}" for f, fam in cat["rules"].items() for r, rule in fam["rules"].items() if not rule["doc"]]
    silent += [f"check {k}" for k, v in cat["checks"].items() if not v]
    silent += [f"extension {k}" for k, e in cat["extensions"].items() if not e["about"]]
    assert not silent


def test_a_model_file_fits_the_schema_and_a_wrong_one_is_told_where():
    doc = plant().to_dict()
    assert conforms(doc, schema()) == []
    doc["pools"][0]["capcity"] = 2
    doc["rules"]["sequence"]["saw"] = "eed"
    doc["options"][0]["duration"]["dist"] = "gauss"
    found = conforms(doc, schema())
    assert "pools[0]: unknown key 'capcity'" in found
    assert any(f.startswith("rules.sequence[saw]") for f in found)
    assert any(f.startswith("options[0].duration") for f in found)


def test_the_catalog_names_who_owns_what():
    cat = catalog()
    assert cat["tables"]["pools"]["columns"]["conveyor"]["extension"] == "conveyor"
    assert cat["tables"]["options"]["columns"]["batch"]["extension"] == "batch"
    assert "extension" not in cat["tables"]["pools"]["columns"]["capacity"]
    assert cat["rules"]["depart"]["extension"] == "tour" and cat["rules"]["depart"]["default"] == "at_once"
    assert cat["rules"]["sequence"]["rules"]["weighted"]["parameters"] == {
        "priority": 0.0, "due": 0.0, "work": 0.0, "waited": 0.0, "setup": 0.0}
    assert cat["extensions"]["paths"]["hooks"] == ["may_start", "path"]
    assert "late" in cat["log"]["activities"] and "process" in cat["log"]["activities"]


# -- rules are data ------------------------------------------------------------------------
def test_a_rule_is_a_word_or_a_word_with_parameters(build):
    """Three jobs at one machine: by due date, by work, or by a weighted score of both."""

    def order(rule):
        sim = build([Pool("m", at="a")], [Option("cut", (("m",),), Time(piece=1.0))], policy=Rules(sequence={"m": rule}))
        sim.release(Token("first", "p", "a", ["cut"], qty=1))  # in work while the others queue up
        sim.release(Token("big_soon", "p", "a", ["cut"], qty=30, due=40))
        sim.release(Token("small_late", "p", "a", ["cut"], qty=2, due=400))
        sim.release(Token("mid", "p", "a", ["cut"], qty=10, due=100))
        sim.run()
        return [r["token"] for r in rows(sim, "process")][1:]

    assert order("edd") == ["big_soon", "mid", "small_late"]
    assert order("spt") == ["small_late", "mid", "big_soon"]
    assert order({"rule": "weighted", "due": 1.0}) == order("edd")
    assert order({"rule": "weighted", "work": 1.0}) == order("spt")
    assert order({"rule": "weighted", "due": 0.1, "work": 1.0}) == ["mid", "big_soon", "small_late"]  # neither


def test_a_wrong_rule_or_parameter_is_told_with_what_exists():
    assert problems("sequence", "fifo") == []
    assert "known: " in problems("sequence", "fifoo")[0] and "edd" in problems("sequence", "fifoo")[0]
    assert problems("sequence", {"rule": "weighted", "dew": 1})[0].startswith("rule 'weighted' has no parameter 'dew'; it has: ")
    assert problems("sequence", {"rule": "fifo", "x": 1}) == ["rule 'fifo' has no parameter 'x'; it has none"]
    assert "unknown rule family" in problems("sekwenz", "fifo")[0]
    with pytest.raises(ValueError, match="no parameter 'dew'"):
        Rules(sequence={"m": {"rule": "weighted", "dew": 1}})
    m = plant()
    m.rules = {"sequence": {"saw": {"rule": "weighted", "dew": 1}, "sew": "fifo"}, "route": {"brakket": "first"},
               "depart": {"agv": {"rule": "min_load", "min": 4}}, "squence": "fifo"}
    found = "\n".join(str(f) for f in check(m))
    for text in ("rule sequence saw: rule 'weighted' has no parameter 'dew'", "rule sequence sew: no pool 'sew'",
                 "rule route brakket: no token type 'brakket'", "rule squence: unknown rule family"):
        assert text in found
    assert "rule depart" not in found  # a rule of an extension is checked the same way, and this one is fine


def test_a_truck_leaves_when_it_is_full_enough_or_has_waited_long_enough():
    """depart is a rule of the tour extension, with parameters: 'leave with 3 pallets, or after 100 minutes'."""
    places = {"plant": (0, 0), "hub": (100, 0)}

    def departures(rule, arrivals=(0, 1, 2, 3, 4)):
        sim = Sim([Pool("truck", at="plant", speed=10.0, load={"pallets": 3})],
                  [Option("move", (("truck",),)), Option("ship", site="hub")], places, deterministic=True,
                  policy=Rules(depart={"truck": rule}))
        for i, t in enumerate(arrivals):
            sim.release_at(t, Token(f"o{i}", "order", "plant", ["ship"], size={"pallets": 1}))
        sim.run(until=1000)
        tours: dict = {}
        for r in rows(sim, "move"):
            tours.setdefault(r["info"], [r["t0"], 0])[1] += 1
        return sorted(map(tuple, tours.values())), sim

    assert departures("at_once")[0] == [(0, 1), (20, 3), (40, 1)]  # whatever is there when the truck is
    full, sim = departures({"rule": "min_load", "unit": "pallets", "min": 3})
    assert full == [(2, 3)] and sim.finished["order"] == 3  # the last two wait for a third for ever
    patient, sim = departures({"rule": "min_load", "unit": "pallets", "min": 3, "patience": 100})
    assert patient == [(2, 3), (113, 2)] and sim.finished["order"] == 5  # ... or leave 100 after the older one came
    from prodsys2.explain import waiting

    _, sim = departures({"rule": "min_load", "unit": "pallets", "min": 3}, arrivals=(0,))
    assert waiting(sim)[0]["why"] == ["truck does not leave with this load yet (rule depart)"]


def test_code_is_the_marked_exception():
    """A run that is fully data is portable; a hand-written policy or a ``then`` is named as code."""
    from prodsys2 import Policy
    from prodsys2.validate import code_in

    assert code_in(plant().build()) == []

    class Mine(Policy):
        pass

    sim = Sim([Pool("m", at="a")], [Option("cut", (("m",),), then=lambda rng, token: ())], {"a": (0, 0)}, policy=Mine())
    assert code_in(sim) == ["the policy is code (Mine): use rules, or a rule family of an extension",
                            "option cut decides with code (then): use branch"]


def test_short_lists_have_names_in_a_file_and_may_have_them_in_code():
    from prodsys2.model import Calendar, Model, Order

    m = plant()
    m.options.append(Option("bake", (("mill",),), Time(3), batch={"min": 2, "max": 9, "patience": 30}))
    m.pools.append(Pool("truck", at="in", speed=1.0, load={"tokens": 3}, departs={"every": 300}))
    m.orders.append(Order("w", "bracket", window=(10, 20)))
    assert m.options[-1].batch == (2, 9, "", 30) and m.pools[-1].departs == (300,)  # the kernel keeps the short form
    doc = m.to_dict()
    assert doc["options"][-1]["batch"] == {"min": 2, "max": 9, "patience": 30}
    assert doc["options"][1]["consumes"] == [{"type": "insert", "per": "piece"}]
    assert doc["options"][1]["branch"] == [{"share": 0.1, "then": ["deburr"]}]
    assert doc["orders"][-1]["window"] == {"from": 10, "to": 20} and doc["pools"][-1]["departs"] == {"every": 300}
    assert doc["calendars"][0]["on"] == [{"from": 0, "to": 480}]
    assert conforms(doc, schema()) == [] and Model.from_dict(doc).to_dict() == doc
    doc["options"][-1]["batch"] = [2, 9]  # the short form is still read
    assert Model.from_dict(doc).options[-1].batch == (2, 9)
    assert apply(m, [{"set": "options[bake@mill].batch.max", "to": 12}]).options[-1].batch == (2, 12, "", 30)
    with pytest.raises(ValueError, match="no field 'mni'; the fields are: min, max, by, patience"):
        Option("bake", batch={"mni": 2})
    with pytest.raises(ValueError, match="field 'max' is missing"):
        Option("bake", batch={"min": 2})


def test_every_column_has_a_role():
    """Fact, decision or assumption: what a planner or an agent may change, and what may be wrong."""
    from prodsys2.catalog import ROLE, TABLES, columns
    from prodsys2 import Setup
    from prodsys2.time import Time as T

    tables = {**TABLES, "time": T, "setup": Setup}
    assert not [k for k in ROLE if k.split(".")[1] not in columns(tables[k.split(".")[0]])]
    cat = catalog()
    role = lambda t, c: cat["tables"][t]["columns"][c]["role"]
    assert (role("pools", "capacity"), role("options", "duration"), role("options", "claims")) == (
        "decision", "assumption", "fact")
    assert schema()["$defs"]["orders"]["properties"]["release"]["x-role"] == "decision"
    decisions = [f"{t}.{c}" for t, table in cat["tables"].items() for c, col in table["columns"].items()
                 if col["role"] == "decision"]
    assert len(decisions) == 22 and "calendars.on" in decisions


# -- a variant is a list of changes --------------------------------------------------------
CHANGES = [{"set": "pools[agv].capacity", "to": 3},
           {"set": "options[cut@saw].duration.mean", "to": 5.2},
           {"set": "rules.sequence[saw]", "to": {"rule": "weighted", "due": 1.0, "setup": 30.0}},
           {"set": "places[dock]", "to": [5, 5]},
           {"add": "pools", "row": {"id": "saw2", "at": "saw"}},
           {"add": "options", "row": {"op": "cut", "claims": [["saw2"], ["worker"]], "duration": {"mean": 4}}},
           {"remove": "orders[rush1]"},
           {"unset": "options[mill@mill].scrap"}]


def test_changes_make_a_variant_and_leave_the_base_alone():
    base = plant()
    before = base.to_dict()
    variant = apply(base, CHANGES)
    assert base.to_dict() == before
    assert variant.pools[3].capacity == 3 and variant.options[0].duration.mean == 5.2
    assert variant.rules["sequence"]["saw"]["rule"] == "weighted" and not variant.orders
    assert variant.options[1].scrap == 0.0 and [o.claims[0][0] for o in variant.options if o.op == "cut"] == ["saw", "saw2"]
    assert not errors(variant)
    variant.build(seed=1).run(until=500)


def test_the_difference_of_two_models_is_the_list_of_changes():
    base = plant()
    variant = apply(base, CHANGES)
    changes = diff(base, variant)
    assert apply(base, changes).to_dict() == variant.to_dict()
    assert apply(variant, diff(variant, base)).to_dict() == base.to_dict()  # and back
    assert diff(base, base) == []
    lines = [describe(c) for c in changes]
    assert "pools[agv].capacity = 3" in lines and "options[cut@saw].duration.mean = 5.2 (was 4)" in lines
    assert "without orders[rush1]" in lines and "new row in pools: saw2" in lines


def test_a_change_that_does_not_fit_says_what_exists():
    base = plant()
    for change, text in (({"set": "pools[agw].capacity", "to": 3}, "no row 'agw' in pools; there are: saw, mill"),
                         ({"set": "pool[agv].capacity", "to": 3}, "a model has no 'pool'"),
                         ({"add": "pool", "row": {}}, "'pool' is not a table"),
                         ({"double": "pools[agv].capacity"}, "a change is set / unset / add / remove")):
        with pytest.raises(ChangeError, match=text):
            apply(base, [change])


def test_a_scenario_is_a_small_file_beside_its_base(tmp_path):
    plant().write(tmp_path / "plant.json")
    s = Scenario("third agv", [{"set": "pools[agv].capacity", "to": 3}], base=str(tmp_path / "plant.json"),
                 note="the agv is the bottleneck in the late shift")
    s.write(tmp_path / "third_agv.json")
    again = Scenario.read(tmp_path / "third_agv.json")
    assert again == s and again.model().pools[3].capacity == 3
    assert set(json.loads((tmp_path / "third_agv.json").read_text())) == {"name", "base", "note", "changes"}


# -- why -----------------------------------------------------------------------------------
def test_what_limits_the_output(build):
    """A fast saw feeds a slow mill: the mill is the bottleneck, and the answer says so."""
    sim = build([Pool("saw", at="a"), Pool("mill", at="a")],
                [Option("cut", (("saw",),), Time(2)), Option("mill", (("mill",),), Time(10))],
                [tok(i, ["cut", "mill"]) for i in range(20)])
    sim.run()
    answer = bottleneck(sim)
    assert answer[0].startswith("mill: busy 99% of its available time")
    assert "in front of it (" in answer[0] and answer[1].startswith("saw: busy 20%")
    from prodsys2.analysis import limits

    first, second = limits(sim.log, {"saw": 1, "mill": 1}, sim.t)
    assert first["pool"] == "mill" and first["queued"] > second["queued"] and first["share"] > 0.6


def test_every_family_of_rules_has_a_default_and_is_listed():
    assert set(families()) == {"route", "sequence", "helper", "release", "lot", "preempt", "bundle", "depart", "stops"}
