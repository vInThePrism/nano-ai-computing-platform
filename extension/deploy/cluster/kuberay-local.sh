#!/usr/bin/env bash
# Run the KubeRay operator as a local process against the current kube context
# (like kueue-local.sh). Kueue integrates RayJob / RayCluster only if the Ray
# CRDs exist when Kueue starts, so run this *before* (re)starting Kueue.
#
# Builds the version Kueue itself is built against (versions.env) from the Go
# module proxy; no image or Helm chart needed.
#
# Usage: deploy/cluster/kuberay-local.sh [crds|start|stop]
set -euo pipefail
cd "$(dirname "$0")"
source ../../../deploy/cluster/versions.env
WORK="${MINIAI_KUBERAY_DIR:-$HOME/.cache/miniai-kuberay}"
BIN="$WORK/kuberay-operator-$KUBERAY_VERSION"
mkdir -p "$WORK"
MOD="github.com/ray-project/kuberay/ray-operator@$KUBERAY_VERSION"

if [[ "${1:-start}" == "stop" ]]; then
  pkill -f "$BIN" || true
  exit 0
fi

SRC="$(cd "$WORK" && GOTOOLCHAIN=auto GOFLAGS=-mod=mod go mod download -json "$MOD" | python3 -c 'import json,sys; print(json.load(sys.stdin)["Dir"])')"
kubectl apply --server-side -f "$SRC/config/crd/bases/" >/dev/null
echo ">> Ray CRDs installed"
[[ "${1:-start}" == "crds" ]] && exit 0

if [[ ! -x "$BIN" ]]; then
  echo ">> building KubeRay operator $KUBERAY_VERSION (one-off)"
  (cd "$SRC" && GOTOOLCHAIN=auto GOFLAGS=-mod=mod go build -o "$BIN" .)
fi
pkill -f "$BIN" || true
for _ in {1..60}; do pgrep -f "$BIN" >/dev/null || break; sleep 0.5; done
nohup "$BIN" --metrics-addr 127.0.0.1:8090 --health-probe-bind-address 127.0.0.1:8091 \
  --enable-leader-election=false > "$WORK/kuberay.log" 2>&1 &
for _ in {1..60}; do
  curl -sf 127.0.0.1:8091/readyz >/dev/null && { echo ">> KubeRay operator running (log: $WORK/kuberay.log)"; exit 0; }
  sleep 1
done
tail -20 "$WORK/kuberay.log" >&2
exit 1
