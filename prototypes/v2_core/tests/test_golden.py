"""The example scenarios print exactly what they printed before a change.

A difference is not always a bug: if behaviour changes on purpose, look at
the diff and refresh the file (python -m examples.scenarios > tests/golden/scenarios.txt).
"""

import contextlib
import importlib
import io
import sys
from pathlib import Path

import pytest

GOLDEN = Path(__file__).parent / "golden"


@pytest.mark.parametrize("name", ["scenarios", "scenarios2", "stages"])
def test_examples_print_the_same(name, monkeypatch):
    module = importlib.import_module(f"examples.{name}")
    monkeypatch.setattr(sys, "argv", [name])
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        module.main()
    want = (GOLDEN / f"{name}.txt").read_text()
    assert out.getvalue() == want


def test_the_challenge_probes_run_and_say_what_is_open():
    """examples/challenge.py is the list of what the core cannot do yet: a probe
    that starts to work shows up here and moves into a test of its own."""
    from examples import challenge

    verdicts = {p.__name__: p()[0] for p in challenge.PROBES if p is not challenge.long_queue}
    assert verdicts == {"rush_order": "missing", "queue_time_limit": "missing", "worker_speed": "detour",
                        "alternative_plans": "detour", "traffic": "works", "batch_time_by_content": "missing"}
