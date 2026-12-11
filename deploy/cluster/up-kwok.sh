#!/usr/bin/env bash
# STEP 1 (+ STEP 4 with --kueue): a whole fake cluster as local processes, no Docker.
# kube-apiserver/etcd/kube-scheduler/kube-controller-manager are real binaries;
# only kubelets are simulated by KWOK (fake GPU nodes node-a 4, node-b 2).
#
#   deploy/cluster/up-kwok.sh           control plane + node-a/node-b + KWOK stages
#   deploy/cluster/up-kwok.sh --kueue   + Kueue as a local process + queues (STEP 4)
#
# The story lab (4x8 H800, scheduler plugins, MultiKueue, ...) is in
# extension/deploy/cluster/up-kwok.sh, which calls this script first.
#
# Requires: kwokctl, kubectl (+ go, git, openssl, python3+PyYAML for --kueue).
set -euo pipefail
cd "$(dirname "$0")"
source versions.env
export KWOK_KUBE_VERSION="${KWOK_KUBE_VERSION:-v1.35.0}"
kwokctl create cluster --name "$CLUSTER_NAME" --runtime binary --config kwok-stages.yaml \
  --kube-feature-gates "$KUBE_FEATURE_GATES" --kube-runtime-config "$KUBE_RUNTIME_CONFIG"
kubectl config use-context "kwok-$CLUSTER_NAME"
kubectl apply -f gpu-nodes.yaml
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
if [[ "${1:-}" == "--kueue" ]]; then
  ./kueue-local.sh
  kubectl apply -f priorities.yaml
  for _ in {1..30}; do kubectl apply -f kueue/queues.yaml && break; sleep 5; done
fi
kubectl get nodes -L nvidia.com/gpu.count
