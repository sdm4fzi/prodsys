"""Extensions: everything that is more than the rule.

An extension is one file.  It says what it adds (its manifest) and answers
the questions of the kernel it has an answer to (its hooks).  The kernel
calls only the hooks an extension overrides and knows none of them by name.

The manifest - read by the validator, the catalog and the tests:

  name        the word it is switched on with
  about       one sentence
  columns     {"Option": ("batch",)}: columns of the tables only it reads
  settings    {"edges": "..."}: keys of ``Model.ext[name]`` it understands
  activities  {"late": "..."}: activities / reasons it writes to the log
  rules       {"bundle": {...}}: rule families it owns (see rules.py); the first
              rule of a family is its default, ``self.rule(family, pool)`` asks
  check(c)    its findings on a model
  why(...)    in words, why ``may_start`` holds a demand back (for explain.py)

The hooks - three kinds, eight in all, and this list is closed:

  flow        may_start(d, opt, primary)        may this demand start on the pool now?  HOLD: the
                                                pool waits; WAIT: only this demand waits
              late_slot(d, opt, primary)        True: the slot at the target of this move is not
                                                claimed at the start, the extension does it
              started(d, opt, primary, picked)  the demand has started; True: the extension runs it
              phase_done(d, activity)           a phase has ended; True: the extension goes on
              move_done(d)                      the token of a move is at the end of its way;
                                                True: the extension lands it
  providers   duration(d, activity, pools, minutes)
                                                how long does this phase take?  None: as planned
              path(pool, a, b)                  how does this mover get from a to b?  Legs
                                                [(place, minutes, pool to hold or None), ...];
                                                None: straight, by the distance
  tap         happened(row)                     a row was written to the log

Two extensions on the same pool or the same row are a combination.  A
combination is tested (``TESTED`` names the test) or the validator refuses
the model: nothing runs "probably".

An extension is on when a row uses one of its columns or the model has
settings for it.  A new one: write the file, ``register`` the class.
Nothing else changes - no table, no kernel, no validator.
"""

from __future__ import annotations

from typing import Optional

FLOW = ("may_start", "late_slot", "started", "phase_done", "move_done")
PROVIDERS = ("duration", "path")
TAP = ("happened",)
HOOKS = FLOW + PROVIDERS + TAP


class Extension:
    name = ""
    about = ""
    columns: dict = {}
    settings: dict = {}
    activities: dict = {}
    rules: dict = {}

    def __init__(self) -> None:
        self.sim = None
        self.config: dict = {}

    @classmethod
    def wanted(cls, pools, options, settings=None) -> bool:
        """Does this model use the extension?"""
        if settings:
            return True
        rows = {"Pool": pools, "Option": options}
        return any(getattr(r, col, None) for table, cols in cls.columns.items()
                   for r in rows.get(table, ()) for col in cols)

    @classmethod
    def touches(cls, c) -> set:
        """The pools and rows of the model ``c.m`` this extension acts on: {("pool", id), ("row", name)}."""
        rows = {"Pool": [("pool", p.id, p) for p in c.m.pools], "Option": [("row", c.name(o), o) for o in c.m.options]}
        return {(kind, name) for table, cols in cls.columns.items() for kind, name, r in rows.get(table, ())
                if any(getattr(r, col, None) for col in cols)}

    @classmethod
    def check(cls, c) -> None:
        """Findings on the model ``c.m`` (``c.error(where, text)``, ``c.warn``)."""

    def attach(self, sim) -> None:
        self.sim = sim
        self.config = sim.settings.get(self.name, {})

    def why(self, d, opt, primary) -> Optional[str]:
        """Why this demand may not start on the pool right now, in words; None: it may."""
        return None

    def rule(self, family: str, key=None):
        """The rule of one of the extension's families for a key (a pool):
        what the policy says, else the first rule of the family."""
        return self.sim.policy.rule(family, key) or next(iter(type(self).rules[family].values()))

    # -- flow --
    def may_start(self, d, opt, primary):
        return None

    def late_slot(self, d, opt, primary) -> bool:
        return False

    def started(self, d, opt, primary, picked) -> bool:
        return False

    def phase_done(self, d, activity) -> bool:
        return False

    def move_done(self, d) -> bool:
        return False

    # -- providers --
    def duration(self, d, activity, pools, minutes):
        return None

    def path(self, pool, a, b):
        return None

    # -- tap --
    def happened(self, row) -> None:
        pass


REGISTRY: list[type] = []  # in the order their hooks are asked

# combinations of two extensions on one pool or one row that are proven: pair -> the test that proves it
TESTED = {
    frozenset(("paths", "tour")): "test_seams.py::test_a_tour_drives_along_the_aisles",
}


def untested(c) -> list[tuple]:
    """(kind, name, extension, extension) for every pool / row of a model two extensions act on untested."""
    seen: dict = {}
    for ext in REGISTRY:
        for where in sorted(ext.touches(c)):
            seen.setdefault(where, []).append(ext.name)
    return [(kind, name, a, b) for (kind, name), names in seen.items()
            for i, a in enumerate(names) for b in names[i + 1:] if frozenset((a, b)) not in TESTED]


def register(cls: type) -> type:
    """Make an extension known.  Usable as a decorator."""
    if not cls.name:
        raise ValueError(f"{cls.__name__} has no name")
    if any(e.name == cls.name for e in REGISTRY if e is not cls):
        raise ValueError(f"an extension named {cls.name!r} is already registered")
    if cls not in REGISTRY:
        REGISTRY.append(cls)
    return cls


def unregister(cls: type) -> None:
    if cls in REGISTRY:
        REGISTRY.remove(cls)


def needed(pools, options, settings=None) -> list:
    """The extensions a model switches on, with its columns or its settings."""
    pools, options, settings = list(pools), list(options), settings or {}
    return [ext() for ext in REGISTRY if ext.wanted(pools, options, settings.get(ext.name))]


def families() -> dict:
    """Rule families the extensions own: family -> {name: function}."""
    out: dict = {}
    for ext in REGISTRY:
        out.update(ext.rules)
    return out


from . import conveyor, takt, tour, batch, paths  # noqa: E402,F401  the built-in ones register themselves
