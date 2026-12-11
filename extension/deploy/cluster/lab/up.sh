#!/usr/bin/env bash
# Add the scheduling "lab" to the current cluster (needs Kueue, see ../up-kind.sh /
# ../up-kwok.sh): 4 fake H800 nodes in 2 racks, two tenants in a cohort,
# workload + pod priority classes. Idempotent.
set -euo pipefail
cd "$(dirname "$0")"
MAIN="$(cd ../../../../deploy/cluster && pwd)"
kubectl apply -f nodes.yaml -f "$MAIN/priorities.yaml" -f pod-priorities.yaml -f ../runtime/runtimeclasses.yaml
# Kueue's webhooks can lag behind its Deployment becoming ready.
for _ in {1..30}; do kubectl apply -f kueue.yaml && break; sleep 5; done
kubectl apply -f dra.yaml   # DRA device inventory (needs the team namespaces above)
kubectl apply -f ../network/policies.yaml   # tenant isolation (ADR-0017)
# Elastic cloud-burst queue (ProvisioningRequest admission check), if Kueue runs it.
if kubectl get crd provisioningrequests.autoscaling.x-k8s.io >/dev/null 2>&1; then
  kubectl apply -f ../autoscaling/elastic.yaml
fi
kubectl get nodes -l miniai.io/pool=lab -L cloud.miniai.io/rack
kubectl get clusterqueues
