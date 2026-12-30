from fakes import FakePrometheus, only

from gii_diagnostics.engine import run
from gii_diagnostics.models import Severity

NO_ECC = {"increase(DCGM_FI_DEV_ECC": None}


def pcie(**changes):
    # Ordered so the narrow ECC key is matched before the general "increase(".
    fake = FakePrometheus()
    fake.answers = {
        "count(": 1,
        **NO_ECC,
        **fake.answers,
        "LINK_WIDTH": 8.0,
        "PCIE_REPLAY": 400.0,
        **changes,
    }
    return fake


def test_narrow_link_is_a_warning():
    f = only(pcie(quantile=0.8))
    assert f.severity is Severity.WARNING
    assert f.customer == "Acme"
    assert f.address == "10.20.1.11"
    assert "x8 instead of x16" in f.summary
    facts = " ".join(e.fact for e in f.evidence)
    assert "400 replays" in facts
    assert "80%" in facts


def test_full_width_is_not_a_finding():
    assert run(pcie(LINK_WIDTH=None)).findings == []


def test_whole_node_degraded_is_still_caught():
    report = run(pcie(LINK_WIDTH=[("n1", str(i), 8.0) for i in range(8)]))
    assert len(report.findings) == 8
    assert "share" in report.findings[0].hypotheses[0].cause


def test_missing_data_is_unknown():
    f = only(pcie(PCIE_REPLAY=None, quantile=None, SM_CLOCK=None))
    assert len(f.unknown) == 4


def test_lspci_gets_a_four_digit_domain():
    assert any("-s 0000:30:00.0 " in c.run for c in only(pcie()).commands)
