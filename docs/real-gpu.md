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

Measured: **NVIDIA GeForce RTX 4060 Laptop GPU** (driver 566.14) on 2026-12-30, once a second. The load is NVIDIA's nbody sample, repeated.

![Chart of power, temperature, use and speed before, during and after the load](evidence/real-gpu-load.svg)

| | Before | Under load | Peak | After |
|---|---|---|---|---|
| Power (W) | 11.2 | 52.8 | 76.5 | 11.1 |
| Temperature (°C) | 47 | 64.5 | 68 | 48.4 |
| Busy (%) | 0 | 100 | 100 | 0 |
| Speed (MHz) | 1854.3 | 1892 | 2280 | 1770 |

*Under load* counts only readings at 99% busy or more, which leaves out the short gaps between two runs. *After* is the last 15 seconds.

### What this recording shows

- **Temperature when the load starts and stops.** It went from 47 °C to 65 °C within 3 seconds of the load starting. When the load stopped, it dropped from 65.4 °C to 53 °C within 3 seconds, and ended the recording at 48.1 °C.
- **It slowed a little as the load went on.** Between the first and last third of the busy time, speed fell from 1941.7 to 1840 MHz (-5.2%) and power from 53.9 to 51.6 W, while temperature averaged 63.7 and then 64.8 °C.
- **Performance.** 9 benchmark runs, best 6867 GFLOP/s, last 6420 (-6.5%).
- **Not known:** why it slowed. This recording did not include the reason the driver gives.

<!-- load-test:end -->

## Why not DCGM Exporter here?

DCGM is NVIDIA's tool for data center GPUs on Linux, and this is a laptop GPU on Windows. `nvidia-smi` comes with the driver and reports the basics. The real DCGM adapter is planned for Phase 4.

## What it taught us

The first PCIe rule said "fewer than 16 lanes is a fault". This card reports **8 lanes in use, 8 maximum**. It is healthy, and the rule would have called it broken. The rule now compares each GPU with its own maximum. See [the design decision](phase-2-guide.md#design-decision-expected-pcie-width).

Some fields read `N/A` here, such as ECC. The collector leaves those out. Writing 0 would claim "no errors" when the truth is "not measured".
