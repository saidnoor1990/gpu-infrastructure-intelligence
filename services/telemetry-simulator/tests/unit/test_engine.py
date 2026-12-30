import pytest

from gii_simulator.config import Settings, parse_customers
from gii_simulator.engine import (
    REASON_HW_POWER_BRAKE,
    REASON_SW_POWER_CAP,
    REASON_SW_THERMAL,
    ConflictError,
    FleetEngine,
    InvalidRequestError,
    TargetNotFoundError,
)
from gii_simulator.scenarios import CATALOG, Scope
from gii_simulator.scenarios import ScenarioName as S

NODE = "sim-gpu-01"


@pytest.fixture
def engine() -> FleetEngine:
    return FleetEngine(node_count=3)


def test_default_fleet_is_16_nodes_and_128_unique_gpus():
    engine = FleetEngine()
    uuids = {g.uuid for n in engine.nodes.values() for g in n.gpus}
    assert len(engine.nodes) == 16
    assert len(uuids) == 128


def test_same_seed_gives_same_fleet():
    a, b = FleetEngine(2, seed=7), FleetEngine(2, seed=7)
    a.advance(30)
    b.advance(30)
    assert a.nodes == b.nodes


def test_healthy_fleet_has_no_fault_signals():
    engine = FleetEngine()
    engine.advance(900)
    for node in engine.nodes.values():
        for g in node.gpus:
            assert g.clock_event_reasons == 0
            assert 30 < g.temperature_celsius < engine.profile.sw_thermal_celsius
            assert (g.ecc_sbe, g.ecc_dbe, g.pcie_replays, g.nvlink_crc_errors) == (0, 0, 0, 0)


def test_thermal_fault_heats_then_throttles_only_the_target(engine):
    gpu, neighbour = engine.nodes[NODE].gpus[:2]
    before = gpu.temperature_celsius
    engine.inject(S.THERMAL_THROTTLE, NODE, 0)
    engine.advance(1)
    assert gpu.clock_event_reasons == 0  # heat takes time; no instant symptom
    engine.advance(120)
    assert gpu.temperature_celsius > before + 15
    assert gpu.clock_event_reasons & REASON_SW_THERMAL
    assert gpu.sm_clock_hz < engine.profile.sm_clock_max_hz
    assert gpu.thermal_throttle_seconds > 0
    assert neighbour.clock_event_reasons == 0


def test_thermal_fault_recovers_after_clear(engine):
    s = engine.inject(S.THERMAL_THROTTLE, NODE, 0)
    engine.advance(180)
    engine.clear(s.id)
    engine.advance(300)
    gpu = engine.nodes[NODE].gpus[0]
    assert gpu.clock_event_reasons == 0
    assert gpu.sm_clock_hz == engine.profile.sm_clock_max_hz


def test_power_cap_slows_clocks_but_runs_cooler(engine):
    gpu = engine.nodes[NODE].gpus[0]
    before = gpu.temperature_celsius
    engine.inject(S.POWER_CAP, NODE, 0)
    engine.advance(120)
    assert gpu.clock_event_reasons == REASON_SW_POWER_CAP
    assert gpu.power_watts < gpu.power_limit_enforced_watts + 10
    assert gpu.temperature_celsius < before  # this is what separates it from a thermal fault


def test_power_brake_hits_every_gpu_on_the_node(engine):
    engine.inject(S.POWER_BRAKE, NODE)
    engine.advance(1)
    node = engine.nodes[NODE]
    assert all(g.clock_event_reasons & REASON_HW_POWER_BRAKE for g in node.gpus)
    assert list(node.psu_healthy.values()).count(False) == 1


def test_uncorrectable_ecc_stays_pending_until_reset(engine):
    s = engine.inject(S.ECC_UNCORRECTABLE, NODE, 2)
    gpu = engine.nodes[NODE].gpus[2]
    with pytest.raises(ConflictError):
        engine.simulated_gpu_reset(NODE, 2)
    engine.clear(s.id)
    assert (gpu.ecc_dbe, gpu.last_xid, gpu.row_remap_pending) == (1, 94, True)
    engine.simulated_gpu_reset(NODE, 2)
    assert (gpu.ecc_dbe, gpu.last_xid, gpu.row_remap_pending) == (0, 0, False)
    assert gpu.rows_remapped_uncorrectable == 1  # a remap is permanent


def test_counters_never_decrease_while_faults_come_and_go(engine):
    gpu = engine.nodes[NODE].gpus[0]
    last = (0.0, 0.0, 0.0)
    for _ in range(3):
        ids = [
            engine.inject(n, NODE, 0).id
            for n in (S.ECC_CORRECTABLE, S.NVLINK_ERRORS, S.PCIE_DEGRADED)
        ]
        engine.advance(10)
        for i in ids:
            engine.clear(i)
        engine.advance(10)
        now = (gpu.ecc_sbe, gpu.nvlink_crc_errors, gpu.pcie_replays)
        assert all(n > p for n, p in zip(now, last, strict=True))
        last = now


def test_rdma_down_stops_only_that_ports_counters(engine):
    engine.inject(S.RDMA_LINK_DOWN, NODE, 3)
    ports = engine.nodes[NODE].rdma_ports
    down, up = ports[3].rx_bytes, ports[4].rx_bytes
    engine.advance(5)
    assert ports[3].rx_bytes == down
    assert ports[4].rx_bytes > up


def test_duration_expires_on_its_own(engine):
    engine.inject(S.BMC_UNREACHABLE, NODE, duration_seconds=5)
    engine.advance(4)
    assert not engine.nodes[NODE].bmc_reachable
    engine.advance(2)
    assert engine.nodes[NODE].bmc_reachable
    assert not engine.active


@pytest.mark.parametrize("name", list(S))
def test_every_scenario_can_be_injected_and_cleared(engine, name):
    gpu = 0 if CATALOG[name].scope is Scope.GPU else None
    s = engine.inject(name, NODE, gpu)
    with pytest.raises(ConflictError):
        engine.inject(name, NODE, gpu)
    engine.advance(5)
    engine.clear(s.id)
    engine.advance(5)
    assert not engine.active


@pytest.mark.parametrize(
    ("args", "error"),
    [
        ((S.GPU_MISSING, "nope", 0), TargetNotFoundError),
        ((S.GPU_MISSING, NODE, 8), TargetNotFoundError),
        ((S.GPU_MISSING, NODE, None), InvalidRequestError),
        ((S.BMC_UNREACHABLE, NODE, 1), InvalidRequestError),
        ((S.GPU_MISSING, NODE, 0, 0.5), InvalidRequestError),
    ],
)
def test_bad_requests_are_rejected(engine, args, error):
    with pytest.raises(error):
        engine.inject(*args)
    assert not engine.active


def test_customers_own_nodes_in_order_and_the_rest_are_unassigned():
    engine = FleetEngine(node_count=4, customers=parse_customers("A:2,B:1:10.30.0.0/24"))
    nodes = list(engine.nodes.values())
    assert [n.customer for n in nodes] == ["A", "A", "B", "Unassigned"]
    assert [n.ip for n in nodes] == ["10.20.1.11", "10.20.1.12", "10.30.0.11", "10.20.0.11"]
    assert [n.bmc_ip for n in nodes] == [f"10.10.0.{i}" for i in range(11, 15)]


@pytest.mark.parametrize(
    "text",
    [
        "A",
        "A:0",
        ":3",
        "A:x",
        "A:1,A:2",
        "A:1:10.0.0.0/24:x",
        "A:1:10.0.0.5/24",  # host address, not a network
        "A:1:8.8.8.0/24",  # public
        "A:5:10.0.0.0/28",  # .15 would be the broadcast address
        "A:1:10.10.0.0/16",  # overlaps the BMC network
        "A:1:10.5.0.0/16,B:1:10.5.1.0/24",
    ],
)
def test_bad_customer_lists_are_rejected(text):
    with pytest.raises(ValueError):
        Settings(customers=text)


def test_a_subnet_can_be_filled_to_the_last_usable_address():
    engine = FleetEngine(node_count=4, customers=parse_customers("A:4:10.0.0.0/28"))
    assert [n.ip for n in engine.nodes.values()][-1] == "10.0.0.14"
