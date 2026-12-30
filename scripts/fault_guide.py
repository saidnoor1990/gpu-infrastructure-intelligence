#!/usr/bin/env python3
"""Record every fault on the running stack and write docs/fault-guide.md from the measurements.

    python3 scripts/fault_guide.py record   # about 11 minutes, needs matplotlib
    python3 scripts/fault_guide.py write    # rebuild the page from docs/evidence/results.json

The charts are drawn from Prometheus data recorded during the run. Nothing is typed in by hand.
"""

import argparse
import datetime
import json
import platform
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

from gii import call, clear_all
from validate_phase1 import CASES, PROM, firing, get, scalar, wait

ROOT = Path(__file__).parents[1]
OUT = ROOT / "docs" / "evidence"
WARMUP, BEFORE, DURING, AFTER = 75, 120, 210, 210
# @N and @G stand for the node and GPU. PromQL is full of braces, so str.format would clash.
GPU = 'node="@N",gpu="@G"'
PEERS = 'node="@N",gpu!="@G"'
NODE = 'node="@N"'


def pair(metric, wrap="{}"):
    """The same query for the affected GPU and for the other GPUs in that server."""
    return tuple(wrap.replace("{}", f"{metric}{{{who}}}") for who in (GPU, PEERS))


D = "DCGM_FI_DEV_"
# scenario: title, plain words, why it matters, how to tell it apart, first checks, panels
# panel: (title, target query, comparison query or None, unit divisor)
FAULTS = {
    "thermal_throttle": (
        "GPU overheats and slows itself down",
        "One GPU cannot get rid of its heat. When it gets too hot, it lowers its own speed to"
        " protect itself.",
        "The job keeps running, only slower. In a job that spans many GPUs, the slowest one holds"
        " back all the others.",
        "It is hot *and* slow while its neighbours are fine. A power-capped GPU is also slow, but"
        " runs cooler. Seven cool neighbours make room temperature an unlikely cause.",
        ("nvidia-smi -q -d TEMPERATURE,PERFORMANCE -i 3", "ipmitool sdr type Fan"),
        [("Temperature (°C)", *pair(D + "GPU_TEMP_CELSIUS"), 1),
         ("GPU speed (MHz)", *pair(D + "SM_CLOCK_HERTZ"), 1e6)],
    ),
    "power_cap": (
        "GPU is held to a low power limit",
        "Someone or something set this GPU's power limit lower than normal, so it cannot run at"
        " full speed.",
        "It looks healthy and cool, so it is easy to miss. The customer just sees a slow GPU.",
        "Slow but *cool*, with a limit below identical GPUs. That comparison matters: a healthy GPU"
        " can briefly touch its normal limit at full load.",
        ("nvidia-smi -q -d POWER -i 1",),
        [("Power limit (W)", *pair(D + "BOARD_POWER_LIMIT_ENFORCED_WATTS"), 1),
         ("GPU speed (MHz)", *pair(D + "SM_CLOCK_HERTZ"), 1e6)],
    ),
    "power_brake": (
        "Server loses a power supply and slows every GPU",
        "One power supply fails. To stay within what the others can deliver, the server forces all"
        " eight GPUs to slow down at once.",
        "Every GPU in the server is affected, not one.",
        "All eight slow down together and the BMC reports a failed power supply. One bad GPU would"
        " not do that. The simulator assumes losing one supply triggers the brake; whether a real"
        " server does depends on its design.",
        ("ipmitool sdr type 'Power Supply'", "nvidia-smi -q -d PERFORMANCE"),
        [("Speed of all 8 GPUs (MHz)", f"{D}SM_CLOCK_HERTZ{{{NODE}}}",
          D + 'SM_CLOCK_HERTZ{node="sim-gpu-13"}', 1e6),
         ("Unhealthy power supplies",
          f"count(gii_bmc_psu_healthy{{{NODE}}} == 0) or 0 * max(gii_bmc_psu_healthy{{{NODE}}})",
          None, 1)],
    ),
    "ecc_correctable": (
        "Memory errors the hardware fixes by itself",
        "GPU memory keeps flipping single bits, and the hardware corrects each one.",
        "No data is lost and nothing slows down. A steady stream is an early warning.",
        "The total only ever goes up, so it says what *ever* happened. The rate says what is"
        " happening *now*. After the fault ends the rate returns to zero and the total stays.",
        ("nvidia-smi -q -d ECC -i 0", "nvidia-smi -q -d ROW_REMAPPER -i 0"),
        [("Total errors", *pair(D + "ECC_SBE_VOL_TOTAL"), 1),
         ("Errors in the last minute", *pair(D + "ECC_SBE_VOL_TOTAL", "increase({}[1m])"), 1)],
    ),
    "ecc_uncorrectable": (
        "Memory error the hardware cannot fix",
        "More than one bit is wrong, so the data is lost. The GPU sets the bad row of memory aside"
        " and swaps in a spare at its next reset.",
        "The job that was using that memory has bad data and is normally stopped.",
        "Clearing the fault is not the end. The swap stays *pending* until the GPU is reset, so the"
        " second chart stays at 1 until the simulated reset.",
        ("nvidia-smi -q -d ECC,ROW_REMAPPER -i 2", "dmesg -T | grep -i 'NVRM: Xid'"),
        [("Uncorrectable errors", *pair(D + "ECC_DBE_VOL_TOTAL"), 1),
         ("Memory swap waiting for a reset", *pair(D + "ROW_REMAP_PENDING"), 1)],
    ),
    "gpu_missing": (
        "GPU disappears",
        "The server should have eight GPUs and only seven answer.",
        "The customer is short a GPU, and any job that was using it has probably failed.",
        "A lost GPU sends no error. It goes silent, so the only way to notice is to compare with"
        " inventory. If the exporter itself is down, the state is *unknown*, not missing.",
        ("nvidia-smi -L", "lspci -d 10de:", "dmesg -T | grep -i 'NVRM: Xid'"),
        [("GPUs reporting", f"count({D}GPU_TEMP_CELSIUS{{{NODE}}})", None, 1),
         ("Its temperature (°C): the line just stops", *pair(D + "GPU_TEMP_CELSIUS"), 1)],
    ),
    "nvlink_errors": (
        "Links between GPUs take errors",
        "NVLink is the fast connection GPUs in one server use to talk to each other. Some links on"
        " one GPU go bad.",
        "Jobs that split work across GPUs slow down or fail, though each GPU looks fine alone.",
        "Errors climb *and* traffic falls on the same GPU. Low traffic alone could simply mean a"
        " quiet job.",
        ("nvidia-smi nvlink --status -i 4", "nvidia-smi nvlink -e -i 4"),
        [("Link errors in the last minute",
          *pair(D + "NVLINK_CRC_ERROR_TOTAL", "increase({}[1m])"), 1),
         ("NVLink traffic (GB/s)", *pair(D + "NVLINK_THROUGHPUT_BYTES_PER_SECOND"), 1e9)],
    ),
    "pcie_degraded": (
        "GPU's connection to the server runs at half width",
        "PCIe connects the GPU to the rest of the server. It should use 16 lanes and drops to 8.",
        "The GPU computes at full speed but loads data more slowly. Light jobs may not notice.",
        "GPU speed stays normal, which rules out heat and power. Compare the width with 16, not"
        " only with neighbours: if a whole server is degraded, the neighbours are wrong too.",
        ("nvidia-smi --query-gpu=index,pcie.link.width.current,pcie.link.width.max --format=csv",
         "lspci -vv | grep -E 'LnkCap|LnkSta'"),
        [("Lanes in use", *pair(D + "PCIE_LINK_WIDTH"), 1),
         ("Data sent again in the last minute", *pair(D + "PCIE_REPLAY_TOTAL", "increase({}[1m])"),
          1)],
    ),
    "rdma_link_down": (
        "Network port goes down",
        "Each GPU has its own fast network port for talking to other servers. One port loses its"
        " link.",
        "Jobs running across several servers stall or fail. Jobs inside one server do not notice.",
        "The port state changes and traffic stops together. The GPU stays healthy, so look at the"
        " cable, transceiver and switch port.",
        ("rdma link show", "ibstat mlx5_7", "ip -br link"),
        [("Port state (4 = up, 1 = down)", 'node_infiniband_state_id{node="@N",device="mlx5_@G"}',
          'node_infiniband_state_id{node="@N",device!="mlx5_@G"}', 1),
         ("Received (GB/s)",
          'rate(node_infiniband_port_data_received_bytes_total{node="@N",device="mlx5_@G"}[1m])',
          'rate(node_infiniband_port_data_received_bytes_total{node="@N",device!="mlx5_@G"}[1m])',
          1e9)],
    ),
    "bmc_unreachable": (
        "Management controller stops answering",
        "The BMC is a small separate computer in the server that reports hardware health and allows"
        " remote power control. It stops answering.",
        "Jobs are not affected. But you are blind to power and temperature sensors, and cannot"
        " power-cycle the server remotely if you need to.",
        "The GPUs keep reporting, so the server is up. It is a management problem, not an outage.",
        ("ping <bmc-ip>", "ipmitool mc info"),
        [("BMC answering (1 = yes)", f"gii_bmc_up{{{NODE}}}", None, 1),
         ("GPUs reporting", f"count({D}GPU_TEMP_CELSIUS{{{NODE}}})", None, 1)],
    ),
    "firmware_mismatch": (
        "Server runs firmware that is not the approved version",
        "One server's BMC firmware differs from the version the fleet is supposed to run.",
        "Nothing is broken now. Mixed versions make faults hard to compare between servers.",
        "Compare with an *approved baseline*, not with the most common version. The majority can be"
        " wrong.",
        ("ipmitool mc info | grep Firmware",),
        [("Parts off the baseline",
          f"count(gii_firmware_info{{{NODE}}} unless on (component, version)"
          f" gii_inventory_firmware_baseline_info) or 0 * max(gii_bmc_up{{{NODE}}})", None, 1)],
    ),
}


def fill(query, node, gpu):
    return query and query.replace("@N", node).replace("@G", str(gpu))


def series(query, start, end):
    args = urllib.parse.urlencode({"query": query, "start": start, "end": end, "step": 5})
    result = get(f"{PROM}/api/v1/query_range?{args}")["data"]["result"]
    return [[(float(t), float(v)) for t, v in r["values"]] for r in result]


def record():
    import matplotlib

    matplotlib.use("Agg")
    clear_all()
    ok, _ = wait(lambda: not firing(), 300)
    if not ok:
        sys.exit(f"alerts are already firing: {sorted(firing())}")
    print(f"healthy; recording {BEFORE}s of normal operation", flush=True)
    time.sleep(WARMUP + BEFORE)  # one-minute rates need a minute of history first
    injected = time.time()
    for scenario, node, gpu in CASES:
        body = {"scenario": scenario, "node": node}
        call("POST", "/api/v1/scenarios", body if gpu is None else {**body, "gpu": gpu})
    print("all 11 faults injected", flush=True)
    time.sleep(DURING)
    reports = diagnose()
    cleared = time.time()
    clear_all()
    print("cleared; recording recovery", flush=True)
    time.sleep(AFTER - 60)
    call("POST", "/api/v1/nodes/sim-gpu-06/gpus/2/simulated-reset")
    time.sleep(60)
    end = time.time()

    results = {
        "recorded": datetime.date.today().isoformat(),
        "platform": f"{platform.system()} {platform.machine()}",
        "prometheus": get(f"{PROM}/api/v1/status/buildinfo")["data"]["version"],
        "gpus": scalar("count(DCGM_FI_DEV_GPU_TEMP_CELSIUS)"),
        "faults": {},
    }
    for (scenario, node, gpu), alerts in CASES.items():
        panels, numbers = [], []
        for title, target, peers, divide in FAULTS[scenario][5]:
            window = (injected - BEFORE, end)
            lines = series(fill(target, node, gpu), *window)
            others = series(fill(peers, node, gpu), *window) if peers else []
            scaled = [[(t - injected, v / divide) for t, v in line] for line in lines]
            grey = [[(t - injected, v / divide) for t, v in line] for line in others]
            panels.append((title, scaled, grey))
            numbers.append(measure(title, scaled, cleared - injected))
        names = sorted({a[0] for a in alerts})
        fired = {}
        for name in names:
            on = series(f'ALERTS{{alertname="{name}",alertstate="firing",node="{node}"}}',
                        injected, end)
            fired[name] = round(min(p[0] for line in on for p in line) - injected) if on else None
        draw(scenario, node, gpu, panels, cleared - injected, fired)
        results["faults"][scenario] = {
            "node": node, "gpu": gpu, "measured": numbers, "alerts": fired,
            "diagnosis": reports.get(node),
        }
        print(f"  {scenario}: {fired}", flush=True)
    (OUT / "results.json").write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")


def diagnose():
    """What the diagnostic engine printed, split by server."""
    text = subprocess.run(  # noqa: S603 - our own script, no user input
        [sys.executable, str(ROOT / "scripts" / "diagnose.py")],
        capture_output=True, text=True, check=False,
    ).stdout
    blocks = [b.strip() for b in text.split("=" * 72) if b.strip()]
    return {b.split("\n")[0].split()[1]: b.split("\nRules run:")[0].rstrip() for b in blocks}


def measure(title, lines, cleared):
    def at(low, high):
        values = [v for line in lines for t, v in line if low <= t <= high]
        return round(sum(values) / len(values), 1) if values else None

    return {"what": title, "before": at(-60, -5), "during": at(cleared - 45, cleared),
            "after": at(cleared + AFTER - 30, cleared + AFTER)}


def draw(scenario, node, gpu, panels, cleared, fired):
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    ink, soft, grid, blue, grey = "#191919", "#666666", "#e7e7e7", "#257de0", "#b8b8b8"
    plt.rcParams["font.family"] = ["Inter", "DejaVu Sans"]
    figure, axes = plt.subplots(len(panels), 1, figsize=(9, 2.7 * len(panels) + 0.9),
                                sharex=True, squeeze=False, dpi=130)
    first = min((s for s in fired.values() if s is not None), default=None)
    label = node if gpu is None else (
        f"{node} port mlx5_{gpu}" if scenario == "rdma_link_down" else f"{node} GPU {gpu}"
    )
    for i, (ax, (title, target, peers)) in enumerate(zip(axes[:, 0], panels, strict=True)):
        ax.axvspan(0, cleared / 60, color="#f3f3f3", zorder=0, lw=0)
        for line in peers:
            ax.plot([t / 60 for t, _ in line], [v for _, v in line], color=grey, lw=1, zorder=2)
        for line in target:
            # Break the line where samples stop, so missing data is visible as a gap.
            x, y = [], []
            for t, v in line:
                if x and t / 60 - x[-1] > 0.3:
                    x.append(t / 60)
                    y.append(float("nan"))
                x.append(t / 60)
                y.append(v)
            ax.plot(x, y, color=blue, lw=2, zorder=3, solid_capstyle="round")
        low, high = ax.get_ylim()
        flat = all(v == int(v) for line in target for _, v in line) and high <= 20
        ax.set_ylim(0 if low >= 0 and (flat or low < 0.3 * high) else low, high * 1.08 + 0.05)
        if first is not None:
            ax.axvline(first / 60, color=soft, lw=1, ls=(0, (3, 3)), zorder=1)
        if flat:
            ax.yaxis.set_major_locator(MaxNLocator(nbins=6, integer=True))
        ax.set_title(title, loc="left", fontsize=11, color=ink, pad=8)
        ax.grid(axis="y", color=grid, lw=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color("#c2c2c2")
        ax.tick_params(colors=soft, labelsize=9, length=0)
        if i == 0:
            top = ax.get_ylim()[1]
            ax.text(cleared / 60 - 0.05, top, "fault active", ha="right", va="bottom",
                    fontsize=9, color=soft)
            if first is not None:
                ax.text(first / 60 + 0.05, top, f"alert at {first} s", ha="left", va="bottom",
                        fontsize=9, color=soft)
    axes[-1, 0].set_xlabel("Minutes since the fault was injected", fontsize=9, color=soft)
    handles = [plt.Line2D([], [], color=blue, lw=2, label=label)]
    if any(p[2] for p in panels):
        other = "GPUs on a healthy server" if scenario == "power_brake" else (
            "other ports on this server" if scenario == "rdma_link_down"
            else "other GPUs on this server")
        handles.append(plt.Line2D([], [], color=grey, lw=1.5, label=other))
    figure.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.012, 0.995), ncols=2,
                  frameon=False, fontsize=9.5, labelcolor=ink)
    figure.text(0.985, 0.978, "Simulated data", ha="right", va="top", fontsize=9, color=soft)
    figure.tight_layout(rect=(0, 0, 1, 0.94))
    figure.savefig(OUT / f"{scenario}.png", facecolor="white")
    plt.close(figure)


def write():
    data = json.loads((OUT / "results.json").read_text(encoding="utf-8"))
    out = [
        "# Fault guide: all 11 faults, with evidence", "",
        "Each fault was injected into the simulated fleet and recorded. The charts and numbers come"
        " from that run. The GPU data is simulated, so they show how the monitoring behaves, not"
        " how one real GPU model behaves.", "",
        f"Recorded {data['recorded']} on {data['platform']}, Prometheus {data['prometheus']}."
        " This page is generated by `scripts/fault_guide.py`.", "",
        "**How to read the charts:** the blue line is the affected part and grey lines are its"
        " healthy neighbours. The shaded area is when the fault was active. The dashed line is"
        " when the first alert fired.", "",
        "| Fault | Where | Alert | Fired after |", "|---|---|---|---|",
    ]
    for name, r in data["faults"].items():
        title = FAULTS[name][0]
        anchor = title.lower().replace("'", "").replace(" ", "-")
        where = r["node"] + ("" if r["gpu"] is None else f" #{r['gpu']}")
        alerts = "<br>".join(f"`{a}`" for a in r["alerts"])
        times = "<br>".join("not seen" if s is None else f"{s} s" for s in r["alerts"].values())
        out.append(f"| [{title}](#{anchor}) | {where} | {alerts} | {times} |")
    for name, r in data["faults"].items():
        title, plain, matters, tell, commands, _ = FAULTS[name]
        gpu = "" if r["gpu"] is None else f" --gpu {r['gpu']}"
        out += ["", f"## {title}", "", plain, "", f"![{title}: chart of the recorded run]"
                f"(evidence/{name}.png)", "", "| Measured | Before | During | After |",
                "|---|---|---|---|"]
        for m in r["measured"]:
            cells = ["no data" if m[k] is None else f"{m[k]:g}" for k in
                     ("before", "during", "after")]
            out.append(f"| {m['what']} | " + " | ".join(cells) + " |")
        out += ["", f"**Why it matters.** {matters}", "", f"**How to tell it apart.** {tell}", "",
                "**Try it.**", "", "```bash",
                f"python3 scripts/gii.py inject {name} {r['node']}{gpu}", "```", "",
                "**First checks on a real server** (read-only):", "", "```bash", *commands, "```"]
        if r.get("diagnosis"):
            out += ["", "<details><summary>What the diagnostic engine printed</summary>", "",
                    "```", r["diagnosis"], "```", "", "</details>"]
    (ROOT / "docs" / "fault-guide.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("wrote docs/fault-guide.md")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("record", "write"))
    if parser.parse_args().action == "record":
        record()
    write()
