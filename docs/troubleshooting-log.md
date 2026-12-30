# Troubleshooting log

Real problems hit while building and running this project, in order. Each entry separates what was **proven** from what is only **likely**.

| # | Problem | Status |
|---|---|---|
| 1 | [Docker client works, engine does not](#1-docker-client-works-engine-does-not) | Fixed |
| 2 | [Grafana is healthy but nobody can open it](#2-grafana-is-healthy-but-nobody-can-open-it) | Fixed |
| 3 | [A newly installed program is not found](#3-a-newly-installed-program-is-not-found) | Fixed |
| 4 | [A new dashboard does not appear](#4-a-new-dashboard-does-not-appear) | Fixed |
| 5 | [A training job is stuck in Pending](#5-a-training-job-is-stuck-in-pending) | Working as intended |
| 6 | [Push fails with "Repository not found"](#6-push-fails-with-repository-not-found) | Fixed |
| 7 | [GitHub Actions jobs never start](#7-github-actions-jobs-never-start) | **Open** |
| 8 | [Bugs found by testing](#8-bugs-found-by-testing) | Fixed |
| 9 | [A real GPU proves a rule wrong](#9-a-real-gpu-proves-a-rule-wrong) | Fixed |
| 10 | [The dashboard shows "No data"](#10-the-dashboard-shows-no-data) | Fixed |
| 11 | [The data contradicts the explanation](#11-the-data-contradicts-the-explanation) | Fixed |

## 1. Docker client works, engine does not

**Symptom**
```
docker compose version  ->  v5.3.0
docker info             ->  failed to connect to the docker API at
                            npipe:////./pipe/dockerDesktopLinuxEngine
                            The system cannot find the file specified.
```
**Cause (proven).** Docker Desktop was not running, so the pipe the client talks to did not exist.

**Fix.** Start Docker Desktop. `docker info` then answered `29.6.1 linux`.

**Lesson.** The first command checks only the client. Test the layer you depend on.

## 2. Grafana is healthy but nobody can open it

**Symptom.** The full test passed 20 of 21 checks:
```
FAIL  Grafana reachable  [WinError 10061] No connection could be made because
                         the target machine actively refused it
```
At the same time Docker reported the container as `healthy`.

**Evidence**
```
docker compose ps
  gii-grafana-1      Up 6 minutes (healthy)   3000/tcp                  <- no arrow
  gii-prometheus-1   Up 7 minutes (healthy)   127.0.0.1:9090->9090/tcp

docker inspect ... HostConfig.PortBindings     {"3000/tcp":[{"HostIp":"127.0.0.1","HostPort":"3000"}]}
docker inspect ... NetworkSettings.Ports       {"3000/tcp":[]}
```
**Cause.** *Proven:* the port was configured but never attached. *Likely:* another project was using port 3000 when the container first tried to start. The original startup error was not captured.

**Fix.** Remove the other project, then `docker compose up -d --force-recreate --wait grafana`. The port showed `127.0.0.1:3000->3000/tcp`, a request from Windows worked, and the full test passed.

**Lesson.** The healthcheck runs *inside* the container, where Grafana was fine. A healthcheck proves only what it tests, from where it runs.

## 3. A newly installed program is not found

**Symptom.** Git was installed, but the terminal said `The term 'git' is not recognized`.

**Evidence.** `Test-Path "$env:ProgramFiles\Git\cmd\git.exe"` returned `True`.

**Cause (proven).** The terminal had been opened before the install and kept its old PATH.

**Fix.** Reload PATH, or open a new terminal.

**Lesson.** A program reads its environment once, at start. The same thing happens to a long-running service after a configuration change.

## 4. A new dashboard does not appear

**Symptom.** Grafana showed `Dashboard not found` for a file that was in the right folder.

**Cause.** *Proven, from Grafana's source:* at the default interval it waits for file-change events instead of checking the folder. *Likely:* those events do not cross from a Windows folder into a Linux container. Restarting Grafana loaded the file, which fits.

**Fix.** Restart once, then set `updateIntervalSeconds: 15` so Grafana checks the folder itself.

**Lesson.** "Tell me when it changes" fails silently if the message is lost. "Check every 15 seconds" does not.

## 5. A training job is stuck in Pending

**Symptom.** Five jobs were started. Four ran and one stayed `Pending`, with no server and no IP.

**Evidence.** Each job asks for 4 GPUs. Two servers with 8 GPUs each gives 16, and the four running jobs use all of them.

![Dashboard showing 16 of 16 GPUs in use, 0 free and 1 pod waiting](images/kubernetes-cluster.png)

**Cause (proven).** Not a fault. The jobs asked for 20 GPUs and 16 exist.

**Options.** Wait, add capacity, or run fewer jobs.

**Lesson.** Pending means *not placed yet*, so there are no logs to read. Check capacity before looking for something broken.

## 6. Push fails with "Repository not found"

**Symptom.** `git push` signed in, then failed with `remote: Repository not found`.

**Cause.** The repository had not been created on GitHub yet. After creating it, the same command worked.

**Lesson.** GitHub gives the same message for a repository that does not exist and one you may not see. It can also mean the wrong account.

## 7. GitHub Actions jobs never start

**Symptom.** Jobs stay `Queued` with no runner assigned and no error message.

| Possible cause | Test | Result |
|---|---|---|
| Our code | Look for any executed step | Nothing ever ran |
| GitHub outage | Status page | All operational |
| Usage limit | Billing page | $0 used, no warning |
| Stuck run | Cancel and re-run | Still queued |
| Machine type | `ubuntu-24.04` to `ubuntu-latest` | Still queued |
| Private repository | Make it public, re-run | Still queued |

**Cause.** Unknown. What remains is on GitHub's side.

**Lesson.** Change one thing at a time, write down each result, and stop when the cheap tests run out.

## 8. Bugs found by testing

| Found | Cause | Fix |
|---|---|---|
| Rule tests crashed in the container | The filesystem is read-only and `promtool` needs a temporary folder | Mount a tmpfs at `/tmp` |
| Two false failures in the validator | It expected alert tables to have rows on a healthy fleet | Check them while faults are active |
| `GPUMissing` alert lost its customer | In PromQL, `on (node)` drops every other label | `group_left ()` keeps them |
| An old alert lingered after a restart | A restart does not mark old series as ended | Reload with a signal instead |
| "No faults found" while blind | The headline ignored checks that could not run | It now starts with `INCOMPLETE` |

**The validator itself was tested too.** One alert rule was broken on purpose, and the validator failed as it should. A test that cannot fail proves nothing.

## 9. A real GPU proves a rule wrong

**Symptom.** The PCIe rule reported a fault below 16 lanes. A healthy RTX 4060 Laptop GPU reported:
```
pcie.link.width.current 8, pcie.link.width.max 8
```
**Cause (proven).** The rule assumed every GPU uses 16 lanes. This one supports 8.

**Fix.** Compare each GPU with its own maximum, and add a test with an 8-lane card so the mistake cannot return.

**Lesson.** A rule tested only on simulated data has been tested only against its author's assumptions.

## 10. The dashboard shows "No data"

**Symptom.** The Real GPU dashboard opened, but every panel was empty.

**Evidence, one hop at a time**

| Hop | Check | Result |
|---|---|---|
| Collector | Request its metrics page | Real readings |
| Prometheus | List targets for `real-gpu` | Nothing listed |

**Cause (proven).** Prometheus had never been told about the collector. The setting that adds it was missing from `.env`.

**Fix.** Add the file to `COMPOSE_FILE` and run `docker compose up -d --wait`.

**Lesson.** "Not listed" and "down" are different. Down means it tried and failed. Not listed means it never tried.

## 11. The data contradicts the explanation

**Symptom.** The first version of the load test page said temperature lags well behind power. The recording showed both reaching 90% of their rise in 2 seconds.

**Cause (proven).** The sentence was written before the measurement, from an assumption.

**Fix.** The page now states only what is computed from the readings. It also says what is *not* known: the card slowed by about 5% during the load, and that recording did not include the reason.

**Lesson.** Write the conclusion after the data.
