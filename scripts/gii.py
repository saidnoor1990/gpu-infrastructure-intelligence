#!/usr/bin/env python3
"""Command line for the simulator's fault API. Standard library only."""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def load_env() -> dict[str, str]:
    path = Path(__file__).parents[1] / ".env"
    lines = path.read_text().splitlines() if path.exists() else []
    pairs = (line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    return {**dict(pairs), **os.environ}


ENV = load_env()
BASE = f"http://127.0.0.1:{ENV.get('GII_SIMULATOR_PORT', '9500')}"


def call(method: str, path: str, body: dict | None = None):
    request = urllib.request.Request(  # noqa: S310 - fixed http://127.0.0.1 base
        BASE + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {ENV.get('GII_CONTROL_TOKEN', '')}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        raw = response.read()
        return json.loads(raw) if raw else None


def clear_all() -> int:
    active = call("GET", "/api/v1/scenarios")
    for s in active:
        call("DELETE", f"/api/v1/scenarios/{s['id']}")
    return len(active)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("catalog", help="list faults you can inject")
    sub.add_parser("status", help="list active faults")
    p = sub.add_parser("inject", help="start a fault")
    p.add_argument("scenario")
    p.add_argument("node")
    p.add_argument("--gpu", type=int)
    p.add_argument("--intensity", type=float, help="0.1 to 1.0")
    p.add_argument("--duration", type=float, help="seconds until it clears itself")
    p = sub.add_parser("clear", help="stop one fault, or all of them")
    p.add_argument("id", help="scenario id, or 'all'")
    p = sub.add_parser("reset-gpu", help="simulated GPU reset (simulator state only)")
    p.add_argument("node")
    p.add_argument("gpu", type=int)
    a = parser.parse_args()

    if a.cmd == "catalog":
        for s in call("GET", "/api/v1/scenarios/catalog"):
            print(f"{s['name']}  [{s['scope']}]\n    fault:  {s['injected_fault']}"
                  f"\n    expect: {s['observable']}")
    elif a.cmd == "status":
        active = call("GET", "/api/v1/scenarios")
        for s in active:
            gpu = "" if s["gpu"] is None else f" gpu={s['gpu']}"
            print(f"{s['id']}  {s['name']}  {s['node']}{gpu}")
        print(f"{len(active)} active")
    elif a.cmd == "inject":
        body = {"scenario": a.scenario, "node": a.node, "gpu": a.gpu,
                "intensity": a.intensity, "duration_seconds": a.duration}
        s = call("POST", "/api/v1/scenarios", {k: v for k, v in body.items() if v is not None})
        print(f"injected {s['name']} on {s['node']}, id {s['id']}")
    elif a.cmd == "clear":
        if a.id == "all":
            print(f"cleared {clear_all()}")
        else:
            call("DELETE", f"/api/v1/scenarios/{a.id}")
            print("cleared")
    else:
        call("POST", f"/api/v1/nodes/{a.node}/gpus/{a.gpu}/simulated-reset")
        print("simulated reset done")


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read().decode()}")
    except urllib.error.URLError as e:
        sys.exit(f"cannot reach the simulator at {BASE}: {e.reason}")
