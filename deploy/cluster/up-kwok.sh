#!/usr/bin/env bash
# Lightest option: a whole fake control plane as local processes (no Docker needed).
# kube-apiserver/etcd/kube-scheduler/kube-controller-manager are real binaries;
# only kubelets are simulated. Kueue is not installed (use up-kind.sh for that).
#
# Requires: kwokctl, kubectl.   Usage: deploy/cluster/up-kwok.sh
set -euo pipefail
cd "$(dirname "$0")"
source versions.env
kwokctl create cluster --name "$CLUSTER_NAME" --runtime binary --config kwok-stages.yaml
kubectl config use-context "kwok-$CLUSTER_NAME"
kubectl apply -f gpu-nodes.yaml
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
kubectl get nodes
