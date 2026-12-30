# GPU Infrastructure Intelligence

Monitoring and diagnostics for GPU fleets. It simulates 16 nodes and 128 GPUs with 11 injectable faults, watches them with Prometheus and Grafana, and explains what it finds with evidence. A real Kubernetes lab runs alongside it.

> **All GPU fleet telemetry here is simulated.** Every hardware series carries `simulated="true"`, and nothing here can reach or change real hardware.

![Fleet Map dashboard: two GPUs in red among healthy ones, with firing alerts counted per customer](docs/images/fleet-map.png)

*Fleet Map with two injected faults: an overheating GPU on `sim-gpu-03` and correctable memory errors on `sim-gpu-08`. Each red cell counts the alerts firing on that GPU. The list scrolls, so 14 of the 16 servers are visible. Customer names are made up.*

## Tested against a real GPU

The fleet is simulated, so the project was also pointed at a real card: an RTX 4060 Laptop GPU, measured before, during and after a heavy load.

![Real RTX 4060: power, temperature, use and speed before, during and after a load](docs/evidence/real-gpu-load.svg)

It proved two assumptions wrong. A PCIe rule would have called this healthy card broken, and a written explanation of how temperature behaves did not match the readings. Both were corrected. [Results and details](docs/real-gpu.md).

## What it does

You inject a fault, such as a GPU with failing cooling. The simulator changes the *cause*, and the symptoms follow from a small physical model: temperature climbs, throttle bits set, clocks fall, power drops. Prometheus scrapes the result and alerts on it.

```mermaid
flowchart LR
  CLI[scripts/gii.py] -- "inject / clear (token)" --> SIM
  subgraph SIM[telemetry-simulator]
    E[Fleet engine<br/>1 s tick] --> X[Exposition]
  end
  X -- "dcgm · node · bmc<br/>one target per node" --> P[(Prometheus)]
  X -- "inventory: what should exist" --> P
  SIM -. "HTTP service discovery" .-> P
  R[Alert rules] --> P
  P --> G[Grafana]
```

## Quick start

Needs Docker with Compose, Python 3.12+, and `make`.

```bash
make up        # create .env with random secrets, build, start, wait until healthy
make validate  # inject all 11 faults, check the exact alerts, check recovery
```

On Windows without `make`, run the same steps in PowerShell:

```powershell
python3 scripts/setup_env.py
docker compose up -d --build --wait
python3 scripts/validate_phase1.py
```

Then open Grafana at <http://localhost:3000> (user `admin`, password in `.env`) or Prometheus at <http://localhost:9090>.

```bash
python3 scripts/gii.py catalog
python3 scripts/gii.py inject thermal_throttle sim-gpu-01 --gpu 3
python3 scripts/gii.py clear all
python3 scripts/blind_fault.py   # random hidden fault to diagnose
```

The [Phase 1 guide](docs/phase-1-guide.md) walks through this step by step.

## See the whole fleet

In Grafana, open **Fleet Map** for all 128 GPUs, one row per server, grouped by simulated customer. Change the customers in `.env` with `GII_CUSTOMERS=Name:nodes:subnet,Name:nodes:subnet`. The names are invented and do not refer to real companies.

## Real Kubernetes lab

![Grafana dashboard of the lab cluster: 16 of 16 pretend GPUs in use and one pod waiting](docs/images/kubernetes-cluster.png)

The [Kubernetes lab](docs/kubernetes-lab.md) runs a real three-node cluster with pretend GPUs and shows it in the same Grafana. The cluster is real; only its GPU count is made up.

## See the evidence

All 11 faults were injected and recorded: [charts, numbers and how to tell each one apart](docs/fault-guide.md).

![A GPU overheats, passes 85 °C and slows down while its neighbours stay normal](docs/evidence/thermal_throttle.png)

The [troubleshooting log](docs/troubleshooting-log.md) covers the real problems hit along the way, including one that is still open.

## Engineering choices worth a look

- **No invented metric names.** [A contract file](contracts/upstream-metrics.json) is generated from NVIDIA and node_exporter source, and a test fails if the simulator emits a name or type that does not exist upstream. Metrics this project defines start with `gii_`.
- **Validation that can fail.** `make validate` needs the set of firing alerts to equal the expected set. A false alarm fails the run just like a missed fault.
- **"Unknown" is not "broken".** A dead exporter raises `TelemetryTargetDown`, never `GPUMissing`.
- **Ground truth is kept apart.** The simulator publishes which faults are active in a separate job, so the Phase 2 diagnostic engine can be scored without reading the answers.
- **Safe defaults.** Ports bind to localhost, containers drop all capabilities, and fault injection is off unless a token is set.

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Simulator, Prometheus, alert rules, Grafana | Validated 2026-12-30. See [record](docs/validation.md) |
| 2 | Python diagnostic engine and REST API | In progress: 4 of 11 rules ([guide](docs/phase-2-guide.md)) |
| 3 | React operations dashboard, Alertmanager | Not started |
| 4 | Adapters for real DCGM, Redfish and RDMA telemetry | Not started |
| 5 | Kubernetes, NetBox inventory, Ansible | [Kubernetes lab](docs/kubernetes-lab.md) working. [NetBox](docs/netbox.md) in progress: servers, optics, cabling and comparison. Ansible not started |

## Development

```bash
make dev lint test   # Python environment, linting, types, tests
make rules           # Prometheus config check and rule unit tests
```

Docs: **[fault guide with recorded evidence](docs/fault-guide.md)** · **[troubleshooting log](docs/troubleshooting-log.md)** · [telemetry reference and simulator limits](docs/telemetry.md) · [validation record](docs/validation.md) · [Phase 1 guide](docs/phase-1-guide.md)

Not affiliated with NVIDIA. MIT licensed.
