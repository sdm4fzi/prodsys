"""Everything planning and control may choose, as one list.

A model has facts (how the plant is), assumptions (what is estimated) and
decisions.  The decisions are spread over rule families and columns; here
they are named once, each with where it is said:

    DECISIONS          decision -> what it is, its rule families, its columns, whether a plan can give it
    space(model)       the concrete choices of one model, each with the path a change uses:
                       {"decision": "sequence", "path": "rules.sequence[saw]", "now": "edd",
                        "choices": ["edd", "fifo", ...]}

Every decision can come from three places: a rule (data in the model file),
a plan (a log that ``Replay`` follows: release times, the row and the order
at every pool) or code (a ``Policy``, e.g. an agent that is asked each time).
What ``space`` returns is what a planner, an optimiser or an agent may
change; ``scenario.apply(model, [{"set": path, "to": value}])`` changes it.
"""

from __future__ import annotations

from .catalog import ROLES, TABLES, columns
from .extensions import REGISTRY
from .rules import DEFAULT, KEYED_BY, families, is_spec
from .scenario import keys

DECISIONS = {
    "release": {
        "about": "when an order enters the plant: at its date, by a WIP limit, by the load of the bottleneck, "
                 "a lead time before it is due",
        "families": ("release",), "columns": ("orders.release", "sources.limit"), "plan": True},
    "lot": {
        "about": "in how many pieces an order runs: lots at release, transfer lots between two steps",
        "families": ("lot",), "columns": ("orders.qty", "products.qty", "options.transfer"), "plan": False,
        "open": "lots are not merged again"},
    "route": {
        "about": "which row does an op when several can: the machine, the variant, the alternative plan; "
                 "bound at release of the step or late, when a pool gets free (pull)",
        "families": ("route",), "columns": ("options.pull",), "plan": True},
    "sequence": {
        "about": "what a pool takes next - by that also when it changes over (same_mode, weighted.setup) and "
                 "when maintenance goes first (priority of the service token)",
        "families": ("sequence",),
        "columns": ("orders.priority", "orders.due", "products.priority", "services.priority"), "plan": True},
    "preempt": {
        "about": "whether urgent work interrupts running work",
        "families": ("preempt",), "columns": (), "plan": False},
    "helper": {
        "about": "which pool of a claim group helps: the nearest worker, the least used tool",
        "families": ("helper",), "columns": (), "plan": True},
    "batch": {
        "about": "which tokens are worked together and how long a pool waits for more",
        "families": (), "columns": ("options.batch",), "plan": False},
    "tour": {
        "about": "what a mover takes along, when it leaves and in which order it stops",
        "families": ("bundle", "depart", "stops"), "columns": ("pools.departs", "orders.window"), "plan": False,
        "open": "which of several movers is asked first is code (Policy.movers)"},
    "capacity": {
        "about": "how much of a pool there is, and when: units, shifts, the size of the night crew",
        "families": (), "columns": ("pools.capacity", "calendars.on", "calendars.units"), "plan": False,
        "open": "overtime as a rule (work on when the backlog is high)"},
    "maintenance": {
        "about": "after how much use a pool is serviced",
        "families": (), "columns": ("services.pieces", "services.minutes"), "plan": False},
    "stock": {
        "about": "what lies in stock at the start, and at which level how much is ordered",
        "families": (), "columns": ("stock.qty", "stock.tokens", "reorders.point", "reorders.qty"), "plan": False},
}


def of(family_or_column: str) -> str:
    """The decision a rule family or a column belongs to."""
    return next(name for name, d in DECISIONS.items() if family_or_column in d["families"] + d["columns"])


def space(model) -> list[dict]:
    """The choices of a model: every rule that is asked and every decision column of every row."""
    from .validate import Context

    doc, c, known, out = model.to_dict(), Context(model), families(), []
    primaries = list(dict.fromkeys(o.claims[0][0] for o in model.options if o.claims))
    several = {op for op, rows in c.rows.items() if len(rows) > 1}
    for name, d in DECISIONS.items():
        for family in d["families"]:
            value, per = model.rules.get(family), KEYED_BY.get(family, "pool")
            default = DEFAULT.get(family) or next(iter(known[family]))
            entry = {"decision": name, "choices": sorted(known[family])}
            if per == "" or is_spec(value):  # one rule for the whole model
                out.append({**entry, "path": f"rules.{family}", "now": value or default})
                continue
            owner = next((e for e in REGISTRY if family in e.rules), None)
            if per == "token type":
                asked = [t for t, p in model.products.items()
                         if family != "route" or several & set(p.route or p.graph or ())]
            elif owner is not None:  # the pools the extension of this family acts on
                asked = sorted(pid for kind, pid in owner.touches(c) if kind == "pool")
            else:
                asked = primaries
            for key in asked:
                now = (value or {}).get(key, (value or {}).get("*", default))
                out.append({**entry, "path": f"rules.{family}[{key}]", "now": now})
        for column in d["columns"]:
            table, col = column.split(".")
            rows = doc.get(table, [])
            about = columns(TABLES[table])[col]
            for key, row in zip(keys(table, rows), rows):
                if table == "options" and (not row.get("claims") or c.is_move(row["op"])):
                    continue  # a row without a pool, a transport: nothing to choose there
                if column == "pools.departs" and not row.get("speed"):
                    continue  # only a mover has a timetable
                out.append({"decision": name, "path": f"{table}[{key}].{col}", "now": row.get(col, about.get("default")),
                            "type": about.get("type", "")})
    return out


def unassigned() -> list[str]:
    """Rule families and decision columns that belong to no decision: must be empty."""
    named = {x for d in DECISIONS.values() for x in d["families"] + d["columns"]}
    return sorted((set(families()) | set(ROLES["decision"])) - named)
