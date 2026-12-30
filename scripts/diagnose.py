#!/usr/bin/env python3
"""Diagnose the fleet from Prometheus metrics. Read-only, standard library only.

Exit codes: 0 no findings, 1 findings, 2 could not check everything.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "services" / "diagnostic-engine" / "src"))

from gii import ENV  # noqa: E402
from gii_diagnostics.engine import run  # noqa: E402
from gii_diagnostics.prometheus import Prometheus, QueryError  # noqa: E402
from gii_diagnostics.report import render  # noqa: E402

url = os.environ.get("GII_PROMETHEUS_URL", f"http://127.0.0.1:{ENV.get('PROMETHEUS_PORT', '9090')}")
try:
    report = run(Prometheus(url))
except QueryError as e:
    print(f"Cannot diagnose: Prometheus did not answer at {url}\n{e}", file=sys.stderr)
    sys.exit(2)
print(render(report))
sys.exit(2 if report.blind_spots else 1 if report.findings else 0)
