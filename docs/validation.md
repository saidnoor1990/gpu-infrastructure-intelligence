# Phase 1 validation record

**Status: validated on 2026-12-30.** A full run of `scripts/validate_phase1.py` ended with `Phase 1 validated.`

## Full run on Windows

Docker Desktop, engine 29.6.1, Compose 5.3.0, Python 3.14.2, using the pinned images: Prometheus 3.17.0 and Grafana 13.4.1. Every check passed, including the three Grafana checks: healthy, can query Prometheus, both dashboards provisioned.

The GitHub Actions workflow has not been run yet. The validator checks dashboard queries, not how the panels look.

### Second run, after more features

The full validator passed again later the same day, on the same PC, after adding customers, subnets, the Fleet Map, the Kubernetes dashboard and a second Docker network. The Kubernetes cluster was connected during the run.

## Earlier run on Linux, with stand-in images

Environment: Ubuntu 24.04 arm64, Docker 29.10.2, Compose 5.8.1. Docker Hub was blocked there, so two images were replaced by stand-ins built from Ubuntu packages.

| Component | Pinned in this repo | Actually tested |
|---|---|---|
| Simulator | `python:3.13-slim` | same Dockerfile, on an Ubuntu 24.04 / Python 3.12 base |
| Prometheus | `prom/prometheus:v3.17.0` | 2.45.3 from Ubuntu |
| Grafana | `grafana/grafana:13.4.1` | **not run** |

| Check | Result |
|---|---|
| Unit and integration tests | 44 passed, 96% line coverage |
| Lint, format, strict types | clean |
| Metric contract against upstream source | matches |
| Prometheus config, 14 rules, 5 rule unit tests | pass |
| Compose stack without Grafana reaches healthy | pass |
| 51 of 51 targets up, 128 GPUs visible | pass |
| No alerts on a healthy fleet | pass |
| 11 of 11 faults raise the expected alerts | pass, 6 to 33 s |
| No alert on any wrong target | pass |
| All 34 dashboard queries return data from Prometheus | pass |
| Alerts clear after faults clear and the GPU is reset | pass, about 2 min |
| Simulator stopped: 50 `TelemetryTargetDown`, no `GPUMissing` | pass |
| Negative control: one rule broken on purpose | validator failed, as it should |
| Grafana | **not run here**, see the Windows run |
| GitHub Actions workflow | **not run** |

## Found and fixed

**Grafana was healthy but unreachable.** Another project already held port 3000 when the container first started. The port was in the container's configuration but not attached to it. The healthcheck runs inside the container, so it still passed. Comparing `HostConfig.PortBindings` with `NetworkSettings.Ports` showed the difference, and recreating the container fixed it. The exact startup sequence was not captured.

**A new dashboard did not appear on Windows.** At its default interval, Grafana waits for file-change events, and these did not arrive from the Windows folder. A restart loaded the file. The provider now checks the folder every 15 seconds.

**Rule tests crashed in the container.** `promtool test rules` writes a temporary database, but the Prometheus container has a read-only filesystem. Mounting a tmpfs at `/tmp` fixed it and kept the root filesystem read-only.

**The validator reported two false failures.** It required every dashboard query to return rows while the fleet was healthy, but an alert table is rightly empty then. The check now runs while faults are active.
