"""Where things are: places, distances, links and regions.

The layout answers two questions of a move: how far is it, and which place
comes next on the way (along a link, or through the gate of a region).
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Optional


class Layout:
    def __init__(self, places: dict, links=(), regions: Optional[dict] = None,
                 distances: Optional[dict] = None, metric: str = "manhattan"):
        self.places: dict[str, tuple] = places  # id -> (x, y)
        # (place, place) -> distance, where it is not the straight (manhattan) one:
        # road distances of a network, paths along the aisles of a hall
        self.table: dict[tuple, float] = distances or {}
        self.straight = self.euclidean if metric == "euclidean" else self.manhattan
        if not self.table:
            self.dist = self.straight
        self.hop: dict[tuple, str] = self._next_hops(links)  # (place, target) -> next place
        # regions: region -> (gate place, places inside).  A token enters and
        # leaves a region through its gate; inside, "move@region" rows move it.
        self.zone: dict[str, str] = {}
        self.gate: dict[str, str] = {}
        for region, (gate, inside) in (regions or {}).items():
            self.gate[region] = gate
            for place in inside:
                self.zone[place] = region

    @staticmethod
    def _next_hops(links) -> dict:
        out = defaultdict(list)
        for a, b in links:
            out[a].append(b)
        hop = {}
        for start in list(out):
            seen, todo = {start}, deque((b, b) for b in out[start])
            while todo:
                first, node = todo.popleft()
                if node in seen:
                    continue
                seen.add(node)
                hop[(start, node)] = first
                todo.extend((first, nxt) for nxt in out.get(node, ()))
        return hop

    def manhattan(self, a: str, b: str) -> float:
        (ax, ay), (bx, by) = self.places[a], self.places[b]
        return abs(ax - bx) + abs(ay - by)

    def euclidean(self, a: str, b: str) -> float:
        (ax, ay), (bx, by) = self.places[a], self.places[b]
        return ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5

    def dist(self, a: str, b: str) -> float:
        d = self.table.get((a, b))
        return self.straight(a, b) if d is None else d

    def measured(self, table: dict) -> None:
        """Distances that are known better than the straight line (paths along aisles)."""
        self.table.update(table)
        self.__dict__.pop("dist", None)  # from now on the table is asked first

    def via(self, at: str, target: str) -> Optional[str]:
        """The place a token at ``at`` goes to first on its way to ``target``,
        or None when it can go there directly."""
        nxt = self.hop.get((at, target))
        if nxt is None:
            za, zb = self.zone.get(at), self.zone.get(target)
            if za != zb:  # through the gate of the region it leaves, then of the one it enters
                if za is not None and at != self.gate[za] and self.zone.get(self.gate[za]) != za:
                    nxt = self.gate[za]
                elif zb is not None and at != self.gate[zb]:
                    nxt = self.gate[zb]
        return None if nxt == target else nxt

    def region(self, at: str, target: str) -> Optional[str]:
        """The region whose movers do the direct move ``at`` -> ``target``."""
        za, zb = self.zone.get(at), self.zone.get(target)
        if za is None and zb is None:
            return None
        return zb if zb is not None and self.gate.get(zb) == at else za if za is not None else zb
