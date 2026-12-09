apiVersion: v1
kind: Node
metadata:
  name: ${NODE}
  annotations: {kwok.x-k8s.io/node: fake}
  labels:
    type: kwok
    kubernetes.io/hostname: ${NODE}
    kubernetes.io/os: linux
    miniai.io/pool: global
    nvidia.com/gpu.product: NVIDIA-H800
    cloud.miniai.io/block: ${DC}
    cloud.miniai.io/rack: ${DC}
spec:
  taints:
  - {key: kwok.x-k8s.io/node, value: fake, effect: NoSchedule}
  - {key: miniai.io/pool, value: global, effect: NoSchedule}
status:
  allocatable: {cpu: "128", memory: 2Ti, pods: "110", nvidia.com/gpu: "8"}
  capacity: {cpu: "128", memory: 2Ti, pods: "110", nvidia.com/gpu: "8"}
