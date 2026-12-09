#!/usr/bin/env bash
# Add the scheduling "lab" to the current cluster (needs Kueue, see up-kind.sh /
# kueue-local.sh): 4 fake H800 nodes in 2 racks, two tenants in a cohort,
# workload + pod priority classes. Idempotent.
set -euo pipefail
cd "$(dirname "$0")"
kubectl apply -f nodes.yaml -f ../priorities.yaml
# Kueue's webhooks can lag behind its Deployment becoming ready.
for _ in {1..30}; do kubectl apply -f kueue.yaml && break; sleep 5; done
kubectl apply -f dra.yaml   # DRA device inventory (needs the team namespaces above)
kubectl get nodes -l miniai.io/pool=lab -L cloud.miniai.io/rack
kubectl get clusterqueues
