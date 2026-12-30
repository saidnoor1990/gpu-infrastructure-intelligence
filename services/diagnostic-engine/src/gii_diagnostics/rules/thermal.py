"""GPU slowing itself down because it is too hot.

The GPU protects itself, so nothing crashes and utilization can look normal. Work just runs slower.
"""

from collections import Counter

from ..models import Command, Evidence, Finding, Hypothesis, Severity
from ..prometheus import Prometheus, Sample

THROTTLE = "DCGM_FI_DEV_GPU_THERMAL_THROTTLE_SECONDS_TOTAL"
TEMP = "DCGM_FI_DEV_GPU_TEMP_CELSIUS"
POWER = "DCGM_FI_DEV_BOARD_POWER_WATTS"
CLOCK = "DCGM_FI_DEV_SM_CLOCK_HERTZ"
CLOCK_MAX = "DCGM_FI_DEV_SM_MAX_CLOCK_HERTZ"
REASONS = "DCGM_FI_DEV_CLOCKS_EVENT_REASONS"
INLET = 'gii_bmc_temperature_celsius{sensor="Inlet"}'

# The same expression as the GPUThermalThrottling alert, so every alert gets an explanation.
# It asks whether the GPU is being slowed, not whether it is above some temperature: safe
# temperatures differ between models, but every model reports when it slows itself down.
THROTTLED = f"rate({THROTTLE}[1m]) > 0.1"

# Bits of the clock event reasons (NVML nvmlClocksEventReasons).
POWER_CAP, HW_THERMAL, POWER_BRAKE = 0x04, 0x40, 0x80


def diagnose(prom: Prometheus) -> list[Finding]:
    throttled = prom.query(THROTTLED)
    affected = Counter(s.labels["node"] for s in throttled)
    return [_finding(prom, s, affected[s.labels["node"]]) for s in throttled]


def _finding(prom: Prometheus, sample: Sample, affected: int) -> Finding:
    node, gpu = sample.labels["node"], sample.labels["gpu"]
    where, here = f'{{node="{node}",gpu="{gpu}"}}', f'{{node="{node}"}}'
    evidence = [
        Evidence(
            f"Slowed by heat for {min(sample.value, 1):.0%} of the last minute",
            f"rate({THROTTLE}{where}[1m])",
        )
    ]
    ruled_out: list[Evidence] = []
    unknown = ["What is wrong with the cooling. Metrics show the heat, not the part at fault."]

    # Is it hotter than GPUs in the same server, which share its air and fans?
    temp = prom.value(f"{TEMP}{where}")
    query = f"{TEMP}{where} - on (node) quantile by (node) (0.5, {TEMP}{here})"
    hotter = prom.value(query)
    if temp is None or hotter is None:
        unknown.append("How hot it is next to its neighbours: no temperature data.")
    else:
        evidence.append(
            Evidence(
                f"Temperature is {temp:.0f} °C, {hotter:+.0f} °C from a typical GPU here", query
            )
        )

    # What does it cost the customer?
    query = f"{CLOCK}{where} / {CLOCK_MAX}{where}"
    clock = prom.value(query)
    if clock is None:
        unknown.append("How much speed is lost: no clock data.")
    elif clock < 0.95:
        evidence.append(Evidence(f"SM clock is at {clock:.0%} of maximum", query))
    else:
        ruled_out.append(Evidence(f"Slow right now: SM clock is at {clock:.0%}", query))

    # A GPU can be hot because it works harder, or because its heat is not carried away.
    query = f"{POWER}{where} / on (node) quantile by (node) (0.5, {POWER}{here})"
    share = prom.value(query)
    if share is None:
        unknown.append("Whether it is simply working harder: no power data.")
    elif share > 1.05:
        evidence.append(Evidence(f"It draws {share:.0%} of a typical GPU's power here", query))
    else:
        ruled_out.append(
            Evidence(f"Working harder: it draws {share:.0%} of a typical GPU's power here", query)
        )

    # Power limits also slow a GPU down. The GPU reports which reason applies.
    query = f"{REASONS}{where}"
    reading = prom.value(query)
    reasons = int(reading or 0)
    if reading is None:
        unknown.append("Whether a power limit also slows it: no clock event reasons.")
    elif reasons & (POWER_CAP | POWER_BRAKE):
        evidence.append(Evidence("A power limit is slowing it as well", query))
    else:
        ruled_out.append(Evidence("Power limit: the GPU does not report one", query))

    # Is the air already warm when it arrives?
    query = f'{INLET[:-1]},node="{node}"}} - scalar(quantile(0.5, {INLET}))'
    warmer = prom.value(query)
    if warmer is None:
        unknown.append("Whether the incoming air is warm: no inlet reading from the BMC.")
    elif warmer > 3:
        evidence.append(Evidence(f"Incoming air is {warmer:.0f} °C warmer than usual here", query))
    else:
        ruled_out.append(Evidence("Warmer incoming air than other servers get", query))

    query = f"count(rate({THROTTLE}{here}[1m]) > 0.1)"
    if affected > 1:
        evidence.append(Evidence(f"{affected} GPUs on {node} are affected", query))
        hypotheses = [
            Hypothesis(
                "Shared cooling: a failed fan, a blocked air path, or low coolant flow",
                "Read the fan and temperature sensors on the BMC and compare a healthy node",
            ),
            Hypothesis(
                "Warm air reaching this server",
                "Compare its inlet temperature with the servers above and below it",
            ),
        ]
    else:
        ruled_out.append(Evidence("Node-wide problem: only this GPU is affected", query))
        hypotheses = [
            Hypothesis(
                "Its heatsink or cold plate carries heat away badly: dust, poor contact, old paste",
                "After draining, inspect and reseat it, then compare temperatures at the same load",
            ),
            Hypothesis(
                "The fan or air path serving this slot",
                "Read the fan sensors on the BMC and compare with a healthy node",
            ),
        ]

    critical = bool(reasons & HW_THERMAL)
    if critical:
        evidence.append(
            Evidence("The hardware's own emergency slowdown is active", f"{REASONS}{where}")
        )
    return Finding(
        rule="thermal",
        target=f"{node} GPU {gpu}",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        node=node,
        customer=sample.labels.get("customer", "unknown"),
        summary="GPU is slowing itself down because it is too hot",
        why_severity=(
            "Normal control was not enough, so the hardware stepped in. Act now."
            if critical
            else "The GPU is protecting itself and still works, but slower. Open a ticket today."
        ),
        evidence=evidence,
        ruled_out=ruled_out,
        hypotheses=hypotheses,
        unknown=unknown,
        commands=[
            Command(
                f"nvidia-smi -q -d TEMPERATURE,PERFORMANCE,CLOCK -i {gpu}",
                "Temperature, its limits, and the reason for any slowdown",
            ),
            Command("sudo ipmitool sdr type Fan", "Fan speeds and failures"),
            Command("sudo ipmitool sdr type Temperature", "Inlet and other chassis temperatures"),
            Command(f"dcgmi diag -r 3 -i {gpu}", "Load the GPU after the repair", disruptive=True),
        ],
        validation=[
            f"rate({THROTTLE}{where}[1m]) stays at 0 while the GPU is under load",
            f"{TEMP}{where} is close to its neighbours under the same load",
            "An idle GPU proves nothing here: weak cooling only shows under load",
        ],
    )
