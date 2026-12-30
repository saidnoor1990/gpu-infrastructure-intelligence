# NetBox: what should exist

Monitoring shows what is reporting **now**. It cannot show a server that never reported. NetBox is the other half: a record of which servers *should* exist, where they are, who uses them and how many GPUs they have.

> The NetBox here is real. The servers in it are simulated, tagged `Simulated`, and every page says so.

```mermaid
flowchart LR
  SIM[telemetry-simulator] -- "seed, once" --> NB[(NetBox<br/>should exist)]
  SIM --> P[(Prometheus<br/>is reporting)]
  NB --> A{audit}
  P --> A
  A --> R[Differences]
```

## Start it

It needs Docker and about 5 minutes the first time, because NetBox creates its whole database.

```bash
python3 scripts/netbox.py setup     # adds random passwords and the add-on to .env
docker compose up -d --wait         # starts NetBox, its database and its cache
python3 scripts/netbox.py seed      # copies the simulated servers in
python3 scripts/netbox.py audit     # compares NetBox with Prometheus
```

Open <http://127.0.0.1:8000>. The user is `admin` and the password is `NETBOX_ADMIN_PASSWORD` in `.env`.

## What is recorded

| In NetBox | In this project |
|---|---|
| Site, racks | One lab, four 42U racks with four servers each |
| Device | One server, 8U high |
| Tenant | Customer |
| Prefix, IP address | Customer and BMC networks |
| Out-of-band IP | BMC address |
| Custom field `expected_gpus` | How many GPUs the server should have |
| Interface | Per server: `eth0`, `bmc`, and eight 400G ports `mlx5_0` to `mlx5_7` |
| Module in a module bay | The optic in each 400G port, with its own serial number |
| Cable | One single-mode fiber for each 400G port |

The simulator reports the eight ports. The switches, optics, fiber type and serial numbers are invented for the lab, and serials start with `SIM-`.

## How the network is wired

There are eight leaf switches, one per **rail**. Port `mlx5_3` of every server goes to `leaf-4`, so GPUs with the same number reach each other through a single switch. NVIDIA calls this a rail-optimized design.

```mermaid
flowchart LR
  A["sim-gpu-01<br/>mlx5_0 ... mlx5_7"] -- mlx5_0 --> L1[leaf-1]
  B["sim-gpu-02<br/>mlx5_0 ... mlx5_7"] -- mlx5_0 --> L1
  A -- mlx5_7 --> L8[leaf-8]
  B -- mlx5_7 --> L8
```

When a port goes down, the audit uses this wiring to list what to inspect: the optic at each end and the fiber between them.

```
SERVER        WHAT        NETBOX SAYS           MONITORING SAYS
sim-gpu-05    mlx5_3      leaf-4 Ethernet5      down

PARTS ON EACH LINK THAT IS NOT UP
  sim-gpu-05 mlx5_3  optic SIM-sim-gpu-05-mlx5_3
    fiber between them
  leaf-4 Ethernet5  optic SIM-leaf-4-Ethernet5
```

## How the comparison reads

| NetBox | Monitoring | Result |
|---|---|---|
| 8 GPUs | 7 GPUs | Difference |
| 8 GPUs | Exporter is down | **Could not compare.** Unknown is not zero |
| Active | Not monitored | Difference: failed, or never added to monitoring |
| Offline | Still reporting | Difference: the record or the server is wrong |
| Offline | Silent | Fine |

It never says which side is right. A missing GPU can be a hardware fault, or a record nobody updated after a repair.

## Choices worth explaining

- **Seeding only creates.** It never edits or deletes, so a change made by hand in NetBox survives. A record that gets overwritten from the live system cannot reveal a mistake.
- **The audit only reads.** It does not correct either side.
- **Only NetBox can reach its database.** The database and cache publish no ports, and NetBox itself listens on this PC only.

## Known gaps

- The switches send no telemetry. A failed switch would appear as the same port down on every server.
- There is no spine layer, so how the leaf switches connect to each other is not recorded.
- Seed and audit share one administrator token. In production the audit would use a separate read-only token.
- Prometheus still gets its server list from the simulator. Taking it from NetBox is the next stage.
- There is no background worker, so NetBox features that need one, such as webhooks, do not run.
- The records came from the simulator, so at first the two sides agree by design.

## Common problems

| Symptom | Likely reason | Check |
|---|---|---|
| `NetBox did not answer` | Still creating its database | `docker compose logs netbox --tail 5` |
| `Invalid v2 token` | `.env` changed after the first start. The token is created only once | Restore the old value, or start again with an empty database |
| Port 8000 in use | Another program has it | Set `NETBOX_PORT` in `.env` |

## References

- [NetBox documentation](https://netboxlabs.com/docs/netbox/)
- [netbox-docker](https://github.com/netbox-community/netbox-docker), the setup this one is based on
