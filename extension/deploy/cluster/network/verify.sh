#!/usr/bin/env bash
# Prove the tenant policies with real packets (CI, kind + kindnet). KWOK nodes
# have no datapath, so the probes run as real busybox pods on the kind node.
#   expect: same tenant -> OK, other tenant -> BLOCKED, monitoring -> OK
set -euo pipefail
cd "$(dirname "$0")"
kubectl create namespace monitoring --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f policies.yaml

IMG=busybox:1.36
run() {  # ns name cmd...
  local ns=$1 name=$2; shift 2
  kubectl -n "$ns" delete pod "$name" --ignore-not-found --wait >/dev/null
  kubectl -n "$ns" run "$name" --image=$IMG --restart=Never --labels=miniai.io/netcheck=true -- "$@" >/dev/null
}
run team-research server sh -c 'echo ok > /tmp/index.html; httpd -f -p 8080 -h /tmp'
run team-research same-tenant sleep 600
run team-quant other-tenant sleep 600
run monitoring prometheus sleep 600
for p in team-research/server team-research/same-tenant team-quant/other-tenant monitoring/prometheus; do
  kubectl -n "${p%/*}" wait --for=condition=Ready "pod/${p#*/}" --timeout=120s >/dev/null
done
ip=$(kubectl -n team-research get pod server -o jsonpath='{.status.podIP}')

probe() {  # ns pod -> OK | BLOCKED
  if kubectl -n "$1" exec "$2" -- wget -q -T 3 -O - "http://$ip:8080/" >/dev/null 2>&1; then
    echo OK; else echo BLOCKED; fi
}
fail=0
expect() {  # ns pod want
  got=$(probe "$1" "$2")
  printf '%-28s -> team-research/server  want %-7s got %s\n' "$1/$2" "$3" "$got"
  [ "$got" = "$3" ] || fail=1
}
expect team-research same-tenant OK
expect team-quant other-tenant BLOCKED
expect monitoring prometheus OK

kubectl delete pod -A -l miniai.io/netcheck=true --wait=false >/dev/null
exit $fail
