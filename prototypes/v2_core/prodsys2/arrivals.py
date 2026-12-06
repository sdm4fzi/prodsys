"""Where tokens come from: planned releases, sources, service by use.

An order that is there enters the plant at once - or, where the model has
rules for it, in several lots ("lot") and only when release control lets it
in ("release"); until then it waits in the backlog.

Part of ``Sim`` (mixin).  Uses from the kernel: ``after``, ``dur``,
``advance``, ``need``, ``seize``, ``log``, ``triggers``, ``policy``.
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
        lot = self.policy.rule("lot", token.type)
        sizes = lot(token, self) if lot else None
        if not sizes or len(sizes) < 2:
            self.admit(token)
            return
        if abs(sum(sizes) - token.qty) > 1e-9:
            raise ValueError(f"the lot rule of {token.type!r} makes {sum(sizes):g} pieces of {token.id}, which has {token.qty:g}")
        self.open += len(sizes) - 1  # the order runs through the plant in several lots
        for k, qty in enumerate(sizes):
            self.admit(token.lot(f"{token.id}.{k + 1}", qty))

    def admit(self, token: Token, waited: bool = False) -> None:
        """The token enters the plant, or waits in the backlog until release control lets it in."""
        admit = self.policy.rule("release", token.type)
        answer = admit(token, self) if admit else True
        row = (self.t, self.t, "release", "", token.at, token.id, token.type, token.order, (), token.qty, "")
        if answer is not True:  # release control: it waits in the backlog
            if not waited:
                self.backlog.append(token)
                self.log.append(row[:2] + ("backlog",) + row[3:])
            if answer is not False and answer not in self.admit_at:  # a time: asked again then
                self.admit_at.add(answer)
                self.after(answer - self.t, self.readmit, answer)
            return
        if waited:
            self.backlog.remove(token)
        self.log.append(row)
        self.advance(token)

    def readmit(self, at: float | None = None) -> None:
        """Ask release control again for everything in the backlog, in the order it came."""
        self.admit_at.discard(at)
        for token in list(self.backlog):
            self.admit(token, True)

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

    def store(self, token: Token) -> None:
        """Initial state: a finished token that lies in stock when the run begins."""
        self.place(token)
        self.stock[token.type].append(token)
        self.opening[token.type] += token.qty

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
