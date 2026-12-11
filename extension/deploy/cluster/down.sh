#!/usr/bin/env bash
# Delete the main cluster, the MultiKueue workers and the extension's local processes.
set -euo pipefail
cd "$(dirname "$0")"
MAIN="$(cd ../../../deploy/cluster && pwd)"
source "$MAIN/versions.env"
"$MAIN/down.sh"
for dc in dc-east dc-west; do   # MultiKueue workers (multikueue/up.sh)
  kind delete cluster --name "$CLUSTER_NAME-$dc" 2>/dev/null || true
  kwokctl delete cluster --name "$CLUSTER_NAME-$dc" 2>/dev/null || true
done
pkill -f miniai-scheduler/miniai-scheduler 2>/dev/null || true
pkill -f miniai-kuberay/kuberay-operator 2>/dev/null || true
