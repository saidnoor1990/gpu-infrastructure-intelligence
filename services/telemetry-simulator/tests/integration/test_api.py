import json
import logging
import time

import pytest
from fastapi.testclient import TestClient

from gii_simulator.api import create_app
from gii_simulator.config import Settings
from gii_simulator.logging import JsonFormatter

AUTH = {"Authorization": "Bearer test-token"}
BODY = {"scenario": "gpu_missing", "node": "sim-gpu-02", "gpu": 1}


@pytest.fixture
def client():
    app = create_app(Settings(node_count=2, control_token="test-token"), run_clock=False)
    with TestClient(app) as c:
        yield c


def test_service_discovery_targets_are_all_scrapable(client):
    for source in ("dcgm", "node", "bmc"):
        groups = client.get(f"/sd/{source}").json()
        assert len(groups) == 2
        for group in groups:
            assert group["labels"]["customer"] == "Frontier AI Lab"
            r = client.get(group["labels"]["__metrics_path__"])
            assert r.status_code == 200
            assert r.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
            assert r.text.endswith("\n")


def test_inject_observe_clear(client):
    path = "/nodes/sim-gpu-02/metrics/dcgm"
    assert 'gpu="1"' in client.get(path).text
    created = client.post("/api/v1/scenarios", json=BODY, headers=AUTH)
    assert created.status_code == 201
    assert 'gpu="1"' not in client.get(path).text
    assert 'scenario="gpu_missing"' in client.get("/metrics").text
    assert client.post("/api/v1/scenarios", json=BODY, headers=AUTH).status_code == 409
    url = f"/api/v1/scenarios/{created.json()['id']}"
    assert client.delete(url, headers=AUTH).status_code == 204
    assert client.delete(url, headers=AUTH).status_code == 404
    assert 'gpu="1"' in client.get(path).text


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_control_needs_the_right_token(client, headers):
    assert client.post("/api/v1/scenarios", json=BODY, headers=headers).status_code == 401
    assert client.delete("/api/v1/scenarios/x", headers=headers).status_code == 401
    reset = "/api/v1/nodes/sim-gpu-01/gpus/0/simulated-reset"
    assert client.post(reset, headers=headers).status_code == 401
    assert client.get("/api/v1/scenarios").json() == []


def test_control_is_disabled_without_a_token():
    with TestClient(create_app(Settings(node_count=1, control_token=None), run_clock=False)) as c:
        assert c.post("/api/v1/scenarios", json=BODY, headers=AUTH).status_code == 403


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"node": "nope"}, 404),
        ({"gpu": None}, 422),
        ({"scenario": "x"}, 422),
        ({"intensity": 5}, 422),
        ({"surprise": 1}, 422),
    ],
)
def test_invalid_input(client, change, status):
    r = client.post("/api/v1/scenarios", json={**BODY, **change}, headers=AUTH)
    assert r.status_code == status


def test_health_goes_stale_when_the_clock_stops(client):
    assert client.get("/healthz").status_code == 200
    client.app.state.last_tick = time.monotonic() - 60
    assert client.get("/healthz").status_code == 503


def test_background_clock_advances():
    settings = Settings(node_count=1, tick_seconds=0.05)
    with TestClient(create_app(settings)) as c:
        before = c.app.state.engine.ticks
        time.sleep(0.4)
        assert c.app.state.engine.ticks > before


def test_logs_are_json_with_context():
    record = logging.makeLogRecord({"msg": "scenario_injected", "node": "n1"})
    entry = json.loads(JsonFormatter().format(record))
    assert entry["msg"] == "scenario_injected"
    assert entry["node"] == "n1"
