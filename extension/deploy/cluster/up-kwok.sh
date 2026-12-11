#!/usr/bin/env bash
# Extension cluster without Docker: binary KWOK control plane (deploy/cluster/up-kwok.sh)
# + KubeRay + Kueue as a local process with the framework integrations + queues
# + the scheduling lab + miniai-scheduler + two MultiKueue worker datacenters.
#
# Requires: kwokctl, kubectl, go, git, openssl, python3 (+PyYAML).
set -euo pipefail
cd "$(dirname "$0")"
MAIN="$(cd ../../../deploy/cluster && pwd)"
"$MAIN/up-kwok.sh"
./kuberay-local.sh   # before Kueue: it enables the RayJob integration only if the CRDs exist
KUEUE_CONFIG_EXTRA="$PWD/kueue-config-extra.yaml" \
  KUEUE_PRE_APPLY="$PWD/autoscaling/provisioningrequest-crd.yaml" "$MAIN/kueue-local.sh"
kubectl apply -f "$MAIN/priorities.yaml"
for _ in {1..30}; do kubectl apply -f "$MAIN/kueue/queues.yaml" && break; sleep 5; done
lab/up.sh
./scheduler-local.sh
multikueue/up.sh     # two worker datacenters for the multikueue scenario
