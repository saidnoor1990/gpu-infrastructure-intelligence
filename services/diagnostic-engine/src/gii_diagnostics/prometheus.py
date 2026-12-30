"""Minimal read-only Prometheus client."""

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass


class QueryError(Exception):
    """Prometheus could not answer. Never treat this as 'nothing found'."""


@dataclass(frozen=True)
class Sample:
    labels: Mapping[str, str]
    value: float


class Prometheus:
    def __init__(self, url: str, timeout: float = 10) -> None:
        if not url.startswith(("http://", "https://")):
            raise ValueError("Prometheus URL must start with http:// or https://")
        self._url = url.rstrip("/")
        self._timeout = timeout

    def query(self, promql: str) -> list[Sample]:
        # The simulator publishes which fault is active. Reading it would be cheating.
        if "gii_simulator" in promql:
            raise QueryError("diagnostics must not read the simulator's ground truth")
        data = urllib.parse.urlencode({"query": promql}).encode()
        try:
            with urllib.request.urlopen(  # noqa: S310 - scheme checked in __init__
                f"{self._url}/api/v1/query", data=data, timeout=self._timeout
            ) as response:
                result = json.loads(response.read())["data"]["result"]
        except (OSError, ValueError, KeyError) as e:
            raise QueryError(f"{e} (query: {promql})") from e
        return [Sample(r["metric"], float(r["value"][1])) for r in result]

    def value(self, promql: str) -> float | None:
        """First value, or None when there is no data. None is different from zero."""
        samples = self.query(promql)
        return samples[0].value if samples else None
