#!/usr/bin/env bash
# Extension cluster on kind: the main cluster (deploy/cluster/up-kind.sh: KWOK
# node-a/node-b + Kueue + queues) plus everything the story needs:
#   ProvisioningRequest CRD, KubeRay operator, Kueue framework integrations,
#   the scheduling lab (4 x 8 H800 in 2 racks, 2 tenants), miniai-scheduler.
# MultiKueue workers are separate: multikueue/up.sh.
#
# Requires: docker, kind, kubectl (+ go for KubeRay and miniai-scheduler).
set -euo pipefail
cd "$(dirname "$0")"
MAIN="$(cd ../../../deploy/cluster && pwd)"
"$MAIN/up-kind.sh"
source "$MAIN/versions.env"

echo ">> extension: ProvisioningRequest CRD + KubeRay (must exist before Kueue restarts)"
kubectl apply --server-side -f autoscaling/provisioningrequest-crd.yaml
if command -v go >/dev/null; then ./kuberay-local.sh; fi

echo ">> extension: Kueue integrations (kueue-config-extra.yaml)"
PY="python3"; command -v uv >/dev/null && PY="uv run --no-project --with pyyaml python3"
kubectl -n kueue-system get configmap kueue-manager-config -o json | $PY -c '
import json, sys, yaml
cm = json.load(sys.stdin)
key = "controller_manager_config.yaml"
cfg = yaml.safe_load(cm["data"][key])
cfg.update(yaml.safe_load(open("kueue-config-extra.yaml")))
cm["data"][key] = yaml.safe_dump(cfg)
for k in ("resourceVersion", "uid", "creationTimestamp", "managedFields"):
    cm["metadata"].pop(k, None)
print(json.dumps(cm))' | kubectl apply -f -
kubectl -n kueue-system rollout restart deployment/kueue-controller-manager
kubectl -n kueue-system rollout status deployment/kueue-controller-manager --timeout=300s

echo ">> scheduling lab (4 x 8 H800 in 2 racks, 2 tenants)"
lab/up.sh
if command -v go >/dev/null; then
  echo ">> miniai-scheduler (Coscheduling + GangTopology) as a second scheduler"
  ./scheduler-local.sh
else
  echo ">> go not found: skipping miniai-scheduler (gang-layers / rack-packing scenarios need it)"
fi
