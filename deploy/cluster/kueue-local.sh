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
set -euo pipefail
cd "$(dirname "$0")"
source versions.env
WORK="${KUEUE_LOCAL_DIR:-$HOME/.cache/miniai-kueue}"
SRC="$WORK/src-$KUEUE_VERSION"
BIN="$WORK/kueue-$KUEUE_VERSION"
CERTS="$WORK/certs"
mkdir -p "$WORK" "$CERTS"

if [[ "${1:-start}" == "stop" ]]; then
  pkill -f "$BIN" || true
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

echo ">> CRDs and webhook configurations (-> https://127.0.0.1:9443)"
kubectl apply --server-side -f "$SRC/config/components/crd/bases/" >/dev/null
# Kueue only starts its ProvisioningRequest admission check if this CRD exists
# when it boots (cluster-autoscaler normally installs it).
kubectl apply --server-side -f autoscaling/provisioningrequest-crd.yaml >/dev/null
kubectl create namespace kueue-system --dry-run=client -o yaml | kubectl apply -f - >/dev/null
python3 - "$SRC/config/components/webhook/manifests.yaml" "$CERTS/tls.crt" <<'EOF' | kubectl apply -f -
import base64, sys, yaml
ca = base64.b64encode(open(sys.argv[2], "rb").read()).decode()
docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
for d in docs:
    d["metadata"]["name"] = "kueue-" + d["metadata"]["name"]
    for w in d.get("webhooks", []):
        path = w["clientConfig"]["service"]["path"]
        w["clientConfig"] = {"url": f"https://127.0.0.1:9443{path}", "caBundle": ca}
        # same exclusion as the released manifests
        w["namespaceSelector"] = {"matchExpressions": [{"key": "kubernetes.io/metadata.name",
                                  "operator": "NotIn", "values": ["kube-system", "kueue-system"]}]}
print(yaml.safe_dump_all(docs))
EOF

cat > "$WORK/config.yaml" <<EOF
apiVersion: config.kueue.x-k8s.io/v1beta2
kind: Configuration
namespace: kueue-system
health: {healthProbeBindAddress: ":8081"}
metrics: {bindAddress: ":8443"}
webhook: {port: 9443, certDir: "$CERTS"}
leaderElection: {leaderElect: false}
internalCertManagement: {enable: false}
$(cat kueue/config-extra.yaml)
EOF

pkill -f "$BIN" || true
# wait for the old process to release its ports (9443/8443/8081)
for _ in {1..60}; do pgrep -f "$BIN" >/dev/null || break; sleep 0.5; done
# Kueue reads metrics certs from a fixed path when internal cert management is off.
SUDO=""; [[ -w /etc ]] || SUDO=sudo
$SUDO mkdir -p /etc/kueue/metrics/certs && $SUDO cp "$CERTS"/tls.* /etc/kueue/metrics/certs/
nohup "$BIN" --config "$WORK/config.yaml" --feature-gates=VisibilityOnDemand=false \
  > "$WORK/kueue.log" 2>&1 &
for _ in {1..60}; do
  curl -sf localhost:8081/readyz >/dev/null && break
  sleep 1
done
curl -sf localhost:8081/readyz >/dev/null || { tail -20 "$WORK/kueue.log"; exit 1; }
echo ">> Kueue running (log: $WORK/kueue.log)"
