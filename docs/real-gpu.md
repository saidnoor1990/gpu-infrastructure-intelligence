# One real GPU

The fleet in this project is simulated. This add-on reads a real NVIDIA GPU in your own PC and shows it in the same Grafana. It only reads.

Real metrics are named `gii_real_gpu_*` and carry `simulated="false"`, so they cannot be confused with the fleet.

```mermaid
flowchart LR
  GPU[Real GPU] --> SMI[nvidia-smi]
  SMI --> E[real_gpu_exporter.py<br/>on the PC, port 9600]
  E -- host.docker.internal --> P[(Prometheus<br/>in Docker)]
  P --> G[Grafana]
```

## Run it

1. Start the collector and leave it open:

   ```bash
   python3 scripts/real_gpu_exporter.py
   ```

2. Add `docker-compose.real-gpu.yml` to `COMPOSE_FILE` in `.env`:

   ```
   COMPOSE_PATH_SEPARATOR=,
   COMPOSE_FILE=docker-compose.yml,docker-compose.real-gpu.yml
   ```

3. Run `docker compose up -d --wait` and open the **Real GPU** dashboard.

On native Linux, start the collector with `--bind 172.17.0.1` or another address the container can reach.

## Before, during and after a heavy load

```bash
python3 scripts/real_gpu_load_test.py
```

<!-- load-test:start -->

Measured on a **NVIDIA GeForce RTX 4060 Laptop GPU** (driver 566.14) on 2026-12-30, once a second. The load is NVIDIA's nbody sample, repeated.

![Chart of power, temperature, use and speed before, during and after the load](evidence/real-gpu-load.svg)

| | Before | Under load | Peak | After |
|---|---|---|---|---|
| Power (W) | 11.2 | 47.3 | 76.5 | 11.1 |
| Temperature (°C) | 47 | 63.4 | 68 | 48.4 |
| Busy (%) | 0 | 84.9 | 100 | 0 |
| Speed (MHz) | 1854.3 | 1837 | 2280 | 1770 |

*Under load* averages the last 30 seconds of load. *After* averages the last 15 seconds recorded. Short dips are the gaps between two runs of the load.

**What it shows.** Power got to 90% of its rise in about 2 s and temperature in 2 s. Metal takes time to warm up and cool down, so temperature describes the last minute or so while power describes this moment.

The benchmark ran 9 times: 6243 GFLOP/s the first time and 6420 the last.

<!-- load-test:end -->

## Why not DCGM Exporter here?

DCGM is NVIDIA's tool for data center GPUs on Linux, and this is a laptop GPU on Windows. `nvidia-smi` comes with the driver and reports the basics. The real DCGM adapter is planned for Phase 4.

## What it taught us

The first PCIe rule said "fewer than 16 lanes is a fault". This card reports **8 lanes in use, 8 maximum**. It is healthy, and the rule would have called it broken. The rule now compares each GPU with its own maximum. See [the design decision](phase-2-guide.md#design-decision-expected-pcie-width).

Some fields read `N/A` here, such as ECC. The collector leaves those out. Writing 0 would claim "no errors" when the truth is "not measured".
