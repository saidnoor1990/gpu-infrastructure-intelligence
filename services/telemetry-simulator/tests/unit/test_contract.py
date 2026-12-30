"""Every metric we emit must exist upstream with the same type, or be named gii_*."""

import json
from pathlib import Path

import pytest
from prometheus_client.parser import text_string_to_metric_families

from gii_simulator import exposition as ex
from gii_simulator.engine import FleetEngine
from gii_simulator.scenarios import CATALOG, Scope

CONTRACT = json.loads(
    (Path(__file__).parents[4] / "contracts" / "upstream-metrics.json").read_text()
)


def _types(text: str) -> dict[str, str]:
    return {
        parts[2]: parts[3]
        for line in text.splitlines()
        if line.startswith("# TYPE") and (parts := line.split())
    }


@pytest.fixture(scope="module")
def faulty() -> FleetEngine:
    engine = FleetEngine(node_count=3)
    for name, spec in CATALOG.items():
        if name not in ("bmc_unreachable", "gpu_missing"):
            engine.inject(name, "sim-gpu-01", 0 if spec.scope is Scope.GPU else None)
    engine.advance(60)
    return engine


def _all(engine: FleetEngine) -> list[str]:
    node = engine.nodes["sim-gpu-01"]
    return [
        ex.render_dcgm(engine, node),
        ex.render_node(node),
        ex.render_bmc(node),
        ex.render_inventory(engine),
        ex.render_self(engine),
    ]


def test_names_and_types_match_upstream(faulty):
    seen = {k: v for text in _all(faulty) for k, v in _types(text).items()}
    assert len(seen) > 40
    for name, kind in seen.items():
        if name.startswith("gii_"):
            continue
        assert name in CONTRACT["metrics"], f"{name} does not exist upstream"
        assert kind == CONTRACT["metrics"][name]["type"], name


def test_output_parses_and_every_sample_is_marked_simulated(faulty):
    count = 0
    for text in _all(faulty):
        for family in text_string_to_metric_families(text):
            for sample in family.samples:
                count += 1
                assert sample.labels["simulated"] == "true"
    assert count > 300


def test_missing_gpu_disappears_instead_of_reporting_zero():
    engine = FleetEngine(node_count=1)
    engine.inject("gpu_missing", "sim-gpu-01", 5)
    text = ex.render_dcgm(engine, engine.nodes["sim-gpu-01"])
    assert 'gpu="4"' in text
    assert 'gpu="5"' not in text


def test_label_values_are_escaped():
    out = ex.Exposition()
    out.add("gii_x", "gauge", "h", 1, {"a": 'q"\\\n'})
    assert r'a="q\"\\\n"' in out.render()
