"""prodsys v2 core -- spike, not production code.

Five tables, one firing rule.

  Pool    anything countable that work holds for a while:
          machine, worker, AGV, crane, tool, buffer slots, a WIP limit, a cell
  Token   anything that flows: piece, tray / lot, kit, container, a
          maintenance job.  Tokens contain tokens and stand for a quantity.
  Option  one row of the eligibility table:
          op -> claims, duration, mode, site, consumed / produced tokens
  Route   per token: the ops it still needs (a sequence or a precedence graph)
  Place   id -> coordinates, optional links and regions

Where to look:

  tables.py, time.py      the columns
  kernel.py               the rule (read this first)
  availability.py         down / up: shifts, breakdowns, handover
  material.py             consumed material, transfer lots, scrap, reorder point
  routing.py              next op: sequence or precedence graph
  arrivals.py             release, sources, service by use
  queues.py               the queue of a pool: its order, and what is offered when
  extensions/             everything beyond the rule: paced line, conveyor, tour, batch, paths
                          (one file each: manifest + hooks, see its docstring)
  rules.py                the decisions as data: a word, or a word with parameters
  policy.py               the decisions; Replay follows a plan
  analysis.py             log -> tables, time accounts
  model.py                a model as one object / one JSON file
  validate.py             checks on the tables before anything runs
  explain.py              why does this token wait?  what limits the output?
  scenario.py             a variant of a model as a list of changes
  catalog.py              the vocabulary as data: columns, rules, extensions; JSON Schema
  state.py                the state of a run as data: fork, save, start from it; the state a log gives
  audit.py                what must hold for every log: of a run, a plan, the shop floor
  decisions.py            every decision of a plant; the choices a model leaves open
  goal.py                 the goal as data: KPIs, cost and targets from any log; rank alternatives
  v1/                     v1 model -> tables, log -> v1 event table
"""

from .analysis import DERIVED, accounts, mine_eligibility, mine_flow, mine_precedence, mine_routes, traces
from .audit import audit, audit_log, balance
from .decisions import DECISIONS, space
from .extensions import Extension
from .goal import evaluate, kpis, rank
from .kernel import Sim
from .model import Model
from .policy import Policy, Replay
from .runtime import HOLD, INF, LOG_COLUMNS, Demand, Run
from .state import State, fork, snapshot, start, state_at
from .tables import Option, Pool, Setup, Token
from .time import Time

__all__ = [
    "DECISIONS", "DERIVED", "HOLD", "INF", "LOG_COLUMNS", "Demand", "Extension", "Model", "Option", "Policy",
    "Pool", "Replay", "Run", "Setup", "Sim", "State", "Time", "Token", "accounts", "audit", "audit_log",
    "balance", "evaluate", "fork", "kpis", "mine_eligibility", "mine_flow", "mine_precedence", "mine_routes", "rank",
    "snapshot", "space", "start", "state_at", "traces",
]
