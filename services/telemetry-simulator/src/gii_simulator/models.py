"""State of the simulated fleet. Plain data, no behaviour."""

from dataclasses import dataclass, field
from ipaddress import IPv4Network


@dataclass(frozen=True)
class GpuProfile:
    """Simulation parameters for one GPU model.

    The shape follows an 8-GPU HGX H100 SXM5 node. The temperature thresholds are
    simulation assumptions: on real hardware they depend on the board and VBIOS, so
    read them from the device (nvidia-smi -q -d TEMPERATURE) and never hard-code them.
    """

    model_name: str = "NVIDIA H100 80GB HBM3"
    fb_total_bytes: int = 81_559 * 1024**2
    fb_reserved_bytes: int = 600 * 1024**2
    power_limit_watts: float = 700.0
    idle_watts: float = 75.0
    sm_clock_max_hz: float = 1980e6
    sm_clock_idle_hz: float = 345e6
    mem_clock_hz: float = 2619e6
    pcie_gen: int = 5
    pcie_width: int = 16
    nvlink_count: int = 18
    nvlink_peak_bytes_per_second: float = 900e9
    sw_thermal_celsius: float = 85.0
    slowdown_celsius: float = 90.0


@dataclass(frozen=True)
class Customer:
    name: str
    nodes: int
    subnet: IPv4Network


@dataclass
class Gpu:
    index: int
    uuid: str
    pci_bus_id: str
    # Fixed per-GPU variation so 128 GPUs do not look identical.
    thermal_resistance: float
    fb_used_fraction: float

    utilization: float = 0.0
    power_watts: float = 75.0
    temperature_celsius: float = 32.0
    sm_clock_hz: float = 345e6
    thermal_factor: float = 1.0
    clock_event_reasons: int = 0
    power_limit_requested_watts: float = 700.0
    power_limit_enforced_watts: float = 700.0
    pcie_width: int = 16
    pcie_bytes_per_second: float = 0.0
    nvlink_bytes_per_second: float = 0.0
    present: bool = True

    # Cumulative counters. Floats, so fractional rates accumulate correctly.
    energy_joules: float = 0.0
    thermal_throttle_seconds: float = 0.0
    power_throttle_seconds: float = 0.0
    pcie_replays: float = 0.0
    ecc_sbe: float = 0.0
    ecc_dbe: float = 0.0
    nvlink_crc_errors: float = 0.0
    nvlink_replays: float = 0.0
    nvlink_recoveries: float = 0.0
    rows_remapped_uncorrectable: int = 0
    row_remap_pending: bool = False
    # Like the real field, this holds only the most recent XID, not a history.
    last_xid: int = 0


@dataclass
class RdmaPort:
    index: int
    device: str
    rate_bytes_per_second: float = 400e9 / 8
    active: bool = True
    rx_bytes: float = 0.0
    tx_bytes: float = 0.0
    link_downed: int = 0


@dataclass
class Node:
    name: str
    workload_utilization: float
    gpus: list[Gpu]
    rdma_ports: list[RdmaPort]
    firmware: dict[str, str]
    customer: str = "Unassigned"
    subnet: str = ""
    ip: str = ""
    bmc_ip: str = ""
    inlet_celsius: float = 24.0
    bmc_reachable: bool = True
    psu_healthy: dict[str, bool] = field(
        default_factory=lambda: {f"PSU{i}": True for i in range(6)}
    )
