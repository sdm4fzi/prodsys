"""Where tokens come from: planned releases, sources, service by use.

Part of ``Sim`` (mixin).  Uses from the kernel: ``after``, ``dur``,
``advance``, ``need``, ``seize``, ``log``, ``triggers``.
"""

from __future__ import annotations

from typing import Callable

from .runtime import Count
from .tables import Pool, Token
from .time import Time


class Arrivals:
    def release(self, token: Token, counted: bool = False) -> None:
        if not counted:
            self.open += 1
        self.log.append((self.t, self.t, "release", "", token.at, token.id, token.type,
                         token.order, (), token.qty, ""))
        self.advance(token)

    def release_at(self, t: float, token: Token) -> None:
        """Planned release (order date, delivery date of a supplier part)."""
        self.open += 1  # expected: the run does not end before it is there
        self.after(t - self.t, self.release, token, True)

    def place(self, token: Token) -> None:
        """Initial state: a token that already occupies its place (WIP at start)."""
        if token.at in self.slots:
            token.slot = self.pools[self.slots[token.at]]
            token.slot_n = self.need(token.slot, token)
            self.seize(token.slot, token.slot_n)

    def source(self, interarrival: Time, make: Callable[[int], Token]) -> None:
        """Release ``make(k)`` again and again, ``interarrival`` apart."""
        counter = Count()

        def arrive() -> None:
            self.release(make(next(counter)))
            self.after(self.dur(interarrival), arrive)

        self.after(self.dur(interarrival), arrive)

    def every(self, pool_id: str, pieces: float, make: Callable[[int], Token], minutes: float = 0.0) -> None:
        """Release a service token (maintenance, charging) each time the pool
        has worked ``pieces`` pieces or ``minutes`` minutes."""
        done = [0]

        def check(pool: Pool) -> None:
            while (pool.worked >= (done[0] + 1) * minutes if minutes else pool.uses >= (done[0] + 1) * pieces):
                done[0] += 1
                self.release(make(done[0]))

        self.triggers[pool_id] = check
