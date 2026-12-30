"""One module per rule. To add a rule, write its function and list it here."""

from collections.abc import Callable

from ..models import Finding
from ..prometheus import Prometheus
from . import ecc_correctable, gpu_missing, pcie_link, thermal

Rule = Callable[[Prometheus], list[Finding]]
RULES: dict[str, Rule] = {
    "gpu_missing": gpu_missing.diagnose,
    "ecc_correctable": ecc_correctable.diagnose,
    "pcie_link": pcie_link.diagnose,
    "thermal": thermal.diagnose,
}
