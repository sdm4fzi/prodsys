"""Tests run from prototypes/v2_core:  ../../.venv/bin/python -m pytest tests -q"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from prodsys2 import Sim, Token  # noqa: E402
from prodsys2.audit import audit  # noqa: E402

PLACES = {"in": (0, 0), "a": (10, 0), "b": (20, 0), "c": (30, 0), "out": (40, 0)}


def rows(sim, activity=None, token=None, op=None):
    """Log rows as dicts, filtered."""
    cols = ("t0", "t1", "activity", "op", "site", "token", "type", "order", "pools", "qty", "info")
    out = [dict(zip(cols, r)) for r in sim.log]
    return [r for r in out if (activity is None or r["activity"] == activity)
            and (token is None or r["token"] == token) and (op is None or r["op"] == op)]


@pytest.fixture(autouse=True)
def every_log_is_audited(monkeypatch):
    """Whatever a test is about: no simulation it builds may break the invariants of a log."""
    built, init = [], Sim.__init__

    def remember(self, *args, **kw):
        init(self, *args, **kw)
        built.append(self)

    monkeypatch.setattr(Sim, "__init__", remember)
    yield
    for sim in built:
        found = audit(sim)
        assert not found, "the log breaks an invariant:\n  " + "\n  ".join(found[:5])


@pytest.fixture
def build():
    """build(pools, options, tokens=[...], **sim_args) -> Sim with the tokens released at t = 0."""

    def _build(pools, options, tokens=(), places=None, **kw):
        kw.setdefault("deterministic", True)
        sim = Sim(pools, options, places or PLACES, **kw)
        for t in tokens:
            sim.release(t)
        return sim

    return _build


def tok(i, route, at="a", typ="p", **kw):
    return Token(f"{typ}{i}", typ, at, list(route), **kw)
