#!/usr/bin/env python3
"""Run NetBox as the record of which servers should exist. Standard library only.

  setup   add NetBox to .env with random passwords (never changes a value already there)
  seed    copy the simulated servers into NetBox (creates what is missing, changes nothing else)
  audit   compare NetBox with what is really reporting (read-only)

Exit codes for audit: 0 they agree, 1 differences, 2 something could not be compared.
"""

import argparse
import json
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "diagnostic-engine" / "src"))

import gii  # noqa: E402
from gii_diagnostics.inventory import Server, compare  # noqa: E402
from gii_diagnostics.prometheus import Prometheus, QueryError  # noqa: E402

COMPOSE = "docker-compose.netbox.yml"
SECRETS = {
    "NETBOX_DB_PASSWORD": lambda: secrets.token_urlsafe(24),
    "NETBOX_VALKEY_PASSWORD": lambda: secrets.token_urlsafe(24),
    "NETBOX_SECRET_KEY": lambda: secrets.token_urlsafe(48),
    "NETBOX_TOKEN_PEPPER": lambda: secrets.token_urlsafe(48),
    "NETBOX_ADMIN_PASSWORD": lambda: secrets.token_urlsafe(18),
    # NetBox v2 tokens: a public 12-character key and a secret 40-character part.
    "NETBOX_API_KEY": lambda: secrets.token_hex(6),
    "NETBOX_API_TOKEN": lambda: secrets.token_hex(20),
}
TAG = "simulated"
RACK_UNITS, SERVER_UNITS, PER_RACK = 42, 8, 4
# The simulator's RDMA ports run at 400 Gb/s. DR4 is a standard 400G optic for single-mode fiber.
PORT_TYPE, OPTIC = "400gbase-x-osfp", "Simulated 400G DR4 optic"


def setup() -> None:
    path = ROOT / ".env"
    if not path.exists():
        sys.exit("No .env yet. Run: python3 scripts/setup_env.py")
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    have = {line.split("=", 1)[0].strip(): i for i, line in enumerate(lines) if "=" in line}
    added = [name for name in SECRETS if name not in have]
    lines += [f"{name}={SECRETS[name]()}" for name in added]

    # Add the NetBox file to whatever add-ons are already switched on.
    if "COMPOSE_FILE" in have:
        i = have["COMPOSE_FILE"]
        separator = ","
        if "COMPOSE_PATH_SEPARATOR" in have:
            separator = lines[have["COMPOSE_PATH_SEPARATOR"]].split("=", 1)[1].strip() or ","
        elif len(lines[i].split("=", 1)[1].split(",")) == 1:
            lines.append("COMPOSE_PATH_SEPARATOR=,")
        if COMPOSE not in lines[i]:
            lines[i] = f"{lines[i].rstrip()}{separator}{COMPOSE}"
            added.append("COMPOSE_FILE (NetBox added)")
    else:
        lines += ["COMPOSE_PATH_SEPARATOR=,", f"COMPOSE_FILE=docker-compose.yml,{COMPOSE}"]
        added.append("COMPOSE_FILE")
    if not added:
        print(".env already has everything NetBox needs; left unchanged")
        return
    # Keep the owner-only permissions: write into the existing file.
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("Added to .env (values not shown):", *added, sep="\n  ")


class NetBoxError(Exception):
    pass


class NetBox:
    def __init__(self) -> None:
        env = gii.ENV
        if not env.get("NETBOX_API_TOKEN"):
            raise NetBoxError("NetBox is not set up. Run: python3 scripts/netbox.py setup")
        self.url = f"http://127.0.0.1:{env.get('NETBOX_PORT', '8000')}"
        self.token = f"nbt_{env['NETBOX_API_KEY']}.{env['NETBOX_API_TOKEN']}"
        self.created = 0

    def call(self, method: str, path: str, body: dict | list | None = None):
        request = urllib.request.Request(  # noqa: S310 - fixed http://127.0.0.1 base
            path if path.startswith("http") else f"{self.url}/api/{path}",
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                return json.loads(response.read() or b"null")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:500]
            raise NetBoxError(f"NetBox refused {method} {path}: HTTP {e.code}\n{detail}") from e
        except OSError as e:
            raise NetBoxError(
                f"NetBox did not answer at {self.url}: {e}\nIs it running? docker compose ps"
            ) from e

    def all(self, path: str, **filters) -> list[dict]:
        """Every page of a list. Reading only the first page would hide servers."""
        rows: list[dict] = []
        offset = 0
        while True:
            query = urllib.parse.urlencode({**filters, "limit": 100, "offset": offset})
            page = self.call("GET", f"{path}?{query}")
            rows += page["results"]
            offset += len(page["results"])
            if not page["next"] or not page["results"]:
                return rows

    def ensure(self, path: str, find: dict, body: dict) -> dict:
        """Return the object, creating it only if it is not there. Never edits an existing one."""
        found = self.all(path, **find)
        if found:
            return found[0]
        self.created += 1
        return self.call("POST", path, {**find, **body})

    def ensure_many(self, path: str, rows: dict, existing: dict) -> dict:
        """Create the missing rows in batches. One request per record would take minutes."""
        missing = [key for key in rows if key not in existing]
        result = dict(existing)
        for start in range(0, len(missing), 50):
            batch = missing[start : start + 50]
            made = self.call("POST", path, [rows[key] for key in batch])
            result.update(zip(batch, made, strict=True))
        self.created += len(missing)
        return result


def slug(text: str) -> str:
    return "-".join("".join(c if c.isalnum() else " " for c in text.lower()).split())


def seed() -> None:
    try:
        nodes = gii.call("GET", "/api/v1/fleet")["nodes"]
    except (OSError, urllib.error.URLError) as e:
        sys.exit(f"The simulator did not answer: {e}")
    nb = NetBox()
    nb.ensure("extras/tags/", {"slug": TAG}, {"name": "Simulated", "color": "ff9800"})
    tag = {"tags": [{"slug": TAG}]}
    nb.ensure(
        "extras/custom-fields/",
        {"name": "expected_gpus"},
        {
            "label": "Expected GPUs",
            "type": "integer",
            "object_types": ["dcim.device"],
            "description": "How many GPUs this server should have",
        },
    )
    site = nb.ensure("dcim/sites/", {"slug": "simulated-lab"}, {"name": "Simulated Lab", **tag})
    maker = nb.ensure("dcim/manufacturers/", {"slug": TAG}, {"name": "Simulated"})
    kind = nb.ensure(
        "dcim/device-types/",
        {"slug": "simulated-gpu-server"},
        {
            "manufacturer": maker["id"],
            "model": "Simulated GPU server",
            "u_height": SERVER_UNITS,
            **tag,
        },
    )
    role = nb.ensure("dcim/device-roles/", {"slug": "gpu-server"}, {"name": "GPU server"})
    bmc_net = "10.10.0.0/24"
    nb.ensure("ipam/prefixes/", {"prefix": bmc_net}, {"description": "BMC network", **tag})

    servers, racks = [], []
    for index, node in enumerate(nodes):
        tenant = None
        if node["customer"] and node["customer"] != "Unassigned":
            tenant = nb.ensure(
                "tenancy/tenants/", {"slug": slug(node["customer"])}, {"name": node["customer"]}
            )["id"]
        nb.ensure(
            "ipam/prefixes/",
            {"prefix": node["subnet"]},
            {"tenant": tenant, "description": "Customer network", **tag},
        )
        rack = nb.ensure(
            "dcim/racks/",
            {"name": f"R{index // PER_RACK + 1:02d}", "site_id": site["id"]},
            {"site": site["id"], "u_height": RACK_UNITS, **tag},
        )
        device = nb.ensure(
            "dcim/devices/",
            {"name": node["name"]},
            {
                "device_type": kind["id"],
                "role": role["id"],
                "site": site["id"],
                "tenant": tenant,
                "rack": rack["id"],
                "position": 1 + (index % PER_RACK) * (SERVER_UNITS + 2),
                "face": "front",
                "status": "active",
                "custom_fields": {"expected_gpus": node["gpus"]},
                **tag,
            },
        )
        servers.append(device)
        if rack not in racks:
            racks.append(rack)
        # An address belongs to an interface. The device then points at its main addresses.
        for name, address, pointer in (
            ("eth0", f"{node['ip']}/{node['subnet'].split('/')[1]}", "primary_ip4"),
            ("bmc", f"{node['bmc_ip']}/{bmc_net.split('/')[1]}", "oob_ip"),
        ):
            port = nb.ensure(
                "dcim/interfaces/",
                {"name": name, "device_id": device["id"]},
                {"device": device["id"], "type": "other", "mgmt_only": name == "bmc"},
            )
            ip = nb.ensure(
                "ipam/ip-addresses/",
                {"address": address},
                {
                    "assigned_object_type": "dcim.interface",
                    "assigned_object_id": port["id"],
                    "tenant": tenant if name == "eth0" else None,
                    **tag,
                },
            )
            if device[pointer] is None:
                nb.call("PATCH", f"dcim/devices/{device['id']}/", {pointer: ip["id"]})
    seed_network(nb, servers, racks, site, maker, nodes[0]["gpus"], tag)
    print(f"{len(nodes)} servers in NetBox, {nb.created} records created")
    print(f"Look at them: {nb.url}/dcim/rack-elevations/")


def by_port(rows: list[dict]) -> dict[tuple[int, str], dict]:
    return {(row["device"]["id"], row["name"]): row for row in rows}


def seed_network(nb, servers, racks, site, maker, rails: int, tag: dict) -> None:
    """One leaf switch per rail: port N of every server goes to the same switch.

    GPUs with the same number then reach each other through a single switch.
    """
    role = nb.ensure("dcim/device-roles/", {"slug": "leaf-switch"}, {"name": "Leaf switch"})
    kind = nb.ensure(
        "dcim/device-types/",
        {"slug": "simulated-leaf-switch"},
        {"manufacturer": maker["id"], "model": "Simulated leaf switch", "u_height": 1, **tag},
    )
    optic = nb.ensure("dcim/module-types/", {"model": OPTIC}, {"manufacturer": maker["id"], **tag})
    leaves = []
    for rail in range(rails):
        rack, depth = racks[rail % len(racks)], rail // len(racks)
        # Units 39 to 42 are free above the servers. With few racks, leave the rest unplaced.
        place = {"rack": rack["id"]}
        if depth < 4:
            place |= {"position": RACK_UNITS - depth, "face": "front"}
        leaves.append(
            nb.ensure(
                "dcim/devices/",
                {"name": f"leaf-{rail + 1}"},
                {
                    "device_type": kind["id"],
                    "role": role["id"],
                    "site": site["id"],
                    "status": "active",
                    "description": f"Rail {rail}: port mlx5_{rail} of every server",
                    **place,
                    **tag,
                },
            )
        )

    # Every link has two ends: (device, port name).
    links = [
        ((server, f"mlx5_{rail}"), (leaf, f"Ethernet{number}"))
        for number, server in enumerate(servers, 1)
        for rail, leaf in enumerate(leaves)
    ]
    ends = {(device["id"], name): device["name"] for link in links for device, name in link}
    ports = nb.ensure_many(
        "dcim/interfaces/",
        {key: {"device": key[0], "name": key[1], "type": PORT_TYPE, **tag} for key in ends},
        by_port(nb.all("dcim/interfaces/")),
    )
    # A port has a slot, and the optic is a separate part in that slot with its own serial number.
    bays = nb.ensure_many(
        "dcim/module-bays/",
        {key: {"device": key[0], "name": key[1], **tag} for key in ends},
        by_port(nb.all("dcim/module-bays/")),
    )
    nb.ensure_many(
        "dcim/modules/",
        {
            bays[key]["id"]: {
                "device": key[0],
                "module_bay": bays[key]["id"],
                "module_type": optic["id"],
                "status": "active",
                "serial": f"SIM-{device}-{key[1]}",
                **tag,
            }
            for key, device in ends.items()
        },
        {m["module_bay"]["id"]: m for m in nb.all("dcim/modules/")},
    )
    cables = {}
    for (server, port), (leaf, socket) in links:
        a, b = ports[server["id"], port], ports[leaf["id"], socket]
        if a.get("cable") or b.get("cable"):
            continue  # already cabled, perhaps differently by hand
        cables[a["id"]] = {
            "a_terminations": [{"object_type": "dcim.interface", "object_id": a["id"]}],
            "b_terminations": [{"object_type": "dcim.interface", "object_id": b["id"]}],
            "type": "smf",
            "status": "connected",
            "label": f"{server['name']}:{port}",
            **tag,
        }
    nb.ensure_many("dcim/cables/", cables, {})


def recorded_ports(nb: NetBox) -> dict[str, dict[str, str]]:
    """Per device: each fast port and what NetBox says is at the other end."""
    found: dict[str, dict[str, str]] = {}
    for port in nb.all("dcim/interfaces/", type=PORT_TYPE):
        peers = port["link_peers"] or []
        to = f"{peers[0]['device']['name']} {peers[0]['name']}" if peers else "not cabled"
        found.setdefault(port["device"]["name"], {})[port["name"]] = to
    return found


def audit() -> int:
    nb = NetBox()
    cabling = recorded_ports(nb)
    recorded = {
        d["name"]: Server(
            d["name"],
            d["tenant"]["name"] if d["tenant"] else "Unassigned",
            d["primary_ip4"]["address"].split("/")[0] if d["primary_ip4"] else None,
            d["custom_fields"].get("expected_gpus"),
            d["status"]["value"],
            cabling.get(d["name"]),
        )
        for d in nb.all("dcim/devices/")
        if d["role"]["slug"] == "gpu-server"
    }
    prom = Prometheus(f"http://127.0.0.1:{gii.ENV.get('PROMETHEUS_PORT', '9090')}")
    try:
        up = prom.query('up{job="dcgm"}')
        info = {s.labels["node"]: s.labels for s in prom.query("gii_inventory_node_info")}
        states = prom.query("node_infiniband_state_id")
        counts = prom.query("count by (node) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)")
    except QueryError as e:
        print(f"Cannot compare: Prometheus did not answer\n{e}", file=sys.stderr)
        return 2
    gpus = {s.labels["node"]: int(s.value) for s in counts}
    links: dict[str, dict[str, str]] = {}
    for s in states:
        # 4 is "active" in the InfiniBand port states that node_exporter reports.
        state = "up" if s.value == 4 else "down"
        links.setdefault(s.labels["node"], {})[s.labels["device"]] = state
    monitored = {
        s.labels["node"]: Server(
            s.labels["node"],
            s.labels.get("customer"),
            info.get(s.labels["node"], {}).get("ip"),
            gpus.get(s.labels["node"]),
            ports=links.get(s.labels["node"]),
        )
        for s in up
    }
    if not recorded or not monitored:
        side = (
            "NetBox has no GPU servers. Run seed first."
            if not recorded
            else "Prometheus has no targets"
        )
        print(f"Cannot compare: {side}", file=sys.stderr)
        return 2
    silent = {s.labels["node"] for s in up if s.value == 0}
    differences, unknown = compare(recorded, monitored, silent)
    print(f"Compared {len(recorded)} servers in NetBox with {len(monitored)} in monitoring")
    if differences:
        print(f"\n{'SERVER':<14}{'WHAT':<12}{'NETBOX SAYS':<22}MONITORING SAYS")
        for d in differences:
            print(f"{d.server:<14}{d.what:<12}{d.inventory:<22}{d.monitoring}")
        bad = [d for d in differences if d.monitoring in ("down", "not reporting")]
        if bad:
            serials = {
                (m["device"]["name"], m["module_bay"]["name"]): m["serial"]
                for m in nb.all("dcim/modules/")
            }
            print("\nPARTS ON EACH LINK THAT IS NOT UP")
            for d in bad:
                far = tuple(d.inventory.split(" ", 1))
                print(f"  {d.server} {d.what}  optic {serials.get((d.server, d.what), 'unknown')}")
                print("    fiber between them")
                print(f"  {d.inventory}  optic {serials.get(far, 'unknown')}")
        print("\nThis shows where the two disagree, not which one is right.")
    elif not unknown:
        print("They agree.")
    if unknown:
        print("\nCOULD NOT COMPARE", *unknown, sep="\n  ? ")
    return 2 if unknown else 1 if differences else 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("cmd", choices=["setup", "seed", "audit"])
    try:
        return {"setup": setup, "seed": seed, "audit": audit}[parser.parse_args().cmd]() or 0
    except NetBoxError as e:
        print(e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
