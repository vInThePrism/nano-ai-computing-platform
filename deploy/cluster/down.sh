#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
source versions.env
kind delete cluster --name "$CLUSTER_NAME" 2>/dev/null || true
kwokctl delete cluster --name "$CLUSTER_NAME" 2>/dev/null || true
