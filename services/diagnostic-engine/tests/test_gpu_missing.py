from fakes import FakePrometheus, only

from gii_diagnostics.engine import run
from gii_diagnostics.models import Severity


def missing(count=1.0, **changes):
    fake = FakePrometheus()
    # Listed first, because the fake answers with the first key found in the query.
    fake.answers = {
        "group_left": count, "last_over_time": [("n1", "5", 57.0)], "expected_gpus": 8.0,
        "psu": 0.0, **fake.answers, "increase(": None, **changes,
    }  # fmt: skip
    fake.answers["group_left"] = count
    return fake


def facts(items):
    return " ".join(e.fact for e in items)


def test_one_missing_gpu_is_critical_and_named():
    f = only(missing())
    assert f.severity is Severity.CRITICAL
    assert f.summary == "1 of 8 GPUs not reporting"
    assert "GPU 5" in facts(f.evidence)
    assert "Crashed exporter" in facts(f.ruled_out)
    assert "bus" in f.hypotheses[0].cause


def test_all_missing_points_to_a_shared_cause():
    f = only(missing(8.0))
    assert len(f.hypotheses) == 1
    assert "share" in f.hypotheses[0].cause


def test_dead_exporter_is_unknown_not_missing():
    report = run(missing(None, **{"up{": 0.0}))
    assert report.findings == []
    assert "GPU state unknown" in report.blind_spots[0]


def test_unhealthy_psu_becomes_evidence():
    f = only(missing(psu=1.0))
    assert "power supply unhealthy" in facts(f.evidence)
    assert "power supply" not in facts(f.ruled_out)


def test_no_history_and_no_psu_data_are_unknowns():
    f = only(missing(last_over_time=None, psu=None))
    assert any("Which GPU" in u for u in f.unknown)
    assert any("power" in u for u in f.unknown)
