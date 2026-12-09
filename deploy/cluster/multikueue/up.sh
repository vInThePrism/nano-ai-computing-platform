#!/usr/bin/env bash
# MultiKueue: two worker "datacenters" next to the current (manager) cluster.
#
#   dc-east: 1 node  x 8 H800       dc-west: 2 nodes x 8 H800
#
# Works with both local setups:
#   kwok-*  context (up-kwok.sh): workers are binary KWOK clusters, each with a
#           local Kueue process (kueue-local.sh with a port offset);
#   kind-*  context (up-kind.sh / CI): workers are kind clusters on the same
#           docker network, Kueue from the release manifests.
# The manager reaches each worker through a kubeconfig stored in a Secret.
#
# Usage: deploy/cluster/multikueue/up.sh [down]
set -euo pipefail
cd "$(dirname "$0")/.."
source versions.env
MANAGER="$(kubectl config current-context)"
DCS=(dc-east dc-west); NODES=(1 2)
# kind: copy the kwok/kueue images the manager node already pulled into a
# worker cluster, instead of every cluster pulling them again (on a CI runner
# the third cluster's pulls were slow enough to time out the rollout).
sideload() {  # worker cluster name
  local src="${MANAGER#kind-}-control-plane" tar ref
  tar="$(mktemp)"
  for ref in $(docker exec "$src" ctr -n k8s.io images ls -q | grep -E '/(kwok|kueue)[^@]*:' || true); do
    docker exec "$src" ctr -n k8s.io images export --platform linux/amd64 - "$ref" > "$tar" &&
      kind load image-archive "$tar" --name "$1" >/dev/null && echo "   preloaded $ref"
  done
  rm -f "$tar"
}
rollout() {  # context namespace deployment
  kubectl --context "$1" -n "$2" rollout status "deployment/$3" --timeout=300s || {
    kubectl --context "$1" -n "$2" describe pods | tail -40; return 1; }
}
render() { python3 -c 'import os,sys; print(os.path.expandvars(open(sys.argv[1]).read()))' "$1"; }

case "$MANAGER" in kwok-*) RT=kwok ;; kind-*) RT=kind ;; *) echo "unsupported context $MANAGER" >&2; exit 1 ;; esac

if [[ "${1:-}" == "down" ]]; then
  for i in "${!DCS[@]}"; do
    if [[ $RT == kwok ]]; then
      KUEUE_INSTANCE="${DCS[$i]}" ./kueue-local.sh stop
      kwokctl delete cluster --name "miniai-${DCS[$i]}" || true
    else
      kind delete cluster --name "miniai-${DCS[$i]}" || true
    fi
  done
  exit 0
fi

for i in "${!DCS[@]}"; do
  DC="${DCS[$i]}"; N="${NODES[$i]}"; NAME="miniai-$DC"
  echo ">> worker datacenter $DC ($N nodes)"
  if [[ $RT == kwok ]]; then
    kwokctl get clusters | grep -qx "$NAME" || \
      KWOK_KUBE_VERSION="${KWOK_KUBE_VERSION:-v1.35.0}" kwokctl create cluster --name "$NAME" \
        --runtime binary --config kwok-stages.yaml
    kubectl config use-context "$MANAGER" >/dev/null   # kwokctl switched it
    CTX="kwok-$NAME"
    KUEUE_INSTANCE="$DC" KUEUE_PORT_OFFSET=$((100 * (i + 1))) KUBE_CONTEXT="$CTX" ./kueue-local.sh
    kubectl --context "$CTX" apply -f priorities.yaml >/dev/null
    KCFG="$(kwokctl get kubeconfig --name "$NAME")"
  else
    kind get clusters | grep -qx "$NAME" || \
      kind create cluster --name "$NAME" --image "$KIND_NODE_IMAGE" --wait 120s
    kubectl config use-context "$MANAGER" >/dev/null   # kind switched it
    CTX="kind-$NAME"
    sideload "$NAME"
    kubectl --context "$CTX" apply -f "https://github.com/kubernetes-sigs/kwok/releases/download/$KWOK_VERSION/kwok.yaml"
    rollout "$CTX" kube-system kwok-controller
    kubectl --context "$CTX" apply -f kwok-stages.yaml
    kubectl --context "$CTX" apply --server-side -f "https://github.com/kubernetes-sigs/kueue/releases/download/$KUEUE_VERSION/manifests.yaml"
    rollout "$CTX" kueue-system kueue-controller-manager
    kubectl --context "$CTX" apply -f priorities.yaml >/dev/null
    # --internal: the API address as seen from other kind nodes (the manager's Kueue pod)
    KCFG="$(kind get kubeconfig --internal --name "$NAME")"
  fi
  KUBE_CONTEXT="$CTX" multikueue/framework-crds.sh
  for n in $(seq 1 "$N"); do
    DC="$DC" NODE="$DC-n$n" render multikueue/node.yaml.tpl | kubectl --context "$CTX" apply -f - >/dev/null
  done
  for _ in {1..30}; do
    DC="$DC" GPUS=$((N * 8)) render multikueue/worker.yaml.tpl | kubectl --context "$CTX" apply -f - >/dev/null && break
    sleep 5
  done
  kubectl --context "$MANAGER" -n kueue-system create secret generic "$DC-kubeconfig" \
    --from-literal=kubeconfig="$KCFG" --dry-run=client -o yaml | kubectl --context "$MANAGER" apply -f - >/dev/null
done

kubectl config use-context "$MANAGER" >/dev/null
for _ in {1..30}; do kubectl apply -f multikueue/manager.yaml >/dev/null && break; sleep 5; done
for _ in {1..60}; do
  [[ "$(kubectl get multikueuecluster -o jsonpath='{range .items[*]}{.status.conditions[?(@.type=="Active")].status}{end}')" == TrueTrue ]] && break
  sleep 2
done
kubectl get multikueueclusters
