"""Paths: movers drive along aisles, leg by leg - with traffic, if asked for.

Switched on by settings, no column:

    ext = {"paths": {
        "edges":     [["dock", "x1"], ["x1", "saw", 12.5]],  # aisles, both ways; length: given or straight
        "one_way":   [["x1", "x2"]],                         # aisles in one direction only
        "capacity":  1,                                      # movers on one aisle at a time (0: any number)
        "stretches": {"tunnel": [["x2", "x3"], ["x3", "x4"]]},  # aisles that are one single lane
        "reaction":  "leg",                                  # the mover's reaction time: per "trip" or per "leg"
        "movers":    ["agv1", "agv2"],                       # who drives here, and only here (default: every mover)
    }}

Several networks (a tugger route beside the AGV aisles):
``{"paths": {"networks": [{...}, {...}]}}``.

The extension answers the kernel's question for the way of a mover with legs
``(place, minutes, pool)``.  The kernel drives them one after the other and
writes each as a row of the log: where a mover was when is in the result.

Traffic is nothing new: an aisle with a capacity is a pool, a leg holds it.
A mover waits at the crossing before the aisle and holds nothing while it
waits, so movers cannot block each other for ever; a single lane of several
aisles is one stretch = one pool, held from its first to its last leg.

The same question is the seam for an external path finder or fleet manager:
an extension whose ``path`` asks that system instead of this graph.
"""

from __future__ import annotations

import heapq

from ..runtime import WAIT
from ..tables import Pool
from . import Extension, register

KEYS = {
    "edges": "aisles [a, b] or [a, b, length], driven both ways",
    "one_way": "aisles [a, b] or [a, b, length], driven from a to b only",
    "capacity": "movers on one aisle at a time; 0 = any number (no traffic)",
    "stretches": "name -> aisles that are one single lane: one mover on all of them",
    "reaction": "'trip': the reaction time of the mover once per trip; 'leg': on every aisle",
    "movers": "the pools that drive on this network and only on it: they take no move that has no way "
              "here; default: every mover, and where there is no way they drive straight",
    "networks": "several networks, each with the keys above",
}


def networks_of(settings: dict) -> list[dict]:
    return list(settings["networks"]) if "networks" in settings else [settings]


def _key(a: str, b: str) -> tuple:
    return (a, b) if a <= b else (b, a)


class Network:
    """One graph of aisles: who drives on it, how long its edges are, which pool an edge needs."""

    def __init__(self, n: int, cfg: dict, straight) -> None:
        self.movers = set(cfg.get("movers") or ())
        self.per_leg = cfg.get("reaction", "trip") == "leg"
        self.next: dict[str, dict[str, float]] = {}  # place -> {neighbour: length}
        for edges, both in ((cfg.get("edges", ()), True), (cfg.get("one_way", ()), False)):
            for a, b, *length in edges:
                d = float(length[0]) if length else straight(a, b)
                self.next.setdefault(a, {})[b] = d
                self.next.setdefault(b, {})
                if both:
                    self.next[b][a] = d
        cap = int(cfg.get("capacity", 0) or 0)
        self.pool_of: dict[tuple, str] = {}  # aisle -> the pool a mover on it holds
        self.pools: dict[str, int] = {}  # pool -> capacity
        for name, edges in (cfg.get("stretches") or {}).items():
            self.pools[f"stretch:{name}"] = 1
            for a, b, *_ in edges:
                self.pool_of[_key(a, b)] = f"stretch:{name}"
        if cap:
            for a, nbrs in self.next.items():
                for b in nbrs:
                    if _key(a, b) not in self.pool_of:
                        pid = "aisle:{}-{}".format(*_key(a, b)) + (f"#{n}" if n else "")
                        self.pool_of[_key(a, b)] = pid
                        self.pools[pid] = cap
        self.ways: dict[tuple, list] = {}

    def from_(self, start: str) -> tuple[dict, dict]:
        """Shortest ways from a place: distance and predecessor of every place reached."""
        dist, before, heap = {start: 0.0}, {}, [(0.0, start)]
        while heap:
            d, a = heapq.heappop(heap)
            if d > dist[a]:
                continue
            for b, w in self.next[a].items():
                if d + w < dist.get(b, float("inf")):
                    dist[b], before[b] = d + w, a
                    heapq.heappush(heap, (d + w, b))
        return dist, before

    def way(self, a: str, b: str):
        """[(place, length, pool or None), ...] from a to b; None if there is none."""
        key = (a, b)
        if key not in self.ways:
            out = None
            if a in self.next and b in self.next:
                _dist, before = self.from_(a)
                if b in before:
                    out, at = [], b
                    while at != a:
                        prev = before[at]
                        out.append((at, self.next[prev][at], self.pool_of.get(_key(prev, at))))
                        at = prev
                    out.reverse()
            self.ways[key] = out
        return self.ways[key]


@register
class Paths(Extension):
    name = "paths"
    about = "paths: movers drive along aisles leg by leg; an aisle with a capacity is traffic"
    settings = KEYS
    activities = {"waiting": "a mover waits at a crossing for the aisle named in info"}

    def __init__(self) -> None:
        super().__init__()
        self.networks: list[Network] = []
        self.bound: dict[str, list] = {}  # mover -> the networks it cannot leave

    def attach(self, sim) -> None:
        super().attach(sim)
        self.networks = [Network(n, cfg, sim.layout.straight) for n, cfg in enumerate(networks_of(self.config))]
        for net in self.networks:
            for pid, cap in net.pools.items():
                sim.pools[pid] = Pool(pid, cap)
            for pid in net.movers:
                self.bound.setdefault(pid, []).append(net)
        if len(self.networks) == 1:  # one network: its ways are the distances the rules see
            net, table = self.networks[0], {}
            for a in net.next:
                dist, _ = net.from_(a)
                table.update({(a, b): d for b, d in dist.items() if b != a})
            sim.layout.measured(table)
            sim.dist = sim.layout.dist

    def no_way(self, d, primary) -> bool:
        nets = self.bound.get(primary.id) if d.move else None
        return bool(nets) and not any(net.way(d.site, d.target) for net in nets)

    def may_start(self, d, opt, primary):
        return WAIT if self.no_way(d, primary) else None  # a move for a mover of another network

    def why(self, d, opt, primary):
        return f"{primary.id} has no way from {d.site} to {d.target} on its network" if self.no_way(d, primary) else None

    def path(self, pool, a, b):
        for net in self.networks:
            if net.movers and pool.id not in net.movers:
                continue
            way = net.way(a, b)
            if way:
                wait = pool.reaction
                return [(place, length / pool.speed + (wait if net.per_leg or i == 0 else 0.0), pid)
                        for i, (place, length, pid) in enumerate(way)]
        return None

    @classmethod
    def touches(cls, c) -> set:
        settings = c.m.ext.get(cls.name)
        if not settings:
            return set()
        return {("pool", pid) for cfg in networks_of(settings)
                for pid in (cfg.get("movers") or [p.id for p in c.m.pools if p.speed > 0])}

    @classmethod
    def check(cls, c) -> None:
        settings = c.m.ext.get(cls.name)
        if not settings:
            return
        m = c.m
        for n, cfg in enumerate(networks_of(settings)):
            w = "ext paths" + (f" network {n + 1}" if "networks" in settings else "")
            if "networks" in settings and "networks" in cfg:
                c.error(w, "a network inside a network")
                continue
            for key in cfg:
                if key not in KEYS:
                    c.error(w, f"no setting {key!r}; it has: {', '.join(KEYS)}")
            edges = list(cfg.get("edges", ())) + list(cfg.get("one_way", ()))
            if not edges:
                c.error(w, "no edges: there is no aisle to drive on")
            known = set()
            for e in edges:
                if not (2 <= len(e) <= 3) or (len(e) == 3 and not (isinstance(e[2], (int, float)) and e[2] >= 0)):
                    c.error(w, f"edge {e!r}: expected [place, place] or [place, place, length]")
                    continue
                known.add(_key(e[0], e[1]))
                for x in e[:2]:
                    if x not in m.places:
                        c.error(w, f"edge {e[0]}-{e[1]}: place {x!r} does not exist")
            for name, stretch in (cfg.get("stretches") or {}).items():
                for e in stretch:
                    if _key(e[0], e[1]) not in known:
                        c.error(w, f"stretch {name}: {e[0]}-{e[1]} is not an edge")
            if cfg.get("reaction", "trip") not in ("trip", "leg"):
                c.error(w, f"reaction is {cfg['reaction']!r}; known: 'trip', 'leg'")
            if not isinstance(cfg.get("capacity", 0), int) or cfg.get("capacity", 0) < 0:
                c.error(w, f"capacity {cfg['capacity']!r}: a whole number, 0 for any number of movers")
            traffic = cfg.get("capacity") or cfg.get("stretches")
            for p in m.pools:
                if traffic and p.load and p.speed > 0 and p.id in (cfg.get("movers") or [p.id]):
                    c.error(w, f"{p.id} drives tours: a tour holds no aisle, traffic with tours is not tested")
            for pid in cfg.get("movers") or ():
                if pid not in c.pools:
                    c.error(w, f"mover {pid!r} does not exist")
                elif c.pools[pid].speed <= 0:
                    c.error(w, f"{pid} has no speed: only movable pools drive")
            on = {x for e in edges if 2 <= len(e) <= 3 for x in e[:2]}
            drives = [c.pools[p] for p in (cfg.get("movers") or [p.id for p in m.pools if p.speed > 0]) if p in c.pools]
            for p in drives:
                if p.at is not None and p.at in m.places and p.at not in on:
                    c.warn(w, f"{p.id} starts at {p.at}, which is on no aisle: it drives there in a straight line")
