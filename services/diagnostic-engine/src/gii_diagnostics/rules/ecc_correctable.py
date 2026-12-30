"""Correctable (single-bit) ECC errors that are happening now.

The steps are the ones an engineer does by hand:
  1. find counters that are still climbing, not ones that are merely above zero
  2. check whether it is worse than it looks (uncorrectable errors, failed row remap)
  3. check whether jobs are being hurt (clock speed)
  4. compare with the other GPUs on the node
  5. say what is still unknown
"""

from collections import Counter

from ..models import Command, Evidence, Finding, Hypothesis, Severity
from ..prometheus import Prometheus, Sample

WINDOW = "2m"
SBE = "DCGM_FI_DEV_ECC_SBE_VOL_TOTAL"
DBE = "DCGM_FI_DEV_ECC_DBE_VOL_TOTAL"
REMAP_FAILED = "DCGM_FI_DEV_ROW_REMAP_FAILED"
CLOCK = "DCGM_FI_DEV_SM_CLOCK_HERTZ"
CLOCK_MAX = "DCGM_FI_DEV_SM_MAX_CLOCK_HERTZ"


def diagnose(prom: Prometheus) -> list[Finding]:
    live = prom.query(f"increase({SBE}[{WINDOW}]) > 0")
    affected = Counter(s.labels["node"] for s in live)
    return [_finding(prom, s, affected[s.labels["node"]]) for s in live]


def _finding(prom: Prometheus, sample: Sample, affected: int) -> Finding:
    node, gpu, recent = sample.labels["node"], sample.labels["gpu"], sample.value
    where = f'{{node="{node}",gpu="{gpu}"}}'
    unknown = [
        "Whether the memory is faulty. The errors are real, but metrics cannot show the cause.",
    ]
    evidence = [
        Evidence(
            f"About {recent:.0f} correctable errors in the last {WINDOW}",
            f"increase({SBE}{where}[{WINDOW}])",
        )
    ]
    ruled_out: list[Evidence] = []
    severity = Severity.WARNING
    why = "The hardware corrected every error and jobs run at full speed. It can wait for a ticket."

    # Impact on speed. Checked first so that a worse signal below can override the severity.
    clock_query = f"{CLOCK}{where} / {CLOCK_MAX}{where}"
    clock = prom.value(clock_query)
    if clock is None:
        unknown.append("Whether jobs are slowed: no clock data.")
    elif clock < 0.95:
        evidence.append(Evidence(f"SM clock is at {clock:.0%} of maximum", clock_query))
        why = "Errors are corrected, but this GPU is also slow. ECC may not be the reason."
    else:
        ruled_out.append(Evidence(f"Slowdown: SM clock is at {clock:.0%} of maximum", clock_query))

    # Signals that would make this urgent.
    for metric, bad, good in (
        (DBE, "Uncorrectable errors are present, so data was lost", "Uncorrectable errors: none"),
        (REMAP_FAILED, "Row remapping has failed", "Row remap failure: flag is not set"),
    ):
        query = f"{metric}{where}"
        value = prom.value(query)
        if value is None:
            unknown.append(f"{metric}: no data, so this could be worse than it looks.")
        elif value > 0:
            evidence.append(Evidence(bad, query))
            severity = Severity.CRITICAL
            why = f"{bad}. This is more than a correctable-error problem."
        else:
            ruled_out.append(Evidence(good, query))

    # One GPU or several? This decides which causes are plausible.
    peers_query = f'count(increase({SBE}{{node="{node}"}}[{WINDOW}]) > 0)'
    if affected > 1:
        evidence.append(Evidence(f"{affected} GPUs on {node} are affected", peers_query))
        hypotheses = [
            Hypothesis(
                "Something the GPUs share, such as heat or power",
                "Compare inlet temperature, PSU state and GPU temperatures across the node",
            )
        ]
    else:
        ruled_out.append(Evidence("Node-wide problem: only this GPU is affected", peers_query))
        hypotheses = [
            Hypothesis(
                "A weak memory region on this GPU",
                "See whether errors return under load after the node is drained and tested",
            ),
            Hypothesis(
                "A temporary disturbance",
                "Watch the rate for 24 hours. A disturbance stops by itself",
            ),
        ]

    return Finding(
        rule="ecc_correctable",
        target=f"{node} GPU {gpu}",
        severity=severity,
        node=node,
        customer=sample.labels.get("customer", "unknown"),
        summary=f"Correctable ECC errors occurred within the last {WINDOW}",
        why_severity=why,
        evidence=evidence,
        ruled_out=ruled_out,
        hypotheses=hypotheses,
        unknown=unknown,
        commands=[
            Command(f"nvidia-smi -q -d ECC -i {gpu}", "Error counts, since reload and lifetime"),
            Command(f"nvidia-smi -q -d ROW_REMAPPER -i {gpu}", "Rows remapped, pending or failed"),
            Command("sudo dmesg -T | grep -i 'NVRM: Xid'", "GPU errors in the kernel log"),
            Command(f"dcgmi diag -r 3 -i {gpu}", "Stress test the GPU", disruptive=True),
        ],
        validation=[
            f"increase({SBE}{where}[{WINDOW}]) stays at 0 while the GPU is under load",
            "The total does not need to be 0. It is history until a GPU reset or driver reload",
            "Uncorrectable errors are still 0",
        ],
    )
