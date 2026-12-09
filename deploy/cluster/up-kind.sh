#!/usr/bin/env bash
# Local GPU "cluster" for development and CI:
#   kind (one real node: runs Kueue / the platform)  +  KWOK (fake GPU nodes node-a, node-b)
#
# Requires: docker, kind, kubectl.   Usage: deploy/cluster/up-kind.sh [--no-kueue]
set -euo pipefail
cd "$(dirname "$0")"
source versions.env
WITH_KUEUE=1
[[ "${1:-}" == "--no-kueue" ]] && WITH_KUEUE=0

if ! kind get clusters | grep -qx "$CLUSTER_NAME"; then
  kind create cluster --name "$CLUSTER_NAME" --image "$KIND_NODE_IMAGE" --config kind-config.yaml --wait 120s
fi
kubectl config use-context "kind-$CLUSTER_NAME"

echo ">> KWOK controller $KWOK_VERSION (simulates kubelets for fake nodes)"
kubectl apply -f "https://github.com/kubernetes-sigs/kwok/releases/download/$KWOK_VERSION/kwok.yaml"
kubectl -n kube-system rollout status deployment/kwok-controller --timeout=180s
kubectl apply -f kwok-stages.yaml

echo ">> fake GPU nodes"
kubectl apply -f gpu-nodes.yaml
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -

if [[ $WITH_KUEUE == 1 ]]; then
  echo ">> Kueue $KUEUE_VERSION"
  kubectl apply --server-side -f "https://github.com/kubernetes-sigs/kueue/releases/download/$KUEUE_VERSION/manifests.yaml"
  kubectl -n kueue-system rollout status deployment/kueue-controller-manager --timeout=300s
  echo ">> Kueue config: waitForPodsReady + integrations (kueue/config-extra.yaml)"
  PY="python3"; command -v uv >/dev/null && PY="uv run --no-project --with pyyaml python3"
  kubectl -n kueue-system get configmap kueue-manager-config -o json | $PY -c '
import json, sys, yaml
cm = json.load(sys.stdin)
key = "controller_manager_config.yaml"
cfg = yaml.safe_load(cm["data"][key])
cfg.update(yaml.safe_load(open("kueue/config-extra.yaml")))
cm["data"][key] = yaml.safe_dump(cfg)
for k in ("resourceVersion", "uid", "creationTimestamp", "managedFields"):
    cm["metadata"].pop(k, None)
print(json.dumps(cm))' | kubectl apply -f -
  # Must exist before Kueue (re)starts, or it skips the ProvisioningRequest check
  # and the RayJob integration.
  kubectl apply --server-side -f autoscaling/provisioningrequest-crd.yaml
  if command -v go >/dev/null; then ./kuberay-local.sh; fi
  kubectl -n kueue-system rollout restart deployment/kueue-controller-manager
  kubectl -n kueue-system rollout status deployment/kueue-controller-manager --timeout=300s
  kubectl apply -f priorities.yaml
  # the webhook can lag behind the deployment becoming Available
  for i in {1..30}; do kubectl apply -f kueue/queues.yaml && break; sleep 5; done
  echo ">> scheduling lab (4 x 8 H800 in 2 racks, 2 tenants)"
  lab/up.sh
  if command -v go >/dev/null; then
    echo ">> miniai-scheduler (Coscheduling + GangTopology) as a second scheduler"
    ./scheduler-local.sh
  else
    echo ">> go not found: skipping miniai-scheduler (gang-layers / rack-packing scenarios need it)"
  fi
fi

kubectl get nodes -L nvidia.com/gpu.product -o wide
echo ">> ready. Try: MINIAI_BACKEND=kubernetes MINIAI_K8S_MODE=platform make dev-backend"
