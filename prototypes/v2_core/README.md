# prodsys v2 core (spike)

A simulation core built from five tables and one rule.

- **Tables:** `Pool` (anything countable that work holds), `Token` (what flows), `Option` (one way to
  perform an op), the route of a token (list or precedence graph), places.
- **Rule:** a demand (token × option) starts when the token is at the site and every claim group has
  a free, available pool. Moves, travel of movable pools, setups, buffer slots and blocking follow
  from the rule; they are not modelled.
- **Log:** one row per interval with everyone involved. A plan has the same format, so a plan can be
  followed (`Replay`) and a log can be mined back into tables.

Requirements, review decisions and the state of the spike are in [ANFORDERUNGEN.md](ANFORDERUNGEN.md)
(German). The click-through explanation is `viz/index.html`.

## Layout

```
prodsys2/              the library
  tables.py            Pool, Option, Setup, Token: the columns
  time.py              Time: durations as data (deterministic or drawn)
  kernel.py            Sim: the event loop and the rule
  availability.py      shifts, breakdowns, partial outage, handover      (mixin of Sim)
  material.py          consume, produce, transfer lots, scrap, stock     (mixin of Sim)
  routing.py           route as list or graph, rework                    (mixin of Sim)
  arrivals.py          release, sources, service by use                  (mixin of Sim)
  queues.py            the queue of a pool: its order, what is offered when (mixin of Sim)
  layout.py            places, links, distance table, regions
  policy.py            Policy: every decision the kernel asks for; Replay follows a plan
  rules.py             Rules: the same decisions as data (a word, or a word with parameters)
  extensions/          flow logics that are more than a column: one file each, manifest + hooks
    takt.py              paced line
    conveyor.py          accumulating / stopping conveyor
    tour.py              load capacity, time windows, timetable
    batch.py             oven, tray: tokens worked together
    paths.py             aisles as a graph, leg by leg; an aisle with a capacity is traffic
  model.py             Model: a whole model as one object and one JSON file
  validate.py          check(model): all findings at once, with path and hint
  explain.py           why does this token wait?  what limits the output?
  analysis.py          time accounts and mining from the log
  scenario.py          a variant of a model as a list of changes: apply, diff
  catalog.py           the vocabulary as data: columns with role, rules, extensions; JSON Schema
  state.py             fork a run, the state as data, start from a state, the state a log gives
  audit.py             what must hold for every log (of a run, a plan, the shop floor); the balance of pieces
  decisions.py         every decision of a plant: its rule families and columns; the choices a model has
  goal.py              the goal as data: KPIs, cost and targets from any log; rank alternatives
  v1/                  bridge to prodsys v1
    translate.py         ProductionSystemData -> Model
    events.py            log -> v1 event table (df_raw)
schema/                model.schema.json, catalog.json: generated, a test fails when they are stale
examples/              scenarios (use cases, review points, staged modelling, open challenges)
tools/                 compare_v1.py, survey_v1.py (every v1 example against v2), export_viz.py
                       bench_v1.py (run time against v1 by run length), sensitivity.py (sketch: where an improvement pays)
tests/                 pytest, ~10 s; every simulation a test builds is audited
viz/                   click dummy
```

## Run

From this folder, with the repository's virtual environment:

```bash
../../.venv/bin/python -m pytest tests -q
```

```bash
../../.venv/bin/python -m examples.scenarios
```

```bash
../../.venv/bin/python -m examples.challenge
```

```bash
../../.venv/bin/python -m tools.compare_v1 5000 5
```

```bash
../../.venv/bin/python -m tools.survey_v1
```

```bash
../../.venv/bin/python -m tools.bench_v1 report
```

```bash
../../.venv/bin/python -m tools.sensitivity plant 14400 8
```

```bash
../../.venv/bin/python -m prodsys2.catalog
```

## A model

```python
from prodsys2 import Option, Pool, Time
from prodsys2.model import Model, Product, Source
from prodsys2.validate import check

model = Model(
    pools=[Pool("saw", at="saw"), Pool("worker", capacity=2, at="saw"), Pool("agv", at="in", speed=60.0)],
    options=[Option("cut", (("saw",), ("worker",)), Time(4, dist="normal", sd=0.5)),
             Option("ship", site="out"),
             Option("move", (("agv",),), Time(0.5))],
    places={"in": (0, 0), "saw": (10, 0), "out": (30, 0)},
    products={"bracket": Product("bracket", ("cut", "ship"), at="in")},
    sources=[Source("bracket", Time(8, dist="exponential"))],
    rules={"sequence": {"saw": "spt"}},
)
for finding in check(model):
    print(finding)
sim = model.build(seed=1)
sim.run(until=1440)
model.write("plant.json")          # everything above is data
```

## A v1 model

```python
import prodsys
from prodsys2.v1 import to_frame, to_model

psd = prodsys.ProductionSystemData.read("model.json")
model, notes = to_model(psd)       # notes: what was translated how, what was left out
sim = model.build(seed=1)
sim.run(until=5000)
df_raw = to_frame(sim.log, psd)    # the v1 event table: v1's PostProcessor and analytics read it
```

## From "now": state, what-if, start from a log

```python
from prodsys2 import State, fork, snapshot, start, state_at

sim.run(until=480)
for rule in ("fifo", "spt", "edd"):            # three futures from one state, the past is not simulated again
    future = fork(sim, keep_log=False)
    future.policy.set("sequence", {"saw": rule})
    future.run(until=1440)

snapshot(sim).write("now.json")                # what is where, what is in work with how much left
sim2 = start(model, State.read("now.json"))    # a new simulation that begins in that state
sim2.approximations                            # what starts again instead of going on ([] for plain work)

now = state_at(model, log, t=480)              # the same state, read from a log: a run's or the plant's
```

In a log of the plant an interval that has not ended has `t1 = None`.

## For planners and agents

```python
from prodsys2.catalog import catalog, schema
from prodsys2.scenario import apply, diff
from prodsys2.explain import bottleneck, waiting
from prodsys2.audit import audit, balance

catalog()        # every column with one sentence, its owner and its role (fact / decision / assumption),
                 # every rule with its parameters, every extension with columns, settings, hooks
schema()         # JSON Schema of the model file (also in schema/model.schema.json)
variant = apply(model, [{"set": "pools[agv].capacity", "to": 3},
                        {"set": "rules.sequence[saw]", "to": {"rule": "weighted", "due": 1, "setup": 5}}])
diff(model, variant)      # the same list back
bottleneck(sim)           # what limits the output, in sentences
audit(sim)                # [] or what must never be in a log
balance(sim.log, sim.opening)   # per token type: opening + release + produce - consume - scrap = left
```

No piece is lost and none comes from nowhere: every row that brings pieces into the plant or takes
them out says how many (`release`, `produce`, `consume`, `scrap`), and the audit asks of every
simulation whether what is left is what the plant holds - in work or in stock. What lies in stock
before the log begins is laid in with `sim.store(token)` (a model file: `stock`).

Rules are data: `"spt"` or `{"rule": "min_load", "unit": "qty", "min": 20, "patience": 30}`, one for
all or one per pool / token type. Positional columns have named fields in the file
(`"batch": {"min": 2, "max": 4, "patience": 15}`).

The decisions of a plant are a list, and so is what a model leaves open:

```python
from prodsys2.decisions import DECISIONS, space
from prodsys2.goal import evaluate, rank

DECISIONS        # release, lot, route, sequence, preempt, helper, batch, tour, capacity, maintenance, stock:
                 # each with its rule families and columns
space(model)     # every choice of this model as a scenario path with what it is now and what it could be:
                 # {"decision": "sequence", "path": "rules.sequence[saw]", "now": "priority", "choices": [...]}
```

| Family | Asked | Rules |
|---|---|---|
| `release` (per token type) | may the order enter the plant now? | `at_once`, `conwip`, `workload` (at a bottleneck), `before_due` |
| `lot` (per token type) | in how many lots? | `whole`, `split` (size), `parts` (number) |
| `route`, `sequence`, `helper` | which row, which job next, which worker / tool / place | see `catalog()` |
| `preempt` (per pool) | may waiting work interrupt running work? | `never`, `priority` (the rest goes on later) |

The goal is part of the model file, and a log is judged against it - of a run, a plan or the shop floor:

```python
model.goal = {"cost": {"late": 2, "wip": 0.01, "setup": 5, "minute": {"process": 0.5}, "pool": {"saw": 1}},
              "targets": {"on_time": 0.95, "output": {"door": 400}, "lead": {"door": 480}}}
evaluate(model, sim)        # {"kpis": ..., "cost": {part: value}, "total": ..., "targets": ..., "met": bool}
rank(model, {"edd": log_a, "campaign": log_b})   # alternatives, cheapest first (logs of forks of one run)
```

## Extending

| I want to ... | Do this | Kernel change |
|---|---|---|
| add a dispatching, routing or helper rule | one entry in `rules.py` (its keyword arguments are its parameters); a sequence rule that sorts by a value of the waiting demand is written as that value: `by(sentence, key)` | no |
| add a rule of an extension (bundle, depart, stops) | one entry in the extension's `rules` | no |
| decide with code, an agent or a plan | subclass `Policy` (the validator marks the model "not portable") | no |
| add a flow logic (curfew, kanban card, ...) | one file in `extensions/`: manifest + some of the eight hooks, switched on by a column or a setting | no |
| ask an outside system for a duration or a way (robot simulation, path finder, fleet manager) | an extension with `duration` or `path` | no |
| listen to what happens (PLC, live view) | an extension with `happened` | no |
| add a state of a resource | a `reason` of `set_down` / a `Calendar` / a `Failure` | no |
| add a check | a function in `validate.py`, listed in `CHECKS`; an extension checks its own columns | no |
| add a column | `tables.py` with a one-line comment (it becomes the schema), the place that reads it, a check, a test | the place that reads it |

An extension is a manifest (`name, about, columns, settings, activities, rules, check, why`) and a
subset of a closed list of hooks: `may_start, late_slot, started, phase_done, move_done` (flow),
`duration, path` (providers), `happened` (tap). `extensions/__init__.py` describes them;
`tests/test_architecture.py::test_a_new_flow_logic_is_one_file` is a complete example.

## What keeps it small

`tests/test_architecture.py` fails when

- the kernel names an extension or one of its columns, or grows beyond its line budget,
- a hook is added to the closed list, or `Policy` gets a method per extension,
- an extension does not declare its columns, activities and rules,
- two extensions act on the same pool or row without a test that names the combination
  (`extensions.TESTED`; the validator refuses such a model),
- a column is added without a sentence and a role.

## Cost and repeatability

A long queue costs what happens in it, not its length (`queues.py`, `tests/test_scale.py`):

- **An arrival is offered alone.** A demand that cannot start says what it waits for (a pool,
  material, a shift, an extension) and is offered again when that changes. An arrival at a pool
  whose queue could not start (`pool.settled`) is therefore the only one that is asked.
- **The queue is kept in the order of its rule.** A sequence rule is a value of the waiting demand
  (`Policy.key`: priority, due date, shortest work, what needs no changeover, the weighted score);
  a start looks at the head of the queue. The queue is sorted again when the rule changes
  (`Rules.set`, a what-if), when the pool changes its mode and the rule looks at the mode
  (`same_mode`, `weighted`: `by(..., mode=True)`), or after `sim.resort()` - call it when
  you change a waiting token.
- **A pass asks no more than it must.** Demands of one option are a lane. If one of them lacks a pool
  that any token of the option would lack, the rest of the lane is passed over: two machines, one
  worker - the second in the queue finds no worker, and so would everybody behind it.

| 10 000 tokens | before | now |
|---|---|---|
| pile up at a machine whose tool is missing | 3 000 took 2.25 s, quadratic | 0.04 s |
| then run off, rule `priority` / `edd` / `weighted` | 1.0 s / 1.8 s / 9.1 s | 0.09 s / 0.09 s / 0.11 s |
| two machines, one worker | 28 s | 0.14 s |
| three machines, two jobs, two workers, `edd` | 11 s (with the first two savings in) | 0.2 s |

These are savings, not decisions: `Sim.shortcuts = False` asks every waiting demand at every pass,
and the log is the same, row for row - for every example and for plants drawn at random (machine
groups, shared workers that fail, changeovers, material, transport, rush orders; a test).

What is still asked one by one: demands that are more than their option (late-bound, moves,
material to bring), every pool of a model that uses an extension with `may_start` (batch, tour,
line, conveyor, paths), a policy with a `sequence` of its own, and rules that order by more of the
state (`nearest_origin`: where the mover stands).

A policy whose `sequence` leaves demands out (the plan that is followed, a line that waits for the
next body in sequence) is asked at every arrival: `Policy.holds_back`. A subclass with a `sequence`
of its own holds back, and is asked for the order at every pass, unless it says otherwise
(`holds_back = False`, `key`); the kernel refuses one that says it only orders and leaves work out.

The same model and seed give the same log, row for row, in every process: nothing is decided by
where an object lies in memory.

## Conventions

- Tables are data. Code (`Option.then`, a hand-written `Policy`) cannot go into a model file.
- The kernel knows no domain words: no machine, worker, AGV, order. Those are pools and tokens.
- Every behaviour has a test in `tests/`; the printed results of the example scenarios are pinned
  in `tests/golden/`.
- `examples/challenge.py` lists what the core cannot do yet. A probe that starts to work moves into
  a test.
