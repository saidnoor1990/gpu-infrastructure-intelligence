"""A node reports fewer GPUs than it should.

A lost GPU sends no error. Its metrics simply stop, so the only way to notice is to compare
what reports with what inventory says should exist.
"""

from ..models import Command, Evidence, Finding, Hypothesis, Severity
from ..prometheus import Prometheus, Sample

HISTORY = "1h"
EXPECTED = "gii_inventory_expected_gpus"
SEEN = "DCGM_FI_DEV_GPU_TEMP_CELSIUS"  # any metric that every GPU always reports
PSU = "gii_bmc_psu_healthy"

# Only nodes whose exporter answers (up == 1) are counted. If the exporter is down we know
# nothing about its GPUs, and the engine reports that as a blind spot instead.
MISSING = (
    f"max by (node, customer) ({EXPECTED}) - on (node) group_left () "
    f'(count by (node) ({SEEN}) or on (node) (0 * (up{{job="dcgm"}} == 1))) > 0'
)


def diagnose(prom: Prometheus) -> list[Finding]:
    return [_finding(prom, s) for s in prom.query(MISSING)]


def _finding(prom: Prometheus, sample: Sample) -> Finding:
    node, missing = sample.labels["node"], int(sample.value)
    where = f'{{node="{node}"}}'
    unknown = [
        "Why it is gone. A GPU that has stopped reporting cannot say what happened to it.",
        "Whether XID 79 (fallen off the bus) was logged. That is in the node's kernel log.",
    ]

    expected_query = f"max by (node) ({EXPECTED}{where})"
    expected = prom.value(expected_query)
    total = "an unknown number of" if expected is None else f"{expected:.0f}"
    evidence = [
        Evidence(f"Inventory expects {total} GPUs", expected_query),
        Evidence(f"{missing} of them not reporting", f"count({SEEN}{where})"),
    ]

    # Identify the GPU by UUID. Index numbers can shift after a reboot; UUIDs do not.
    query = f"last_over_time({SEEN}{where}[{HISTORY}]) unless on (UUID) {SEEN}{where}"
    lost = {s.labels.get("UUID", "?"): s.labels.get("gpu", "?") for s in prom.query(query)}
    for uuid, index in sorted(lost.items(), key=lambda item: item[1]):
        evidence.append(Evidence(f"Last seen in the past {HISTORY}: GPU {index}, {uuid}", query))
    if not lost:
        unknown.append(f"Which GPU it is: nothing was seen in the past {HISTORY}.")

    ruled_out = [
        Evidence("Crashed exporter: it is up and answering", f'up{{job="dcgm",node="{node}"}}')
    ]
    query = f"count({PSU}{where} == 0) or 0 * max({PSU}{where})"
    bad_psus = prom.value(query)
    if bad_psus is None:
        unknown.append("Whether power is a factor: no power supply data.")
    elif bad_psus > 0:
        evidence.append(Evidence(f"{bad_psus:.0f} power supply unhealthy on this node", query))
    else:
        ruled_out.append(Evidence("Failed power supply: all report healthy", query))

    if expected is not None and missing >= expected:
        hypotheses = [
            Hypothesis(
                "Something all the GPUs share: driver, baseboard or its power",
                "Run nvidia-smi. If it cannot talk to the driver, start there, not with a GPU",
            )
        ]
    else:
        evidence.append(Evidence("The other GPUs on this node still report", f"{SEEN}{where}"))
        hypotheses = [
            Hypothesis(
                "The GPU dropped off the PCIe bus",
                "It is absent from lspci as well as nvidia-smi",
            ),
            Hypothesis(
                "The GPU is on the bus but the driver cannot use it",
                "lspci lists it but nvidia-smi does not",
            ),
        ]

    return Finding(
        rule="gpu_missing",
        target=node,
        severity=Severity.CRITICAL,
        node=node,
        customer=sample.labels.get("customer", "unknown"),
        summary=f"{missing} of {total} GPUs not reporting",
        why_severity="The customer has fewer GPUs than expected. Any job that was using a lost"
        " GPU has probably failed.",
        evidence=evidence,
        ruled_out=ruled_out,
        hypotheses=hypotheses,
        unknown=unknown,
        commands=[
            Command("nvidia-smi -L", "GPUs the driver can see, with UUIDs"),
            Command("lspci -d 10de:", "NVIDIA devices on the PCIe bus (10de is NVIDIA's ID)"),
            Command("sudo dmesg -T | grep -i 'NVRM: Xid'", "Look for XID 79 near the time it left"),
            Command("sudo ipmitool sel elist | tail -20", "Recent hardware events from the BMC"),
            Command("sudo ipmitool chassis power cycle", "Re-detect the GPU", disruptive=True),
        ],
        validation=[
            f"count({SEEN}{where}) equals {total}",
            "The same UUID is back, or inventory was updated with the replacement",
            "It stays present under load and after another reboot",
        ],
    )
