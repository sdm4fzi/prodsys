"""A variant of a model is a list of changes.

    changes = [{"set": "pools[agv].capacity", "to": 3},
               {"set": "options[cut@saw].duration.mean", "to": 5.2},
               {"set": "rules.sequence[saw]", "to": "spt"},
               {"add": "pools", "row": {"id": "saw2", "at": "saw"}},
               {"remove": "orders[rush1]"}]
    variant = apply(model, changes)
    diff(model, variant) == changes          # what is different, in the same words

So "scenario B is A plus three changes" is data: it can be stored, shown,
discussed, undone, and proposed by a person, an optimiser or an agent.

A path names a place in the model file (``Model.to_dict``).  ``name[key]``
picks a row of a table by its key, or an entry of a mapping:

    pools[id]             options[op@primary pool]      products[type]
    orders[id]            setups[pool:from>to]          sources[product]
    failures[pool:reason] calendars[pool+pool]          places[id]

Rows that share a key are told apart by their order: ``options[cut@saw#2]``.
Nothing here knows the columns: a column an extension adds can be changed
the same way.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .model import Model

# table -> key of a row
KEY = {
    "pools": lambda r: r["id"],
    "options": lambda r: f"{r['op']}@{r['claims'][0][0]}" if r.get("claims") else f"{r['op']}@{r.get('site', '')}",
    "products": lambda r: r["type"],
    "orders": lambda r: r["id"],
    "sources": lambda r: r["product"],
    "stock": lambda r: r["product"],
    "reorders": lambda r: r["product"],
    "setups": lambda r: f"{r['pool']}:{r.get('from') or '*'}>{r.get('to') or '*'}",
    "calendars": lambda r: "+".join(r["pools"]),
    "failures": lambda r: f"{r['pool']}:{r.get('reason', 'breakdown')}",
    "services": lambda r: f"{r['pool']}:{r.get('type', 'service')}",
}
MAPPINGS = ("places", "slots", "out_slots", "regions")  # id -> value: an entry is ``name[id]``
TOP = {f.name for f in dataclasses.fields(Model)}
STEP = re.compile(r"([^.\[\]]+)(?:\[([^\]]*)\])?(?:\.|$)")


class ChangeError(ValueError):
    """A change that does not fit the model; the message names what exists."""


def keys(table: str, rows: list) -> list[str]:
    """The keys of the rows of a table; a repeated key gets #2, #3, ..."""
    seen: dict = {}
    out = []
    for r in rows:
        k = KEY[table](r)
        seen[k] = seen.get(k, 0) + 1
        out.append(k if seen[k] == 1 else f"{k}#{seen[k]}")
    return out


def _steps(path: str) -> list[tuple]:
    out, pos = [], 0
    while pos < len(path):
        m = STEP.match(path, pos)
        if not m:
            raise ChangeError(f"cannot read the path {path!r} at {path[pos:]!r}")
        out.append((m.group(1), m.group(2)))
        pos = m.end()
    return out


def _enter(node, name: str, key, path: str, create: bool = False):
    """One step of a path -> (container, index or key) of the value it names."""
    if not isinstance(node, dict):
        raise ChangeError(f"{path}: {name!r} is not inside a table or a mapping")
    if key is None:
        return node, name
    if name not in node:
        if not create:
            raise ChangeError(f"{path}: the model has no {name!r}")
        node[name] = {}
    inner = node[name]
    if isinstance(inner, list):
        if name not in KEY:
            raise ChangeError(f"{path}: {name!r} is a list without keys; set it as a whole")
        have = keys(name, inner)
        if key not in have:
            raise ChangeError(f"{path}: no row {key!r} in {name}; there are: {', '.join(have[:12]) or 'none'}")
        return inner, have.index(key)
    return inner, key


def _locate(doc: dict, path: str, create: bool = False):
    node, at = doc, None
    steps = _steps(path)
    if not steps or steps[0][0] not in TOP:
        raise ChangeError(f"{path}: a model has no {steps[0][0] if steps else ''!r}; it has: {', '.join(sorted(TOP))}")
    for i, (name, key) in enumerate(steps):
        if at is not None:
            box, k = node, at
            if isinstance(box, dict) and k not in box:
                if not create:
                    raise ChangeError(f"{path}: nothing at {k!r}")
                box[k] = {}
            node = box[k]
        node, at = _enter(node, name, key, path, create)
    return node, at


def apply(model: Model, changes: list[dict]) -> Model:
    """The model with the changes, as a new model.  The original is untouched."""
    doc = model.to_dict()
    for c in changes:
        if "set" in c:
            box, k = _locate(doc, c["set"], create=True)
            box[k] = copy.deepcopy(c["to"])
        elif "unset" in c:  # back to the default of the column
            box, k = _locate(doc, c["unset"])
            if isinstance(box, dict):
                box.pop(k, None)
        elif "add" in c:
            table = c["add"]
            if table not in KEY:
                raise ChangeError(f"add: {table!r} is not a table; tables are: {', '.join(KEY)}")
            doc.setdefault(table, []).append(copy.deepcopy(c["row"]))
        elif "remove" in c:
            box, k = _locate(doc, c["remove"])
            if isinstance(box, dict) and k not in box:
                raise ChangeError(f"{c['remove']}: nothing to remove")
            del box[k]
        else:
            raise ChangeError(f"a change is set / unset / add / remove, not {sorted(c)}")
    return Model.from_dict(doc)


def diff(a: Model, b: Model) -> list[dict]:
    """The changes that turn ``a`` into ``b``."""
    out: list[dict] = []
    _diff(a.to_dict(), b.to_dict(), "", out)
    return out


def _diff(x: dict, y: dict, path: str, out: list, keyed: bool = False) -> None:
    for name in list(x) + [k for k in y if k not in x]:
        here = f"{path}[{name}]" if keyed else f"{path}.{name}" if path else name
        u, v = x.get(name), y.get(name)
        if u == v:
            continue
        if name in KEY and not path:  # a table: row by row, by key
            ku, kv = keys(name, u or []), keys(name, v or [])
            rows_u, rows_v = dict(zip(ku, u or [])), dict(zip(kv, v or []))
            for k in ku:
                if k not in rows_v:
                    out.append({"remove": f"{name}[{k}]"})
                elif rows_u[k] != rows_v[k]:
                    _diff(rows_u[k], rows_v[k], f"{name}[{k}]", out)
            out.extend({"add": name, "row": rows_v[k]} for k in kv if k not in rows_u)
        elif isinstance(u, dict) and isinstance(v, dict):
            _diff(u, v, here, out, keyed=(not path and name in MAPPINGS) or path == "rules")
        elif name not in y:
            out.append({"remove": here} if keyed else {"unset": here, "was": u})
        else:
            out.append({"set": here, "to": v, **({"was": u} if name in x else {})})


def describe(change: dict) -> str:
    """One change as one line."""
    if "set" in change:
        was = f" (was {json.dumps(change['was'])})" if "was" in change else ""
        return f"{change['set']} = {json.dumps(change['to'])}{was}"
    if "unset" in change:
        return f"{change['unset']} back to its default"
    if "add" in change:
        table = change["add"]
        return f"new row in {table}: {KEY[table](change['row'])}"
    return f"without {change['remove']}"


@dataclass
class Scenario:
    """A named variant: a base model plus changes."""

    name: str
    changes: list = field(default_factory=list)
    base: str = ""  # file of the base model, when the scenario is stored on its own
    note: str = ""  # why: the idea behind the variant

    def model(self, base: Model | None = None) -> Model:
        return apply(base if base is not None else Model.read(self.base), self.changes)

    def to_dict(self) -> dict:
        return {k: v for k, v in (("name", self.name), ("base", self.base), ("note", self.note),
                                  ("changes", self.changes)) if v}

    def write(self, path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=1))

    @classmethod
    def read(cls, path) -> "Scenario":
        return cls(**json.loads(Path(path).read_text()))
