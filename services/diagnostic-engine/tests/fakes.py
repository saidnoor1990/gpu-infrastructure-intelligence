from gii_diagnostics.engine import run
from gii_diagnostics.prometheus import Prometheus, Sample

COMMON = {"customer": "Acme", "ip": "10.20.1.11", "pci_bus_id": "00000000:30:00.0"}


class FakePrometheus(Prometheus):
    """Answers from canned samples, chosen by the first matching piece of the query."""

    def __init__(self, **changes):
        self.answers = {
            "group_left": None,  # the missing-GPU comparison
            "THERMAL_THROTTLE": None,  # the overheating comparison
            "node_info": 1.0,
            "count(": 1,
            "PCIE_REPLAY": 0.0,
            "quantile": 1.0,
            "LINK_WIDTH <": None,  # the PCIe comparison
            "MAX_LINK_WIDTH": 16.0,
            "LINK_WIDTH": None,
            "increase(": [("n1", "3", 240.0)],
            "SM_CLOCK": 1.0,
            "ECC_DBE": 0.0,
            "REMAP_FAILED": 0.0,
            "up{": 1.0,
            **changes,
        }

    def query(self, promql):
        for key, answer in self.answers.items():
            if key in promql:
                if isinstance(answer, Exception):
                    raise answer
                if answer is None:
                    return []
                rows = answer if isinstance(answer, list) else [("n1", "3", answer)]
                return [
                    Sample(
                        {
                            "node": n,
                            "gpu": g,
                            "customer": "Acme",
                            "ip": "10.20.1.11",
                            "pci_bus_id": "00000000:30:00.0",
                        },
                        v,
                    )
                    for n, g, v in rows
                ]
        raise AssertionError(f"unexpected query: {promql}")


def only(prom):
    report = run(prom)
    assert len(report.findings) == 1
    return report.findings[0]
