#!/usr/bin/env python3
"""End-to-end check of a running Phase 1 stack.

Injects every fault at once on different nodes, then requires the set of firing alerts to equal
the expected set exactly. An extra alert fails the run just like a missing one.

Exit codes: 0 all passed, 1 something failed, 3 passed but Grafana was skipped.
"""

import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from gii import BASE, ENV, call, clear_all

ROOT = Path(__file__).parents[1]
PROM = f"http://127.0.0.1:{ENV.get('PROMETHEUS_PORT', '9090')}"
GRAFANA = f"http://127.0.0.1:{ENV.get('GRAFANA_PORT', '3000')}"

# (scenario, node, gpu) -> alerts expected as (name, node, gpu or RDMA device)
CASES = {
    ("thermal_throttle", "sim-gpu-01", 3): {("GPUThermalThrottling", "sim-gpu-01", "3")},
    ("power_cap", "sim-gpu-02", 1): {("GPUPowerCapped", "sim-gpu-02", "1")},
    ("power_brake", "sim-gpu-04", None): {
        ("PSUUnhealthy", "sim-gpu-04", ""),
        *(("GPUHardwarePowerBrake", "sim-gpu-04", str(i)) for i in range(8)),
    },
    ("ecc_correctable", "sim-gpu-05", 0): {("GPUCorrectableECCRate", "sim-gpu-05", "0")},
    ("ecc_uncorrectable", "sim-gpu-06", 2): {
        ("GPUUncorrectableECC", "sim-gpu-06", "2"),
        ("GPURowRemapPending", "sim-gpu-06", "2"),
    },
    ("gpu_missing", "sim-gpu-07", 5): {("GPUMissing", "sim-gpu-07", "")},
    ("nvlink_errors", "sim-gpu-08", 4): {("GPUNVLinkErrors", "sim-gpu-08", "4")},
    ("pcie_degraded", "sim-gpu-09", 6): {("GPUPCIeWidthDegraded", "sim-gpu-09", "6")},
    ("rdma_link_down", "sim-gpu-10", 7): {("RDMAPortDown", "sim-gpu-10", "mlx5_7")},
    ("bmc_unreachable", "sim-gpu-11", None): {("BMCUnreachable", "sim-gpu-11", "")},
    ("firmware_mismatch", "sim-gpu-12", None): {("FirmwareDrift", "sim-gpu-12", "")},
}
failures = 0
# Optional add-ons are not part of the simulated fleet. Dashboard -> the job that feeds it.
ADDONS = {"gii-kubernetes": "kubernetes", "gii-real-gpu": "real-gpu"}
FLEET_UP = 'count(up{job!~"kubernetes|real-gpu"} == 1)'


def report(ok: bool, name: str, detail: str = "") -> None:
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  ' + detail if detail else ''}", flush=True)


def get(url: str, data: bytes | None = None, headers: dict | None = None):
    request = urllib.request.Request(url, data=data, headers=headers or {})  # noqa: S310
    with urllib.request.urlopen(request, timeout=10) as r:  # noqa: S310
        return json.loads(r.read())


def query(expr: str) -> list:
    data = urllib.parse.urlencode({"query": expr}).encode()
    return get(f"{PROM}/api/v1/query", data)["data"]["result"]


def scalar(expr: str) -> float:
    result = query(expr)
    return float(result[0]["value"][1]) if result else 0.0


def firing() -> set:
    return {
        (m["alertname"], m.get("node", ""), m.get("gpu") or m.get("device", ""))
        for m in (r["metric"] for r in query('ALERTS{alertstate="firing",job!~"kubernetes|real-gpu"}'))
    }


def wait(predicate, timeout: float) -> tuple[bool, float]:
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        try:
            if predicate():
                return True, time.monotonic() - start
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(3)
    return False, timeout


def check_baseline() -> None:
    ok, took = wait(lambda: scalar(FLEET_UP) == 51, 90)
    report(ok, "all 51 scrape targets up", f"{scalar(FLEET_UP):.0f}/51 in {took:.0f}s")
    # Wait: a GPU that was just restored only shows up after the next scrape.
    ok, _ = wait(lambda: scalar("count(DCGM_FI_DEV_GPU_TEMP_CELSIUS)") == 128, 60)
    report(ok, "128 GPUs visible", f"{scalar('count(DCGM_FI_DEV_GPU_TEMP_CELSIUS)'):.0f}")
    unmarked = query('{__name__=~"DCGM_.+|node_infiniband_.+|gii_.+",simulated!="true",job!="real-gpu"}')
    report(not unmarked, "every hardware series is labelled simulated")
    ok, _ = wait(lambda: not firing(), 180)
    report(ok, "no alerts on a healthy fleet", str(sorted(firing())) if not ok else "")


def check_dashboards() -> None:
    for path in sorted((ROOT / "observability/grafana/dashboards").glob("*.json")):
        addon = ADDONS.get(path.stem)
        if addon and not query(f'up{{job="{addon}"}} == 1'):
            print(f"SKIP  {path.stem}: {addon} is not connected")
            continue
        empty = []
        total = 0
        for panel in json.loads(path.read_text())["panels"]:
            for target in panel["targets"]:
                total += 1
                expr = target["expr"].replace("$node", "sim-gpu-01").replace("$gpu", ".*")
                expr = expr.replace("$customer", ".*")
                if not query(expr):
                    empty.append(panel["title"])
        report(not empty, f"{path.stem}: all {total} panel queries return data", str(empty or ""))


def check_faults() -> None:
    expected = set().union(*CASES.values())
    for scenario, node, gpu in CASES:
        body = {"scenario": scenario, "node": node}
        call("POST", "/api/v1/scenarios", body if gpu is None else {**body, "gpu": gpu})
    start = time.monotonic()
    first_seen: dict[tuple, float] = {}

    def settled() -> bool:
        now = firing()
        for alert in now:
            first_seen.setdefault(alert, time.monotonic() - start)
        return now == expected

    wait(settled, 110)
    now = firing()
    for (scenario, node, _), alerts in CASES.items():
        missing = alerts - set(first_seen)
        slowest = max((first_seen.get(a, 0) for a in alerts), default=0)
        report(not missing, f"{scenario} on {node} detected",
               f"in {slowest:.0f}s" if not missing else f"missing {sorted(missing)}")
    unexpected = (set(first_seen) | now) - expected
    report(not unexpected, "no alert fired on the wrong target", str(sorted(unexpected) or ""))


def check_recovery() -> None:
    clear_all()
    ok, took = wait(lambda: firing() == {("GPURowRemapPending", "sim-gpu-06", "2")}, 360)
    report(ok, "after clearing, only the pending row remap remains",
           f"in {took:.0f}s" if ok else str(sorted(firing())))
    call("POST", "/api/v1/nodes/sim-gpu-06/gpus/2/simulated-reset")
    ok, took = wait(lambda: not firing(), 60)
    report(ok, "simulated GPU reset clears it", f"in {took:.0f}s" if ok else str(firing()))


def check_grafana() -> None:
    credentials = f"admin:{ENV.get('GRAFANA_ADMIN_PASSWORD', '')}".encode()
    auth = {"Authorization": "Basic " + base64.b64encode(credentials).decode()}
    try:
        report(get(f"{GRAFANA}/api/health").get("database") == "ok", "Grafana healthy")
        health = get(f"{GRAFANA}/api/datasources/uid/prometheus/health", headers=auth)
        report(health.get("status") == "OK", "Grafana can query Prometheus")
        found = {d["uid"] for d in get(f"{GRAFANA}/api/search?tag=gii", headers=auth)}
        report(found == {"gii-fleet", "gii-map", "gii-node", *ADDONS}, "all 5 dashboards provisioned", str(found))
    except (urllib.error.URLError, OSError) as e:
        report(False, "Grafana reachable", str(e))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-grafana", action="store_true")
    skip = parser.parse_args().skip_grafana
    services = {"simulator": f"{BASE}/healthz", "Prometheus": f"{PROM}/api/v1/query?query=1"}
    for name, url in services.items():
        try:
            get(url)
        except (urllib.error.URLError, OSError) as e:
            sys.exit(f"FAIL  {name} not reachable at {url}: {e}")
    if clear_all():
        # An alert for a fault that was just cleared can still fire late. Let it pass first.
        print("cleared leftover faults; waiting 20s", flush=True)
        time.sleep(20)
    check_baseline()
    if not skip:
        check_grafana()
    if failures:  # no point spending minutes on faults when the basics are broken
        sys.exit(f"\n{failures} check(s) FAILED before fault injection. Fix these first.")
    try:
        check_faults()
        check_dashboards()  # needs active faults: the alert tables are rightly empty without them
    finally:
        check_recovery()
    if failures:
        sys.exit(f"\n{failures} check(s) FAILED")
    if skip:
        print("\nPARTIAL: checks passed, but Grafana was SKIPPED. Phase 1 is not validated.")
        sys.exit(3)
    print("\nPhase 1 validated.")
