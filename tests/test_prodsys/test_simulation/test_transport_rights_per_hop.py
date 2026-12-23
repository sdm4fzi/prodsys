"""Per-hop transport rights for capability transports in the simulation.

Line: source -> A -> {B1 | B2} -> C -> sink with two vehicle classes (AGV, Human)
offering the capability ``wip``; the product requests ``rcp_wip``.

The rights are expressed in one of two ways (``rights_via``):

* ``"links"``: a station port is only attached to the links of the classes
  allowed there.
* ``"dependency"``: every port is attached to every class's links; a
  ``transport_access`` dependency on the port lists the allowed transport
  processes.

=========  ==========  ===========
station    input       output
=========  ==========  ===========
A          AGV         AGV + Human (configurable)
B1         AGV         Human
B2         Human       Human
C          Human       AGV + Human
=========  ==========  ===========
"""

from __future__ import annotations

import pytest

import prodsys.express as psx
from prodsys.models.dependency_data import TransportAccessDependencyData
from prodsys.models.port_data import PortInterfaceType
from prodsys.models.production_system_data import ProductionSystemData
from prodsys.simulation import runner as runner_module
from prodsys.util.transport_compatibility import (
    capability_transport_process_ids,
    compute_transport_compatibility,
)

AGV, HUMAN = "agv", "human"
#: the one vehicle of each class in this line
UNIT = {AGV: "Agv_1", HUMAN: "Human_1"}
OUT, IN = PortInterfaceType.OUTPUT, PortInterfaceType.INPUT

STATIONS = {
    #       location      process   input rights    output rights
    "A": ([4.0, 0.0], "pA", {AGV}, {AGV, HUMAN}),
    "B1": ([8.0, 4.0], "pB", {AGV}, {HUMAN}),
    "B2": ([8.0, -4.0], "pB", {HUMAN}, {HUMAN}),
    "C": ([12.0, 0.0], "pC", {HUMAN}, {AGV, HUMAN}),
}
NODES = {
    "n0": [0.0, 0.0],
    "nA": [4.0, 0.0],
    "nB": [8.0, 0.0],
    "nB1": [8.0, 4.0],
    "nB2": [8.0, -4.0],
    "nC": [12.0, 0.0],
    "n9": [16.0, 0.0],
}
AISLE = [("n0", "nA"), ("nA", "nB"), ("nB", "nB1"), ("nB", "nB2"), ("nB", "nC"), ("nC", "n9")]
STATION_NODE = {"A": "nA", "B1": "nB1", "B2": "nB2", "C": "nC"}


def build_model(
    a_output: frozenset = frozenset({AGV, HUMAN}),
    interarrival: float = 20.0,
    rights_via: str = "links",
) -> ProductionSystemData:
    """The line above; ``a_output`` sets who may load at A's output."""
    assert rights_via in ("links", "dependency", "none")
    rights = dict(STATIONS)
    loc, proc, ins, _ = rights["A"]
    rights["A"] = (loc, proc, ins, set(a_output))

    nodes = {nid: psx.Node(location=xy, ID=nid) for nid, xy in NODES.items()}
    processes = {
        pid: psx.ProductionProcess(
            time_model=psx.FunctionTimeModel("constant", dur, ID=f"tm_{pid}"), ID=pid
        )
        for pid, dur in (("pA", 5.0), ("pB", 30.0), ("pC", 5.0))
    }
    ltps = {
        cls: psx.LinkTransportProcess(
            time_model=psx.DistanceTimeModel(
                speed=speed, reaction_time=0.0, metric="euclidean", ID=f"tm_ltp_{cls}"
            ),
            capability="wip",
            ID=f"ltp_{cls}",
            links=[],
        )
        for cls, speed in ((AGV, 0.5), (HUMAN, 1.0))
    }
    rcp = psx.RequiredCapabilityProcess(capability="wip", ID="rcp_wip")

    stations = {}
    for sid, (xy, pid, _, _) in rights.items():
        res = psx.Resource(processes=[processes[pid]], location=xy, capacity=1, ID=sid)
        res.ports = [
            psx.Queue(ID=f"{sid}_input", capacity=0, location=xy, interface_type=IN),
            psx.Queue(ID=f"{sid}_output", capacity=0, location=xy, interface_type=OUT),
        ]
        stations[sid] = res

    units = {}
    for uid, cls in (("Agv_1", AGV), ("Human_1", HUMAN)):
        unit = psx.Resource(processes=[ltps[cls]], location=[0.0, 0.0], capacity=1, ID=uid)
        unit.ports = [
            psx.Queue(
                ID=f"{uid}_queue", capacity=0, location=[0.0, 0.0],
                interface_type=PortInterfaceType.INPUT_OUTPUT,
            )
        ]
        units[uid] = (unit, cls)

    product = psx.Product(process=[processes["pA"], processes["pB"], processes["pC"]],
                          transport_process=rcp, ID="P")
    source = psx.Source(
        product=product, ID="src", location=[0.0, 0.0],
        time_model=psx.FunctionTimeModel("constant", interarrival, ID="tm_arrival"),
    )
    source.ports = [psx.Queue(ID="src_output", capacity=0, location=[0.0, 0.0], interface_type=OUT)]
    sink = psx.Sink(product=product, ID="sink", location=[16.0, 0.0])
    sink.ports = [psx.Queue(ID="sink_input", capacity=0, location=[16.0, 0.0], interface_type=IN)]

    for cls, ltp in ltps.items():
        links = []

        def both(a, b):
            links.append([a, b])
            links.append([b, a])

        for a, b in AISLE:
            links.append([nodes[a], nodes[b]])
            links.append([nodes[b], nodes[a]])
        for sid, (_, _, ins, outs) in rights.items():
            node = nodes[STATION_NODE[sid]]
            if cls in ins or rights_via != "links":
                both(node, stations[sid].ports[0])
            if cls in outs or rights_via != "links":
                both(node, stations[sid].ports[1])
        for unit, ucls in units.values():
            if ucls == cls:
                both(nodes["n0"], unit.ports[0])
        both(nodes["n0"], source.ports[0])
        both(nodes["n9"], sink.ports[0])
        ltp.links = links

    system = psx.ProductionSystem(
        resources=[*stations.values(), *(u for u, _ in units.values())],
        sources=[source],
        sinks=[sink],
        ID="transport_rights_line",
    )
    ps = system.to_model()
    if rights_via == "dependency":
        add_access_dependencies(ps, rights)
    return ps


def add_access_dependencies(ps: ProductionSystemData, rights: dict) -> None:
    """One ``transport_access`` dependency per station port, as the rights table says."""
    ports = {q.ID: q for q in ps.port_data}
    for sid, (_, _, ins, outs) in rights.items():
        for port_id, classes in ((f"{sid}_input", ins), (f"{sid}_output", outs)):
            dep = TransportAccessDependencyData(
                ID=f"access_{port_id}",
                description=f"transport access at {port_id}",
                allowed_resources=sorted(UNIT[c] for c in classes),
            )
            ps.dependency_data.append(dep)
            ports[port_id].dependency_ids = [dep.ID]




def _run(ps: ProductionSystemData, time_range: float = 600.0):
    r = runner_module.Runner(production_system_data=ps.model_copy(deep=True))
    r.initialize_simulation()
    r.run(time_range)
    return r.event_logger.get_data_as_dataframe()


VIA = pytest.mark.parametrize("rights_via", ["links", "dependency"])


def test_capability_transport_ids():
    assert capability_transport_process_ids(build_model()) == {"rcp_wip"}


@VIA
def test_compatibility_table_follows_rights(rights_via):
    ps = build_model(rights_via=rights_via)
    table = compute_transport_compatibility(ps)
    assert table.allowed("src_output", "A_input", "rcp_wip") == {"Agv_1": "ltp_agv"}
    assert table.allowed("A_output", "B1_input", "rcp_wip") == {"Agv_1": "ltp_agv"}
    assert table.allowed("A_output", "B2_input", "rcp_wip") == {"Human_1": "ltp_human"}
    assert table.allowed("B2_output", "C_input", "rcp_wip") == {"Human_1": "ltp_human"}
    assert set(table.allowed("C_output", "sink_input", "rcp_wip")) == {"Agv_1", "Human_1"}
    assert table.resources_offering("rcp_wip") == {"Agv_1": "ltp_agv", "Human_1": "ltp_human"}
    # the caller's data is not modified
    assert ps == build_model(rights_via=rights_via)


def test_without_rights_every_class_serves_every_hop():
    table = compute_transport_compatibility(build_model(rights_via="none"))
    assert set(table.allowed("A_output", "B1_input", "rcp_wip")) == {"Agv_1", "Human_1"}
    assert set(table.allowed("A_output", "B2_input", "rcp_wip")) == {"Agv_1", "Human_1"}


def test_access_dependency_survives_json_round_trip(tmp_path):
    ps = build_model(rights_via="dependency")
    path = tmp_path / "model.json"
    ps.write(str(path))
    back = ProductionSystemData.read(str(path))
    deps = [d for d in back.dependency_data if d.ID == "access_B1_input"]
    assert len(deps) == 1 and isinstance(deps[0], TransportAccessDependencyData)
    assert deps[0].allowed_resources == ["Agv_1"]
    table = compute_transport_compatibility(back)
    assert table.allowed("A_output", "B1_input", "rcp_wip") == {"Agv_1": "ltp_agv"}


def test_access_dependencies_on_one_port_intersect():
    ps = build_model(rights_via="dependency")
    extra = TransportAccessDependencyData(
        ID="access_extra", description="", allowed_resources=["Human_1"]
    )
    ps.dependency_data.append(extra)
    port = next(q for q in ps.port_data if q.ID == "C_output")
    port.dependency_ids = [*port.dependency_ids, extra.ID]  # AGV+Human ∩ Human
    table = compute_transport_compatibility(ps)
    assert table.allowed("C_output", "sink_input", "rcp_wip") == {"Human_1": "ltp_human"}


def test_access_dependency_with_unknown_resource_is_rejected():
    ps = build_model(rights_via="dependency")
    ps.dependency_data[-1].allowed_resources = ["Agv_typo"]
    with pytest.raises(ValueError, match="Agv_typo"):
        compute_transport_compatibility(ps)


@VIA
@pytest.mark.parametrize("a_output", [frozenset({AGV, HUMAN}), frozenset({AGV})])
def test_simulation_finishes_all_products(a_output, rights_via):
    """With A's output AGV-only, B2 (Human-only input) is unreachable from A.

    Routing must then only offer B1; before, picking B2 raised
    "No resource available for transport".
    """
    df = _run(build_model(a_output, rights_via=rights_via))
    finished = df[df["Activity"] == "finished product"]["Product"].nunique()
    assert finished >= 5


@VIA
def test_unreachable_parallel_station_is_not_used(rights_via):
    df = _run(build_model(frozenset({AGV}), rights_via=rights_via))
    started = df[(df["Activity"] == "start state") & (df["State Type"].astype(str).str.contains("Production"))]
    assert "B2" not in set(started["Resource"])


def test_simulated_unloads_respect_access_dependencies():
    """Every delivery to a station input in the simulation is by an allowed class."""
    df = _run(build_model(rights_via="dependency"), time_range=1200.0)
    unloads = df[
        (df["State Type"].astype(str).str.contains("Unloading"))
        & (df["Activity"].astype(str).str.contains("start"))
        & (df["Resource"].isin(["Agv_1", "Human_1"]))
    ]
    allowed_in = {f"{sid}_input": ins for sid, (_, _, ins, _) in STATIONS.items()}
    seen = 0
    for rid, target in zip(unloads["Resource"], unloads["Target location"]):
        if target in allowed_in:
            seen += 1
            assert (AGV if rid == "Agv_1" else HUMAN) in allowed_in[target], (rid, target)
    assert seen > 0


def _first_loaded_segment(rights_via: str, agv_class_speed: float) -> float:
    """Duration of the AGV's first loaded aisle segment n0 -> nA (4 m), on the way src -> A."""
    ps = build_model(rights_via=rights_via)
    tm = next(t for t in ps.time_model_data if t.ID == "tm_ltp_agv")
    tm.speed = agv_class_speed
    df = _run(ps, time_range=200.0)
    rows = df[
        (df["Resource"] == "Agv_1")
        & (df["Origin location"] == "n0")
        & (df["Target location"] == "nA")
        & (df["Empty Transport"] == False)  # noqa: E712
    ]
    start = rows[rows["Activity"].astype(str).str.contains("start")]["Time"].min()
    end = rows[rows["Activity"].astype(str).str.contains("end")]["Time"].min()
    return end - start


@VIA
def test_vehicle_drives_at_its_own_process_speed(rights_via):
    """The AGV's transport process (0.5 m/s) sets its travel time, not the human's."""
    assert _first_loaded_segment(rights_via, 0.5) == pytest.approx(8.0)
    assert _first_loaded_segment(rights_via, 1.0) == pytest.approx(4.0)
