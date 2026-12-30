import pytest
from fakes import FakePrometheus, only

from gii_diagnostics.engine import run
from gii_diagnostics.models import Severity
from gii_diagnostics.prometheus import Prometheus, QueryError
from gii_diagnostics.report import render


def test_live_errors_alone_are_a_warning():
    f = only(FakePrometheus())
    assert f.target == "n1 GPU 3"
    assert f.severity is Severity.WARNING
    assert len(f.ruled_out) == 4


def test_no_live_errors_means_no_finding():
    report = run(FakePrometheus(**{"increase(": None}))
    assert report.findings == []
    assert report.blind_spots == []
    assert "ecc_correctable" in render(report)
    assert "Rules run:" in render(report)


@pytest.mark.parametrize("signal", ["ECC_DBE", "REMAP_FAILED"])
def test_worse_signals_escalate(signal):
    assert only(FakePrometheus(**{signal: 1.0})).severity is Severity.CRITICAL


def test_missing_data_is_unknown_not_healthy():
    f = only(FakePrometheus(ECC_DBE=None, SM_CLOCK=None))
    assert not any("Uncorrectable" in e.fact for e in f.ruled_out)
    assert any("ECC_DBE" in u for u in f.unknown)
    assert any("clock" in u for u in f.unknown)


def test_several_gpus_point_to_a_shared_cause():
    report = run(FakePrometheus(**{"increase(": [("n1", "0", 9.0), ("n1", "1", 9.0)]}))
    assert len(report.findings) == 2
    assert all("share" in f.hypotheses[0].cause for f in report.findings)


def test_causes_are_never_presented_as_confirmed():
    f = only(FakePrometheus())
    assert all(h.test for h in f.hypotheses)
    assert f.unknown
    assert "POSSIBLE CAUSES (not confirmed)" in render(run(FakePrometheus()))


def test_disruptive_commands_are_flagged():
    text = render(run(FakePrometheus()))
    line = next(x for x in text.splitlines() if "dcgmi diag" in x)
    assert "DISRUPTIVE" in line


def test_broken_rule_is_a_blind_spot():
    report = run(FakePrometheus(**{"increase(": QueryError("boom")}))
    assert "could not run" in report.blind_spots[0]
    assert "ecc_correctable" not in report.rules_run
    assert "pcie_link" in report.rules_run  # one broken rule does not stop the others


def test_dead_exporter_is_a_blind_spot():
    report = run(FakePrometheus(**{"increase(": None, "up{": 0.0}))
    assert "GPU state unknown" in report.blind_spots[0]
    assert render(report).startswith("INCOMPLETE")
    assert "COULD NOT CHECK" in render(report)


def test_ground_truth_is_off_limits():
    with pytest.raises(QueryError, match="ground truth"):
        Prometheus("http://127.0.0.1:1").query("gii_simulator_scenario_active")


def test_unreachable_prometheus_raises():
    with pytest.raises(QueryError):
        run(Prometheus("http://127.0.0.1:1", timeout=1))


def test_missing_inventory_does_not_lose_the_diagnosis():
    assert only(FakePrometheus(node_info=QueryError("boom"))).address == "unknown"
