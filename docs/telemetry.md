# Telemetry reference

## Sources

| Job | Stands in for | Names come from |
|---|---|---|
| `dcgm` | dcgm-exporter on each node | dcgm-exporter 4.10.0 |
| `node` | node_exporter InfiniBand collector (also covers RoCE) | node_exporter 1.13.1 |
| `bmc` | a Redfish poller | this project (`gii_`) |
| `inventory` | a source of truth such as NetBox | this project (`gii_`) |
| `simulator` | nothing real: injected-fault ground truth | this project (`gii_`) |

Redfish is a REST API and defines no Prometheus names, so these are ours:

| Metric | Redfish property |
|---|---|
| `gii_bmc_temperature_celsius` | `Thermal` → `Temperatures[].ReadingCelsius` |
| `gii_bmc_psu_healthy` | `PowerSupply` → `Status.Health` |
| `gii_firmware_info` | `UpdateService/FirmwareInventory/{id}` → `Version` |

## DCGM names changed in dcgm-exporter 4.9.0

Most tutorials and many running clusters still use the old names. Units changed too, so renaming a query without rescaling its threshold breaks it silently.

| Up to 4.8.4 | From 4.9.0 | Unit change |
|---|---|---|
| `DCGM_FI_DEV_GPU_TEMP` | `DCGM_FI_DEV_GPU_TEMP_CELSIUS` | none |
| `DCGM_FI_DEV_POWER_USAGE` | `DCGM_FI_DEV_BOARD_POWER_WATTS` | none |
| `DCGM_FI_DEV_SM_CLOCK` | `DCGM_FI_DEV_SM_CLOCK_HERTZ` | MHz → Hz |
| `DCGM_FI_DEV_GPU_UTIL` | `DCGM_FI_DEV_GPU_UTIL_RATIO` | 0–100 → 0–1 |
| `DCGM_FI_DEV_FB_USED` | `DCGM_FI_DEV_FB_USED_BYTES` | MiB → bytes |
| `DCGM_FI_DEV_XID_ERRORS` | `DCGM_FI_DEV_XID_ERROR` | none |

This project uses the new names. The real DCGM adapter will need to map the old ones.

Several fields used here, including throttle seconds, ECC, PCIe width, power limits and NVLink errors, are commented out in the exporter's default CSV. `CLOCKS_EVENT_REASONS` and `ROW_REMAP_PENDING` are not in it at all, although DCGM defines them. A real deployment needs a custom counters CSV.

## Clock event reasons

`DCGM_FI_DEV_CLOCKS_EVENT_REASONS` is a bitmask. Add the values that apply.

| Bit | Value | Meaning |
|---|---|---|
| 0x04 | 4 | Software power cap |
| 0x08 | 8 | Hardware slowdown |
| 0x20 | 32 | Software thermal slowdown |
| 0x40 | 64 | Hardware thermal slowdown |
| 0x80 | 128 | Hardware power brake |

## Where the simulator is simpler than reality

- One GPU model, shaped like an 8-GPU H100 SXM5 node. The 85 °C and 90 °C thresholds are assumptions; real ones depend on board and VBIOS.
- Temperature follows one 20-second curve. A [real RTX 4060](real-gpu.md) behaved differently: it jumped about 18 °C within 3 seconds, dropped about 12 °C within 3 seconds of the load ending, and then cooled slowly.
- A missing GPU simply stops reporting. On a real node XID 79 would usually be in the kernel log, which this project does not read yet.
- The last-XID gauge holds one value, as in DCGM. A real uncorrectable error often logs several XIDs, for example 48, 63 and 94.
- Faults do not spread. A real NVLink or RDMA fault would also slow the job on other nodes.
- NVLink counters are the ones NVIDIA lists for Hopper. Blackwell uses different recovery counters.
- NVSwitch and fabric health are not simulated yet.
- PSU loss is modelled as triggering a power brake. Whether that happens on real hardware depends on platform design and redundancy.

## Official references

- [dcgm-exporter default counters, 4.10.0](https://github.com/NVIDIA/dcgm-exporter/blob/4.10.0/etc/default-counters.csv)
- [DCGM field identifiers](https://docs.nvidia.com/datacenter/dcgm/latest/reference/field-identifiers.html)
- [NVIDIA XID catalog](https://docs.nvidia.com/deploy/xid-errors/analyzing-xid-catalog.html)
- [NVML clock event reasons](https://docs.nvidia.com/deploy/nvml-api/group__nvmlClocksEventReasons.html)
- [node_exporter InfiniBand collector](https://github.com/prometheus/node_exporter/blob/v1.13.1/collector/infiniband_linux.go)
