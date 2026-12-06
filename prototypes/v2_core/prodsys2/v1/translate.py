"""Translator: a prodsys v1 model (ProductionSystemData) -> a v2 ``Model``.

    model, notes = to_model(psd)
    sim = model.build(seed=1)
    sim.run(until=horizon)

``notes`` lists every place where the translation follows a rule instead of
copying a field, and everything that is not translated.

  v1                                   v2
  ------------------------------------ -------------------------------------------
  resource (production)                pool with capacity, a place
  resource (transport)                 movable pool (speed, reaction time), "move" rows
  port / queue with capacity           slot pool of the place (0 = no limit)
  production process on a resource     row (op, pool, time);  mode = process if set-ups exist
  capability / required capability     rows for every resource that offers the capability
  process model on a resource          one row, its steps are the phases
  process model in a product           its steps are spliced into the route / graph
  process_capacities                   helper pool of that size in the rows of the process
  product.processes  (chain | DAG)     route (list | precedence graph) + sink op
  time model                           Time (const, normal, lognormal, exponential, samples)
  SetupState                           set-up table (pool, from, to)
  BreakDownState, MaintenanceState     failures of the pool
  ProcessBreakDownState                failures of the helper pool of that process
  NonScheduled                         calendar (constant or scheduled times), else failures
  ChargingState                        service token every n minutes of work
  source                               source by inter-arrival time; scheduled -> orders
  order source + orders                orders (release, due date, priority)
  schedule                             orders + a plan for the Replay policy (``plan``)
  routing heuristic, control policy    rules (route per type, sequence per pool)
  conwip_number                        arrivals are skipped while the WIP is at the limit
  ReworkProcess                        branch of the reworked row
  dependency: resource / process       claim group: that resource / any that offers the process
  dependency: tool (primitive)         pool with one unit per stored primitive, claimed by the row
  dependency: assembly                 consumes one token of the type
  dependency: lot                      batch (min, max) of the row; on a transport: load of the mover
  primitives in storages               stock
  links of a link transport            a network of the paths extension: driven link by link
"""

from __future__ import annotations

import heapq
from collections import defaultdict

from .. import Option, Pool, Replay, Setup, Sim, Time
from ..model import Calendar, Failure, Model, Order, Product, Service, Source, Stock

TRANSPORT = ("TransportProcesses", "LinkTransportProcesses")
ROUTE_RULE = {"FIFO": "first", "random": "random", "shortest_queue": "least_work_random_ties"}
SEQUENCE_RULE = {"FIFO": "fifo", "LIFO": "lifo", "SPT": "spt", "SPT_transport": "shortest_trip"}


def kind(x) -> str:
    t = getattr(x, "type", "")
    return getattr(t, "value", t)


def val(x):
    return getattr(x, "value", x)


def time_of(tm) -> Time:
    if tm is None:
        return Time()
    if hasattr(tm, "distribution_function"):
        dist = val(tm.distribution_function)
        if dist == "constant":
            return Time(tm.location)
        if dist == "exponential":
            return Time(tm.location, dist="exponential")
        return Time(tm.location, dist=dist, sd=tm.scale)
    if hasattr(tm, "samples"):
        return Time(dist="empirical", samples=tuple(tm.samples))
    raise ValueError(f"time model {tm.ID} cannot be a duration")


class _Translation:
    def __init__(self, psd, order_lots: bool = False):
        self.psd = psd
        self.order_lots = order_lots  # an order line is one token with a quantity, times are per piece
        self.notes: list[str] = []
        self.times = {t.ID: t for t in psd.time_model_data}
        self.procs = {p.ID: p for p in psd.process_data}
        self.states = {s.ID: s for s in psd.state_data}
        self.ports = {q.ID: q for q in psd.port_data}
        self.deps = {d.ID: d for d in (psd.dependency_data or [])}
        self.products = {p.type: p for p in psd.product_data}
        self.prims = {p.type: p for p in (psd.primitive_data or [])}
        self.m = Model(name=getattr(psd, "ID", "") or "", time_unit=str(val(getattr(psd, "time_unit", "min")) or "min"))
        self.rule: dict[str, str] = {}
        self.offers = defaultdict(list)  # process id -> resources that list it
        for r in psd.resource_data:
            for pid in r.process_ids:
                self.offers[pid].append(r.ID)
        self.links: list = []  # (link transport process, metric, mover)
        self.used_ids: set = set()
        self.rework = {}  # reworked process -> rework process
        for p in psd.process_data:
            if kind(p) == "ReworkProcesses":
                for pid in p.reworked_process_ids:
                    self.rework[pid] = p.ID
                if not p.blocking:
                    self.note(f"rework {p.ID}: non-blocking rework runs right after the failed step, not at the end")

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    # -- small helpers ---------------------------------------------------------------
    def op_of(self, pid: str) -> str:
        p = self.procs[pid]
        return f"cap:{p.capability}" if getattr(p, "capability", None) and kind(p) not in TRANSPORT else pid

    def where(self, x, kinds=("input", "input_output")) -> tuple:
        """v1 measures transports between port locations, not resource locations."""
        for q in (self.ports[i] for i in (getattr(x, "ports", None) or []) if i in self.ports):
            if q.location is not None and val(q.interface_type) in kinds:
                return tuple(q.location)
        return tuple(x.location)

    def duration(self, p) -> Time:
        t = time_of(self.times.get(getattr(p, "time_model_id", None)))
        if self.order_lots and not t.samples:  # the v1 time is per product = per piece of the lot
            return Time(piece=t.mean, dist=t.dist, cv=t.sd / t.mean if t.mean else 0.0)
        return t

    def is_mover(self, r) -> bool:
        return any(kind(self.procs[pid]) in TRANSPORT for pid in r.process_ids if pid in self.procs)

    # -- dependencies -> claims, material, batch ------------------------------------------
    def needs(self, dep_ids, resource_id: str, where: str) -> dict:
        """What the dependencies of a row mean for it."""
        out = {"groups": [], "consumes": [], "batch": (), "load": 0}
        for did in dep_ids or ():
            d = self.deps.get(did)
            if d is None:
                continue
            t = val(d.dependency_type)
            if t == "resource":
                out["groups"].append((d.required_resource,))
            elif t == "process":
                group = tuple(r for r in self.offers.get(d.required_process, ()) if r != resource_id)
                if group:
                    out["groups"].append(group)
                else:
                    self.note(f"dependency {did}: no resource offers {d.required_process}; ignored")
            elif t == "tool":
                if d.required_entity in self.prims:
                    out["groups"].append((f"tool:{d.required_entity}",))
                else:
                    self.note(f"dependency {did}: tool {d.required_entity} is not a primitive; ignored")
            elif t == "assembly":
                out["consumes"].append((d.required_entity, 1))
            elif t in ("lot", "link_lot", "linklot"):
                lo, hi = int(d.min_lot_size), int(d.max_lot_size)
                per_link = getattr(d, "link_lot_sizes", None) or []
                if per_link:
                    hi = max([hi] + [int(e.max_lot_size) for e in per_link])
                    self.note(f"dependency {did}: lot sizes per link are not translated; the largest ({hi}) "
                              f"is the load of the mover on every link, without a minimum")
                if hi > 1:
                    pure = ("order",) if getattr(d, "order_pure", False) else ()
                    out["batch"] = (1 if per_link else lo, hi, *pure)
                    out["load"] = max(out["load"], hi)
                    if pure:
                        self.m.rules["bundle"] = "same_order"
            else:
                self.note(f"dependency {did} ({t}) on {where}: not translated")
            if t in ("resource", "process") and getattr(d, "interaction_node", None):
                self.note("worker dependencies: the worker comes to the station; the interaction node next to "
                          "it and the worker's own process time are not translated")
        return out

    # -- resources ----------------------------------------------------------------------
    def resources(self) -> None:
        m, psd = self.m, self.psd
        for r in psd.resource_data:
            if hasattr(r, "subresource_ids"):
                self.note(f"system resource {r.ID}: cells are not translated; its sub-resources work on their own")
                continue
            m.places[r.ID] = self.where(r)
            if self.where(r, ("output", "input_output")) != self.where(r):
                self.note(f"resource {r.ID}: input and output port lie at different locations; v2 uses the input location")
            self.rule[r.ID] = val(r.control_policy)
            own = [self.procs[pid] for pid in r.process_ids if pid in self.procs]
            if self.is_mover(r):
                self.mover(r, own)
            else:
                m.pools.append(Pool(r.ID, r.capacity, r.ID))
            self.rows(r, own)
            self.queues(r)
            self.resource_states(r)

    def mover(self, r, own: list) -> None:
        m = self.m
        m.places[r.ID] = tuple(r.location)
        p = next(p for p in own if kind(p) in TRANSPORT)
        tm = self.times[p.time_model_id]
        handling = Time(sum(time_of(self.times[t]).expected() for t in
                            (getattr(p, "loading_time_model_id", None), getattr(p, "unloading_time_model_id", None))
                            if t))
        if hasattr(tm, "speed"):
            pool, duration = Pool(r.ID, r.capacity, r.ID, speed=tm.speed, reaction=tm.reaction_time), handling
            if val(tm.metric) != "manhattan":
                if m.metric not in ("", val(tm.metric)):
                    self.note("transports with different metrics: all distances use the first one")
                m.metric = m.metric or val(tm.metric)
        else:  # a transport that takes a time, whatever the distance
            pool, duration = Pool(r.ID, r.capacity, r.ID), time_of(tm)
        if r.capacity > 1:
            self.note(f"transport {r.ID}: capacity {r.capacity} is one pool, its units share one position")
        m.pools.append(pool)
        for t in (q for q in own if kind(q) in TRANSPORT):
            need = self.needs(getattr(t, "dependency_ids", ()), r.ID, f"transport {t.ID}")
            if need["load"]:
                pool.load = {"tokens": need["load"]}
                if pool.capacity > 1:
                    self.note(f"transport {r.ID}: with transport lots it is one vehicle that carries up to "
                              f"{need['load']} tokens (v1: capacity {pool.capacity})")
                    pool.capacity = 1
                if need["batch"][0] > 1:
                    self.note(f"transport {t.ID}: the minimum lot size of a transport is not translated")
            for typ, prod in {**self.products, **self.prims}.items():
                tp = self.procs.get(prod.transport_process)
                if tp is None:
                    continue
                same = tp.ID == t.ID or (getattr(tp, "capability", None) and
                                         getattr(tp, "capability", None) == getattr(t, "capability", None))
                if same:
                    m.options.append(Option(f"move:{typ}", ((r.ID,), *need["groups"]), duration))
            if kind(t) == "LinkTransportProcesses" and t.links and getattr(r, "can_move", True) is False:
                self.note(f"transport {r.ID} does not move (a conveyor along links): v2 drives it like a vehicle, "
                          f"with empty trips; v1 has none and measures every link from the place of {r.ID}")
            if kind(t) == "LinkTransportProcesses" and t.links:
                self.links.append((t, val(getattr(tm, "metric", "manhattan")), r.ID))

    def rows(self, r, own: list) -> None:
        """The production rows of a resource (a mover that also works gets them too)."""
        m = self.m
        own_states = [self.states[sid] for sid in (r.state_ids or []) if sid in self.states]
        has_setup = any(kind(s) == "SetupState" for s in own_states)
        broken = {s.process_id: s for s in own_states if kind(s) == "ProcessBreakDownState"}
        caps = dict(zip(r.process_ids, r.process_capacities or []))
        todo = list(own)
        for p in own:  # a compound process stands for its parts
            if kind(p) == "CompoundProcesses":
                todo += [self.procs[q] for q in p.process_ids if q in self.procs and self.procs[q] not in todo]
        for p in todo:
            k = kind(p)
            if k in TRANSPORT or k in ("CompoundProcesses", "RequiredCapabilityProcesses"):
                continue
            if k == "LoadingProcesses":
                self.note(f"process {p.ID} (loading): not translated")
                continue
            claims = [(r.ID,)]
            limit = caps.get(p.ID, r.capacity)
            if limit < r.capacity or p.ID in broken:  # a pool for this process on this resource
                helper = f"{r.ID}.{p.ID}"
                m.pools.append(Pool(helper, limit, r.ID))
                claims.append((helper,))
                if p.ID in broken:
                    s = broken[p.ID]
                    m.failures.append(Failure(helper, time_of(self.times[s.time_model_id]),
                                              time_of(self.times[s.repair_time_model_id]), s.ID))
            mode = p.ID if has_setup else None
            if k == "ProcessModels":
                self.model_row(r, p, claims, mode)
                continue
            if k == "ReworkProcesses":
                m.options.append(Option(p.ID, tuple(claims), self.duration(p), mode=mode))
                continue
            need = self.needs(list(getattr(p, "dependency_ids", ())) + list(r.dependency_ids or ()), r.ID,
                              f"process {p.ID}")
            branch = ()
            if getattr(p, "failure_rate", 0) and p.ID in self.rework:
                branch = ((p.failure_rate, (self.op_of(self.rework[p.ID]),)),)
            elif getattr(p, "failure_rate", 0):
                self.note("failure_rate without rework only marks parts in v1; ignored")
            m.options.append(Option(self.op_of(p.ID), tuple(claims) + tuple(need["groups"]), self.duration(p),
                                    mode=mode, branch=branch, consumes=tuple(need["consumes"]),
                                    batch=need["batch"]))

    def model_row(self, r, pm, claims: list, mode) -> None:
        """A process model on a resource: one row, its steps are the phases."""
        variant = self.procs.get((getattr(pm, "resource_variants", None) or {}).get(r.ID), pm)
        steps = self.steps(variant)
        own = self.needs(list(pm.dependency_ids or ()) + list(r.dependency_ids or ()), r.ID, f"process model {pm.ID}")
        phases, consumes, batch = [], list(own["consumes"]), own["batch"]
        for pid in steps:
            p = self.procs[pid]
            need = self.needs(getattr(p, "dependency_ids", ()), r.ID, f"process {pid}")
            phases.append((pid, tuple(need["groups"]), self.duration(p)))
            consumes += need["consumes"]
            if need["batch"] and need["batch"][1] > (batch[1] if batch else 1):
                batch = need["batch"]
        self.m.options.append(Option(pm.ID, tuple(claims) + tuple(own["groups"]), mode=mode, phases=tuple(phases),
                                     consumes=tuple(consumes), batch=batch))

    def steps(self, pm) -> list:
        """The production steps of a process model in order (nested models are flattened)."""
        adj = self.flat(dict(pm.adjacency_matrix))
        order = _chain(adj) or _topological(adj)
        if _chain(adj) is None and len(adj) > 1:
            self.note(f"process model {pm.ID}: its steps form a graph; on one resource they run one after the other")
        return order

    def flat(self, adj: dict, offered_only: bool = False) -> dict:
        """Replace nodes that are process models by their steps.  With
        ``offered_only`` a model that a resource offers as a whole stays one node."""
        adj = {k: list(v) for k, v in adj.items()}
        for _ in range(1000):
            node = next((n for n in adj if kind(self.procs.get(n)) == "ProcessModels"
                         and not (offered_only and self.offers.get(n))), None)
            if node is None:
                return adj
            sub = {f"{k}": list(v) for k, v in self.procs[node].adjacency_matrix.items()}
            clash = [k for k in sub if k in adj and k != node]
            if clash:  # the same step twice in one route
                ren = {k: f"{k}#{node}" for k in sub}
                sub = {ren[k]: [ren[x] for x in v] for k, v in sub.items()}
            succ = adj.pop(node)
            starts = [k for k in sub if not any(k in v for v in sub.values())]
            ends = [k for k, v in sub.items() if not v]
            for k, v in adj.items():
                if node in v:
                    adj[k] = [x for x in v if x != node] + starts
            for e in ends:
                sub[e] = list(succ)
            adj.update(sub)
        return adj

    def queues(self, r) -> None:
        """A finite input queue is a slot pool of the place, a finite output queue blocks the resource."""
        m = self.m
        for q in (self.ports[i] for i in (r.ports or []) if i in self.ports):
            if q.capacity and q.capacity > 0:
                if not any(pool.id == q.ID for pool in m.pools):
                    m.pools.append(Pool(q.ID, int(q.capacity)))
                if val(q.interface_type) in ("input", "input_output"):
                    m.slots[r.ID] = q.ID
                if val(q.interface_type) in ("output", "input_output"):
                    m.out_slots[r.ID] = q.ID
            if getattr(q, "dependency_ids", None):
                self.note(f"port {q.ID}: dependencies on ports (lots per queue) are not translated")

    def resource_states(self, r) -> None:
        m = self.m
        for s in (self.states[sid] for sid in (r.state_ids or []) if sid in self.states):
            k = kind(s)
            if k == "SetupState":
                m.setups[(r.ID, s.origin_setup, s.target_setup)] = Setup(time_of(self.times[s.time_model_id]))
            elif k in ("BreakDownState", "MaintenanceState"):
                m.failures.append(Failure(r.ID, time_of(self.times[s.time_model_id]),
                                          time_of(self.times[s.repair_time_model_id]),
                                          f"{'breakdown' if k == 'BreakDownState' else 'maintenance'}:{s.ID}"))
            elif k == "NonScheduled":
                self.calendar(r, s)
            elif k == "ChargingState":
                work = time_of(self.times[s.battery_time_model_id]).expected() * 0.9  # v1 charges at 10 % left
                m.options.append(Option(f"charge:{r.ID}", ((r.ID,),), site="token",
                                        phases=(("charging", (), time_of(self.times[s.time_model_id])),)))
                m.services.append(Service(r.ID, (f"charge:{r.ID}",), minutes=work))
        if _setup_gap(m.setups, r, self.procs):
            self.note(f"resource {r.ID}: a change without SetupState takes no time; v2 then remembers the new set-up, v1 does not")

    def calendar(self, r, s) -> None:
        on, off = self.times[s.time_model_id], self.times[s.non_scheduled_time_model_id]
        a, b = _sequence(on), _sequence(off)
        if a and b:  # constant or scheduled times: a calendar
            n = max(len(a), len(b))
            windows, t = [], 0.0
            for i in range(n):
                windows.append((t, t + a[i % len(a)]))
                t += a[i % len(a)] + b[i % len(b)]
            self.m.calendars.append(Calendar((r.ID,), tuple(windows), period=t))
        else:  # random: the pool goes off and on like a failure
            self.m.failures.append(Failure(r.ID, time_of(on), time_of(off), "off_shift"))

    # -- products, sources, orders ---------------------------------------------------------
    def routes(self) -> None:
        m, psd = self.m, self.psd
        sinks = defaultdict(list)
        for s in psd.sink_data:
            m.places[s.ID] = self.where(s)
            sinks[s.product_type].append(s.ID)
        for typ, prod in self.products.items():
            if len(sinks[typ]) > 1:
                self.note(f"product {typ}: several sinks, v2 uses the first")
            end = []
            if sinks[typ]:
                end = [f"sink:{typ}"]
                m.options.append(Option(end[0], site=sinks[typ][0]))
            else:
                self.note("products without a sink are finished after their last process")
            raw = prod.processes if isinstance(prod.processes, dict) else {p: [] for p in prod.processes}
            adj = self.flat(raw, offered_only=True)
            chain = _chain(adj)
            if chain is not None:
                m.products[typ] = Product(typ, tuple(self.op_of(p.split("#")[0]) for p in chain) + tuple(end))
            elif _cyclic(adj):
                self.note(f"product {typ}: the process graph has a cycle (a repeated process in a list); "
                          f"v2 runs each process once in list order")
                m.products[typ] = Product(typ, tuple(self.op_of(p) for p in adj) + tuple(end))
            else:
                node = lambda p: self.op_of(p.split("#")[0]) + ("#" + p.split("#")[1] if "#" in p else "")
                pre = defaultdict(list)
                for a, succ in adj.items():
                    for b in succ:
                        pre[b].append(a)
                graph = {node(p): tuple(node(q) for q in pre[p]) for p in adj}
                if end:
                    graph[end[0]] = tuple(node(p) for p, succ in adj.items() if not succ)
                m.products[typ] = Product(typ, graph=graph)
        for typ, prim in self.prims.items():  # stored primitives: stock, or the units of a tool pool
            total, first = 0, None
            for store, qty in zip(getattr(prim, "storages", None) or [], getattr(prim, "quantity_in_storages", None) or []):
                q = self.ports.get(store)
                if q is not None and q.location is not None:
                    m.places.setdefault(store, tuple(q.location))
                    first = first or store
                    m.stock.append(Stock(typ, tokens=int(qty), at=store))
                total += int(qty)
            m.products[typ] = Product(typ, at=first or "")
            used_as_tool = any(val(d.dependency_type) == "tool" and d.required_entity == typ for d in self.deps.values())
            if used_as_tool:
                m.pools.append(Pool(f"tool:{typ}", max(total, 1)))
                m.stock = [s for s in m.stock if s.product != typ]
                self.note(f"tool {typ}: held for the step it is needed in; its own trips from and to the storage "
                          f"are not simulated")

    def sources(self) -> None:
        m, psd = self.m, self.psd
        orders = {o.ID: o for o in (psd.order_data or [])}
        counter = defaultdict(int)
        placed = set()
        for s in psd.source_data:
            m.places[s.ID] = self.where(s, ("output", "input_output"))
            if hasattr(s, "order_ids"):  # an order source
                m.rules.setdefault("route", {})["*"] = ROUTE_RULE.get(val(s.routing_heuristic), "least_work")
                for oid in s.order_ids:
                    self.order(orders.get(oid), s.ID, counter)
                    placed.add(oid)
                continue
            typ = s.product_type
            if typ not in m.products:
                self.note(f"source {s.ID}: product {typ} does not exist")
                continue
            m.rules.setdefault("route", {})[typ] = ROUTE_RULE.get(val(s.routing_heuristic), "least_work")
            if not m.products[typ].at:
                m.products[typ].at = s.ID
            tm = self.times[s.time_model_id]
            if hasattr(tm, "schedule"):
                t = 0.0
                for x in tm.schedule:
                    t = x if tm.absolute else t + x
                    m.orders.append(Order(f"{typ}_{counter[typ]}", typ, release=t, at=s.ID))
                    counter[typ] += 1
                continue
            m.sources.append(Source(typ, time_of(tm), at=s.ID, limit=psd.conwip_number or 0))
        for oid, o in orders.items():  # orders without an order source: released where the product starts
            if oid not in placed:
                self.order(o, None, counter)
        for typ in self.products:
            if m.rules.get("route", {}).get(typ) == "least_work_random_ties":
                self.note("routing shortest_queue: v2 counts waiting + in work + on the way, v1 only waiting requests")
        if any(len([o for o in m.options if o.op == f"move:{t}"]) > 1 for t in self.products):
            self.note("several transport resources: v2 gives a transport to the first free one, v1 assigns it when requested")

    def order(self, o, at, counter) -> None:
        if o is None:
            return
        release = o.release_time if o.release_time is not None else (o.order_time or 0.0)
        instances = {(i.product_type, n): i.product_id for n, i in enumerate(o.products or [])}
        for item in o.ordered_products:
            if item.product_type not in self.m.products:
                self.note(f"order {o.ID}: product {item.product_type} does not exist")
                continue
            typ = item.product_type
            if self.order_lots:
                pid = f"{o.ID}/{typ}"
                self.m.orders.append(Order(pid, typ, release=release, qty=int(item.quantity), order=o.ID,
                                           priority=float(o.priority or 0), due=o.due_time, at=at))
                continue
            for _ in range(int(item.quantity)):
                pid = next((v for (t, n), v in sorted(instances.items(), key=lambda kv: kv[0][1])
                            if t == typ and v not in self.used_ids), None) or f"{typ}_{counter[typ]}"
                self.used_ids.add(pid)
                counter[typ] += 1
                self.m.orders.append(Order(pid, typ, release=release, order=o.ID, priority=float(o.priority or 0),
                                           due=o.due_time, at=at))

    # -- ways along links --------------------------------------------------------------------
    def paths(self) -> None:
        """Link transports drive along their links, link by link, with the reaction time on every
        link: each set of links becomes a network of the paths extension."""
        if not self.links:
            return
        m, psd = self.m, self.psd
        loc = {n.ID: tuple(n.location) for n in (psd.node_data or [])}
        alias = {}  # a port lies at its resource: both names are the same point of the network
        for q in psd.port_data:
            for r in list(psd.resource_data) + list(psd.source_data) + list(psd.sink_data):
                if q.ID in (getattr(r, "ports", None) or []) and r.ID in m.places:
                    alias[q.ID] = r.ID
        networks: dict[tuple, dict] = {}
        skipped = 0
        for t, metric, mover in self.links:
            edges = {}
            for a, b in t.links:
                a, b = alias.get(a, a), alias.get(b, b)
                for x in (a, b):
                    if x not in m.places and x in loc:
                        m.places[x] = loc[x]  # a node of the network: a place nothing stands at
                if a not in m.places or b not in m.places:
                    skipped += 1
                    continue
                if a != b:
                    (ax, ay), (bx, by) = m.places[a], m.places[b]
                    d = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5 if metric == "euclidean" else abs(ax - bx) + abs(ay - by)
                    edges[(a, b) if a <= b else (b, a)] = d
            if edges:
                key = tuple(sorted(edges.items()))
                net = networks.setdefault(key, {"edges": [[a, b, d] for (a, b), d in sorted(edges.items())],
                                                "reaction": "leg", "movers": []})
                if mover not in net["movers"]:
                    net["movers"].append(mover)
        if not networks:
            return
        nets = list(networks.values())
        m.ext["paths"] = nets[0] if len(nets) == 1 else {"networks": nets}
        if skipped:
            self.note(f"links: {skipped} links name a place that is not in the model; they are left out")
        self.note("links: taken as two-way; a transport drives its shortest way along them link by link, "
                  "with its reaction time on every link (extension paths)")

    def finish(self) -> Model:
        m, psd = self.m, self.psd
        m.rules["sequence"] = {"*": "fifo"}
        for rid, rule in self.rule.items():
            if rule in SEQUENCE_RULE:
                name = SEQUENCE_RULE[rule]
            elif str(rule).startswith("Nearest_origin"):
                name = "nearest_origin_longest_target_queue" if "longest" in rule else "nearest_origin_shortest_target_queue"
            else:
                name = "fifo"
            if name != "fifo":
                m.rules["sequence"][rid] = name
        first_row = {}
        for o in m.options:
            if o.claims and o.op not in first_row:
                first_row[o.op] = o.claims[0][0]
        at_of = {q.id: q.at for q in m.pools}
        nowhere = 0
        for p in m.products.values():
            if not p.at and (p.route or p.graph):
                p.at = next((o.at for o in m.orders if o.product == p.type and o.at), "") or \
                       next(iter(s.ID for s in psd.source_data), "")
            if not p.at and (p.route or p.graph):  # no source at all: it appears where its first step is done
                ops = list(p.route) or [n for n, pre in p.graph.items() if not pre]
                p.at = at_of.get(first_row.get(ops[0] if ops else ""), "") or ""
                nowhere += 1
        if nowhere:
            self.note(f"{nowhere} products have no source: their tokens appear at the first station that can work on them")
        if psd.schedule:
            self.note("schedule: ``plan(psd)`` gives it as a plan for the Replay policy")
        used = {pid for o in m.options for g in o.claims for pid in g} | \
               {pid for o in m.options for _, gs, _ in o.phases for g in gs for pid in g}
        known = {p.id for p in m.pools}
        for pid in sorted(used - known):
            self.note(f"pool {pid} is required by a dependency but is not a resource; a pool with one unit is assumed")
            m.pools.append(Pool(pid))
        return m


def to_model(psd, order_lots: bool = False) -> tuple[Model, list[str]]:
    """``order_lots``: an order line of n products becomes one token of n pieces
    (v1 releases n products); the process times then count per piece."""
    t = _Translation(psd, order_lots)
    t.resources()
    t.routes()
    t.sources()
    t.paths()
    return t.finish(), t.notes


def translate(psd, seed: int = 0, deterministic: bool = False) -> tuple[Sim, list[str]]:
    """v1 model -> a simulation ready to run."""
    model, notes = to_model(psd)
    return model.build(seed=seed, deterministic=deterministic), notes


def plan(psd) -> list[tuple]:
    """The schedule of a v1 model in the format of the log: a plan for ``Replay``."""
    procs = {p.ID: p for p in psd.process_data}
    rows = []
    for e in psd.schedule or []:
        if e.activity != "start state" or e.state_type not in ("Production", "Setup"):
            continue
        if e.state_type != "Production" or not e.product:
            continue
        p = procs.get(e.process or e.state)
        op = f"cap:{p.capability}" if p is not None and getattr(p, "capability", None) else (e.process or e.state)
        typ = e.product.rsplit("_", 1)[0]
        end = e.expected_end_time if e.expected_end_time is not None else e.time
        rows.append((e.time, end, "process", op, e.resource, e.product, typ, e.order_id, (e.resource,), 1, ""))
    return rows


def replay(psd, strict: bool = True) -> Replay:
    return Replay(plan(psd), strict=strict)


# -- graph helpers -----------------------------------------------------------------------------
def _sequence(tm) -> list:
    """A time model as a list of fixed values (constant or scheduled), else []."""
    if hasattr(tm, "schedule"):
        xs = list(tm.schedule)
        return [b - a for a, b in zip([0.0] + xs, xs)] if getattr(tm, "absolute", False) else xs
    t = time_of(tm)
    return [t.mean] if t.dist == "const" else []


def _setup_gap(setups: dict, r, procs: dict) -> bool:
    mine = {k[1:] for k in setups if k[0] == r.ID}
    if not mine:
        return False
    ids = [p for p in r.process_ids if p in procs]
    return any((a, b) not in mine for a in ids for b in ids if a != b)


def _chain(adj: dict):
    """The processes as a list if the graph is a simple chain, else None."""
    pre = defaultdict(list)
    for a, succ in adj.items():
        for b in succ:
            pre[b].append(a)
    starts = [p for p in adj if not pre[p]]
    if len(starts) != 1 or any(len(s) > 1 for s in adj.values()) or any(len(v) > 1 for v in pre.values()):
        return None
    out, node = [], starts[0]
    while True:
        out.append(node)
        if not adj[node]:
            return out if len(out) == len(adj) else None
        node = adj[node][0]
        if node in out:
            return None


def _topological(adj: dict) -> list:
    pre = {n: 0 for n in adj}
    for succ in adj.values():
        for b in succ:
            if b in pre:
                pre[b] += 1
    todo, out = [n for n in adj if pre[n] == 0], []
    while todo:
        n = todo.pop(0)
        out.append(n)
        for b in adj[n]:
            if b in pre:
                pre[b] -= 1
                if pre[b] == 0:
                    todo.append(b)
    return out + [n for n in adj if n not in out]


def _cyclic(adj: dict) -> bool:
    state: dict = {}

    def visit(n) -> bool:
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        if any(visit(m) for m in adj.get(n, ())):
            return True
        state[n] = 2
        return False

    return any(visit(n) for n in adj)


