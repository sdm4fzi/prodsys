"""The v2 log as a v1 event table.

Everything that reads prodsys results today (analytics, the 3D replay, the
event views, parquet / ClickHouse, the v1 post processor) reads one table:
one row per event with the columns below.  The v2 log is one row per
interval.  This module turns one into the other:

    events = to_events(sim.log, psd)        # list of dicts, v1 column names
    frame = to_frame(sim.log, psd)          # pandas, ready for v1's PostProcessor

What cannot be the same (and is documented instead of faked):

  locations   v1 names queues and ports, v2 names places (the resource, the
              source, the sink); origin and target are place ids
  loading     v1 logs loading / unloading as states of their own; in v2 the
              handling time is part of the move
  idle        v1 logs idle / waiting-for-transport states of a resource; in
              v2 idle is the time no interval covers
"""

from __future__ import annotations

COLUMNS = ["Time", "Resource", "State", "State Type", "Activity", "Product", "Expected End Time",
           "Origin location", "Target location", "Empty Transport", "Requesting Item", "Dependency",
           "process", "Order ID", "Initial Transport Step", "Last Transport Step", "process_ok"]

START, END, PAUSE, RESUME = "start state", "end state", "start interrupt", "end interrupt"
STATE_OF_ACTIVITY = {"setup": "Setup", "charging": "Charging", "blocked": "Blocked"}


def _lookups(psd) -> dict:
    """Names v1 uses that the v2 log does not carry: process ids behind
    capabilities, the transport process of a mover, resources behind helper pools."""
    out = {"cap": {}, "transport": {}, "resources": set(), "setup": {}, "kinds": {}}
    if psd is None:
        return out
    procs = {p.ID: p for p in psd.process_data}
    for r in psd.resource_data:
        out["resources"].add(r.ID)
        for pid in r.process_ids:
            p = procs.get(pid)
            kind = str(getattr(getattr(p, "type", ""), "value", getattr(p, "type", "")))
            if kind in ("TransportProcesses", "LinkTransportProcesses"):
                out["transport"].setdefault(r.ID, pid)
            elif getattr(p, "capability", None):
                out["cap"][(r.ID, f"cap:{p.capability}")] = pid
    for s in psd.state_data:
        out["kinds"][s.ID] = str(getattr(getattr(s, "type", ""), "value", getattr(s, "type", "")))
    for r in psd.resource_data:
        for s in psd.state_data:
            if s.ID in (r.state_ids or []) and hasattr(s, "target_setup"):
                out["setup"][(r.ID, s.origin_setup, s.target_setup)] = s.ID
                out["setup"].setdefault((r.ID, None, s.target_setup), s.ID)
    return out


def to_events(log: list[tuple], psd=None) -> list[dict]:
    names = _lookups(psd)
    rows: list[tuple] = []  # (time, order within the instant, dict)

    def emit(t: float, rank: int, **kw) -> None:
        rows.append((t, rank, len(rows), kw))

    def pair(t0: float, t1: float, first: str, last: str, common: dict, rank: int = 3) -> None:
        """An interval as two events; ends sort before starts in an instant,
        except the end of an interval that has no length."""
        emit(t0, rank, Activity=first, **common)
        emit(t1, rank if t1 <= t0 else rank - 1, Activity=last, **common)

    at: dict[str, str] = {}  # token / mover -> where it is
    open_run: dict[tuple, bool] = {}  # (resource, token, state) -> an interrupted run is open
    mode: dict[str, str] = {}  # resource -> the process it is set up for
    for t0, t1, act, op, site, token, _typ, order, pools, _qty, info in sorted(log, key=lambda r: (r[0], r[1])):
        res = pools[0] if pools else site
        base = {"Product": token or None, "Order ID": order}
        if act == "release":
            at[token] = site
            emit(t0, 0, Resource=site, **{"State Type": "Source"}, Activity="created product", **base,
                 **{"Requesting Item": token})
        elif act == "consume":
            emit(t0, 1, Resource=site, **{"State Type": "Assembly"}, Activity="consumed product", **base,
                 **{"Requesting Item": info})
        elif act in ("move", "travel"):
            empty = act == "travel"
            origin = at.get(res if empty else token, at.get(res, ""))
            first = last = True
            head, _, count = info.rpartition(" ")
            if head.endswith(">" + site) and "/" in count:  # a leg of a way along aisles: "from>to k/n"
                k, n = count.split("/")
                origin, first, last = head[: -len(site) - 1], k == "1", k == n
            state = names["transport"].get(res, op)
            common = dict(Resource=res, State=state, **{"State Type": "Transport"}, **base, process=state,
                          **{"Expected End Time": t1, "Origin location": origin, "Target location": site,
                             "Empty Transport": empty, "Initial Transport Step": first,
                             "Last Transport Step": last})
            pair(t0, t1, START, END, common)
            at[res] = site
            if not empty:
                at[token] = site
        elif act == "down":
            state, kind = _down(op, names)
            owner = res if res in names["resources"] or "." not in res else res.split(".", 1)[0]
            common = dict(Resource=owner, State=state, **{"State Type": kind, "Expected End Time": t1})
            emit(t0, 4, Activity=START, **common)
            emit(t1, 1 if t1 > t0 else 4, Activity=END, **common)
        elif act in ("scrap", "produce", "late", "waiting"):
            continue
        elif op.startswith("sink:") and not pools:
            emit(t1, 5, Resource=site, **{"State Type": "Sink"}, Activity="finished product", **base,
                 **{"Requesting Item": token})
        elif pools:  # work on a resource: process, a step of a process model, setup, charging, blocked
            kind = STATE_OF_ACTIVITY.get(act, "Production")
            state = names["cap"].get((res, op), op) if act in ("process", "setup", "blocked", "charging") else act
            if act == "setup":  # v1 pairs events by (resource, state): a setup needs a state of its own
                state = (names["setup"].get((res, mode.get(res), state))
                         or names["setup"].get((res, None, state)) or f"setup:{state}")
            elif act == "process":
                mode[res] = state
            common = dict(Resource=res, State=state, **{"State Type": kind}, **base, process=state,
                          **{"Expected End Time": t1})
            if info in ("ok", "nok"):
                common["process_ok"] = info == "ok"
            key = (res, token, state)
            paused = info in ("interrupted", "handover")
            pair(t0, t1, RESUME if open_run.pop(key, False) else START, PAUSE if paused else END, common)
            if paused:
                open_run[key] = True
            for helper in pools[1:]:  # a worker / tool that the step needed
                if helper in names["resources"]:
                    dep = dict(Resource=helper, State=state, **{"State Type": "Dependency"}, **base,
                               **{"Requesting Item": token, "Dependency": res, "Expected End Time": t1})
                    pair(t0, t1, START, END, dep)
    out = []
    for t, _rank, _n, kw in sorted(rows, key=lambda r: r[:3]):
        row = dict.fromkeys(COLUMNS)
        row["Time"] = t
        row.update(kw)
        out.append(row)
    return out


def _down(reason: str, names: dict) -> tuple[str, str]:
    """Reason of a v2 "down" interval -> (state id, v1 state type)."""
    kinds = {"BreakDownState": "Breakdown", "MaintenanceState": "Maintenance", "NonScheduled": "NonScheduled",
             "ProcessBreakDownState": "ProcessBreakdown"}
    if ":" in reason:
        head, state = reason.split(":", 1)
        return state, {"breakdown": "Breakdown", "maintenance": "Maintenance"}.get(head, "Breakdown")
    if reason in names["kinds"]:
        return reason, kinds.get(names["kinds"][reason], "Breakdown")
    if reason == "off_shift":
        return reason, "NonScheduled"
    if reason in ("blocked", "line_stop"):
        return reason, "Blocked"
    return reason, "Breakdown"


def to_frame(log: list[tuple], psd=None):
    """The event table as a pandas frame (what v1 calls ``df_raw``)."""
    import pandas as pd

    return pd.DataFrame(to_events(log, psd), columns=COLUMNS)
