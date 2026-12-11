#!/usr/bin/env bash
# Delete the local cluster (kind or KWOK) and the local Kueue process.
set -euo pipefail
cd "$(dirname "$0")"
source versions.env
kind delete cluster --name "$CLUSTER_NAME" 2>/dev/null || true
kwokctl delete cluster --name "$CLUSTER_NAME" 2>/dev/null || true
pkill -f miniai-kueue/kueue- 2>/dev/null || true
