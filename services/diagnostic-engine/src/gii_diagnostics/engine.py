"""Runs every rule and reports what could not be checked."""

from collections.abc import Mapping
from dataclasses import replace

from .models import Finding, Report
from .prometheus import Prometheus, QueryError
from .rules import RULES, Rule


def run(prom: Prometheus, rules: Mapping[str, Rule] = RULES) -> Report:
    findings: list[Finding] = []
    completed: list[str] = []
    blind_spots = _coverage(prom)
    for name, rule in rules.items():
        # One broken rule must not hide the others, and must not look like good health.
        try:
            findings.extend(rule(prom))
            completed.append(name)
        except (QueryError, KeyError) as e:
            blind_spots.append(f"rule '{name}' could not run: {e}")
    try:
        inventory = prom.query("gii_inventory_node_info")
    except QueryError:
        inventory = []  # a missing address must not cost us the diagnosis
    addresses = {s.labels.get("node", ""): s.labels.get("ip", "unknown") for s in inventory}
    findings = [replace(f, address=addresses.get(f.node, "unknown")) for f in findings]
    findings.sort(key=lambda f: (-f.severity, f.target))
    return Report(findings, completed, blind_spots)


def _coverage(prom: Prometheus) -> list[str]:
    targets = prom.query('up{job="dcgm"}')
    if not targets:
        return ["Prometheus has no DCGM targets, so no GPU was checked"]
    return [
        f"{s.labels.get('node', '?')}: exporter is down, GPU state unknown"
        for s in targets
        if s.value == 0
    ]
