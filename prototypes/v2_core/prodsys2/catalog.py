"""What can a model say?  The vocabulary, as data.

    catalog()   every table with its columns, every rule with its parameters,
                every extension with its settings, every activity of the log,
                every check - each with one sentence
    schema()    the model file as JSON Schema

    python -m prodsys2.catalog        writes schema/model.schema.json and schema/catalog.json

Nothing here is written by hand: the columns and their sentences are read
from the tables (the comment behind a column is its documentation), the
rules from the registries, the rest from the manifests of the extensions.
A person, a form generator or an agent reads this instead of the code.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import re
from pathlib import Path

from . import model as M
from .extensions import HOOKS, REGISTRY
from .rules import DEFAULT, KEYED_BY, families, parameters
from .runtime import ACTIVITIES, LOG_COLUMNS
from .tables import NAMED, NAMED_ROWS, Option, Pool, Setup
from .time import DISTRIBUTIONS, Time

TABLES = {"pools": Pool, "options": Option, "products": M.Product, "sources": M.Source, "orders": M.Order,
          "stock": M.Stock, "reorders": M.Reorder, "calendars": M.Calendar, "failures": M.Failure,
          "services": M.Service}
PARTS = {"Time": Time, "Setup": Setup}
FIELD = re.compile(r"^\s+(\w+):[^#]*?(?:#\s*(.*))?$")
JSON_TYPE = {"str": "string", "int": "integer", "float": "number", "bool": "boolean", "tuple": "array",
             "list": "array", "dict": "object"}
# What a column is to a planner or an agent.  "fact": how the plant is - changing it means rebuilding
# the plant or correcting the model.  "decision": what planning and control may choose.  "assumption":
# what is estimated or measured and may be wrong (times, shares, failures).  Everything not listed is a fact.
ROLES = {
    "decision": (
        "pools.capacity", "pools.departs", "options.batch", "options.transfer", "options.pull",
        "products.qty", "products.priority", "sources.limit",
        "orders.release", "orders.qty", "orders.priority", "orders.due", "orders.window",
        "stock.qty", "stock.tokens", "reorders.point", "reorders.qty", "calendars.on", "calendars.units",
        "services.pieces", "services.minutes", "services.priority"),
    "assumption": (
        "pools.speed", "pools.reaction", "pools.headway", "options.duration", "options.phases", "options.scrap",
        "options.branch", "options.takt", "setup.duration", "sources.every", "failures.ttf", "failures.ttr",
        "failures.units", "time.mean", "time.piece", "time.dist", "time.sd", "time.cv", "time.samples"),
}
ROLE = {column: role for role, columns_ in ROLES.items() for column in columns_}
MODEL_ROLES = {"rules": "decision", "ext": "fact", "distances": "assumption", "goal": "goal"}

CHANGES = ("a variant of a model is a list of changes: {'set': path, 'to': value}, {'unset': path}, "
           "{'add': table, 'row': {...}}, {'remove': path}; a path is table[key].column, "
           "e.g. pools[agv].capacity, options[cut@saw].duration.mean, rules.sequence[saw]")


def columns(cls) -> dict:
    """Column -> {"type", "default", "doc"} of a table, read from its source."""
    docs, pending = {}, []
    for line in inspect.getsource(cls).splitlines():
        text = line.strip()
        if text.startswith("# -- state"):
            break
        if text.startswith("#"):
            pending.append(text.lstrip("# "))
            continue
        m = FIELD.match(line)
        if m and not text.startswith(("def ", "return", '"""', "class ")):
            docs[m.group(1)] = m.group(2) or " ".join(pending)
        pending = []
    out = {}
    for f in dataclasses.fields(cls):
        if not f.init:
            continue  # state of a run, not a column
        default = (f.default if f.default is not dataclasses.MISSING
                   else f.default_factory() if f.default_factory is not dataclasses.MISSING else None)
        col = {"type": str(f.type), "doc": docs.get(f.name, "")}
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
            col["required"] = True
        elif default is None or isinstance(default, (str, int, float, bool)):
            col["default"] = default
        out[f.name] = col
    return out


def owner_of_columns() -> dict:
    """(table class name, column) -> the extension that reads it."""
    return {(table, col): ext.name for ext in REGISTRY for table, cols in ext.columns.items() for col in cols}


def catalog() -> dict:
    owned = owner_of_columns()
    tables = {}
    for name, cls in {**TABLES, **{k.lower(): v for k, v in PARTS.items()}}.items():
        cols = columns(cls)
        for col, entry in cols.items():
            entry["role"] = ROLE.get(f"{name}.{col}", "fact")
            fields = NAMED.get(f"{cls.__name__}.{col}") or NAMED_ROWS.get(f"{cls.__name__}.{col}")
            if fields:
                entry["fields"] = list(fields)
                entry["type"] = "named values" if f"{cls.__name__}.{col}" in NAMED else "list of named values"
            if (cls.__name__, col) in owned:
                entry["extension"] = owned[(cls.__name__, col)]
        tables[name] = {"doc": _first(cls.__doc__), "columns": cols}
    rules = {}
    for family, known in families().items():
        owner = next((e.name for e in REGISTRY if family in e.rules), None)
        rules[family] = {
            "per": KEYED_BY.get(family, "pool") or "model",
            "default": DEFAULT.get(family) or next(iter(known)),
            **({"extension": owner} if owner else {}),
            "rules": {n: {"doc": _first(fn.__doc__), **({"parameters": parameters(fn)} if parameters(fn) else {}),
                          **({"kept": True} if getattr(fn, "key", None) else {})}  # the queue is kept in this order
                      for n, fn in known.items()},
        }
    from .decisions import DECISIONS
    from .goal import PARTS as GOAL
    from .validate import CHECKS

    return {
        "schema": M.SCHEMA,
        "goal": {part: dict(keys) if isinstance(keys, dict) else keys for part, keys in GOAL.items()},
        "roles": {"fact": "how the plant is", "decision": "what planning and control may choose",
                  "goal": "what is good: the costs and targets a log is measured by",
                  "assumption": "estimated or measured, may be wrong"},
        "model": {f.name: _model_doc(f.name) for f in dataclasses.fields(M.Model)},
        "tables": tables,
        "distributions": list(DISTRIBUTIONS),
        "rules": rules,
        "decisions": {name: {**d, "families": list(d["families"]), "columns": list(d["columns"])}
                      for name, d in DECISIONS.items()},
        "extensions": {e.name: {"about": e.about, "columns": {t: list(c) for t, c in e.columns.items()},
                                "settings": dict(e.settings), "activities": dict(e.activities),
                                "rules": sorted(e.rules),
                                "hooks": [h for h in HOOKS if getattr(e, h) is not getattr(e.__mro__[-2], h)]}
                       for e in REGISTRY},
        "log": {"columns": list(LOG_COLUMNS),
                "activities": {**ACTIVITIES, **{a: f"{d} ({e.name})" for e in REGISTRY
                                                for a, d in e.activities.items() if a not in ACTIVITIES}}},
        "checks": {fn.__name__: _first(fn.__doc__) for fn in CHECKS},
        "changes": CHANGES,
    }


def _first(doc) -> str:
    return " ".join((doc or "").strip().split("\n\n")[0].split())


def _model_doc(name: str) -> str:
    for line in inspect.getsource(M.Model).splitlines():
        m = FIELD.match(line)
        if m and m.group(1) == name:
            return m.group(2) or ""
    return ""


# -- JSON Schema ---------------------------------------------------------------------------
def _type(annotation: str) -> dict:
    a = annotation.replace("Optional[", "").rstrip("]") if annotation.startswith("Optional[") else annotation
    if a == "Time":
        out = {"anyOf": [{"type": "number"}, {"$ref": "#/$defs/time"}]}
    elif a in JSON_TYPE:
        out = {"type": JSON_TYPE[a]}
    else:
        out = {}
    if annotation.startswith("Optional[") and "type" in out:
        out = {"type": [out["type"], "null"]}
    return out


def _row(cls, extra: dict | None = None) -> dict:
    props, required = {}, []
    table = next((t for t, c in {**TABLES, "time": Time, "setup": Setup}.items() if c is cls), "")
    for name, col in columns(cls).items():
        key = f"{cls.__name__}.{name}"
        fields = NAMED.get(key) or NAMED_ROWS.get(key)
        if fields:
            one = {"type": "object", "additionalProperties": False,
                   "properties": {k: (_type("Time") if k == "duration" else {}) for k in fields},
                   "required": [k for k, default in fields.items() if default is None]}
            shape = one if key in NAMED else {"type": "array", "items": one}
        else:
            shape = _type(col["type"])
        props[name] = {**shape, **({"description": col["doc"]} if col["doc"] else {}),
                       "x-role": ROLE.get(f"{table}.{name}", "fact")}
        if name == "dist":
            props[name]["enum"] = list(DISTRIBUTIONS)
        if col.get("required"):
            required.append(name)
    props.update(extra or {})
    return {"type": "object", "description": _first(cls.__doc__), "properties": props,
            **({"required": required} if required else {}), "additionalProperties": False}


def _rule(known: dict) -> dict:
    with_params = [{"type": "object", "description": _first(fn.__doc__),
                    "properties": {"rule": {"const": n}, **{p: {} for p in parameters(fn)}},
                    "required": ["rule"], "additionalProperties": False} for n, fn in known.items()]
    return {"anyOf": [{"enum": list(known)}, *with_params]}


def schema() -> dict:
    """The model file (``Model.to_dict``) as JSON Schema."""
    cat = catalog()
    place = {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}
    props: dict = {name: {"type": "array", "items": {"$ref": f"#/$defs/{name}"}} for name in TABLES}
    rules = {}
    for family, known in families().items():
        one = _rule(known)
        per = cat["rules"][family]["per"]
        rules[family] = {"description": f"one rule, or a rule per {per} ('*' = all others); "
                                        f"default: {cat['rules'][family]['default']}",
                         "anyOf": [one, {"type": "object", "additionalProperties": one}]}
    props.update({
        "schema": {"const": M.SCHEMA},
        "places": {"type": "object", "additionalProperties": place, "description": cat["model"]["places"]},
        "setups": {"type": "array", "items": {"$ref": "#/$defs/setup"}},
        "slots": {"type": "object", "additionalProperties": {"type": "string"}, "description": cat["model"]["slots"]},
        "out_slots": {"type": "object", "additionalProperties": {"type": "string"},
                      "description": cat["model"]["out_slots"]},
        "links": {"type": "array", "items": {"type": "array", "items": {"type": "string"}},
                  "description": cat["model"]["links"]},
        "regions": {"type": "object", "description": cat["model"]["regions"]},
        "distances": {"type": "array", "description": "[place, place, distance]: " + cat["model"]["distances"]},
        "metric": {"enum": ["", "manhattan", "euclidean"], "description": cat["model"]["metric"]},
        "rules": {"type": "object", "properties": rules, "additionalProperties": False, "x-role": "decision"},
        "goal": {"type": "object", "additionalProperties": False, "x-role": "goal", "description": cat["model"]["goal"],
                 "properties": {
                     "horizon": {"type": "number", "description": cat["goal"]["horizon"]},
                     **{part: {"type": "object", "additionalProperties": False, "properties": {
                         key: ({"type": "object", "additionalProperties": {"type": "number"}, "description": doc}
                               if "->" in doc else {"type": "number", "description": doc})
                         for key, doc in cat["goal"][part].items()}} for part in ("cost", "targets")}}},
        "ext": {"type": "object", "additionalProperties": False, "properties": {
            e.name: {"type": "object", "description": e.about, "additionalProperties": False,
                     "properties": {k: {"description": d} for k, d in e.settings.items()}}
            for e in REGISTRY if e.settings}},
        "handover": {"type": "array", "items": {"type": "string"}},
        "name": {"type": "string"},
        "time_unit": {"type": "string"},
    })
    defs = {name: _row(cls) for name, cls in TABLES.items()}
    defs["time"] = _row(Time)
    defs["setup"] = _row(Setup, {"pool": {"type": "string"}, "from": {"type": ["string", "null"]},
                                 "to": {"type": ["string", "null"]}})
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": "prodsys2 model",
            "type": "object", "properties": props, "required": ["pools", "options", "places"],
            "additionalProperties": False, "$defs": defs}


def conforms(value, sch: dict, root: dict | None = None, path: str = "") -> list[str]:
    """What of ``value`` does not fit the schema (the subset of JSON Schema used here)."""
    root = root or sch
    if "$ref" in sch:
        return conforms(value, root["$defs"][sch["$ref"].rsplit("/", 1)[1]], root, path)
    if "anyOf" in sch:
        tries = [conforms(value, s, root, path) for s in sch["anyOf"]]
        if any(not t for t in tries):
            return []
        return max(tries, key=lambda t: max(len(e.split(":")[0]) for e in t))  # the try that got furthest
    if "const" in sch:
        return [] if value == sch["const"] else [f"{path}: expected {sch['const']!r}"]
    if "enum" in sch:
        return [] if value in sch["enum"] else [f"{path}: {value!r} is not one of {sch['enum']}"]
    kinds = sch.get("type")
    if kinds:
        ok = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list,
              "object": dict, "null": type(None)}
        if not any(isinstance(value, ok[k]) and not (k in ("integer", "number") and isinstance(value, bool))
                   for k in ([kinds] if isinstance(kinds, str) else kinds)):
            return [f"{path}: expected {kinds}, not {type(value).__name__}"]
    out = []
    if isinstance(value, dict):
        props = sch.get("properties", {})
        for k, v in value.items():
            if k in props:
                out += conforms(v, props[k], root, f"{path}.{k}" if path else k)
            elif sch.get("additionalProperties") is False:
                out.append(f"{path or 'model'}: unknown key {k!r}")
            elif isinstance(sch.get("additionalProperties"), dict):
                out += conforms(v, sch["additionalProperties"], root, f"{path}[{k}]")
        out += [f"{path or 'model'}: {k!r} is missing" for k in sch.get("required", ()) if k not in value]
    elif isinstance(value, list) and "items" in sch:
        for i, v in enumerate(value):
            out += conforms(v, sch["items"], root, f"{path}[{i}]")
    return out


def write(folder=None) -> list[Path]:
    folder = Path(folder) if folder else Path(__file__).resolve().parents[1] / "schema"
    folder.mkdir(exist_ok=True)
    files = {"model.schema.json": schema(), "catalog.json": catalog()}
    for name, content in files.items():
        (folder / name).write_text(json.dumps(content, indent=1, default=str) + "\n")
    return [folder / name for name in files]


if __name__ == "__main__":
    for path in write():
        print(path)
