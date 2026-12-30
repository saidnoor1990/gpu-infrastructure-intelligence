# Phase 1 guide

## How telemetry moves

1. Every second the **engine** advances the fleet: load, heat, clocks, counters.
2. Prometheus asks `/sd/dcgm`, `/sd/node` and `/sd/bmc` **which targets exist**. It gets one per node, so each node has its own `up` series, as with real exporters.
3. Every 5 seconds it **scrapes** each target. It pulls, so a silent node is visible as `up == 0`.
4. It evaluates **alert rules** on the stored samples. `for: 10s` means the condition must hold that long before firing.
5. **Grafana** stores no metrics. Each panel sends a PromQL query to Prometheus.

## Why these tools

| Tool | Reason |
|---|---|
| Prometheus | dcgm-exporter and node_exporter already speak its format |
| Grafana | Dashboards as files, reviewed in Git like code |
| FastAPI | Validates requests from type hints and documents the API at `/docs` |
| Compose | One command gives everyone the same stack. Kubernetes comes later |

## Lab: hot GPU or capped GPU?

Both slow a GPU down. Telling them apart is the point.

```bash
python3 scripts/gii.py inject thermal_throttle sim-gpu-01 --gpu 3
python3 scripts/gii.py inject power_cap sim-gpu-02 --gpu 1
```

Wait a minute, then run these in Prometheus:

```promql
DCGM_FI_DEV_SM_CLOCK_HERTZ / DCGM_FI_DEV_SM_MAX_CLOCK_HERTZ < 0.95
DCGM_FI_DEV_GPU_TEMP_CELSIUS{node="sim-gpu-01"}
DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS < 700
```

| Evidence | Thermal | Power cap |
|---|---|---|
| SM clock | low | low |
| Temperature | far above its neighbours | *below* its neighbours |
| Event reason bits | 32, maybe 64 and 8 | 4 |
| Enforced limit | normal | lowered |

The evidence shows the GPU is thermally throttled. It does **not** show why. Seven cool neighbours in the same chassis make room temperature unlikely, but a bad thermal interface and a blocked heatsink look the same from here. That is an observation, a hypothesis and a next step, not a confirmed cause.

On a real node the read-only equivalents are:

```bash
nvidia-smi -q -d TEMPERATURE,POWER,CLOCK,PERFORMANCE -i 3   # limits, thresholds, active reasons
nvidia-smi --query-gpu=index,temperature.gpu,power.draw,clocks.sm --format=csv
```

## Lab: did the fix work?

```bash
python3 scripts/gii.py clear all
python3 scripts/gii.py inject ecc_uncorrectable sim-gpu-06 --gpu 2
python3 scripts/gii.py clear all
```

The fault is gone, yet `GPURowRemapPending` keeps firing. The memory row is only swapped out when the GPU resets.

```bash
python3 scripts/gii.py reset-gpu sim-gpu-06 2   # simulator only
```

A fix is validated when **the original signal is gone**, **no new one appeared**, and **it stays that way under load**. An alert that went quiet proves only the first.

A real `nvidia-smi --gpu-reset` kills work on that GPU, and on NVSwitch systems it can involve the others. Drain the node first and follow the vendor procedure.

## Commands

| Command | What it does |
|---|---|
| `docker compose up -d --build --wait` | `-d` background, `--build` rebuild the simulator, `--wait` return only once healthchecks pass |
| `docker compose ps` | Container state and health |
| `docker compose logs -f telemetry-simulator` | Follow JSON logs |
| `promtool check config` | Catch config mistakes before a reload |
| `promtool test rules` | Run alert rules against made-up series |
| `docker kill -s HUP gii-prometheus-1` | Reload Prometheus config without a restart |

## Interview questions

**Why alert on throttle seconds rather than temperature?** Temperature is a possible cause, throttling is the impact. A counter also records throttling that starts and stops between two scrapes, which a gauge misses.

**How do you detect a missing GPU?** Its series vanish, so there is no value to alert on. Compare the count with inventory. Handle a dead exporter separately, or one crashed exporter becomes eight false GPU failures.

**`rate()` or `increase()`?** Same calculation: `rate` is per second, `increase` is over the window. Both handle counter resets, so a GPU reset that zeroes ECC counts is not seen as an error.

**How do you test a bitmask in PromQL?** There is no bitwise AND. `floor(x / 128) % 2 == 1` isolates bit 0x80.

**Correctable or uncorrectable ECC?** Correctable errors were fixed by hardware, so the rate matters. An uncorrectable error means data was lost: work is affected and the GPU may need a reset to finish a row remap.

**Why check PCIe width but not generation?** An idle GPU can drop link generation to save power. Lost lanes are not normal power saving.

**How do you know your alerts work?** Inject known faults and need an exact match. Then break a rule and confirm the check fails.

**What would change at 10,000 GPUs?** Longer scrape intervals, sharded or per-cluster Prometheus, recording rules for fleet views, and long-term storage such as Thanos or Mimir. Series count drives cost: this lab holds about 6,000.
