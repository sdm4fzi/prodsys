"""The state of a plant, as data - beside the tables that describe it.

Planning and control do not begin at zero; they begin at "now".  Three
things make "now" a first-class input:

    fork(sim)                  an exact, independent copy of a running simulation: from one state,
                               try several alternatives without simulating the past again
    snapshot(sim)              the state as data (``State``): what is where, what is in work with how
                               much left, which pools are down - to show, store or hand to a planner
    state_at(model, log, t)    the same state, read from a log: of a simulation, or of the real shop
                               floor (an interval that is still open has ``t1 = None``)
    start(model, state)        a simulation that begins in that state

``fork`` is exact for everything, extensions included.  ``start`` rebuilds a
run from data and is exact for what the data says: tokens at their places
with what is left of their routes, work and transports in progress with their
remaining time, positions and modes of pools, breakdowns with their remaining
time, stock and counters.  What it starts again instead of continuing is
listed in ``sim.approximations`` (a tour, a paced line, a batch, a drive
along aisles, work on a token with a precedence graph).
"""

from __future__ import annotations

import copy
import json
import sys
import types
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .analysis import DERIVED
from .audit import held
from .extensions import REGISTRY
from .runtime import Demand, Log
from .tables import Token

SCHEMA = "prodsys2.state/1"
MOVING = ("move", "travel")


# -- an exact copy of a running simulation -----------------------------------------------
def fork(sim, keep_log: bool = True):
    """An independent copy of ``sim`` in exactly its state: both go on as the one would have.
    Change the rules, the policy or a pool of the copy and run it: a what-if from "now".
    ``keep_log=False``: the copy starts with an empty log (its past is the original's)."""
    memo: dict = {}

    def function(fn, memo):  # a closure is copied with what it holds
        if fn.__closure__ is None and not fn.__defaults__:
            return fn
        cells = tuple(types.CellType() for _ in fn.__closure__ or ())
        new = types.FunctionType(fn.__code__, fn.__globals__, fn.__name__, None, cells or None)
        memo[id(fn)] = new
        new.__defaults__ = copy.deepcopy(fn.__defaults__, memo)
        new.__kwdefaults__ = copy.deepcopy(fn.__kwdefaults__, memo)
        new.__dict__.update(fn.__dict__)
        new.__doc__ = fn.__doc__
        for old, cell in zip(fn.__closure__ or (), cells):
            try:
                cell.cell_contents = copy.deepcopy(old.cell_contents, memo)
            except ValueError:
                pass  # a cell that is not filled yet
        return new

    log = sim.log
    rows = list(log) if keep_log else []  # the rows cannot change: they are shared, not copied
    if type(log) is Log:
        new_log = memo[id(log)] = Log(rows)
    else:
        new_log = memo[id(log)] = rows
    dispatch, limit = copy._deepcopy_dispatch, sys.getrecursionlimit()
    before = dispatch.get(types.FunctionType)
    dispatch[types.FunctionType] = function
    sys.setrecursionlimit(max(limit, 50_000))
    try:
        twin = copy.deepcopy(sim, memo)
        if type(log) is Log:  # the copies of the extensions listen to the copy
            new_log.taps = copy.deepcopy(log.taps, memo)
    finally:
        dispatch[types.FunctionType] = before
        sys.setrecursionlimit(limit)

    def key(k):  # keys made of id(): the copies have new ids
        if isinstance(k, int) and k in memo:
            return id(memo[k])
        return tuple(key(x) for x in k) if isinstance(k, tuple) else k

    twin.det = type(twin.det)(float, {key(k): v for k, v in twin.det.items()})
    for p in twin.pools.values():
        p.waiters = {key(k): v for k, v in p.waiters.items()}
        p.lanes = {key(k): v for k, v in p.lanes.items()}
    for typ, waiters in twin.stock_waiters.items():
        twin.stock_waiters[typ] = {key(k): v for k, v in waiters.items()}
    if not keep_log:  # its log begins now, with what is in the plant
        twin.opening = held(twin)
    return twin


# -- the state as data ---------------------------------------------------------------------
@dataclass
class State:
    t: float = 0.0
    tokens: list = field(default_factory=list)  # open tokens: {id, type, at, route | graph + done, qty, ..., doing}
    pools: dict = field(default_factory=dict)  # pool -> {at, mode, down: {reason: remaining or None}} where not as the model says
    stock: list = field(default_factory=list)  # finished tokens that lie in stock: {id, type, at, qty, order}
    finished: dict = field(default_factory=dict)  # token type -> number so far
    released: dict = field(default_factory=dict)  # token type -> number so far

    def to_dict(self) -> dict:
        return {"schema": SCHEMA, **asdict(self)}

    @classmethod
    def from_dict(cls, d: dict) -> "State":
        if d.get("schema", SCHEMA) != SCHEMA:
            raise ValueError(f"state has schema {d.get('schema')!r}, this reader knows {SCHEMA!r}")
        return cls(**{k: v for k, v in d.items() if k != "schema"})

    def write(self, path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=1))

    @classmethod
    def read(cls, path) -> "State":
        return cls.from_dict(json.loads(Path(path).read_text()))

    def wip(self) -> dict:
        """Token type -> open tokens."""
        out: dict = {}
        for tok in self.tokens:
            out[tok["type"]] = out.get(tok["type"], 0) + 1
        return out


def _token(t: Token) -> dict:
    out = {"id": t.id, "type": t.type, "at": t.at, "qty": t.qty}
    if t.graph is not None:
        out["graph"], out["done"] = {k: list(v) for k, v in t.graph.items()}, sorted(t.done)
        if t.width != 1:
            out["width"] = t.width
    else:
        out["route"] = list(t.route[t.i:])
    for name, default in (("order", None), ("priority", 0.0), ("due", None), ("size", None), ("window", None)):
        value = getattr(t, name)
        if value != default:
            out[name] = list(value) if isinstance(value, tuple) else value
    if t.children:  # the material that is built into it
        out["children"] = [{"id": c.id, "type": c.type, "qty": c.qty} for c in t.children]
    if t.holds:
        out["holds"] = [p.id for p in t.holds]
    if t.slot is not None:
        out["slot"] = t.slot.id
    return out


def snapshot(sim) -> State:
    """The state of a simulation right now."""
    state = State(t=sim.t, finished=dict(sim.finished))
    for r in sim.log:
        if r[2] == "release":
            state.released[r[6]] = state.released.get(r[6], 0) + 1
    doing: dict[str, dict] = {}
    reserved: dict[str, Token] = {}  # material on its way to an op that has not begun: it is stock again
    for pool in sim.pools.values():
        for d in pool.queue:
            if not d.started:
                reserved.update((t.id, t) for t in d.material)
                opt = d.alts[pool.id] if d.alts else d.opt
                doing.setdefault(d.token.id, {"waits_for": opt.op, "since": d.t,
                                              **({"to": d.target} if d.move else {})})
        for run in pool.runs:
            left = run.remaining - (sim.t - run.t0 if run.paused == 0 else 0.0)
            for d in (run.d, *run.also):
                doing[d.token.id] = {"activity": run.activity, "op": d.opt.op, "pools": list(run.ids),
                                     "remaining": max(left, 0.0), "site": run.site or d.target or d.site,
                                     **({"paused": True} if run.paused else {})}
    for t in sim.tokens.values():
        row = _token(t)
        row["doing"] = doing.get(t.id) or {"held": True}  # between two steps: waits for a helper, is blocked, rides
        state.tokens.append(row)
    for t in sim.backlog:  # there, but release control holds it back
        state.tokens.append({**_token(t), "doing": {"backlog": True}})
    state.tokens.sort(key=lambda r: (r["doing"].get("since", sim.t), r["id"]))
    material = {c[0] for options in sim.elig.values() for o in options for c in o.consumes}
    for t in [t for typ, tokens in sim.stock.items() if typ in material for t in tokens] + list(reserved.values()):
        state.stock.append({"id": t.id, "type": t.type, "at": t.at, "qty": t.qty,  # what left the plant is
                            **({"order": t.order} if t.order else {})})  # counted in ``finished``, not listed
    for p in sim.pools.values():
        row = {}
        if p.speed > 0:
            row["at"] = p.at
        if p.mode is not None:
            row["mode"] = p.mode
        if p.down or p.part:
            row["down"] = {reason: None for reason in list(p.down) + list(p.part)}
        if row:
            state.pools[p.id] = row
    for (pid, reason), back in sim.back.items():  # a breakdown ends at a time the run knows
        if reason in state.pools.get(pid, {}).get("down", {}):
            state.pools[pid]["down"][reason] = max(back - sim.t, 0.0)
    return state


def open_rows(sim) -> list[tuple]:
    """What is going on in a simulation right now, as rows without an end (``t1 = None``): work and
    transports in progress, pools that are down.  ``sim.log + open_rows(sim)`` is the log as the shop
    floor would report it at this moment."""
    out = []
    for pool in sim.pools.values():
        for run in pool.runs:
            for d in (run.d, *run.also):
                tok = d.token
                row = (run.t0, None, run.activity, d.opt.op, run.site or d.target or d.site, tok.id, tok.type,
                       tok.order, run.ids, d.n or tok.qty, "")
                if run.paused == 0 and row not in out:
                    out.append(row)
        for reason, t0 in pool.down.items():
            out.append((t0, None, "down", reason, pool.at or "", "", "", None, (pool.id,), 0, reason))
        for reason, rec in pool.part.items():
            out.append((rec[0], None, "down", reason, pool.at or "", "", "", None, (pool.id,), rec[1], reason))
    return out


def state_at(model, log: list[tuple], t: float) -> State:
    """The state a log says the plant was in at time ``t``.

    The log may be that of a simulation or of the real plant.  An interval
    that had not ended when the log was taken has ``t1 = None``: its work
    is in progress, with the expected duration of the model minus what has
    passed as the time that is left.

    Read from the log: releases, finished and running work, transports,
    consumed material, scrap, rework after a failed op, downs.  Not read:
    tokens that came into being inside the plant (produced tokens, transfer
    lots) and the branch taken where an op has several."""
    state = State(t=t)
    rows = sorted((r for r in log if r[0] <= t), key=lambda r: (r[0], r[1] if r[1] is not None else float("inf")))
    tokens: dict[str, dict] = {}
    done_ops: dict[str, list] = {}
    gone: set = set()
    used: list = []  # (consumed token, pieces, for which token, op, when)
    began: dict = {}  # (token, op) -> when its work began last
    stock = {}
    for i, st in enumerate(model.stock):
        for k in range(st.tokens):
            tok = model.token(st.product, f"{st.product}.stock{i}.{k}", qty=st.qty, at=st.at)
            stock[tok.id] = {"id": tok.id, "type": tok.type, "at": tok.at, "qty": tok.qty}
    primary_of = {(o.op, o.claims[0][0]): o for o in model.options if o.claims}
    ruler: list = []  # a simulation of the model, built only to measure the way of an open transport

    def expected(activity, opt, pools, tok, site, qty) -> float:
        work = opt.duration.expected(qty or 1) if opt is not None and opt.duration is not None else 0.0
        if activity not in MOVING or not pools:
            return work
        sim = ruler[0] if ruler else ruler.append(model.build(deterministic=True)) or ruler[0]
        mover = sim.pools[pools[0]]
        if activity == "travel":  # the mover is on its way to the token
            return sim.trip(mover, state.pools.get(mover.id, {}).get("at", mover.at), tok["at"])
        return sim.trip(mover, tok["at"], site) + work

    for t0, t1, activity, op, site, token, typ, order, pools, qty, info in rows:
        running = t1 is None or t1 > t
        if activity == "backlog":
            tokens[token] = {"id": token, "type": typ, "at": site, "qty": qty, **({"order": order} if order else {}),
                             "doing": {"backlog": True, "since": t0}}
        elif activity == "release":
            tokens[token] = {"id": token, "type": typ, "at": site, "qty": qty, **({"order": order} if order else {}),
                             "doing": {"waits_for": "", "since": t0}}
            state.released[typ] = state.released.get(typ, 0) + 1
        elif activity == "consume":
            used.append((token, typ, qty, info, op, t0))
        elif activity == "scrap":
            if token in tokens:
                tokens[token]["qty"] -= qty
                if tokens[token]["qty"] <= 0:
                    gone.add(token)
        elif activity == "down":
            if running and pools:
                state.pools.setdefault(pools[0], {}).setdefault("down", {})[op] = None if t1 is None else t1 - t
        elif token in tokens:
            tok = tokens[token]
            if activity not in DERIVED:
                began[(token, op)] = t0
            if running:
                opt = primary_of.get((op, pools[0])) if pools else None
                left = (t1 - t) if t1 is not None else max(expected(activity, opt, pools, tok, site, qty) - (t - t0), 0.0)
                tok["doing"] = {"activity": activity, "op": op, "pools": list(pools), "remaining": left, "site": site}
            elif info == "interrupted":  # stopped by a down: it goes on with what is left when the pool is back
                opt = primary_of.get((op, pools[0])) if pools else None
                done = (t1 - t0) + (tok["doing"].get("worked", 0.0) if tok["doing"].get("op") == op else 0.0)
                tok["doing"] = {"activity": activity, "op": op, "pools": list(pools), "site": site, "paused": True,
                                "remaining": max(expected(activity, opt, pools, tok, site, qty) - done, 0.0),
                                "worked": done}
            else:
                tok["doing"] = {"waits_for": "", "since": t1}
                if activity == "move":
                    tok["at"] = site
                elif activity not in DERIVED and info != "interrupted":
                    tok["at"] = site
                    if not done_ops.setdefault(token, []) or done_ops[token][-1][:2] != (op, t0):
                        done_ops[token].append((op, t0, primary_of.get((op, pools[0])) if pools else None, info))
        if token in tokens and (activity in ("move", "setup") or activity not in DERIVED):  # the buffer place a token lies in
            opt = primary_of.get((op, pools[0])) if pools else None
            if activity == "move":
                tokens[token].pop("slot", None)
                if not running and site in model.slots:
                    tokens[token]["slot"] = model.slots[site]
            elif opt is not None and opt.site == "primary" and not opt.pull:
                tokens[token].pop("slot", None)
        if pools and activity in MOVING + ("process", "setup") and not running:
            p = next((q for q in model.pools if q.id == pools[0]), None)
            if p is not None and p.speed > 0:
                state.pools.setdefault(p.id, {})["at"] = site
            opt = primary_of.get((op, pools[0]))
            if opt is not None and opt.mode is not None:
                state.pools.setdefault(pools[0], {})["mode"] = opt.mode
    orders = {o.id: o for o in model.orders}
    said = ("due", "priority") + tuple(col for e in REGISTRY for col in e.columns.get("Token", ()))
    for tid, tok in tokens.items():
        if tid in gone:
            continue
        product = model.products.get(tok["type"])
        order = orders.get(tid) or orders.get(tid.rsplit(".", 1)[0])  # the order, or the order a lot is of
        for name in said:  # what the log does not say about a token, the model does
            value = getattr(order, name, None) or (getattr(product, name, None) if name == "priority" else None)
            if value:
                tok[name] = list(value) if isinstance(value, tuple) else value
        route = list(product.route) if product is not None else []
        for op, _t0, opt, info in done_ops.get(tid, ()):
            if route and route[0] == op:
                route.pop(0)
            elif op in route:
                route.remove(op)
            if opt is not None:  # what the op added to the route: a sub-route, rework after "nok"
                route[0:0] = list(opt.expand) + (list(opt.branch[0][1]) if info == "nok" and len(opt.branch) == 1 else [])
        doing = tok["doing"]
        if not route and not doing.get("activity"):
            if any(tok["type"] == c[0] for o in model.options for c in o.consumes):  # finished material lies in stock
                stock[tid] = {k: v for k, v in tok.items() if k not in ("doing", "slot")}
            state.finished[tok["type"]] = state.finished.get(tok["type"], 0) + 1
            continue
        if doing.get("waits_for") == "" and route:
            doing["waits_for"] = route[0]
        tok["route"] = route
        if product is not None and product.graph is not None:
            tok["graph"] = {k: list(v) for k, v in product.graph.items()}
            tok["done"] = sorted({done[0] for done in done_ops.get(tid, ())})
            tok.pop("route")
        state.tokens.append(tok)
    by_id = {tok["id"]: tok for tok in state.tokens}
    for tid, typ, n, parent, op, when in used:
        if began.get((parent, op), -1.0) < when:
            continue  # reserved for an op that has not begun: it is stock again
        whole = tid if tid in stock else tid.rsplit(".", 1)[0]  # a whole token, or pieces out of one (``<token>.<k>``)
        if whole in stock:
            stock[whole]["qty"] -= n
            if tid in stock or stock[whole]["qty"] <= 0:
                del stock[whole]
        if parent in by_id:  # built into a token that is still in the plant
            by_id[parent].setdefault("children", []).append({"id": tid, "type": typ, "qty": n})
    state.stock = list(stock.values())
    state.tokens.sort(key=lambda r: (r["doing"].get("since", t), r["id"]))
    return state


# -- a simulation that begins in a state ----------------------------------------------------
def start(model, state: State, seed: int = 0, deterministic: bool = False, policy=None, extensions=None):
    """A simulation of ``model`` that begins in ``state``: at its time, with its tokens, its work in
    progress and the state of its pools.  Orders that were due before are taken as released.
    ``sim.approximations`` says what begins again instead of going on."""
    sim = model.build(seed=seed, deterministic=deterministic, policy=policy, extensions=extensions, state=state)
    sim.approximations = []
    by_model = {c.reason for c in model.calendars} | {f.reason for f in model.failures}
    for pid, row in state.pools.items():
        pool = sim.pools[pid]
        pool.at = row.get("at", pool.at)
        pool.mode = row.get("mode", pool.mode)
        for reason in row.get("down", {}):
            if reason not in by_model and reason not in pool.down:  # neither a shift nor a failure of the model
                sim.set_down(pool, reason)
    for typ, n in state.finished.items():
        sim.finished[typ] = n
    for tid in [row["id"] for row in state.tokens + state.stock]:  # names of tokens made in the plant are taken
        (lot, _, k), (first, _, n) = tid.rpartition("/"), tid.rpartition("#")
        if k.isdigit():
            sim.made[lot + "/"] = max(sim.made[lot + "/"], int(k) + 1)
        name, n = (first, int(n)) if first and n.isdigit() else (tid, 1)
        sim.made[name] = max(sim.made[name], n)
    for row in state.stock:
        tok = Token(row["id"], row["type"], row["at"], [], row.get("order"), qty=row.get("qty", 1))
        sim.store(tok)
    tokens = []
    for row in state.tokens:
        tok = Token(row["id"], row["type"], row["at"], list(row.get("route", ())), row.get("order"),
                    qty=row.get("qty", 1), priority=row.get("priority", 0.0), size=row.get("size"),
                    graph={k: tuple(v) for k, v in row["graph"].items()} if "graph" in row else None,
                    width=row.get("width", 1), due=row.get("due"),
                    window=tuple(row["window"]) if row.get("window") else None)
        tok.done = set(row.get("done", ()))
        tok.children = [Token(c["id"], c["type"], tok.at, [], qty=c.get("qty", 1)) for c in row.get("children", ())]
        for pid in row.get("holds", ()):
            pool = sim.pools[pid]
            tok.holds.append(pool)
            tok.held_n[pid] = sim.need(pool, tok)
            sim.seize(pool, tok.held_n[pid])
        if "slot" in row:  # the buffer place it lies in
            tok.slot = sim.pools[row["slot"]]
            tok.slot_n = sim.need(tok.slot, tok)
            sim.seize(tok.slot, tok.slot_n)
        sim.open += 1
        if not row.get("doing", {}).get("backlog"):  # what waits for its release is not in the plant yet
            sim.opening[tok.type] += tok.qty
        tokens.append((tok, row))
    waiting = []
    for tok, row in tokens:  # first what is in work: it holds its pools before anything else asks for them
        doing = row.get("doing", {})
        if doing.get("backlog"):
            sim.backlog.append(tok)
            continue
        sim.tokens[tok.id] = tok
        if not (_ride(sim, tok, doing) if doing.get("activity") in MOVING else _resume(sim, tok, doing)):
            if doing.get("activity") or doing.get("held"):
                what = f"{doing['activity']} {doing['op']}" if doing.get("activity") else "what it was in"
                sim.approximations.append(f"{tok.id}: {what} is not continued, its next step starts again")
                waiting.insert(len(sim.approximations) - 1, tok)  # before those that only waited
            else:
                waiting.append(tok)
    for tok in waiting:  # then what waits, in the order it has waited
        sim.advance(tok)
    if sim.backlog:
        sim.after(0.0, sim.readmit)
    return sim


def _by_extension(row, table: str) -> bool:
    """An extension acts on this row: its state is not in the data."""
    return any(getattr(row, col, None) for e in REGISTRY for col in e.columns.get(table, ()))


def _ride(sim, tok: Token, doing: dict) -> bool:
    """Go on with a transport: the same mover, the time that is left, then the token is there.
    ``travel``: the mover is on its way to the token; ``move``: it carries it."""
    mover = sim.pools.get(doing["pools"][0]) if len(doing.get("pools", ())) == 1 else None
    opt = mover and next((o for o in sim.elig.get(doing["op"], ()) if o.claims and o.claims[0][0] == mover.id), None)
    target, carried = doing.get("site"), doing["activity"] == "move"
    if not opt or mover.free < opt.units or _by_extension(mover, "Pool") or tok.graph is not None:
        return False  # a tour, a belt: the extension starts it again
    if sim.hooks["path"] or target not in sim.layout.places:
        return False  # along aisles, leg by leg: it starts again
    d = Demand(tok, opt, tok.at, target=target, then=lambda: sim.advance(tok), arrived=True, started=True, t=sim.t)
    d.n = tok.qty
    sim.seize(mover, opt.units)
    d.held.append(mover)
    slot = sim.pools.get(sim.slots.get(target))
    if slot is not None and slot.free >= sim.need(slot, tok):  # its place at the target is kept for it
        d.new_slot, d.slot_n = slot, sim.need(slot, tok)
        sim.seize(slot, d.slot_n)

    def carry(minutes: float) -> None:
        sim.drop_slot(tok)
        sim.start_run(d, "move", [mover], minutes, lambda: sim.complete(d))

    if carried:
        carry(doing.get("remaining", 0.0))
    else:
        mover.at = tok.at
        sim.start_run(d, "travel", [mover], doing.get("remaining", 0.0),
                      lambda: carry(sim.trip(mover, tok.at, target) + sim.dur(opt.duration, d.n)))
    return True


def _resume(sim, tok: Token, doing: dict) -> bool:
    """Go on with work in progress: the same pools, the time that is left."""
    if doing.get("activity") in (None, *MOVING, "waiting", "blocked") or tok.graph is not None:
        return False
    opt = next((o for o in sim.elig.get(doing["op"], ()) if o.claims and o.claims[0][0] == doing["pools"][0]), None)
    if opt is None or opt.transfer or _by_extension(opt, "Option"):
        return False  # a row an extension runs, or a transfer lot: it starts again
    primary, helpers = sim.pools[doing["pools"][0]], [sim.pools[p] for p in doing["pools"][1:]]
    if primary.free < opt.units or any(p.free < 1 for p in helpers):
        return False
    d = Demand(tok, opt, sim.site_of(tok, opt), arrived=True, started=True, t=sim.t)
    d.n = tok.qty
    tok.at = d.site
    sim.seize(primary, opt.units)
    d.held.append(primary)
    for p in helpers:
        sim.seize(p, sim.need(p, tok))
        if p.speed > 0:
            p.at = d.site
    whole = opt.claims[1:] if opt.phases else ()
    sim.plan(d, opt, primary, None, whole, d.n)
    left = doing.get("remaining", 0.0)
    if doing["activity"] == "setup":  # the rest of the changeover, then the op
        d.phases.insert(0, ("setup", (), lambda: left, 0))
        d.locked = primary.free
        sim.seize(primary, d.locked)
    else:
        d.k = next((k for k, phase in enumerate(d.phases) if phase[0] == doing["activity"]), 0)
        activity, groups, _duration, keep = d.phases[d.k]
        d.phases[d.k] = (activity, groups, lambda: left, min(keep, len(helpers)) if d.k == 0 else 0)
        if d.k > 0 and whole:  # the helpers of the whole op are held already
            d.held += helpers[: len(whole)]
            helpers = helpers[len(whole):]
    sim.phase(d, helpers)
    return True
