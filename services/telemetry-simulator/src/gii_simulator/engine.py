"""Fleet simulation.

Faults change *causes* (thermal resistance, power limit, link state). Symptoms such as
temperature, clocks and throttle bits then follow from one small physical model, so
related metrics stay consistent with each other the way they do on a real node.

The engine is synchronous and not thread-safe. The API runs everything on one event
loop and never awaits mid-update, so a scrape always sees a complete tick.
"""

import random
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .config import BMC_SUBNET, FIRST_HOST, SPARE_SUBNET
from .models import Customer, Gpu, GpuProfile, Node, RdmaPort
from .scenarios import CATALOG, ScenarioName, Scope

# DCGM_CLOCKS_EVENT_REASON_* bit values from NVIDIA/DCGM dcgm_fields.h.
REASON_SW_POWER_CAP = 0x04
REASON_HW_SLOWDOWN = 0x08
REASON_SW_THERMAL = 0x20
REASON_HW_THERMAL = 0x40
REASON_HW_POWER_BRAKE = 0x80

FIRMWARE_BASELINE = {"bmc": "SIM-BMC-1.4.0", "bios": "SIM-BIOS-2.1.0", "hca": "SIM-HCA-28.0.0"}
DRIVER_VERSION = "SIM-DRIVER-1.0"

THERMAL_TIME_CONSTANT_SECONDS = 20.0
MAX_STEP_SECONDS = 1.0


class EngineError(Exception):
    """Base for errors a caller can fix."""


class TargetNotFoundError(EngineError):
    pass


class InvalidRequestError(EngineError):
    pass


class ConflictError(EngineError):
    pass


@dataclass
class ActiveScenario:
    name: ScenarioName
    node: str
    gpu: int | None
    intensity: float
    remaining_seconds: float | None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class FleetEngine:
    def __init__(
        self,
        node_count: int = 16,
        gpus_per_node: int = 8,
        seed: int = 42,
        customers: Sequence[Customer] = (),
    ) -> None:
        self.profile = GpuProfile()
        self.gpus_per_node = gpus_per_node
        self._rng = random.Random(seed)  # noqa: S311 - simulation noise, not security
        self.nodes = {n.name: n for n in (self._build_node(i) for i in range(1, node_count + 1))}
        # Nodes beyond the listed customers stay "Unassigned", like spare capacity.
        owners = [(c.name, c.subnet, i) for c in customers for i in range(c.nodes)]
        for position, node in enumerate(self.nodes.values()):
            if position < len(owners):
                node.customer, subnet, offset = owners[position]
            else:
                subnet, offset = SPARE_SUBNET, position - len(owners)
            node.subnet = str(subnet)
            node.ip = str(subnet[FIRST_HOST + offset])
            node.bmc_ip = str(BMC_SUBNET[FIRST_HOST + position])
        self.active: dict[str, ActiveScenario] = {}
        self.ticks = 0
        # Settle temperatures so a fresh start does not look like a cold fleet warming up.
        self.advance(120)

    def _build_node(self, number: int) -> Node:
        rng = self._rng
        name = f"sim-gpu-{number:02d}"
        gpus = [
            Gpu(
                index=i,
                uuid=f"GPU-SIM-{number:02d}{i:02d}-{rng.getrandbits(48):012x}",
                pci_bus_id=f"00000000:{0x10 + i * 0x10:02X}:00.0",
                thermal_resistance=rng.uniform(0.050, 0.060),
                fb_used_fraction=rng.uniform(0.70, 0.92),
            )
            for i in range(self.gpus_per_node)
        ]
        ports = [RdmaPort(index=i, device=f"mlx5_{i}") for i in range(self.gpus_per_node)]
        # Roughly two thirds training nodes, one third lighter inference nodes.
        load = 0.90 if number % 3 else 0.60
        return Node(name, load, gpus, ports, dict(FIRMWARE_BASELINE))

    # ---- time -----------------------------------------------------------------

    def advance(self, seconds: float) -> None:
        while seconds > 1e-9:
            step = min(seconds, MAX_STEP_SECONDS)
            self._tick(step)
            seconds -= step

    def _tick(self, dt: float) -> None:
        self.ticks += 1
        for scenario in list(self.active.values()):
            if scenario.remaining_seconds is not None:
                scenario.remaining_seconds -= dt
                if scenario.remaining_seconds <= 0:
                    self.clear(scenario.id)
        for node in self.nodes.values():
            node.inlet_celsius += (24.0 - node.inlet_celsius) * 0.1 + self._rng.gauss(0, 0.05)
            for gpu in node.gpus:
                self._tick_gpu(node, gpu, dt)
            for port in node.rdma_ports:
                if port.active:
                    traffic = port.rate_bytes_per_second * 0.5 * node.workload_utilization * dt
                    port.rx_bytes += traffic * self._rng.uniform(0.9, 1.1)
                    port.tx_bytes += traffic * self._rng.uniform(0.9, 1.1)

    def _tick_gpu(self, node: Node, gpu: Gpu, dt: float) -> None:
        if not gpu.present:
            return
        p, rng = self.profile, self._rng
        thermal = self._find(ScenarioName.THERMAL_THROTTLE, node.name, gpu.index)
        power_cap = self._find(ScenarioName.POWER_CAP, node.name, gpu.index)
        brake = self._find(ScenarioName.POWER_BRAKE, node.name, None)
        sbe = self._find(ScenarioName.ECC_CORRECTABLE, node.name, gpu.index)
        nvlink = self._find(ScenarioName.NVLINK_ERRORS, node.name, gpu.index)
        pcie = self._find(ScenarioName.PCIE_DEGRADED, node.name, gpu.index)

        noise = rng.gauss(0, 0.015)
        gpu.utilization += (node.workload_utilization - gpu.utilization) * 0.2 + noise
        gpu.utilization = min(1.0, max(0.0, gpu.utilization))

        # Power limit: how far must clocks drop for this load to fit under the limit?
        limit = p.power_limit_watts - (400.0 * power_cap.intensity if power_cap else 0.0)
        gpu.power_limit_requested_watts = gpu.power_limit_enforced_watts = limit
        dynamic = max(1e-6, (p.power_limit_watts - p.idle_watts) * gpu.utilization)
        power_factor = min(1.0, (limit - p.idle_watts) / dynamic)

        # Thermal control: ease clocks down above the threshold, recover below it.
        if gpu.temperature_celsius >= p.sw_thermal_celsius:
            gpu.thermal_factor = max(0.2, gpu.thermal_factor - 0.03 * dt)
        elif gpu.temperature_celsius < p.sw_thermal_celsius - 2:
            gpu.thermal_factor = min(1.0, gpu.thermal_factor + 0.01 * dt)
        hw_thermal = gpu.temperature_celsius >= p.slowdown_celsius
        hw_factor = 0.5 if hw_thermal or brake else 1.0

        factor = min(power_factor, gpu.thermal_factor, hw_factor)
        reasons = 0
        if power_factor < 1.0:
            reasons |= REASON_SW_POWER_CAP
            gpu.power_throttle_seconds += dt
        if gpu.thermal_factor < 1.0:
            reasons |= REASON_SW_THERMAL
        if hw_thermal:
            reasons |= REASON_HW_THERMAL | REASON_HW_SLOWDOWN
        if brake:
            reasons |= REASON_HW_POWER_BRAKE | REASON_HW_SLOWDOWN
            gpu.power_throttle_seconds += dt
        if gpu.thermal_factor < 1.0 or hw_thermal:
            gpu.thermal_throttle_seconds += dt
        gpu.clock_event_reasons = reasons

        gpu.sm_clock_hz = p.sm_clock_max_hz * factor
        gpu.power_watts = p.idle_watts + dynamic * factor + rng.gauss(0, 2)
        gpu.energy_joules += gpu.power_watts * dt

        resistance = gpu.thermal_resistance * (1 + 2.0 * thermal.intensity if thermal else 1)
        target = node.inlet_celsius + resistance * gpu.power_watts
        gpu.temperature_celsius += (
            (target - gpu.temperature_celsius) * dt / THERMAL_TIME_CONSTANT_SECONDS
        )

        gpu.pcie_width = p.pcie_width // 2 if pcie else p.pcie_width
        # Gen5 carries roughly 4 GB/s per lane per direction.
        ceiling = gpu.pcie_width * 4e9
        gpu.pcie_bytes_per_second = min(ceiling * 0.9, 40e9 * gpu.utilization * factor)
        gpu.pcie_replays += 3.0 * dt if pcie else 0.0

        links_up = p.nvlink_count
        if nvlink:
            links_up -= max(1, round(p.nvlink_count * 0.5 * nvlink.intensity))
            gpu.nvlink_crc_errors += 20 * nvlink.intensity * dt
            gpu.nvlink_replays += 5 * nvlink.intensity * dt
            gpu.nvlink_recoveries += 0.5 * nvlink.intensity * dt
        gpu.nvlink_bytes_per_second = (
            p.nvlink_peak_bytes_per_second
            * 0.6
            * gpu.utilization
            * factor
            * links_up
            / p.nvlink_count
        )
        gpu.ecc_sbe += 2.0 * sbe.intensity * dt if sbe else 0.0

    # ---- faults ---------------------------------------------------------------

    def _find(self, name: ScenarioName, node: str, gpu: int | None) -> ActiveScenario | None:
        for s in self.active.values():
            if s.name is name and s.node == node and s.gpu == gpu:
                return s
        return None

    def get_node(self, name: str) -> Node:
        try:
            return self.nodes[name]
        except KeyError:
            raise TargetNotFoundError(f"unknown node '{name}'") from None

    def get_gpu(self, node: str, index: int) -> Gpu:
        gpus = self.get_node(node).gpus
        if not 0 <= index < len(gpus):
            raise TargetNotFoundError(f"node '{node}' has no GPU slot {index}")
        return gpus[index]

    def inject(
        self,
        name: ScenarioName,
        node: str,
        gpu: int | None = None,
        intensity: float | None = None,
        duration_seconds: float | None = None,
    ) -> ActiveScenario:
        spec = CATALOG[name]
        target = self.get_node(node)
        if spec.scope is Scope.GPU:
            if gpu is None:
                raise InvalidRequestError(f"'{name}' needs a gpu index")
            self.get_gpu(node, gpu)
        elif gpu is not None:
            raise InvalidRequestError(f"'{name}' applies to a whole node; omit gpu")
        if intensity is not None and not spec.supports_intensity:
            raise InvalidRequestError(f"'{name}' does not support intensity")
        if self._find(name, node, gpu):
            raise ConflictError(f"'{name}' is already active on that target")
        if (
            gpu is not None
            and not target.gpus[gpu].present
            and name is not (ScenarioName.RDMA_LINK_DOWN)
        ):
            raise ConflictError(f"GPU {gpu} on '{node}' is missing; clear gpu_missing first")

        scenario = ActiveScenario(name, node, gpu, intensity or 1.0, duration_seconds)
        self.active[scenario.id] = scenario
        self._on_start(scenario, target)
        return scenario

    def _on_start(self, s: ActiveScenario, node: Node) -> None:
        match s.name:
            case ScenarioName.BMC_UNREACHABLE:
                node.bmc_reachable = False
            case ScenarioName.FIRMWARE_MISMATCH:
                node.firmware["bmc"] = "SIM-BMC-1.2.0"
            case ScenarioName.POWER_BRAKE:
                node.psu_healthy["PSU0"] = False
        if s.gpu is None:
            return
        gpu, port = node.gpus[s.gpu], node.rdma_ports[s.gpu]
        match s.name:
            case ScenarioName.GPU_MISSING:
                gpu.present = False
            case ScenarioName.RDMA_LINK_DOWN:
                port.active = False
                port.link_downed += 1
            case ScenarioName.NVLINK_ERRORS:
                gpu.last_xid = 74
            case ScenarioName.ECC_UNCORRECTABLE:
                gpu.ecc_dbe += 1
                gpu.last_xid = 94
                gpu.rows_remapped_uncorrectable += 1
                gpu.row_remap_pending = True

    def clear(self, scenario_id: str) -> ActiveScenario:
        """Remove the cause. Counters, last XID and pending remaps deliberately remain."""
        s = self.active.pop(scenario_id, None)
        if s is None:
            raise TargetNotFoundError(f"no active scenario '{scenario_id}'")
        node = self.nodes[s.node]
        match s.name:
            case ScenarioName.BMC_UNREACHABLE:
                node.bmc_reachable = True
            case ScenarioName.FIRMWARE_MISMATCH:
                node.firmware["bmc"] = FIRMWARE_BASELINE["bmc"]
            case ScenarioName.POWER_BRAKE:
                node.psu_healthy["PSU0"] = True
            case ScenarioName.GPU_MISSING if s.gpu is not None:
                node.gpus[s.gpu].present = True
            case ScenarioName.RDMA_LINK_DOWN if s.gpu is not None:
                node.rdma_ports[s.gpu].active = True
        return s

    def simulated_gpu_reset(self, node: str, index: int) -> None:
        """Model what a GPU reset does to state: volatile ECC, last XID, pending remaps."""
        gpu = self.get_gpu(node, index)
        if any(s.node == node and s.gpu == index for s in self.active.values()):
            raise ConflictError("clear active scenarios on this GPU before resetting it")
        gpu.ecc_sbe = gpu.ecc_dbe = 0.0
        gpu.last_xid = 0
        gpu.row_remap_pending = False
