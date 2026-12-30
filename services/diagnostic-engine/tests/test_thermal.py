from pathlib import Path

import pytest
from fakes import FakePrometheus, only

from gii_diagnostics.engine import run
from gii_diagnostics.models import Severity
from gii_diagnostics.rules.thermal import THROTTLED


def hot(**changes):
    fake = FakePrometheus()
    # The narrow keys go first, because the first match answers the query.
    mine = {
        "group_left": None,
        "THERMAL_THROTTLE": 1.0,
        'GPU_TEMP_CELSIUS{node="n1",gpu="3"} -': 32.0,
        "GPU_TEMP": 84.0,
        "BOARD_POWER": 0.8,
        "EVENT_REASONS": 0x20,
        "bmc_temperature": 0.1,
        "increase(": None,
        "SM_CLOCK": 0.74,
    }
    rest = {k: v for k, v in fake.answers.items() if k not in mine}
    fake.answers = {**mine, **rest, **changes}
    return fake


def text(items):
    return " ".join(e.fact for e in items)


def test_one_hot_gpu_is_a_warning_with_local_causes():
    f = only(hot())
    assert f.severity is Severity.WARNING
    assert "84 °C, +32 °C" in text(f.evidence)
    assert "74%" in text(f.evidence)
    for cause in ("Working harder", "Power limit", "incoming air", "Node-wide"):
        assert cause in text(f.ruled_out)
    assert "heatsink" in f.hypotheses[0].cause


def test_no_throttling_is_not_a_finding():
    assert run(hot(THERMAL_THROTTLE=None)).findings == []


def test_hardware_slowdown_is_critical():
    assert only(hot(EVENT_REASONS=0x68)).severity is Severity.CRITICAL


@pytest.mark.parametrize("bit", [0x04, 0x80])
def test_power_limit_is_reported_not_ruled_out(bit):
    f = only(hot(EVENT_REASONS=0x20 | bit))
    assert "power limit" in text(f.evidence)
    assert "Power limit" not in text(f.ruled_out)


def test_harder_work_and_warm_air_are_evidence():
    f = only(hot(BOARD_POWER=1.3, bmc_temperature=9.0))
    assert "130%" in text(f.evidence)
    assert "9 °C warmer" in text(f.evidence)


def test_several_hot_gpus_point_to_shared_cooling():
    report = run(hot(THERMAL_THROTTLE=[("n1", str(i), 1.0) for i in range(8)]))
    assert len(report.findings) == 8
    assert "Shared cooling" in report.findings[0].hypotheses[0].cause


def test_missing_data_is_unknown():
    f = only(hot(GPU_TEMP=None, BOARD_POWER=None, EVENT_REASONS=None, bmc_temperature=None,
                 SM_CLOCK=None))  # fmt: skip
    assert len(f.unknown) == 6
    assert "Power limit" not in text(f.ruled_out)


def test_alert_and_rule_ask_the_same_question():
    rules = Path(__file__).parents[3] / "observability/prometheus/rules/gpu-fleet.yml"
    assert f"expr: {THROTTLED}\n" in rules.read_text()
