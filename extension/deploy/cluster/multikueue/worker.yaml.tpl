# One worker datacenter. Rendered by up.sh: DC (name) and NODES (count).
# Each DC keeps its own Kueue and its own quota; the manager only dispatches.
apiVersion: v1
kind: Namespace
metadata:
  name: team-research
  labels: {miniai.io/tenant: research}
---
apiVersion: v1
kind: Namespace
metadata:
  name: team-quant
  labels: {miniai.io/tenant: quant}
---
apiVersion: kueue.x-k8s.io/v1beta2
kind: ResourceFlavor
metadata:
  name: h800
spec:
  nodeLabels: {miniai.io/pool: global}
  tolerations:
  - {key: kwok.x-k8s.io/node, operator: Exists, effect: NoSchedule}
  - {key: miniai.io/pool, operator: Equal, value: global, effect: NoSchedule}
---
apiVersion: kueue.x-k8s.io/v1beta2
kind: ClusterQueue
metadata:
  name: ${DC}
spec:
  namespaceSelector:
    matchExpressions: [{key: miniai.io/tenant, operator: Exists}]
  resourceGroups:
  - coveredResources: ["cpu", "memory", "nvidia.com/gpu"]
    flavors:
    - name: h800
      resources:
      - {name: cpu, nominalQuota: 1000}
      - {name: memory, nominalQuota: 16Ti}
      - {name: nvidia.com/gpu, nominalQuota: ${GPUS}}
---
# Same LocalQueue name as on the manager: MultiKueue creates the copy of the
# workload in the same namespace and queue on the worker.
apiVersion: kueue.x-k8s.io/v1beta2
kind: LocalQueue
metadata: {name: gpu-global, namespace: team-research}
spec: {clusterQueue: ${DC}}
---
apiVersion: kueue.x-k8s.io/v1beta2
kind: LocalQueue
metadata: {name: gpu-global, namespace: team-quant}
spec: {clusterQueue: ${DC}}
