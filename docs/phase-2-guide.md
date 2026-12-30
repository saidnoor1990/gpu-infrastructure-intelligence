# Phase 2 guide: the diagnostic engine

An alert says *something crossed a line*. The engine says what was measured, what was ruled out, what might be behind it, and what is still unknown.

```bash
python3 scripts/gii.py inject ecc_correctable sim-gpu-05 --gpu 3
python3 scripts/diagnose.py
```

## How one diagnosis works

```mermaid
flowchart LR
  A[Any counter climbing?] --> B[Worse signals?<br/>uncorrectable, failed remap]
  B --> C[Jobs slowed?]
  C --> D[One GPU or<br/>the whole node?]
  D --> E[Finding]
```

| File | Job |
|---|---|
| `prometheus.py` | Sends queries. Refuses to read the simulator's ground truth |
| `rules/ecc_correctable.py` | The reasoning for one fault type |
| `rules/gpu_missing.py` | Fewer GPUs than inventory expects |
| `rules/pcie_link.py` | PCIe link narrower than x16 |
| `engine.py` | Runs all rules and records what could not be checked |
| `models.py` | Keeps measured evidence and possible causes in separate fields |
| `report.py` | Prints the result |

## Rules the design enforces

- **Rate, not total.** `increase(...[2m])` finds errors from the last two minutes. Old totals are ignored.
- **No data is not good news.** A failed query or dead exporter lands under `COULD NOT CHECK`.
- **Causes stay hypotheses.** Each one must say how to test it.
- **Read-only.** The engine prints commands and never runs them. Disruptive ones are marked.

After a fault stops, the finding can stay for up to two minutes, until the window has passed.

## Design decision: missing or unknown?

| What we see | What the engine says |
|---|---|
| Exporter answers, 7 of 8 GPUs | `CRITICAL`: 1 of 8 GPUs not reporting |
| Exporter answers, 0 of 8 GPUs | `CRITICAL`: 8 of 8, look for a shared cause |
| Exporter does not answer | `COULD NOT CHECK`: GPU state unknown |

A lost GPU is identified by UUID, because index numbers can shift after a reboot.

## Design decision: expected PCIe width

The PCIe rule compares each link with a fixed value, 16 lanes, not with other GPUs of the same model.

| | Fixed x16 (chosen) | Compare with peers |
|---|---|---|
| Every GPU degraded at once | caught | missed |
| Hardware that uses x8 on purpose | false alarm until configured | no alarm |

The Prometheus alert `GPUPCIeWidthDegraded` uses the peer comparison, so the two cover each other's gap.

## Why customer is a label from service discovery

Prometheus attaches `customer` to every series when it discovers a node, the way an inventory such as NetBox would supply it. Queries, alerts and findings can then all be split by customer without each exporter knowing who rents the server.

Addresses are handled differently. They sit on one info series per node, `gii_inventory_node_info`, and are joined in when needed:

```promql
DCGM_FI_DEV_GPU_TEMP_CELSIUS * on (node) group_left (ip, subnet) gii_inventory_node_info
```

| Network | Range | Used for |
|---|---|---|
| Customer | one subnet each, 10.20.1.0/24 onward | Server traffic |
| Spare | 10.20.0.0/24 | Servers without a customer |
| BMC | 10.10.0.0/24 | Out-of-band management, never shared with customers |

Servers start at .11, leaving .1 to .10 for the gateway and network services. These are inventory records only: nothing answers on them.

Grouping is not access control. Everyone who can open this Grafana sees every customer. Real tenant isolation needs separate access rules.

## Exit codes

`0` nothing found, `1` findings, `2` something could not be checked.

## References

- [NVIDIA XID catalog](https://docs.nvidia.com/deploy/xid-errors/analyzing-xid-catalog.html)
- [NVIDIA RMA policy for memory errors](https://docs.nvidia.com/deploy/a100-gpu-mem-error-mgmt/rma-policy-thresholds-for-row-remapping.html)
