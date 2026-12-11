#!/usr/bin/env bash
# Install the CRDs of every job framework Kueue integrates with (JobSet, Ray,
# Kubeflow PyTorchJob, Kubeflow Trainer TrainJob) into one cluster.
#
# Why a worker needs them even if it never runs a RayJob: the MultiKueue
# manager opens a watch on each worker for every integration enabled on the
# manager, and marks the worker disconnected if any kind is missing.
# CRDs come from the Go module proxy at the versions Kueue is built against.
#
# Usage: KUBE_CONTEXT=<ctx> multikueue/framework-crds.sh
set -euo pipefail
cd "$(dirname "$0")/.."
source ../../../deploy/cluster/versions.env
CTX="${KUBE_CONTEXT:-$(kubectl config current-context)}"
dir() { GOTOOLCHAIN=auto GOFLAGS=-mod=mod go mod download -json "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["Dir"])'; }
JS="$(dir "sigs.k8s.io/jobset@$JOBSET_VERSION")"
RAY="$(dir "github.com/ray-project/kuberay/ray-operator@$KUBERAY_VERSION")"
TO="$(dir "github.com/kubeflow/training-operator@$TRAINING_OPERATOR_VERSION")"
TR="$(dir "github.com/kubeflow/trainer/v2@$TRAINER_VERSION")"
for f in "$JS/config/components/crd/bases/" "$RAY/config/crd/bases/" \
  "$TO/manifests/base/crds/kubeflow.org_pytorchjobs.yaml" \
  "$TR/manifests/base/crds/trainer.kubeflow.org_trainjobs.yaml" \
  "$TR/manifests/base/crds/trainer.kubeflow.org_trainingruntimes.yaml" \
  "$TR/manifests/base/crds/trainer.kubeflow.org_clustertrainingruntimes.yaml"; do
  kubectl --context "$CTX" apply --server-side -f "$f" >/dev/null
done
echo ">> framework CRDs installed in $CTX"
