#!/usr/bin/env python3
"""Practice: inject one random fault without saying which. Reveal it with `gii.py status`."""

import random
import sys
import urllib.error

from gii import call, clear_all

try:
    clear_all()
    spec = random.choice(call("GET", "/api/v1/scenarios/catalog"))
    node = random.choice(call("GET", "/api/v1/fleet")["nodes"])
    body = {"scenario": spec["name"], "node": node["name"]}
    if spec["scope"] == "gpu":
        body["gpu"] = random.randrange(node["gpus"])
    call("POST", "/api/v1/scenarios", body)
except urllib.error.URLError as e:
    sys.exit(f"could not inject a fault: {e}")
print("One fault is active somewhere in the fleet. Give it 90 seconds, then find it.")
