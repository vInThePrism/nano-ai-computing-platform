#!/usr/bin/env bash
# Run miniai-scheduler (kube-scheduler + Coscheduling + GangTopology, see
# scheduler/ in the repo root) as a local process against the current kube
# context. Works for both the binary KWOK cluster and kind: the scheduler is
# just an API client, so it does not need to run inside the cluster.
#
# Usage: deploy/cluster/scheduler-local.sh [start|stop]
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(cd ../.. && pwd)"
WORK="${MINIAI_SCHED_DIR:-$HOME/.cache/miniai-scheduler}"
BIN="$WORK/miniai-scheduler"
mkdir -p "$WORK"

if [[ "${1:-start}" == "stop" ]]; then
  pkill -f "$BIN" || true
  exit 0
fi

echo ">> building miniai-scheduler"
(cd "$ROOT/scheduler" && GOTOOLCHAIN=auto go build -o "$BIN" ./cmd/miniai-scheduler)

kubectl apply --server-side -f scheduler/podgroup-crd.yaml >/dev/null
kubectl config view --minify --flatten > "$WORK/kubeconfig"
sed "s#KUBECONFIG_PATH#$WORK/kubeconfig#" scheduler/config.yaml > "$WORK/config.yaml"

pkill -f "$BIN" || true
for _ in {1..60}; do pgrep -f "$BIN" >/dev/null || break; sleep 0.5; done
# --pod-max-in-unschedulable-pods-duration: Coscheduling only re-queues a
# rejected PodGroup on Pod/PodGroup *add* events, not when GPUs are released
# (an assigned pod finishing). Without this the gang waits for the 5 minute
# default flush. Deprecated flag, but still the only knob for it in 1.35.
nohup "$BIN" --config "$WORK/config.yaml" --secure-port 10360 --bind-address 127.0.0.1 \
  --pod-max-in-unschedulable-pods-duration 10s -v 2 > "$WORK/scheduler.log" 2>&1 &
for _ in $(seq 60); do
  if curl -sk https://127.0.0.1:10360/healthz 2>/dev/null | grep -q ok; then
    echo ">> miniai-scheduler is up (log: $WORK/scheduler.log)"
    exit 0
  fi
  sleep 1
done
echo "miniai-scheduler did not become healthy" >&2
tail -30 "$WORK/scheduler.log" >&2
exit 1
