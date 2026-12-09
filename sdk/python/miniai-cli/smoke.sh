#!/usr/bin/env bash
# End-to-end: backend (kubernetes backend) + generated SDK + CLI against the lab.
# Needs a cluster with the lab (make cluster-up / cluster-up-lite). Used by CI.
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$(cd ../../.. && pwd)
uv sync -q
(cd "$ROOT/backend" && MINIAI_BACKEND=kubernetes MINIAI_K8S_MODE=kueue \
  uv run uvicorn miniai.api.app:app --port 8765 > /tmp/miniai-cli-smoke.log 2>&1) &
API=$!
trap 'kill $API 2>/dev/null || true; uv run miniai cancel research/cli-a >/dev/null 2>&1 || true; uv run miniai cancel research/cli-b >/dev/null 2>&1 || true' EXIT
export MINIAI_URL=http://127.0.0.1:8765
for _ in $(seq 60); do curl -sf "$MINIAI_URL/healthz" >/dev/null && break; sleep 1; done

uv run miniai submit cli-a --tenant research --replicas 4 --gpus 8 --topology preferred:rack
uv run miniai submit cli-b --tenant research --replicas 2 --gpus 8 --priority low
for _ in $(seq 30); do
  out=$(uv run miniai ls --tenant research)
  grep -q "research/cli-a .*Running" <<<"$out" && grep -q "research/cli-b .*Queued" <<<"$out" && break
  sleep 1
done
echo "$out"
grep -q "research/cli-a .*Running" <<<"$out"
grep -q "research/cli-b .*Queued" <<<"$out"     # whole gang waits, no partial start
why=$(uv run miniai why research/cli-b)
echo "$why"
grep -q "WaitingForQuota\|insufficient" <<<"$why"
uv run miniai timeline research/cli-a
# invalid input comes back as problem+json and a non-zero exit
! uv run miniai submit Bad_Name --tenant quant 2>/dev/null
curl -sf "$MINIAI_URL/dcgm/metrics" | grep -q 'DCGM_FI_DEV_GPU_UTIL{.*pod="cli-a-'
echo "CLI smoke OK"
