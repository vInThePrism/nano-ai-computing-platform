#!/usr/bin/env bash
# Run Kueue as a local process against the current kube context (no Docker).
#
# For the binary KWOK control plane (up-kwok.sh), where nothing can run in
# containers. Builds the pinned Kueue release from source once, serves its
# webhooks on 127.0.0.1:9443 with a self-signed cert, and points the webhook
# configurations at that URL instead of a Service. kind users: up-kind.sh
# installs the released manifests instead; both give the same behaviour.
#
# Requires: go (toolchain auto-download allowed), git, openssl, kubectl, python3+PyYAML.
# Usage: deploy/cluster/kueue-local.sh [start|stop]
#   KUEUE_CONFIG_EXTRA=<file>  Configuration fields to merge (default kueue/config-extra.yaml)
#   KUEUE_PRE_APPLY="<files>"  manifests applied before Kueue starts
#
# Several instances can run side by side (MultiKueue: one per cluster):
#   KUEUE_INSTANCE=dc-east KUEUE_PORT_OFFSET=100 KUBE_CONTEXT=kwok-miniai-dc-east ./kueue-local.sh
# shifts the webhook/metrics/health ports by the offset.
set -euo pipefail
cd "$(dirname "$0")"
source versions.env
WORK="${KUEUE_LOCAL_DIR:-$HOME/.cache/miniai-kueue}"
SRC="$WORK/src-$KUEUE_VERSION"
BIN="$WORK/kueue-$KUEUE_VERSION"
CERTS="$WORK/certs"
INSTANCE="${KUEUE_INSTANCE:-main}"
OFF="${KUEUE_PORT_OFFSET:-0}"
WEBHOOK_PORT=$((9443 + OFF)); METRICS_PORT=$((8443 + OFF)); HEALTH_PORT=$((8081 + OFF))
CTX="${KUBE_CONTEXT:-$(kubectl config current-context)}"
RUN="$WORK/run-$INSTANCE"
LOG="$WORK/kueue$([[ $INSTANCE == main ]] || echo "-$INSTANCE").log"
mkdir -p "$WORK" "$CERTS" "$RUN"
k() { kubectl --context "$CTX" "$@"; }

stop() {
  if [[ -f "$RUN/pid" ]] && kill "$(cat "$RUN/pid")" 2>/dev/null; then
    for _ in {1..60}; do kill -0 "$(cat "$RUN/pid")" 2>/dev/null || break; sleep 0.5; done
  fi
  rm -f "$RUN/pid"
}
if [[ "${1:-start}" == "stop" ]]; then
  stop
  exit 0
fi

if [[ ! -x "$BIN" ]]; then
  echo ">> building Kueue $KUEUE_VERSION from source (one-off, a few minutes)"
  [[ -d "$SRC" ]] || git clone -q --depth 1 --branch "$KUEUE_VERSION" https://github.com/kubernetes-sigs/kueue "$SRC"
  (cd "$SRC" && GOTOOLCHAIN=auto go build -o "$BIN" ./cmd/kueue)
fi

if [[ ! -f "$CERTS/tls.crt" ]]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj /CN=127.0.0.1 \
    -addext subjectAltName=IP:127.0.0.1 -keyout "$CERTS/tls.key" -out "$CERTS/tls.crt" 2>/dev/null
fi

echo ">> [$INSTANCE] CRDs and webhook configurations in $CTX (-> https://127.0.0.1:$WEBHOOK_PORT)"
k apply --server-side -f "$SRC/config/components/crd/bases/" >/dev/null
# Extra manifests that must exist before Kueue boots (the extension passes the
# ProvisioningRequest CRD: Kueue only starts that admission check if it exists).
for f in ${KUEUE_PRE_APPLY:-}; do k apply --server-side -f "$f" >/dev/null; done
k create namespace kueue-system --dry-run=client -o yaml | k apply -f - >/dev/null
python3 - "$SRC/config/components/webhook/manifests.yaml" "$CERTS/tls.crt" "$WEBHOOK_PORT" <<'EOF' | k apply -f -
import base64, sys, yaml
ca = base64.b64encode(open(sys.argv[2], "rb").read()).decode()
docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
for d in docs:
    d["metadata"]["name"] = "kueue-" + d["metadata"]["name"]
    for w in d.get("webhooks", []):
        path = w["clientConfig"]["service"]["path"]
        w["clientConfig"] = {"url": f"https://127.0.0.1:{sys.argv[3]}{path}", "caBundle": ca}
        # same exclusion as the released manifests
        w["namespaceSelector"] = {"matchExpressions": [{"key": "kubernetes.io/metadata.name",
                                  "operator": "NotIn", "values": ["kube-system", "kueue-system"]}]}
print(yaml.safe_dump_all(docs))
EOF

cat > "$RUN/config.yaml" <<EOF
apiVersion: config.kueue.x-k8s.io/v1beta2
kind: Configuration
namespace: kueue-system
health: {healthProbeBindAddress: ":$HEALTH_PORT"}
metrics: {bindAddress: ":$METRICS_PORT"}
webhook: {port: $WEBHOOK_PORT, certDir: "$CERTS"}
leaderElection: {leaderElect: false}
internalCertManagement: {enable: false}
$(cat "${KUEUE_CONFIG_EXTRA:-kueue/config-extra.yaml}")
EOF

stop   # and wait for the old process to release its ports
# Kueue reads metrics certs from a fixed path when internal cert management is off.
SUDO=""; [[ -w /etc ]] || SUDO=sudo
$SUDO mkdir -p /etc/kueue/metrics/certs && $SUDO cp "$CERTS"/tls.* /etc/kueue/metrics/certs/
k config view --minify --flatten > "$RUN/kubeconfig"
KUBECONFIG="$RUN/kubeconfig" nohup "$BIN" --config "$RUN/config.yaml" \
  --feature-gates=VisibilityOnDemand=false > "$LOG" 2>&1 &
echo $! > "$RUN/pid"
for _ in {1..60}; do
  curl -sf "localhost:$HEALTH_PORT/readyz" >/dev/null && break
  sleep 1
done
# (also check it is *our* process answering: a port clash would hit someone else's readyz)
if ! kill -0 "$(cat "$RUN/pid")" 2>/dev/null || ! curl -sf "localhost:$HEALTH_PORT/readyz" >/dev/null; then
  tail -20 "$LOG"; exit 1
fi
echo ">> Kueue [$INSTANCE] running against $CTX (log: $LOG)"
