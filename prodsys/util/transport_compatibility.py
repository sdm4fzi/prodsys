"""Which transport resource may serve which hop - as an ID-based table.

The simulation decides which transporters may move an item from an origin
queue to a target queue in :class:`~prodsys.simulation.process_matcher.ProcessMatcher`
(``transport_compatibility``).  That table already encodes per-hop transport
rights: a resource only appears for a hop if the links of its transport
process connect origin and target and no ``transport_access`` dependency on
the origin or target port excludes it (e.g. "only AGVs may unload at this
input").

Planning code outside the simulation (e.g. a scheduler) must obey the same
rights.  Re-implementing the route search would let plan and simulation drift
apart, so this module builds the simulation's own matcher and exports its table
with plain IDs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, Optional, Set, Tuple

from prodsys.models import processes_data, production_system_data

#: ``(origin_id, target_id, requested_process_id) -> {resource_id: offered_process_id}``
HopTable = Dict[Tuple[str, str, str], Dict[str, str]]


def capability_transport_process_ids(
    ps_data: production_system_data.ProductionSystemData,
) -> Set[str]:
    """IDs of products' transport processes that are ``RequiredCapabilityProcess``es.

    Such a product does not name the process (and with it the speed) that
    moves it: every transport process offering the capability qualifies, e.g.
    one per vehicle type.  Which resource serves a hop, and with which of
    its processes, is in the table (:func:`compute_transport_compatibility`).
    """
    capability_ids = {
        p.ID
        for p in ps_data.process_data or []
        if isinstance(p, processes_data.RequiredCapabilityProcessData)
    }
    return {
        p.transport_process
        for p in ps_data.product_data or []
        if getattr(p, "transport_process", None) in capability_ids
    }


def product_transport_process_ids(
    ps_data: production_system_data.ProductionSystemData,
) -> Set[str]:
    """IDs of the products' transport processes."""
    return {
        p.transport_process
        for p in ps_data.product_data or []
        if getattr(p, "transport_process", None)
    }


@dataclass
class TransportCompatibility:
    """ID-based view of the simulation's transport compatibility table."""

    hops: HopTable = field(default_factory=dict)

    def allowed(self, origin_id: str, target_id: str, requested_process_id: str) -> Dict[str, str]:
        """``{resource_id: offered_process_id}`` allowed for one hop (empty if none)."""
        return self.hops.get((origin_id, target_id, requested_process_id), {})

    def is_allowed(
        self,
        resource_id: str,
        origin_ids: Iterable[str],
        target_ids: Iterable[str],
        requested_process_id: str,
    ) -> bool:
        """True if ``resource_id`` may serve any hop from ``origin_ids`` to ``target_ids``."""
        targets = list(target_ids)
        for o in origin_ids:
            for t in targets:
                if resource_id in self.hops.get((o, t, requested_process_id), {}):
                    return True
        return False

    def resources_offering(self, requested_process_id: str) -> Dict[str, str]:
        """``{resource_id: offered_process_id}`` over all hops of one requested process."""
        out: Dict[str, str] = {}
        for (_, _, rp), mapping in self.hops.items():
            if rp != requested_process_id:
                continue
            for rid, pid in mapping.items():
                out.setdefault(rid, pid)
        return out


def compute_transport_compatibility(
    ps_data: production_system_data.ProductionSystemData,
    requested_process_ids: Optional[Iterable[str]] = None,
) -> TransportCompatibility:
    """Build the simulation's transport compatibility table for ``ps_data``.

    Args:
        ps_data: The production system. It is copied, the caller's object is not
            modified.
        requested_process_ids: Requested transport processes to export. Defaults
            to every product's ``transport_process``.

    Returns:
        The table keyed by origin ID, target ID and requested process ID.
    """
    from prodsys.simulation import runner as runner_module

    data = ps_data.model_copy(deep=True)
    if requested_process_ids is None:
        requested_process_ids = product_transport_process_ids(data)
    requested = set(requested_process_ids)

    sim_runner = runner_module.Runner(production_system_data=data)
    sim_runner.initialize_simulation()
    matcher = sim_runner.router_factory.process_matcher

    signature_to_ids: Dict[str, Set[str]] = {}
    for pid in requested:
        proc = sim_runner.process_factory.get_process(pid)
        if proc is None:
            continue
        signature_to_ids.setdefault(proc.get_process_signature(), set()).add(pid)

    hops: HopTable = {}
    for key, pairs in matcher.transport_compatibility.items():
        for requested_pid in signature_to_ids.get(key.process_signature, ()):
            mapping = hops.setdefault((key.origin_id, key.target_id, requested_pid), {})
            for resource, offered in pairs:
                mapping.setdefault(resource.data.ID, offered.data.ID)
    return TransportCompatibility(hops=hops)
