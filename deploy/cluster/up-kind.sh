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
  kind create cluster --name "$CLUSTER_NAME" --image "$KIND_NODE_IMAGE" --wait 120s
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
  # the webhook can lag behind the deployment becoming Available
  for i in {1..30}; do kubectl apply -f kueue/queues.yaml && break; sleep 5; done
fi

kubectl get nodes -L nvidia.com/gpu.product -o wide
echo ">> ready. Try: MINIAI_BACKEND=kubernetes MINIAI_K8S_MODE=platform make dev-backend"
