#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
source versions.env
kind delete cluster --name "$CLUSTER_NAME" 2>/dev/null || true
kwokctl delete cluster --name "$CLUSTER_NAME" 2>/dev/null || true
for dc in dc-east dc-west; do   # MultiKueue workers (multikueue/up.sh)
  kind delete cluster --name "$CLUSTER_NAME-$dc" 2>/dev/null || true
  kwokctl delete cluster --name "$CLUSTER_NAME-$dc" 2>/dev/null || true
done
# local processes started by the *-local.sh scripts
pkill -f miniai-kueue/kueue- 2>/dev/null || true
pkill -f miniai-scheduler/miniai-scheduler 2>/dev/null || true
pkill -f miniai-kuberay/kuberay-operator 2>/dev/null || true
