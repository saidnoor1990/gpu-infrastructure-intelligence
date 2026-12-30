#!/usr/bin/env python3
"""Build contracts/upstream-metrics.json from NVIDIA and Prometheus source files.

Run with --check in CI to fail if the committed contract no longer matches the pinned tags.
"""

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

DCGM_EXPORTER = "4.10.0"
NODE_EXPORTER = "v1.13.1"
RAW = "https://raw.githubusercontent.com"
SOURCES = {
    "dcgm": f"{RAW}/NVIDIA/dcgm-exporter/{DCGM_EXPORTER}/etc/default-counters.csv",
    "header": f"{RAW}/NVIDIA/DCGM/master/dcgmlib/dcgm_fields.h",
    "node": f"{RAW}/prometheus/node_exporter/{NODE_EXPORTER}/collector/infiniband_linux.go",
}
# Real DCGM fields that the shipped CSV omits. dcgm-exporter can still collect them through a
# custom CSV, where the operator chooses the Prometheus type, so the type is set here.
HEADER_ONLY = {
    "DCGM_FI_DEV_CLOCKS_EVENT_REASONS": "gauge",
    "DCGM_FI_DEV_ROW_REMAP_PENDING": "gauge",
    "DCGM_FI_DEV_PCIE_MAX_LINK_WIDTH": "gauge",
}
OUTPUT = Path(__file__).parents[1] / "contracts" / "upstream-metrics.json"


def fetch(url: str) -> str:
    with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 - fixed https URLs
        return response.read().decode()


def build() -> dict:
    metrics: dict[str, dict[str, str]] = {}
    pattern = r"^#?\s*(DCGM_FI_\w+)\s*,\s*(gauge|counter)\s*,"
    for name, kind in re.findall(pattern, fetch(SOURCES["dcgm"]), re.M):
        metrics[name] = {"type": kind, "source": f"dcgm-exporter {DCGM_EXPORTER}"}
    header = fetch(SOURCES["header"])
    for name, kind in HEADER_ONLY.items():
        if not re.search(rf"#define {name} \d+", header):
            sys.exit(f"{name} is not defined in dcgm_fields.h")
        metrics[name] = {"type": kind, "source": "dcgm_fields.h (custom CSV needed)"}
    go = fetch(SOURCES["node"])
    gauges = set(re.findall(r'pushMetric\(ch, "(\w+)"', go))
    counters = set(re.findall(r'pushCounter\(ch, "(\w+)"', go))
    for name in gauges | counters | {"info"}:
        metrics[f"node_infiniband_{name}"] = {
            "type": "counter" if name in counters else "gauge",
            "source": f"node_exporter {NODE_EXPORTER}",
        }
    if len(metrics) < 100:
        sys.exit(f"only {len(metrics)} metrics parsed; an upstream format probably changed")
    return {"sources": SOURCES, "metrics": dict(sorted(metrics.items()))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    text = json.dumps(build(), indent=1) + "\n"
    if parser.parse_args().check:
        if OUTPUT.read_text() != text:
            sys.exit("contract differs from upstream; run scripts/sync_upstream_metrics.py")
        print("contract matches upstream")
    else:
        OUTPUT.write_text(text)
        print(f"wrote {OUTPUT}")
