"""A duration as data."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

DISTRIBUTIONS = ("const", "normal", "lognormal", "exponential", "uniform", "triangular", "empirical")


@dataclass(frozen=True, slots=True)
class Time:
    """``mean`` per run plus ``piece`` per piece of the token.

    The same row serves both kinds of run: ``expected`` for a deterministic
    one, ``draw`` for a stochastic one."""

    mean: float = 0.0  # per run, whatever the quantity
    piece: float = 0.0  # per piece (per cycle when ``batch`` pieces are made at once)
    dist: str = "const"  # one of DISTRIBUTIONS
    sd: float = 0.0  # spread of the whole duration (uniform / triangular: half width)
    cv: float = 0.0  # spread relative to the expected value, used when sd is 0
    samples: tuple = ()  # empirical: observed durations, drawn at random
    batch: int = 0  # pieces per cycle (cavities of a mould)

    def expected(self, n: float = 1) -> float:
        if self.samples:
            return sum(self.samples) / len(self.samples)
        return self.mean + self.piece * (math.ceil(n / self.batch) if self.batch else n)

    def draw(self, rng: random.Random, n: float = 1) -> float:
        m, dist = self.expected(n), self.dist
        if dist == "const":
            return m
        if dist == "empirical":
            return rng.choice(self.samples)
        sd = self.sd or self.cv * m
        if dist == "normal":
            return max(0.0, rng.gauss(m, sd))
        if dist == "exponential":
            return rng.expovariate(1.0 / m) if m > 0 else 0.0
        if dist == "uniform":
            return rng.uniform(m - sd, m + sd)
        if dist == "triangular":
            return rng.triangular(m - sd, m + sd, m)
        if dist == "lognormal":
            s2 = math.log(1.0 + (sd / m) ** 2)
            return rng.lognormvariate(math.log(m) - s2 / 2, math.sqrt(s2))
        raise ValueError(f"unknown distribution {dist!r}")
