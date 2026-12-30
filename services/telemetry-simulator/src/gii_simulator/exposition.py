"""Render simulator state in the Prometheus text exposition format (0.0.4).

Hand-written because prometheus_client forces counters to end in lowercase `_total`,
while NVIDIA's names end in `_TOTAL`. Output is checked by a real parser in the tests.

Naming rule: DCGM_* names come from dcgm-exporter 4.10.0 and node_infiniband_* names from
node_exporter. Anything this project defines itself starts with gii_. See contracts/.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

from .engine import DRIVER_VERSION, FIRMWARE_BASELINE, FleetEngine
from .models import Gpu, Node, RdmaPort

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _escape(value: str) -> str:
    return value.replace("\\", r"\\").replace("\n", r"\n").replace('"', r"\"")


@dataclass
class _Family:
    kind: str
    help: str
    samples: list[tuple[dict[str, str], float]] = field(default_factory=list)


class Exposition:
    """Groups samples by metric name, as the format requires."""

    def __init__(self) -> None:
        self._families: dict[str, _Family] = {}

    def add(
        self, name: str, kind: str, help_: str, value: float, labels: Mapping[str, str]
    ) -> None:
        family = self._families.setdefault(name, _Family(kind, help_))
        # Every sample says it is synthetic, even if someone scrapes it by hand.
        family.samples.append(({**labels, "simulated": "true"}, value))

    def render(self) -> str:
        return "".join(self._lines())

    def _lines(self) -> Iterator[str]:
        for name, family in self._families.items():
            yield f"# HELP {name} {family.help}\n# TYPE {name} {family.kind}\n"
            for labels, value in family.samples:
                pairs = ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items())
                yield f"{name}{{{pairs}}} {float(value)!r}\n"


def render_dcgm(engine: FleetEngine, node: Node) -> str:
    out = Exposition()
    for gpu in node.gpus:
        if gpu.present:
            _add_gpu(out, engine, node, gpu)
    return out.render()


def _add_gpu(out: Exposition, engine: FleetEngine, node: Node, gpu: Gpu) -> None:
    p = engine.profile
    labels = {
        "gpu": str(gpu.index),
        "UUID": gpu.uuid,
        "pci_bus_id": gpu.pci_bus_id,
        "device": f"nvidia{gpu.index}",
        "modelName": p.model_name,
        "hostname": node.name,
        "DCGM_FI_SYSTEM_DRIVER_VERSION": DRIVER_VERSION,
    }
    used = int((p.fb_total_bytes - p.fb_reserved_bytes) * gpu.fb_used_fraction)
    gauges: list[tuple[str, str, float]] = [
        ("SM_CLOCK_HERTZ", "SM clock frequency in hertz.", gpu.sm_clock_hz),
        ("MEMORY_CLOCK_HERTZ", "Memory clock frequency in hertz.", p.mem_clock_hz),
        ("SM_MAX_CLOCK_HERTZ", "Maximum SM clock in hertz.", p.sm_clock_max_hz),
        ("GPU_TEMP_CELSIUS", "GPU temperature (in C).", gpu.temperature_celsius),
        ("MEMORY_TEMP_CELSIUS", "Memory temperature (in C).", gpu.temperature_celsius + 8),
        (
            "GPU_TEMP_SLOWDOWN_CELSIUS",
            "GPU temperature at which clocks slow down (in C).",
            p.slowdown_celsius,
        ),
        ("BOARD_POWER_WATTS", "Power draw (in W).", gpu.power_watts),
        (
            "BOARD_POWER_LIMIT_REQUESTED_WATTS",
            "Configured board power limit (in W).",
            gpu.power_limit_requested_watts,
        ),
        (
            "BOARD_POWER_LIMIT_ENFORCED_WATTS",
            "Effective board power limit (in W).",
            gpu.power_limit_enforced_watts,
        ),
        ("GPU_UTIL_RATIO", "GPU utilization as a ratio.", gpu.utilization),
        ("FB_CAPACITY_BYTES", "Total framebuffer capacity in bytes.", p.fb_total_bytes),
        ("FB_USED_BYTES", "Used framebuffer memory in bytes.", used),
        ("FB_RESERVED_BYTES", "Reserved framebuffer memory in bytes.", p.fb_reserved_bytes),
        (
            "FB_FREE_BYTES",
            "Free framebuffer memory in bytes.",
            p.fb_total_bytes - p.fb_reserved_bytes - used,
        ),
        ("CLOCKS_EVENT_REASONS", "Current clock event reasons (bitmask).", gpu.clock_event_reasons),
        ("PCIE_LINK_GEN", "Current PCIe link generation.", p.pcie_gen),
        ("PCIE_LINK_WIDTH", "Current PCIe link width in lanes.", gpu.pcie_width),
        ("PCIE_MAX_LINK_WIDTH", "Maximum PCIe link width in lanes.", p.pcie_width),
        (
            "NVLINK_THROUGHPUT_BYTES_PER_SECOND",
            "Total NVLink throughput in bytes per second.",
            gpu.nvlink_bytes_per_second,
        ),
        ("XID_ERROR", "Value of the last XID error encountered.", gpu.last_xid),
        ("ROW_REMAP_PENDING", "Whether a row remap is pending a GPU reset.", gpu.row_remap_pending),
        ("ROW_REMAP_FAILED", "Whether remapping of rows has failed.", 0),
    ]
    counters: list[tuple[str, str, float]] = [
        ("GPU_ENERGY_JOULES_TOTAL", "GPU energy consumed in joules.", gpu.energy_joules),
        (
            "GPU_THERMAL_THROTTLE_SECONDS_TOTAL",
            "Time throttled by thermal policy in seconds.",
            gpu.thermal_throttle_seconds,
        ),
        (
            "GPU_POWER_THROTTLE_SECONDS_TOTAL",
            "Time throttled by power policy in seconds.",
            gpu.power_throttle_seconds,
        ),
        ("PCIE_REPLAY_TOTAL", "Total number of PCIe retries.", int(gpu.pcie_replays)),
        ("ECC_SBE_VOL_TOTAL", "Total single-bit volatile ECC errors.", int(gpu.ecc_sbe)),
        ("ECC_DBE_VOL_TOTAL", "Total double-bit volatile ECC errors.", int(gpu.ecc_dbe)),
        (
            "ROW_REMAP_UNCORRECTABLE_TOTAL",
            "Rows remapped for uncorrectable errors.",
            gpu.rows_remapped_uncorrectable,
        ),
        (
            "NVLINK_CRC_ERROR_TOTAL",
            "Total NVLink data-link CRC errors.",
            int(gpu.nvlink_crc_errors),
        ),
        ("NVLINK_REPLAY_TOTAL", "Total NVLink data-link replay errors.", int(gpu.nvlink_replays)),
        (
            "NVLINK_RECOVERY_TOTAL",
            "Total NVLink data-link recovery errors.",
            int(gpu.nvlink_recoveries),
        ),
    ]
    for name, help_, value in gauges:
        out.add(f"DCGM_FI_DEV_{name}", "gauge", help_, value, labels)
    for name, help_, value in counters:
        out.add(f"DCGM_FI_DEV_{name}", "counter", help_, value, labels)
    for direction in ("TX", "RX"):
        out.add(
            f"DCGM_FI_PROF_PCIE_{direction}_BYTES_PER_SECOND",
            "gauge",
            f"PCIe {direction} rate in bytes per second.",
            gpu.pcie_bytes_per_second,
            labels,
        )


def render_node(node: Node) -> str:
    out = Exposition()
    for port in node.rdma_ports:
        _add_port(out, node, port)
    return out.render()


def _add_port(out: Exposition, node: Node, port: RdmaPort) -> None:
    out.add(
        "node_infiniband_info",
        "gauge",
        "Non-numeric data from /sys/class/infiniband.",
        1,
        {
            "device": port.device,
            "board_id": "SIM0000000001",
            "firmware_version": node.firmware["hca"],
            "hca_type": "MT4129",
        },
    )
    labels = {"device": port.device, "port": "1"}
    rows: list[tuple[str, str, str, float]] = [
        ("state_id", "gauge", "Port state (1: down, 4: active).", 4 if port.active else 1),
        (
            "physical_state_id",
            "gauge",
            "Physical state (2: polling, 5: link up).",
            5 if port.active else 2,
        ),
        (
            "rate_bytes_per_second",
            "gauge",
            "Maximum signal transfer rate.",
            port.rate_bytes_per_second,
        ),
        ("port_data_received_bytes_total", "counter", "Data octets received.", port.rx_bytes),
        ("port_data_transmitted_bytes_total", "counter", "Data octets sent.", port.tx_bytes),
        ("link_downed_total", "counter", "Times the link went down.", port.link_downed),
    ]
    for name, kind, help_, value in rows:
        out.add(f"node_infiniband_{name}", kind, help_, value, labels)


def render_bmc(node: Node) -> str:
    """Project-defined metrics. The Redfish property each one maps to is in docs/telemetry.md."""
    out = Exposition()
    out.add(
        "gii_bmc_up", "gauge", "Whether the BMC answered the last poll.", node.bmc_reachable, {}
    )
    if not node.bmc_reachable:
        return out.render()
    out.add(
        "gii_bmc_temperature_celsius",
        "gauge",
        "Chassis temperature sensor reading.",
        node.inlet_celsius,
        {"sensor": "Inlet"},
    )
    for psu, healthy in node.psu_healthy.items():
        out.add(
            "gii_bmc_psu_healthy", "gauge", "1 when PSU Status.Health is OK.", healthy, {"psu": psu}
        )
    for component, version in node.firmware.items():
        out.add(
            "gii_firmware_info",
            "gauge",
            "Installed firmware version, value is always 1.",
            1,
            {"component": component, "version": version},
        )
    return out.render()


def render_inventory(engine: FleetEngine) -> str:
    """What the fleet *should* look like. Absence can only be detected against this."""
    out = Exposition()
    for name, node in engine.nodes.items():
        out.add(
            "gii_inventory_expected_gpus",
            "gauge",
            "GPUs this node should have.",
            engine.gpus_per_node,
            {"node": name, "customer": node.customer},
        )
    for name, node in engine.nodes.items():
        # Addresses live on one info series per node, not on every metric. Changing an address
        # then restarts one series instead of all of the node's series.
        out.add(
            "gii_inventory_node_info",
            "gauge",
            "Addresses planned for this node, value is always 1.",
            1,
            {
                "node": name,
                "customer": node.customer,
                "ip": node.ip,
                "subnet": node.subnet,
                "bmc_ip": node.bmc_ip,
            },
        )
    for component, version in FIRMWARE_BASELINE.items():
        out.add(
            "gii_inventory_firmware_baseline_info",
            "gauge",
            "Approved firmware version.",
            1,
            {"component": component, "version": version},
        )
    return out.render()


def render_self(engine: FleetEngine) -> str:
    """Simulator internals, including ground truth. Diagnostics must never read this job."""
    out = Exposition()
    out.add("gii_simulator_ticks_total", "counter", "Simulation steps executed.", engine.ticks, {})
    out.add(
        "gii_simulator_active_scenarios",
        "gauge",
        "Number of injected faults.",
        len(engine.active),
        {},
    )
    for s in engine.active.values():
        out.add(
            "gii_simulator_scenario_active",
            "gauge",
            "Ground truth for one injected fault.",
            1,
            {"scenario": s.name, "node": s.node, "gpu": "" if s.gpu is None else str(s.gpu)},
        )
    return out.render()
