"""Fault catalog: what can be injected, and what an operator should then observe."""

from dataclasses import dataclass
from enum import StrEnum


class ScenarioName(StrEnum):
    THERMAL_THROTTLE = "thermal_throttle"
    POWER_CAP = "power_cap"
    POWER_BRAKE = "power_brake"
    ECC_CORRECTABLE = "ecc_correctable"
    ECC_UNCORRECTABLE = "ecc_uncorrectable"
    GPU_MISSING = "gpu_missing"
    NVLINK_ERRORS = "nvlink_errors"
    PCIE_DEGRADED = "pcie_degraded"
    RDMA_LINK_DOWN = "rdma_link_down"
    BMC_UNREACHABLE = "bmc_unreachable"
    FIRMWARE_MISMATCH = "firmware_mismatch"


class Scope(StrEnum):
    NODE = "node"
    GPU = "gpu"  # for rdma_link_down the index selects the port on that GPU's rail


@dataclass(frozen=True)
class ScenarioSpec:
    scope: Scope
    supports_intensity: bool
    injected_fault: str
    observable: str


CATALOG: dict[ScenarioName, ScenarioSpec] = {
    ScenarioName.THERMAL_THROTTLE: ScenarioSpec(
        Scope.GPU,
        True,
        "Heat transfer from one GPU to its heatsink degrades.",
        "Temperature climbs over about a minute, thermal clock-event bits set, SM clock falls.",
    ),
    ScenarioName.POWER_CAP: ScenarioSpec(
        Scope.GPU,
        True,
        "The configured board power limit is lowered.",
        "Both power limits drop, SW power-cap bit set, SM clock falls, GPU runs cooler.",
    ),
    ScenarioName.POWER_BRAKE: ScenarioSpec(
        Scope.NODE,
        False,
        "One PSU fails and the platform asserts hardware power brake.",
        "All GPUs on the node show the HW power-brake bit; the BMC reports one unhealthy PSU.",
    ),
    ScenarioName.ECC_CORRECTABLE: ScenarioSpec(
        Scope.GPU,
        True,
        "A memory region returns correctable single-bit errors.",
        "The SBE counter climbs steadily. No XID, no performance change.",
    ),
    ScenarioName.ECC_UNCORRECTABLE: ScenarioSpec(
        Scope.GPU,
        False,
        "One uncorrectable memory error occurs.",
        "DBE counter +1, last XID 94, one row remap recorded and pending until a GPU reset.",
    ),
    ScenarioName.GPU_MISSING: ScenarioSpec(
        Scope.GPU,
        False,
        "A GPU drops off the PCIe bus.",
        "All series for that GPU stop. No error metric appears: absence is the signal.",
    ),
    ScenarioName.NVLINK_ERRORS: ScenarioSpec(
        Scope.GPU,
        True,
        "Some NVLink links on one GPU take errors and stop carrying traffic.",
        "CRC, replay and recovery counters climb, throughput falls, last XID 74.",
    ),
    ScenarioName.PCIE_DEGRADED: ScenarioSpec(
        Scope.GPU,
        False,
        "The PCIe link retrains from x16 to x8.",
        "Link width reads 8, replay counter climbs, PCIe throughput ceiling halves.",
    ),
    ScenarioName.RDMA_LINK_DOWN: ScenarioSpec(
        Scope.GPU,
        False,
        "One RoCE port loses link.",
        "Port state 1 (down), physical state 2 (polling), byte counters stop, link_downed +1.",
    ),
    ScenarioName.BMC_UNREACHABLE: ScenarioSpec(
        Scope.NODE,
        False,
        "The BMC stops answering on the management network.",
        "gii_bmc_up is 0 and other BMC series vanish while GPU telemetry continues.",
    ),
    ScenarioName.FIRMWARE_MISMATCH: ScenarioSpec(
        Scope.NODE,
        False,
        "A node carries a BMC firmware version that is not the baseline.",
        "gii_firmware_info for that node differs from the inventory baseline.",
    ),
}
