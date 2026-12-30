# Kubernetes lab

A real three-node Kubernetes cluster on one PC, using [kind](https://kind.sigs.k8s.io/). The scheduler, IPs and pods are real. The GPU count is made up, because the PC has no data center GPUs.

```bash
kind create cluster --config kubernetes/kind-cluster.yaml
kubectl --context kind-gii patch node gii-worker gii-worker2 --subresource=status --type=merge --patch-file kubernetes/fake-gpus.json
kubectl --context kind-gii apply -f kubernetes/train.yaml
```

Five jobs ask for 4 GPUs each. There are 16, so one stays `Pending`.

## Connect it to Grafana

```bash
kubectl --context kind-gii apply -f kubernetes/kube-state-metrics.yaml
kubectl --context kind-gii -n kube-system rollout status deployment/kube-state-metrics
```

Add these lines to `.env`, then run `docker compose up -d --wait`:

```
COMPOSE_PATH_SEPARATOR=,
COMPOSE_FILE=docker-compose.yml,docker-compose.kubernetes.yml
```

Open the **Kubernetes Cluster** dashboard.

```mermaid
flowchart LR
  API[Kubernetes API] -- nodes, pods --> KSM[kube-state-metrics pod]
  KSM -- "port 30080 on every node" --> P[(Prometheus<br/>on both networks)]
  P --> G[Grafana]
```

## Troubleshooting

| Symptom | Check |
|---|---|
| `network kind declared as external, but could not be found` | The cluster does not exist yet |
| `up{job="kubernetes"}` is 0 | `kubectl --context kind-gii -n kube-system get pods -l app.kubernetes.io/name=kube-state-metrics` |
| GPUs show 0 after a node restarts | The kubelet forgets the made-up count. Run the patch again |

To disconnect, delete the two `COMPOSE_` lines and run `docker compose up -d --wait`. Do this before deleting the cluster.
