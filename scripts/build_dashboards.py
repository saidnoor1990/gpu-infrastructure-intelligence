#!/usr/bin/env python3
"""Generate the Grafana dashboards. Edit this file, not the JSON. CI runs it with --check."""

import json
import sys
from pathlib import Path

OUT = Path(__file__).parents[1] / "observability" / "grafana" / "dashboards"
DS = {"type": "prometheus", "uid": "prometheus"}
GREEN, AMBER, RED = "green", "orange", "red"
NODE = 'node="$node"'
GPU = 'node="$node",gpu=~"$gpu"'


def steps(*pairs):
    return {
        "mode": "absolute",
        "steps": [{"color": c, "value": v} for c, v in ((GREEN, None), *pairs)],
    }


class Dashboard:
    def __init__(self, uid, title, variables=()):
        self.uid, self.title, self.panels = uid, title, []
        self.variables = [
            {
                "name": n, "label": n, "type": "query", "datasource": DS, "refresh": 2, "sort": 3,
                "query": {"query": q, "refId": n}, "definition": q,
                "includeAll": multi, "multi": multi,
                "current": {"text": ["All"], "value": ["$__all"]} if multi else {},
            }
            for n, q, multi in variables
        ]
        self.x = self.y = self.row = 0

    def panel(self, kind, title, queries, w, h, unit="short", thresholds=None, desc="", **extra):
        if self.x + w > 24:
            self.x, self.y = 0, self.y + self.row
            self.row = 0
        table = kind in ("table",)
        defaults = {"unit": unit, **extra.pop("defaults", {})}
        if thresholds:
            defaults["thresholds"] = thresholds
        self.panels.append({
            "id": len(self.panels) + 1, "type": kind, "title": title, "description": desc,
            "datasource": DS, "gridPos": {"x": self.x, "y": self.y, "w": w, "h": h},
            "targets": [
                {"refId": chr(65 + i), "datasource": DS, "expr": e, "legendFormat": legend,
                 "instant": kind != "timeseries" and kind != "state-timeline",
                 "range": kind in ("timeseries", "state-timeline"),
                 "format": "table" if table else "time_series"}
                for i, (e, legend) in enumerate(queries)
            ],
            "fieldConfig": {"defaults": defaults, "overrides": extra.pop("overrides", [])},
            **extra,
        })
        self.x += w
        self.row = max(self.row, h)

    def stat(self, title, expr, unit="short", thresholds=None, w=4, desc=""):
        self.panel("stat", title, [(expr, "")], w, 4, unit, thresholds or steps(), desc, options={
            "colorMode": "value", "graphMode": "none",
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}})

    def graph(self, title, queries, unit="short", w=12, h=8, desc="", **defaults):
        self.panel("timeseries", title, queries, w, h, unit, None, desc,
                   defaults={"custom": {"lineWidth": 1, "fillOpacity": 0, "showPoints": "never"},
                             **defaults},
                   options={"tooltip": {"mode": "multi", "sort": "desc"},
                            "legend": {"displayMode": "list", "placement": "bottom"}})

    def alerts(self, matcher="", w=24, h=8):
        self.panel(
            "table", "Firing alerts",
            [(f'ALERTS{{alertstate="firing"{matcher}}}', "")], w, h,
            options={"showHeader": True},
            transformations=[{"id": "organize", "options": {
                "excludeByName": {k: True for k in (
                    "Time", "Value", "__name__", "alertstate", "simulated", "telemetry_source",
                    "UUID", "modelName", "hostname", "instance", "job", "pci_bus_id",
                    "DCGM_FI_SYSTEM_DRIVER_VERSION")},
                "indexByName": {"severity": 0, "alertname": 1, "customer": 2, "node": 3, "gpu": 4, "device": 5}}}],
        )

    def save(self, check):
        doc = {
            "uid": self.uid, "title": self.title, "tags": ["gii", "simulated"],
            "schemaVersion": 39, "version": 1, "refresh": "5s", "timezone": "browser",
            "editable": False, "time": {"from": "now-15m", "to": "now"},
            "templating": {"list": self.variables}, "panels": self.panels,
            "links": [{"type": "dashboards", "tags": ["gii"], "title": "Dashboards",
                       "asDropdown": False, "keepTime": True, "includeVars": True}],
        }
        path, text = OUT / f"{self.uid}.json", json.dumps(doc, indent=2) + "\n"
        if check:
            if not path.exists() or path.read_text() != text:
                sys.exit(f"{path.name} is stale; run scripts/build_dashboards.py")
        else:
            path.write_text(text)


def fleet():
    d = Dashboard("gii-fleet", "Fleet Overview (SIMULATED)")
    expected = "sum(max by (node) (gii_inventory_expected_gpus))"
    visible = "count(DCGM_FI_DEV_GPU_TEMP_CELSIUS)"
    d.stat("Nodes reporting", 'sum(up{job="dcgm"})')
    d.stat("GPUs visible", visible)
    d.stat("GPUs missing", f"{expected} - {visible}", thresholds=steps((RED, 1)))
    d.stat("Critical alerts", 'count(ALERTS{alertstate="firing",severity="critical"}) or vector(0)',
           thresholds=steps((RED, 1)))
    d.stat("Average GPU utilization", "avg(DCGM_FI_DEV_GPU_UTIL_RATIO)", "percentunit")
    d.stat("Fleet GPU power", "sum(DCGM_FI_DEV_BOARD_POWER_WATTS)", "watt")
    d.alerts()
    d.graph("Hottest GPU per node", [("max by (node) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)", "{{node}}")],
            "celsius")
    d.graph("Slowest SM clock per node, as a share of maximum",
            [("min by (node) (DCGM_FI_DEV_SM_CLOCK_HERTZ / DCGM_FI_DEV_SM_MAX_CLOCK_HERTZ)",
              "{{node}}")], "percentunit", min=0, max=1)
    d.graph("GPU power per node", [("sum by (node) (DCGM_FI_DEV_BOARD_POWER_WATTS)", "{{node}}")],
            "watt")
    d.graph("RDMA receive per node",
            [("sum by (node) (rate(node_infiniband_port_data_received_bytes_total[1m]))",
              "{{node}}")], "Bps")
    return d


def node():
    d = Dashboard("gii-node", "Node Detail (SIMULATED)",
                  [("node", 'label_values(up{job="dcgm"}, node)', False),
                   ("gpu", 'label_values(DCGM_FI_DEV_GPU_TEMP_CELSIUS{node="$node"}, gpu)', True)])
    d.stat("GPUs visible", f"count(DCGM_FI_DEV_GPU_TEMP_CELSIUS{{{NODE}}})")
    d.stat("BMC reachable", f"gii_bmc_up{{{NODE}}}",
           thresholds={"mode": "absolute", "steps": [{"color": RED, "value": None},
                                                     {"color": GREEN, "value": 1}]})
    d.stat("Unhealthy PSUs", f"count(gii_bmc_psu_healthy{{{NODE}}} == 0) or vector(0)",
           thresholds=steps((RED, 1)))
    d.stat("Inlet temperature", f"gii_bmc_temperature_celsius{{{NODE}}}", "celsius")
    d.stat("RDMA ports active", f"count(node_infiniband_state_id{{{NODE}}} == 4)")
    d.stat("Row remaps pending", f"sum(DCGM_FI_DEV_ROW_REMAP_PENDING{{{NODE}}})",
           thresholds=steps((AMBER, 1)))
    d.alerts(f",{NODE}", h=6)
    gpu = "GPU {{gpu}}"

    def per_gpu(title, metric, unit, **kw):
        d.graph(title, [(f"DCGM_FI_DEV_{metric}{{{GPU}}}", gpu)], unit, w=8, **kw)

    def per_gpu_rate(title, metric, unit="short", scale="", **kw):
        d.graph(title, [(f"rate(DCGM_FI_DEV_{metric}{{{GPU}}}[1m]){scale}", gpu)], unit, w=8, **kw)

    per_gpu("Temperature", "GPU_TEMP_CELSIUS", "celsius")
    per_gpu("Power draw", "BOARD_POWER_WATTS", "watt")
    per_gpu("SM clock", "SM_CLOCK_HERTZ", "hertz")
    per_gpu("Utilization", "GPU_UTIL_RATIO", "percentunit", min=0, max=1)
    per_gpu("Memory used", "FB_USED_BYTES", "bytes")
    per_gpu("Clock event reasons (bitmask)", "CLOCKS_EVENT_REASONS", "short",
            desc="4 = SW power cap, 8 = HW slowdown, 32 = SW thermal, 64 = HW thermal, "
                 "128 = HW power brake. Values add up.")
    per_gpu_rate("Time thermally throttled", "GPU_THERMAL_THROTTLE_SECONDS_TOTAL", "percentunit")
    per_gpu_rate("Time power throttled", "GPU_POWER_THROTTLE_SECONDS_TOTAL", "percentunit")
    per_gpu("Last XID", "XID_ERROR", "short", desc="Most recent XID only. 0 means none.")
    per_gpu_rate("Correctable ECC errors per minute", "ECC_SBE_VOL_TOTAL", scale=" * 60")
    per_gpu("Uncorrectable ECC errors since reset", "ECC_DBE_VOL_TOTAL", "short")
    per_gpu_rate("NVLink CRC errors per minute", "NVLINK_CRC_ERROR_TOTAL", scale=" * 60")
    per_gpu("NVLink throughput", "NVLINK_THROUGHPUT_BYTES_PER_SECOND", "Bps")
    per_gpu("PCIe link width (lanes)", "PCIE_LINK_WIDTH", "short", min=0)
    d.graph("RDMA receive per port",
            [(f"rate(node_infiniband_port_data_received_bytes_total{{{NODE}}}[1m])", "{{device}}")],
            "Bps", w=8)
    d.panel("table", "Firmware", [(f"gii_firmware_info{{{NODE}}}", "")], 24, 5,
            transformations=[{"id": "organize", "options": {"excludeByName": {k: True for k in (
                "Time", "Value", "__name__", "instance", "job", "simulated",
                "telemetry_source")}}}])
    return d


def fleet_map():
    d = Dashboard("gii-map", "Fleet Map: every GPU (SIMULATED)",
                  [("customer", "label_values(gii_inventory_expected_gpus, customer)", True)])
    who = 'customer=~"$customer"'

    def per_customer(title, expr, unit="short", thresholds=None):
        d.panel("stat", title, [(expr, "{{customer}}")], 8, 5, unit, thresholds or steps(),
                options={"colorMode": "value", "graphMode": "none", "orientation": "vertical",
                         "textMode": "value_and_name",
                         "reduceOptions": {"calcs": ["lastNotNull"], "fields": "",
                                           "values": False}})

    def grid(title, expr, unit, thresholds, desc, mappings=()):
        # One row per server, one column per GPU slot. Sorting by gpu first fixes column order,
        # because the matrix keeps columns in the order it first meets them.
        corner = "server\\gpu"
        d.panel(
            "table", title,
            [(f'label_join({expr}, "server", " / ", "customer", "node")', "")], 24, 16, unit,
            thresholds, desc, options={"showHeader": True, "cellHeight": "sm"},
            defaults={"custom": {"align": "center", "cellOptions": {"type": "color-background"}},
                      "mappings": list(mappings), "decimals": 0},
            overrides=[{"matcher": {"id": "byName", "options": corner}, "properties": [
                {"id": "custom.cellOptions", "value": {"type": "auto"}},
                {"id": "custom.align", "value": "left"}, {"id": "custom.width", "value": 280}]}],
            transformations=[
                {"id": "sortBy", "options": {"fields": {}, "sort": [{"field": "gpu"}]}},
                {"id": "groupingToMatrix", "options": {
                    "columnField": "gpu", "rowField": "server", "valueField": "Value",
                    "emptyValue": "null"}},
                {"id": "sortBy", "options": {"fields": {}, "sort": [{"field": corner}]}},
            ],
        )

    missing = {"type": "special", "options": {
        "match": "null", "result": {"text": "MISSING", "color": RED, "index": 0}}}
    ok = {"type": "value", "options": {"0": {"text": "OK", "color": GREEN, "index": 1}}}

    per_customer("GPUs reporting", f"count by (customer) (DCGM_FI_DEV_GPU_TEMP_CELSIUS{{{who}}})")
    per_customer("Average utilization", f"avg by (customer) (DCGM_FI_DEV_GPU_UTIL_RATIO{{{who}}})",
                 "percentunit")
    per_customer("Firing alerts",
                 f'count by (customer) (ALERTS{{alertstate="firing",{who}}})'
                 f" or 0 * max by (customer) (gii_inventory_expected_gpus{{{who}}})",
                 thresholds=steps((RED, 1)))
    by = "by (customer, node, gpu)"
    grid("GPU health: number of firing alerts",
         f'(count {by} (ALERTS{{alertstate="firing",gpu!="",{who}}})'
         f" or 0 * max {by} (DCGM_FI_DEV_GPU_TEMP_CELSIUS{{{who}}}))",
         "short", steps((RED, 1)),
         "Columns are GPU slots 0 to 7. OK means no alert on that GPU.", [missing, ok])
    d.panel(
        "table", "Server addresses", [(f"gii_inventory_node_info{{{who}}}", "")], 24, 14,
        desc="Planned addresses from inventory. Simulated: nothing answers on them.",
        options={"showHeader": True, "cellHeight": "sm"},
        transformations=[
            {"id": "organize", "options": {
                "excludeByName": {k: True for k in (
                    "Time", "Value", "__name__", "instance", "job", "simulated",
                    "telemetry_source")},
                "indexByName": {"customer": 0, "node": 1, "ip": 2, "subnet": 3, "bmc_ip": 4},
                "renameByName": {"customer": "Customer", "node": "Server", "ip": "Server IP",
                                 "subnet": "Subnet", "bmc_ip": "BMC IP"}}},
            {"id": "sortBy", "options": {"fields": {}, "sort": [{"field": "Server"}]}},
        ],
    )
    grid("GPU temperature", f"max {by} (DCGM_FI_DEV_GPU_TEMP_CELSIUS{{{who}}})", "celsius",
         steps((AMBER, 75), (RED, 85)),
         "Colours are lab thresholds. Real limits depend on the GPU board.", [missing])
    return d


def kubernetes():
    d = Dashboard("gii-kubernetes", "Kubernetes Cluster (lab, pretend GPUs)")
    gpu = 'resource="nvidia_com_gpu"'
    total = f"kube_node_status_allocatable{{{gpu}}}"
    # A finished pod still lists its request but no longer holds the GPUs.
    held = (f'kube_pod_container_resource_requests{{{gpu},node!=""}}'
            ' unless on (namespace, pod) (kube_pod_status_phase{phase=~"Succeeded|Failed"} == 1)')
    waiting = 'kube_pod_status_phase{phase="Pending"} == 1'
    # Stacked, because two servers using the same number of GPUs would hide each other as lines.
    stacked = {"lineWidth": 1, "fillOpacity": 40, "showPoints": "never",
               "stacking": {"mode": "normal", "group": "A"}}
    customer = "* on (node) group_left (label_customer) kube_node_labels"
    d.stat("Nodes ready", 'sum(kube_node_status_condition{condition="Ready",status="true"})')
    d.stat("GPUs in cluster", f"sum({total}) or vector(0)")
    d.stat("GPUs in use", f"sum({held}) or vector(0)")
    d.stat("GPUs free", f"(sum({total}) or vector(0)) - (sum({held}) or vector(0))",
           thresholds={"mode": "absolute", "steps": [{"color": AMBER, "value": None},
                                                     {"color": GREEN, "value": 1}]})
    d.stat("Pods running", 'sum(kube_pod_status_phase{phase="Running"})')
    d.stat("Pods waiting", f"count({waiting}) or vector(0)", thresholds=steps((AMBER, 1)))
    d.graph("GPUs in use per server", [(f"sum by (node) ({held})", "{{node}}")], min=0,
            custom=stacked)
    d.graph("GPUs in use per customer",
            [(f"sum by (label_customer) (({held}) {customer})", "{{label_customer}}")], min=0,
            custom=stacked)

    def table(title, expr, order, names, h, desc=""):
        hidden = ("Time", "Value", "__name__", "instance", "job", "cluster", "uid", "container")
        d.panel("table", title, [(expr, "")], 24, h, desc=desc,
                options={"showHeader": True, "cellHeight": "sm"},
                transformations=[{"id": "organize", "options": {
                    "excludeByName": {k: True for k in hidden},
                    "indexByName": {k: i for i, k in enumerate(order)},
                    "renameByName": dict(zip(order, names, strict=True))}}])

    table("Servers",
          "max by (node, internal_ip, pod_cidr, kubelet_version) (kube_node_info)"
          " * on (node) group_left (label_customer) kube_node_labels",
          ("node", "label_customer", "internal_ip", "pod_cidr", "kubelet_version"),
          ("Server", "Customer", "Server IP", "Pod range", "Kubernetes"), 6)
    table("Pods and their IPs",
          "max by (namespace, pod, node, pod_ip) (kube_pod_info)"
          " * on (namespace, pod) group_left (phase) (kube_pod_status_phase == 1)",
          ("namespace", "pod", "phase", "node", "pod_ip"),
          ("Namespace", "Pod", "State", "Server", "Pod IP"), 12,
          "A Pending pod has no server and no IP because it has not been placed yet.")
    return d


def real_gpu():
    d = Dashboard("gii-real-gpu", "Real GPU (this PC, not simulated)")
    m = "gii_real_gpu_"
    d.stat("Temperature", f"{m}temperature_celsius", "celsius", steps((AMBER, 80), (RED, 87)))
    d.stat("Power", f"{m}power_watts", "watt")
    d.stat("Busy", f"{m}utilization_ratio", "percentunit")
    d.stat("Speed", f"{m}sm_clock_hertz", "hertz")
    d.stat("PCIe lanes in use", f"{m}pcie_link_width")
    d.stat("PCIe lanes missing", f"{m}pcie_link_width_max - {m}pcie_link_width",
           thresholds=steps((RED, 1)), desc="Compared with the most this GPU and PC support.")
    gpu = "GPU {{gpu}}"
    d.graph("Temperature", [(f"{m}temperature_celsius", gpu)], "celsius")
    d.graph("Power", [(f"{m}power_watts", gpu)], "watt", min=0)
    d.graph("Busy", [(f"{m}utilization_ratio", gpu)], "percentunit", min=0, max=1)
    d.graph("Speed", [(f"{m}sm_clock_hertz", gpu)], "hertz", min=0)
    d.graph("Memory in use", [(f"{m}memory_used_bytes", gpu)], "bytes", w=24, h=6, min=0)
    return d


if __name__ == "__main__":
    for dashboard in (fleet(), fleet_map(), kubernetes(), node(), real_gpu()):
        dashboard.save("--check" in sys.argv)
    print("dashboards ok")
