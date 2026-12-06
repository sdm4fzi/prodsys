"""The bridge to v1: its model in, its event table out, its schedule followed."""

from collections import Counter
from pathlib import Path

import pytest

from prodsys2 import Option, Pool, Time, accounts
from prodsys2.v1 import COLUMNS, to_events

from conftest import tok

EXAMPLE = (Path(__file__).resolve().parents[3] / "examples" / "modelling_and_simulation"
           / "simulation_example_data" / "example_configuration.json")
HORIZON = 3000


# -- the event table, without v1 ---------------------------------------------------------
def test_every_interval_is_a_start_and_an_end_event(build):
    sim = build([Pool("m", at="b"), Pool("agv", at="a", speed=1.0)],
                [Option("saw", (("m",),), Time(10)), Option("move", (("agv",),))],
                [tok(i, ["saw"]) for i in range(3)])
    sim.run()
    events = to_events(sim.log)
    assert all(list(e) == COLUMNS for e in events)
    assert [e["Time"] for e in events] == sorted(e["Time"] for e in events)
    kinds = Counter((e["State Type"], e["Activity"]) for e in events)
    assert kinds["Source", "created product"] == 3
    assert kinds["Production", "start state"] == kinds["Production", "end state"] == 3
    assert kinds["Transport", "start state"] == kinds["Transport", "end state"]
    loaded = [e for e in events if e["State Type"] == "Transport" and e["Empty Transport"] is False
              and e["Activity"] == "start state"]
    assert {(e["Origin location"], e["Target location"]) for e in loaded} == {("a", "b")}


def test_an_interrupted_run_is_one_state_with_an_interrupt(build):
    sim = build([Pool("m", at="a")], [Option("saw", (("m",),), Time(100))], [tok(0, ["saw"])])
    sim.after(30, sim.set_down, sim.pools["m"], "breakdown")
    sim.after(50, sim.set_up, sim.pools["m"], "breakdown")
    sim.run()
    acts = [(e["Time"], e["State Type"], e["Activity"]) for e in to_events(sim.log) if e["Resource"] == "m"]
    assert (0, "Production", "start state") in acts
    assert (30, "Production", "start interrupt") in acts
    assert (30, "Breakdown", "start state") in acts and (50, "Breakdown", "end state") in acts
    assert (50, "Production", "end interrupt") in acts
    assert acts[-1] == (120, "Production", "end state")


# -- against v1 itself -------------------------------------------------------------------
@pytest.fixture(scope="module")
def v1_run():
    prodsys = pytest.importorskip("prodsys")
    from prodsys2.v1 import to_frame, to_model

    psd = prodsys.ProductionSystemData.read(str(EXAMPLE))
    model, _notes = to_model(psd)
    sim = model.build(seed=1)
    sim.run(until=HORIZON)
    return prodsys, psd, model, sim, to_frame(sim.log, psd)


def test_v1_post_processor_reads_the_v2_run(v1_run):
    """The KPIs v1 computes from the exported table are the ones of the v2 log."""
    _prodsys, psd, _model, sim, frame = v1_run
    from prodsys.util.post_processing import PostProcessor

    pp = PostProcessor(df_raw=frame, production_system_data=psd, time_range=HORIZON)
    done = Counter(r[6] for r in sim.log if r[3].startswith("sink:"))
    out = pp.df_aggregated_output_and_throughput["Output"].to_dict()
    assert out == dict(done)

    states = pp.df_aggregated_resource_states
    for r in psd.resource_data:
        if r.ID not in sim.pools or sim.pools[r.ID].speed:
            continue
        if sim.pools[r.ID].capacity > 1:
            continue  # v1 counts the time anything runs, v2 the used share of the capacity
        mine = accounts(sim.log, r.ID, HORIZON)
        for kind, activity in (("PR", "process"), ("ST", "setup")):
            share = states[(states["Resource"] == r.ID) & (states["Time_type"] == kind)]["percentage"].sum()
            assert share == pytest.approx(100 * mine.get(activity, 0.0), abs=0.01)


def test_events_validate_as_v1_events(v1_run):
    prodsys, _psd, _model, sim, _frame = v1_run
    from prodsys.models.performance_data import Event

    events = [Event(**e) for e in to_events(sim.log)[:500]]
    assert len(events) == 500


def test_a_v1_schedule_is_followed(v1_run):
    """v2 run -> v1 events -> v1 schedule -> plan: the replay does what the plan says."""
    prodsys, psd, model, sim, _frame = v1_run
    from prodsys.models.performance_data import Event
    from prodsys2.v1 import plan, replay

    planned = psd.model_copy(deep=True)
    object.__setattr__(planned, "schedule", [Event(**e) for e in to_events(sim.log, psd)])
    steps = plan(planned)
    work = [r for r in sim.log if r[2] == "process" and r[8]]
    assert len(steps) == len(work) - sum(r[10] in ("interrupted", "handover") for r in work)

    again = model.build(seed=1, policy=replay(planned, strict=False))
    again.run(until=HORIZON)
    first = lambda s: {(r[5], r[3]): r[8][0] for r in s.log if r[2] == "process" and r[8]}
    a, b = first(sim), first(again)
    same = [k for k in a if k in b]
    assert len(same) > 0.8 * len(a)  # the plan ends at the horizon: the last jobs wait for work that is not planned
    assert all(a[k] == b[k] for k in same)  # every step on the planned resource
