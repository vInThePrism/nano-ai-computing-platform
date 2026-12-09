#!/usr/bin/env bash
# Lightest option: a whole fake control plane as local processes (no Docker needed).
# kube-apiserver/etcd/kube-scheduler/kube-controller-manager are real binaries;
# only kubelets are simulated.
#
#   deploy/cluster/up-kwok.sh            control plane + node-a/node-b
#   deploy/cluster/up-kwok.sh --full     + Kueue as a local process (kueue-local.sh)
#                                        + the scheduling lab (lab/up.sh)
#                                        + miniai-scheduler (scheduler-local.sh)
#                                        + KubeRay operator (kuberay-local.sh)
#                                        + MultiKueue workers (multikueue/up.sh)
#
# Requires: kwokctl, kubectl (+ go, openssl, python3 for --full).
set -euo pipefail
cd "$(dirname "$0")"
source versions.env
export KWOK_KUBE_VERSION="${KWOK_KUBE_VERSION:-v1.35.0}"
kwokctl create cluster --name "$CLUSTER_NAME" --runtime binary --config kwok-stages.yaml \
  --kube-feature-gates "$KUBE_FEATURE_GATES" --kube-runtime-config "$KUBE_RUNTIME_CONFIG"
kubectl config use-context "kwok-$CLUSTER_NAME"
kubectl apply -f gpu-nodes.yaml
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
if [[ "${1:-}" == "--full" ]]; then
  ./kuberay-local.sh   # before Kueue: it enables the RayJob integration only if the CRDs exist
  ./kueue-local.sh
  kubectl apply -f kueue/queues.yaml
  lab/up.sh
  ./scheduler-local.sh
  multikueue/up.sh     # two worker datacenters for the multikueue scenario
fi
kubectl get nodes
