"""Quantities and material: what a token stands for and what an op consumes.

  consumes   tokens (or pieces) of other types are reserved, staged at the
             site and become children of the token
  transfer   a lot leaves the machine in transfer lots
  scrap      pieces are lost in an op
  produces   an op makes tokens of other types; with ``split`` what a token
             contains goes on alone
  reorder    stock that falls to its reorder point releases a new token

Part of ``Sim`` (mixin).  Uses from the kernel: ``move``, ``free``,
``need``, ``release``, ``log``, ``stock``, ``stock_waiters``.
"""

from __future__ import annotations

from typing import Callable, Optional

from .runtime import Demand
from .tables import Option, Pool, Token


class Material:
    # -- consumed material ---------------------------------------------------------
    def stage(self, d: Demand, opt: Option, primary: Optional[Pool], key, retry: Callable) -> bool:
        """True when everything the op consumes lies at the site."""
        if not d.material:
            if d.alts and not d.move:  # staging binds a late-bound step to this pool
                for pid in d.alts:
                    if pid != primary.id:
                        self.dequeue(self.pools[pid], d)
                d.alts, d.opt = None, opt
            if not self.reserve(d, key, retry):
                return False
        return d.staged

    def reserve(self, d: Demand, key, retry: Callable) -> bool:
        """Tokens of the consumed types (same order first) are reserved and
        staged at the site BEFORE any pool is seized."""
        token = d.token
        plan = []
        for typ, n, *unit in d.opt.consumes:
            unit = unit[0] if unit else "token"
            have = self.stock[typ]
            mine = [t for t in have if t.order == token.order] or [t for t in have if t.order is None]
            want = n * token.qty if unit == "each" else n
            if (len(mine) if unit == "token" else sum(t.qty for t in mine)) < want:
                self.stock_waiters[typ][key] = retry
                return False
            plan.append((typ, want, unit, mine))
        material = []
        for typ, want, unit, mine in plan:
            if unit == "token":
                take = mine[:want]
            else:
                take = []
                for t in mine:
                    if want <= 0:
                        break
                    take.append(self.part(t, want) if t.qty > want else t)  # a rest stays in stock
                    want -= take[-1].qty
            for t in take:
                if t in self.stock[typ]:
                    self.stock[typ].remove(t)
                self.log.append((self.t, self.t, "consume", d.opt.op, d.site, t.id, t.type, token.order,
                                 (), t.qty, token.id))
            material += take
            self.replenish(typ)
        d.material = material
        left = [len([t for t in material if t.at != d.site])]

        def one_staged() -> None:
            left[0] -= 1
            if left[0] == 0:
                d.staged = True
                retry()

        if left[0] == 0:
            d.staged = True
        for t in material:  # material goes into the token, not into the buffer
            if t.at != d.site:
                self.move(t, d.site, one_staged, slot=False)
        return d.staged

    # -- quantities ------------------------------------------------------------------
    def part(self, token: Token, n: float) -> Token:
        """Take ``n`` pieces out of a token; the rest keeps its place."""
        new = Token(f"{token.id}.{next(self.ids)}", token.type, token.at, [], token.order, qty=n,
                    priority=token.priority, size=token.size)
        token.qty -= n
        self.shrink(token)
        return new

    def shrink(self, token: Token) -> None:
        """The token got smaller: it gives back what its place counts in pieces / area."""
        if token.slot is not None and token.slot.unit:
            keep = self.need(token.slot, token)
            self.free(token.slot, token.slot_n - keep)
            token.slot_n = keep

    def transfer_lot(self, d: Demand) -> Token:
        """The finished pieces of a lot leave as a token of their own."""
        token = d.token
        if d.part is None:
            self.made[token.id + "/"] += 1  # numbered through all ops of the token: no two lots with one name
            d.part = Token(f"{token.id}/{self.made[token.id + '/'] - 1}", token.type, token.at, list(token.route),
                           token.order, qty=d.n, priority=token.priority, size=token.size)
            self.fork_route(token, d.part)
        return d.part

    def scrap(self, d: Demand, token: Token) -> bool:
        """Lose pieces in the op.  True when nothing of the token is left."""
        opt = d.opt
        bad = self.bad(token.qty, opt.scrap, id(opt))
        if not bad:
            return False
        token.qty -= bad
        token.scrap += bad
        self.log.append((self.t, self.t, "scrap", opt.op, d.site, token.id, token.type, token.order,
                         tuple(p.id for p in d.held[:1]), bad, ""))
        self.shrink(token)
        if token.qty <= 0:
            self.drop(token)
            return True
        return False

    def come_out(self, opt: Option, token: Token) -> None:
        """Tokens that come out of the op beside ``token``: the ones it makes (``produces``) and,
        with ``split``, the ones the token contained.  A row each: their pieces are in the plant now."""
        new = []
        for typ, factor, route in opt.produces:
            name = f"{token.id}.{typ}"
            self.made[name] += 1  # an op that is done again (rework) makes another token, not the same one
            new.append(Token(name if self.made[name] == 1 else f"{name}#{self.made[name]}", typ, token.at,
                             list(route), token.order, qty=int(token.qty * factor)))
        if opt.split:
            new, token.children = new + token.children, []
        for t in new:
            t.at = token.at
            self.open += 1
            self.log.append((self.t, self.t, "produce", opt.op, t.at, t.id, t.type, t.order, (), t.qty, token.id))
            self.advance(t)

    def drop(self, token: Token) -> None:
        """The token is scrap: it leaves the system."""
        self.open -= 1
        self.tokens.pop(token.id, None)
        self.scrapped[token.type] += 1
        if self.backlog:
            self.after(0.0, self.readmit)
        self.drop_slot(token)
        self.give_back(token)

    # -- stock ---------------------------------------------------------------------
    def reorder(self, typ: str, point: float, qty: float, make: Callable[[int, float], Token]) -> None:
        """Reorder point: when the free stock of ``typ`` plus what is on its
        way falls to ``point`` pieces, ``make(k, qty)`` is released."""
        self.reorders[typ] = [point, qty, make, {}, 0]
        self.after(0.0, self.replenish, typ)

    def replenish(self, typ: str) -> None:
        rec = self.reorders.get(typ)
        if rec is None:
            return
        point, qty, make, on_order, _ = rec
        level = sum(t.qty for t in self.stock[typ] if t.order is None) + sum(on_order.values())
        while level <= point:
            rec[4] += 1
            token = make(rec[4], qty)
            on_order[token.id] = token.qty
            level += token.qty
            self.release(token)
