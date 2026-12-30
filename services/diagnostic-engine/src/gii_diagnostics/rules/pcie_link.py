"""PCIe link running with fewer lanes than it should.

The GPU still works, so nothing crashes. It just moves data to and from the host more slowly.
"""

from collections import Counter

from ..models import Command, Evidence, Finding, Hypothesis, Severity
from ..prometheus import Prometheus, Sample

# Each GPU is compared with the maximum it reports for itself. The first version used a fixed 16,
# which would have called a healthy RTX 4060 (x8 by design) broken. The fixed number remains only
# for exporters that do not publish the maximum.
FALLBACK_LANES = 16

WINDOW = "2m"
WIDTH = "DCGM_FI_DEV_PCIE_LINK_WIDTH"
MAX_WIDTH = "DCGM_FI_DEV_PCIE_MAX_LINK_WIDTH"
REPLAYS = "DCGM_FI_DEV_PCIE_REPLAY_TOTAL"
TRAFFIC = "DCGM_FI_PROF_PCIE_TX_BYTES_PER_SECOND"
CLOCK = "DCGM_FI_DEV_SM_CLOCK_HERTZ"
CLOCK_MAX = "DCGM_FI_DEV_SM_MAX_CLOCK_HERTZ"
# Both metrics come from the same exporter with the same labels, so no `on ()` is needed. Adding
# one would drop the node and customer labels from the result.
DEGRADED = f"{WIDTH} < {MAX_WIDTH} or ({WIDTH} unless {MAX_WIDTH}) < {FALLBACK_LANES}"


def diagnose(prom: Prometheus) -> list[Finding]:
    degraded = prom.query(DEGRADED)
    affected = Counter(s.labels["node"] for s in degraded)
    return [_finding(prom, s, affected[s.labels["node"]]) for s in degraded]


def _finding(prom: Prometheus, sample: Sample, affected: int) -> Finding:
    node, gpu = sample.labels["node"], sample.labels["gpu"]
    where = f'{{node="{node}",gpu="{gpu}"}}'
    lanes = f"x{sample.value:.0f}"
    maximum = prom.value(f"{MAX_WIDTH}{where}")
    expected = f"x{maximum or FALLBACK_LANES:.0f}"
    evidence = [Evidence(f"Link is {lanes}, this GPU supports {expected}", f"{WIDTH}{where}")]
    ruled_out: list[Evidence] = []
    unknown = ["Which part is at fault. Metrics show the link is narrow, not why."]

    if maximum is None:
        unknown.append("The GPU's real maximum: not published, so x16 was assumed.")

    # Is data being re-sent? That points to a poor signal rather than a settings problem.
    query = f"increase({REPLAYS}{where}[{WINDOW}])"
    replays = prom.value(query)
    if replays is None:
        unknown.append("Whether data is being re-sent: no replay data.")
    elif replays > 0:
        evidence.append(Evidence(f"About {replays:.0f} replays in the last {WINDOW}", query))
    else:
        ruled_out.append(Evidence("Active link errors: no recent replays", query))

    # Does it cost bandwidth now? Compare with the typical GPU on the same node.
    query = f'{TRAFFIC}{where} / on (node) quantile by (node) (0.5, {TRAFFIC}{{node="{node}"}})'
    share = prom.value(query)
    if share is None:
        unknown.append("Whether traffic is reduced: no throughput data.")
    elif share < 0.9:
        evidence.append(Evidence(f"PCIe traffic is {share:.0%} of its neighbours", query))
    else:
        ruled_out.append(Evidence(f"Reduced traffic now: {share:.0%} of its neighbours", query))

    query = f"{CLOCK}{where} / {CLOCK_MAX}{where}"
    clock = prom.value(query)
    if clock is None:
        unknown.append("Whether the GPU itself is slow: no clock data.")
    elif clock < 0.95:
        evidence.append(Evidence(f"SM clock is at {clock:.0%} of maximum", query))
    else:
        ruled_out.append(Evidence(f"Slow GPU core: SM clock is at {clock:.0%}", query))

    here = f'{{node="{node}"}}'
    query = f"count({WIDTH}{here} < {MAX_WIDTH}{here})"
    if affected > 1:
        evidence.append(Evidence(f"{affected} GPUs on {node} are affected", query))
        hypotheses = [
            Hypothesis(
                "Something they share: BIOS setting, PCIe switch, or a different server design",
                "Compare BIOS settings and link widths with a healthy node of the same model",
            )
        ]
    else:
        ruled_out.append(Evidence("Node-wide problem: only this GPU is affected", query))
        hypotheses = [
            Hypothesis(
                "The link negotiated badly at boot",
                f"After draining, power-cycle the node and see whether it returns to {expected}",
            ),
            Hypothesis(
                "A bad connection: seating, dirt, or a damaged connector or riser",
                "If a power cycle does not help, have it inspected and reseated, then recheck",
            ),
            Hypothesis(
                "Failing hardware: GPU, baseboard, or slot",
                "If the platform allows it, swap parts and see if the fault follows the GPU",
            ),
        ]

    # DCGM writes the PCI domain with 8 digits, lspci with 4.
    address = sample.labels.get("pci_bus_id", "")[4:] or "<pci address>"
    return Finding(
        rule="pcie_link",
        target=f"{node} GPU {gpu}",
        severity=Severity.WARNING,
        node=node,
        customer=sample.labels.get("customer", "unknown"),
        summary=f"PCIe link is running at {lanes} instead of {expected}",
        why_severity="The GPU works, but data transfers can be slower. It can wait for a ticket.",
        evidence=evidence,
        ruled_out=ruled_out,
        hypotheses=hypotheses,
        unknown=unknown,
        commands=[
            Command(
                "nvidia-smi --query-gpu=index,pcie.link.width.current,pcie.link.width.max"
                f" --format=csv -i {gpu}",
                "Current width next to the maximum this GPU and slot support",
            ),
            Command(
                f"sudo lspci -s {address} -vv | grep -E 'LnkCap|LnkSta'",
                "LnkCap is what the link can do, LnkSta is what it is doing",
            ),
            Command("sudo dmesg -T | grep -iE 'AER|pcie'", "PCIe errors in the kernel log"),
            Command("sudo ipmitool chassis power cycle", "Retrain every link", disruptive=True),
        ],
        validation=[
            f"{WIDTH}{where} reads {expected[1:]} after the repair and again after a reboot",
            f"increase({REPLAYS}{where}[{WINDOW}]) stays at 0 under load",
        ],
    )
