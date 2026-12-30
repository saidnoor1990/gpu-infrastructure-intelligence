#!/usr/bin/env python3
"""Measure this PC's real GPU before, during and after a heavy load, and add it to the docs.

    python3 scripts/real_gpu_load_test.py            # measure
    python3 scripts/real_gpu_load_test.py --redraw   # rebuild the page from the saved readings

About 4 minutes. Needs Docker with GPU support and nothing else. The load is NVIDIA's nbody
sample. Readings come from `nvidia-smi`, once a second. The load stops early if the GPU reaches
the temperature limit. Close games and other heavy programs first, and plug in a laptop.
"""

import argparse
import datetime
import json
import math
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from html import escape
from pathlib import Path

from real_gpu_exporter import read_gpus

ROOT = Path(__file__).parents[1]
PAGE = ROOT / "docs" / "real-gpu.md"
CHART = ROOT / "docs" / "evidence" / "real-gpu-load.svg"
DATA = ROOT / "docs" / "evidence" / "real-gpu-load.json"
IMAGE = "nvcr.io/nvidia/k8s/cuda-sample:nbody"
CONTAINER = "gii-gpu-load"
START, END = "<!-- load-test:start -->", "<!-- load-test:end -->"
PANELS = [
    ("power.draw", "Power", "W"),
    ("temperature.gpu", "Temperature", "°C"),
    ("utilization.gpu", "Busy", "%"),
    ("clocks.sm", "Speed", "MHz"),
]

# Why the driver says it is holding the clock back. Bits from NVML nvmlClocksEventReasons.
REASONS = {0x04: "power limit", 0x08: "hardware slowdown", 0x20: "temperature (software)",
           0x40: "temperature (hardware)", 0x80: "power brake"}  # fmt: skip
REASON_FIELDS = ("clocks_event_reasons.active", "clocks_throttle_reasons.active")


def read_reasons(command: str, field: str) -> int | None:
    result = subprocess.run([command, f"--query-gpu={field}", "--format=csv,noheader", "--id=0"],
                            capture_output=True, text=True, timeout=10, check=False)  # fmt: skip
    try:
        return int(result.stdout.strip(), 16) if result.returncode == 0 else None
    except ValueError:
        return None


class Recorder(threading.Thread):
    """Reads the GPU once a second until told to stop."""

    def __init__(self, command: str) -> None:
        super().__init__(daemon=True)
        self.command, self.samples = command, []
        self.started, self.done = time.monotonic(), threading.Event()
        self.error: Exception | None = None
        # The field was renamed between driver versions, so use whichever this one answers.
        self.reason_field = next(
            (f for f in REASON_FIELDS if read_reasons(command, f) is not None), None
        )

    def run(self) -> None:
        while not self.done.wait(max(0.0, 1.0 - (time.monotonic() - self.started) % 1.0)):
            try:
                gpu = read_gpus(self.command)[0]
            except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
                self.error = e
                continue
            row = {"t": round(time.monotonic() - self.started, 1)}
            for field, _, _ in PANELS:
                try:
                    row[field] = float(gpu[field])
                except ValueError:
                    row[field] = None  # not measurable on this card
            if self.reason_field:
                row["reasons"] = read_reasons(self.command, self.reason_field)
            self.samples.append(row)

    def now(self) -> float:
        return round(time.monotonic() - self.started, 1)

    def temperature(self) -> float:
        return next((s["temperature.gpu"] or 0.0 for s in reversed(self.samples)), 0.0)


def run_load(docker: str, recorder: Recorder, seconds: int, limit: float) -> tuple[bool, list]:
    """Repeat the benchmark until time is up. Returns (stopped early, GFLOP/s of each run)."""
    scores: list[float] = []
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        process = subprocess.Popen(  # fixed arguments, no shell
            [docker, "run", "--rm", "--name", CONTAINER, "--gpus=all", IMAGE,
             "nbody", "-gpu", "-benchmark", "-numbodies=512000"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )  # fmt: skip
        too_hot = False
        while process.poll() is None:
            too_hot = recorder.temperature() >= limit
            if too_hot or time.monotonic() > until:
                subprocess.run([docker, "kill", CONTAINER], capture_output=True, check=False)
                break
            time.sleep(0.5)
        output = process.communicate(timeout=60)[0]
        if too_hot:
            return True, scores
        if process.returncode and time.monotonic() < until:
            sys.exit(f"The GPU load could not run:\n{output[-1500:]}")
        found = re.search(r"([\d.]+) single-precision GFLOP/s", output)
        if found:
            scores.append(float(found[1]))
            print(f"  run {len(scores)}: {scores[-1]:.0f} GFLOP/s, {recorder.temperature():.0f} °C",
                  flush=True)  # fmt: skip
    return False, scores


def average(samples: list, field: str) -> float | None:
    values = [s[field] for s in samples if s[field] is not None]
    return round(sum(values) / len(values), 1) if values else None


def between(samples: list, low: float, high: float) -> list:
    return [s for s in samples if low <= s["t"] <= high]


def busy(data: dict) -> list:
    """Readings taken while the load was really running, without the gaps between two runs."""
    during = between(data["samples"], data["load_start"], data["load_end"])
    return [s for s in during if s["utilization.gpu"] is None or s["utilization.gpu"] >= 99]


def summarize(data: dict) -> dict:
    samples, last = data["samples"], data["samples"][-1]["t"]
    working = busy(data)
    out = {}
    for field, name, unit in PANELS:
        during = [s[field] for s in working if s[field] is not None]
        out[field] = {
            "name": name,
            "unit": unit,
            "before": average(between(samples, 0, data["load_start"] - 2), field),
            "during": average(working, field),
            "peak": round(max(during), 1) if during else None,
            "after": average(between(samples, last - 15, last), field),
        }
    return out


def findings(data: dict) -> list[str]:
    """Only statements computed from this recording. No assumptions about how GPUs behave."""
    samples, begin, end = data["samples"], data["load_start"], data["load_end"]
    heat, out = "temperature.gpu", []
    first = between(samples, begin, begin + 3)
    ended = between(samples, end, end + 3)
    idle = average(between(samples, 0, begin - 2), heat)
    working = busy(data)
    if first and ended and working and idle is not None:
        hot = average(working[-5:], heat)
        jump = max(s[heat] for s in first)
        fell = min(s[heat] for s in ended)
        out.append(
            f"**Temperature when the load starts and stops.** It went from {idle:g} °C to {jump:g} °C"
            f" within 3 seconds of the load starting. When the load stopped, it dropped from"
            f" {hot:g} °C to {fell:g} °C within 3 seconds, and ended the recording at"
            f" {average(samples[-10:], heat):g} °C."
        )
    third = len(working) // 3
    if third >= 5:
        early, late = working[:third], working[-third:]
        power = average(early, "power.draw"), average(late, "power.draw")
        speed = average(early, "clocks.sm"), average(late, "clocks.sm")
        warm = average(early, heat), average(late, heat)
        if None not in (*power, *speed, *warm) and speed[1] < 0.97 * speed[0]:
            out.append(
                f"**It slowed a little as the load went on.** Between the first and last third of"
                f" the busy time, speed fell from {speed[0]:g} to {speed[1]:g} MHz"
                f" ({100 * (speed[1] / speed[0] - 1):+.1f}%) and power from {power[0]:g} to"
                f" {power[1]:g} W, while temperature averaged {warm[0]:g} and then {warm[1]:g} °C."
            )
    scores = data["gflops"]
    if len(scores) >= 2:
        change = 100 * (scores[-1] / max(scores) - 1)
        out.append(
            f"**Performance.** {len(scores)} benchmark runs, best {max(scores):.0f} GFLOP/s, last"
            f" {scores[-1]:.0f} ({change:+.1f}%)."
        )
    known = [s["reasons"] for s in working if s.get("reasons") is not None]
    if known:
        share = {n: sum(bool(v & bit) for v in known) / len(known) for bit, n in REASONS.items()}
        given = ", ".join(f"{n} {v:.0%}" for n, v in share.items() if v)
        out.append(
            "**What the driver says held the speed back,** as a share of busy readings: "
            + (given or "nothing")
            + "."
        )
    elif any("slowed" in line for line in out):
        out.append("**Not known:** why it slowed. This recording did not include the reason the"
                   " driver gives.")  # fmt: skip
    return out


def chart(data: dict) -> str:
    """Drawn as plain SVG, so no plotting library is needed."""
    ink, soft, grid, blue = "#191919", "#666666", "#e7e7e7", "#257de0"
    width, left, right, height, gap, top = 900, 64, 24, 120, 58, 74
    samples, begin, end = data["samples"], data["load_start"], data["load_end"]
    total = samples[-1]["t"]
    panels = [p for p in PANELS if any(s[p[0]] is not None for s in samples)]
    full = top + len(panels) * (height + gap)

    def x(t: float) -> float:
        return left + (width - left - right) * t / total

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {full}" '
        f'font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif" role="img">',
        f"<title>{escape(data['gpu'])} before, during and after a heavy load</title>",
        f'<rect width="{width}" height="{full}" fill="#ffffff"/>',
        f'<text x="{left}" y="28" font-size="17" fill="{ink}">{escape(data["gpu"])}</text>',
        f'<text x="{width - right}" y="28" font-size="13" fill="{soft}" text-anchor="end">'
        "Real hardware, not simulated</text>",
    ]
    for i, (field, name, unit) in enumerate(panels):
        y0 = top + i * (height + gap)
        points = [(s["t"], s[field]) for s in samples if s[field] is not None]
        highest = max(v for _, v in points)
        step = next(s for s in (1, 2, 5, 10, 20, 25, 50, 100, 200, 500, 1000, 2000, 5000)
                    if highest / s <= 4.5)  # fmt: skip
        ceiling = step * math.ceil(highest / step)

        def y(v: float, y0: float = y0, ceiling: float = ceiling) -> float:
            return y0 + height * (1 - v / ceiling)

        svg.append(f'<rect x="{x(begin):.1f}" y="{y0}" width="{x(end) - x(begin):.1f}" '
                   f'height="{height}" fill="#f3f3f3"/>')  # fmt: skip
        svg.append(f'<text x="{left}" y="{y0 - 12}" font-size="14" fill="{ink}">'
                   f"{name} ({unit})</text>")  # fmt: skip
        if i == 0:
            svg.append(f'<text x="{(x(begin) + x(end)) / 2:.1f}" y="{y0 - 12}" font-size="13" '
                       f'fill="{soft}" text-anchor="middle">load running</text>')  # fmt: skip
        for k in range(int(ceiling / step) + 1):
            svg.append(f'<line x1="{left}" x2="{width - right}" y1="{y(k * step):.1f}" '
                       f'y2="{y(k * step):.1f}" stroke="{grid}"/>')  # fmt: skip
            svg.append(f'<text x="{left - 8}" y="{y(k * step) + 4:.1f}" font-size="12" '
                       f'fill="{soft}" text-anchor="end">{k * step}</text>')  # fmt: skip
        path = " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in points)
        svg.append(f'<polyline points="{path}" fill="none" stroke="{blue}" stroke-width="2" '
                   'stroke-linejoin="round"/>')  # fmt: skip
    for minute in range(int(total // 60) + 1):
        svg.append(f'<text x="{x(minute * 60):.1f}" y="{full - 30}" font-size="12" fill="{soft}" '
                   f'text-anchor="middle">{minute}</text>')  # fmt: skip
    svg.append(f'<text x="{(left + width - right) / 2}" y="{full - 10}" font-size="12" '
               f'fill="{soft}" text-anchor="middle">Minutes</text></svg>')  # fmt: skip
    return "\n".join(svg) + "\n"


def section(data: dict) -> str:
    s = summarize(data)
    show = lambda v: "not measured" if v is None else f"{v:g}"  # noqa: E731
    lines = [
        START, "",
        f"Measured: **{data['gpu']}** (driver {data['driver']}) on {data['recorded']}, once a"
        " second. The load is NVIDIA's nbody sample, repeated.", "",
        "![Chart of power, temperature, use and speed before, during and after the load]"
        "(evidence/real-gpu-load.svg)", "",
        "| | Before | Under load | Peak | After |", "|---|---|---|---|---|",
    ]  # fmt: skip
    for m in s.values():
        cells = [show(m[k]) for k in ("before", "during", "peak", "after")]
        lines.append(f"| {m['name']} ({m['unit']}) | " + " | ".join(cells) + " |")
    lines += ["", "*Under load* counts only readings at 99% busy or more, which leaves out the"
              " short gaps between two runs. *After* is the last 15 seconds."]  # fmt: skip
    lines += ["", "### What this recording shows", "", *(f"- {f}" for f in findings(data))]
    if data["stopped_early"]:
        lines += ["", f"The load was stopped early at the {data['limit']:g} °C safety limit."]
    return "\n".join([*lines, "", END])


def write_page(data: dict) -> None:
    text = PAGE.read_text(encoding="utf-8")
    if START not in text or END not in text:
        sys.exit(f"{PAGE} has lost its load-test markers")
    page = text[: text.index(START)] + section(data) + text[text.index(END) + len(END) :]
    PAGE.write_text(page, encoding="utf-8", newline="\n")
    CHART.write_text(chart(data), encoding="utf-8", newline="\n")
    DATA.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--before", type=int, default=45, help="seconds of idle first")
    parser.add_argument("--load", type=int, default=100, help="seconds of load")
    parser.add_argument("--after", type=int, default=90, help="seconds of cooling down")
    parser.add_argument("--limit", type=float, default=87, help="stop the load at this °C")
    parser.add_argument("--nvidia-smi", default="nvidia-smi")
    parser.add_argument("--docker", default="docker")
    parser.add_argument("--redraw", action="store_true", help="rebuild from saved readings")
    args = parser.parse_args()
    if args.redraw:
        write_page(json.loads(DATA.read_text(encoding="utf-8")))
        print("rebuilt docs/real-gpu.md")
        return
    smi, docker = shutil.which(args.nvidia_smi), shutil.which(args.docker)
    if not smi or not docker:
        sys.exit(f"{args.docker if smi else args.nvidia_smi} was not found")

    # Download first, so it does not disturb the idle measurement.
    print("1/4 getting the load program (a download the first time)", flush=True)
    if subprocess.run([docker, "pull", "--quiet", IMAGE], check=False).returncode:
        sys.exit("could not download the load program")
    gpu = read_gpus(smi)[0]
    recorder = Recorder(smi)
    recorder.start()
    stopped = False
    scores: list[float] = []
    try:
        print(f"2/4 measuring idle for {args.before} s. Leave the PC alone", flush=True)
        time.sleep(args.before)
        begin = recorder.now()
        print(f"3/4 heavy load for about {args.load} s", flush=True)
        stopped, scores = run_load(docker, recorder, args.load, args.limit)
        end = recorder.now()
        print(f"4/4 cooling down for {args.after} s", flush=True)
        time.sleep(args.after)
    except KeyboardInterrupt:
        sys.exit("\nstopped; nothing was saved")
    finally:
        subprocess.run([docker, "kill", CONTAINER], capture_output=True, check=False)
        recorder.done.set()
        recorder.join(timeout=15)
    if len(recorder.samples) < 10:
        sys.exit(f"too few readings to use: {recorder.error}")
    data = {
        "gpu": gpu["name"], "driver": gpu["driver_version"], "platform": platform.system(),
        "recorded": datetime.date.today().isoformat(), "load_start": begin, "load_end": end,
        "limit": args.limit, "stopped_early": stopped, "gflops": scores,
        "samples": recorder.samples,
    }  # fmt: skip
    write_page(data)
    print("\nBefore -> under load -> after")
    for m in summarize(data).values():
        print(f"  {m['name']:<12} {m['before']} -> {m['during']} -> {m['after']} {m['unit']}")
    print("\nSaved to docs/real-gpu.md, with the chart in docs/evidence/")


if __name__ == "__main__":
    main()
