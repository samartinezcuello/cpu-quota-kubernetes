# CPU Quota for Kubernetes namespaces

![ci](https://github.com/samartinezcuello/cpu-quota-kubernetes/actions/workflows/ci.yml/badge.svg)

Kubernetes limits the CPU a pod can use at a given moment, but it has no native way to cap the **total CPU time a namespace consumes over time**. This project adds that control: it measures the CPU time used by the pods of each namespace and, when a namespace exceeds its quota, blocks the creation of new pods and removes the running ones.

It was developed as the M.Sc. thesis of the *Cloud Computing & High-Performance Computing* program at the Universitat Politècnica de València (automated resource management and CPU quota enforcement in Kubernetes clusters).

## How it works

```mermaid
flowchart LR
    kubelet["kubelet<br/>/metrics/resource"] --> monitor
    subgraph cluster["Kubernetes cluster"]
        monitor["CronJob: pod-cpu-scraper<br/>(every 4 min)"] --> db[("MySQL<br/>cpu_metrics<br/>namespaces_cpu")]
        db --> enforcer["CronJob: check-cpu-namespace<br/>(every 4 min)"]
    end
    enforcer -->|"ResourceQuota pods=0<br/>+ delete pods"| ns["Namespace over its quota"]
```

1. **`pod-cpu-scraper`** reads the cumulative CPU usage of every pod from the kubelet (`pod_cpu_usage_seconds_total`) and stores it in MySQL, per pod. System namespaces (`kube-system`, `default`, `monitoring`) are ignored.
2. When a pod disappears, its last CPU usage is **added to the namespace total** (`cpu_time_terminated_pods`). Deleting and recreating pods therefore does not reset the consumption.
3. For every namespace, the total CPU time is `cpu_time_actual_pods + cpu_time_terminated_pods`, compared with `cpu_quota` (in CPU seconds, 100 by default).
4. **`check-cpu-namespace`** looks for namespaces over their quota. For each one it applies a `ResourceQuota` with `pods: 0` (no new pods can be created) and deletes the pods that are running.

## Repository layout

```
monitoring/
├── scripts/       Python scripts and Dockerfiles of the two CronJobs
├── cronjob/       CronJob manifests
├── db_mysql/      MySQL deployment, storage and an example Secret
└── kubelet/       ServiceAccount, ClusterRole and binding
test/              Thesis test scenario: namespace, pods, roles and a sample quota
unit_tests/       Unit tests for the scripts (no cluster needed)
```

## Deployment (minikube)

Requirements: a Kubernetes cluster (the lab used minikube), `kubectl` and Docker.

```bash
# 1. Database credentials (never committed)
kubectl create secret generic mysql-credentials \
  --from-literal=root-password="$(openssl rand -base64 18)" \
  --from-literal=user-password="$(openssl rand -base64 18)"

# 2. Storage, database and RBAC
kubectl apply -f monitoring/db_mysql/mysql-storage.yaml
kubectl apply -f monitoring/db_mysql/mysql-deployment.yaml
kubectl apply -f monitoring/kubelet/role-kubelet.yaml

# 3. Build and publish the images (or use your own registry)
docker build -t <user>/pod-cpu-scraper:1.1.0 -f monitoring/scripts/Dockerfile_monitor_pods monitoring/scripts
docker build -t <user>/check-cpu-namespace:1.1.0 -f monitoring/scripts/Dockerfile_check_cpu_namespace monitoring/scripts
docker push <user>/pod-cpu-scraper:1.1.0 && docker push <user>/check-cpu-namespace:1.1.0

# 4. The two CronJobs (adjust the image names first)
kubectl apply -f monitoring/cronjob/
```

> The MySQL user and password are created only when the database volume is initialized. If you change the Secret after the first start, recreate the volume (or run `ALTER USER`).

## Configuration

The scripts read their configuration from environment variables.

| Variable | Default | Purpose |
|---|---|---|
| `DB_PASSWORD` | (required) | MySQL password, injected from the `mysql-credentials` Secret |
| `DB_HOST`, `DB_NAME`, `DB_USER` | `mysql`, `metrics`, `monitor` | Database connection |
| `NODE_IP` | (required, monitor) | Node address of the kubelet, injected with the Downward API (`status.hostIP`) |
| `KUBELET_CA_FILE` | unset | CA used to verify the kubelet certificate. When unset the check is skipped (see limitations) |

`kubectl` authenticates with the ServiceAccount token mounted in each pod, so no token or API server address is configured.

## Test scenario

The `test/` folder creates a namespace `test` with a ServiceAccount restricted to that namespace, a `ResourceQuota` of 5 pods and several nginx + PHP pods. To see the enforcement, let the pods run until the namespace exceeds its CPU quota, or lower `cpu_quota` in the `namespaces_cpu` table:

```bash
kubectl apply -f test/nm_test.yaml -f test/roles/ -f test/resources/ -f test/pods/
kubectl exec deploy/mysql -- mysql -u monitor -p metrics \
  -e "UPDATE namespaces_cpu SET cpu_quota = 5 WHERE namespace = 'test'"
kubectl get resourcequota,pods -n test --watch
```

## Tests and CI

`unit_tests/test_scripts.py` checks the scripts with fakes for kubectl and MySQL. On every push and pull request the CI runs `ruff`, the unit tests, `hadolint` on the Dockerfiles and `kubeconform` on the manifests.

## Status

Tested end to end on minikube v1.31.0 (WSL2, containerd) on 2026-11-27:

- Deployment of MySQL 8.4 with persistence, the credentials Secret and the RBAC.
- Metrics collection: a manual run of the `pod-cpu-scraper` job read the kubelet
  `/metrics/resource` endpoint with the ServiceAccount token and stored the
  accumulated CPU time of the `test` namespace in MySQL.
- Enforcement: with the quota lowered below the measured usage, a manual run of the
  `check-cpu-namespace` job applied the `pods-to-zero` ResourceQuota and deleted the
  running pods of the namespace.

Not tested yet: lifting the block once the namespace is back under its quota.

## Limitations

- **Granularity:** CPU is sampled every 4 minutes, so enforcement is not immediate.
- **TLS to the kubelet:** the lab kubelet uses a self-signed certificate, so verification is skipped unless `KUBELET_CA_FILE` is set. In production it should be verified.
- **RBAC scope:** the ClusterRole lets the scrapers delete pods and manage ResourceQuotas in any namespace; system namespaces are protected by the scripts, not by RBAC.
- **Accounting:** a pod is identified by the ID of its first container.

## Related projects

- [enterprise-cloud-network-automation](https://github.com/samartinezcuello/enterprise-cloud-network-automation): AWS hub-and-spoke network built with Terraform, with CI and post-deployment verification.
- [network-automation-lab](https://github.com/samartinezcuello/network-automation-lab): EVPN-VXLAN fabric automated with Ansible and Jinja2, with operational validation.

## License

MIT
