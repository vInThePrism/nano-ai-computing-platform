---
status: accepted
date: 2026-12-09
---

# 运行时与网络隔离：Kata 按信任等级选用、开销计入配额；租户用 NetworkPolicy 隔离；RDMA 走 Multus + SR-IOV 旁路

## 背景

多租户平台要回答两个问题：一个租户的代码能不能碰到别人（内核、网络），以及隔离的代价算谁的。
JD 里对应 containerd/Kata、CNI/eBPF、RDMA 三项。

## 1. 运行时：runc 默认，Kata 按租户信任等级选用

| 方案 | 隔离边界 | GPU | 开销 | 结论 |
|---|---|---|---|---|
| runc（共享内核） | namespace + cgroup + seccomp，一个内核漏洞就能逃逸 | 设备节点直接挂进容器，MIG/时间片都能用 | 几乎为零 | 自家研究员默认 |
| gVisor | 用户态内核拦系统调用 | 只支持部分 NVIDIA 驱动 ioctl，CUDA 版本受限 | 系统调用慢，I/O 密集任务受影响 | 不选：GPU 兼容性是硬伤 |
| **Kata Containers（QEMU + VFIO 直通）** | 每个 Pod 一个轻量虚机，逃逸要先突破虚拟化 | 整卡 VFIO 直通，不能 MIG/时间片；guest 看到的 PCIe 拓扑被拍平，NCCL 可能选错路径 | 每 Pod 多一个 guest 内核 + agent + QEMU | 外部合作方、客户 notebook |
| 机密计算（Kata + H100/H800 CC 模式） | 连宿主机管理员也看不到显存 | 需要 CC 固件，性能有损 | 更高 | 记为后续，取决于合规要求 |

### 开销由谁付

`RuntimeClass.overhead.podFixed`（`deploy/cluster/runtime/runtimeclasses.yaml`，1 CPU + 2Gi）是声明式的。
RuntimeClass 准入插件把它写进每个 Pod 的 `spec.overhead`，kube-scheduler 装箱时算上它，Kueue 准入时也把它计入租户配额（`pkg/workload/effective_resources.go`）。
`DEMO=kata` 读 Workload 的 `podSetAssignments[].resourceUsage` 验证：2x8 的 Kata 作业被记了 2 CPU + 4Gi，runc 作业 0。
取舍：开销记在租户头上，隔离不会变成全平台分摊的隐性成本，租户自己权衡要不要用 Kata。

### 场景踩到的坑：Kueue TAS 看不到 RuntimeClass 的 nodeSelector

RuntimeClass 的 `scheduling.nodeSelector` 在 Pod 创建时才合并进 Pod。
但 Kueue 的拓扑感知准入在 Pod 创建之前就按 Job 的 Pod 模板选好主机，于是选到了没装 Kata 的 rack-1，Pod 被 kube-scheduler 拒绝，最后 `PodsReady` 超时。
修法：平台提交时读取 RuntimeClass，把它的 nodeSelector 抄进 Job 模板（`Lab.with_runtime_scheduling`）。
另一个坑：nodeSelector 只拦 Kata Pod 去别处，不拦 runc Pod 占 Kata 节点。生产上要给 Kata 节点加污点（RuntimeClass 的 `scheduling.tolerations` 自动带上容忍），或者在 Kueue 里给 Kata 节点单独一个 ResourceFlavor，让配额也能分开管。

## 2. 网络：租户隔离用标准 NetworkPolicy，出口控制才上 Cilium

`deploy/cluster/network/policies.yaml` 给每个租户命名空间三条规则：默认拒绝入站、同租户互通（NCCL 引导和 TCP 回退）、允许 monitoring 抓指标。

- 为什么只管入站：要防的是"一个租户访问另一个租户的 Pod"，两边都只放行自己人，跨租户就断了。
- 为什么用标准 NetworkPolicy 而不直接写 CiliumNetworkPolicy：任何实现了它的 CNI（kindnet、Calico、Cilium）都能执行，CI 能在 kind 上用真实数据包验证（`network/verify.sh`：同租户 OK、跨租户 BLOCKED、monitoring OK）。
- 出口控制（防数据外泄）是"只许访问 huggingface.co 和内部 S3"，规则对象是域名，IP 随时变。标准 NetworkPolicy 只认 IP，所以这里需要 Cilium：eBPF 数据面截获 DNS 应答，按 Pod 放行对应 IP（`network/cilium-egress.yaml`，示例，lab 不执行）。
- Cilium 的其他收益（不用 kube-proxy 的 iptables、Hubble 流量可见性）是集群规模上来以后的事，lab 里没有验证。

## 3. RDMA：第二张网卡，绕过 CNI

Pod 主网卡是经过宿主机内核的 veth，几十 Gb/s 还要 CPU 拷贝；跨机 AllReduce 要的是 8×400Gb/s 的 IB/RoCE，并且网卡直接读写显存（GPUDirect RDMA）。

- Multus 给 Pod 加第二、三……张网卡；SR-IOV device plugin 把每个物理口切出的 VF 报成扩展资源（`nvidia.com/rdma_rail_<i>`），调度器像数 GPU 一样数 VF；SR-IOV CNI 把 VF 移进 Pod 的网络命名空间。
- `TrainingJob(rdma_rails=N)` 生成 Pod 侧：`k8s.v1.cni.cncf.io/networks` 注解、每条 rail 一个 VF、`IPC_LOCK`（RDMA 要锁页内存）。单测覆盖，lab 没有网卡所以不跑。
- 取舍：RDMA 流量完全不经过 CNI，NetworkPolicy 管不到它。RDMA 网络上的租户隔离要靠网络本身：IB 用 PKey 分区，RoCE 用 VLAN/VRF。这是平台和网络团队的边界。
- "GPU 和网卡要在同一个 PCIe 交换机下"由 DRA 场景（ADR-0010，`DEMO=dra`）解决；SR-IOV device plugin 的 NUMA 对齐只到 socket 级。

## 后果

- 正面：隔离强度按租户选，代价可见、可计费；网络隔离有真实数据包的 CI 测试。
- 负面：Kata 节点和 runc 节点要分池运维；RDMA 隔离不在 K8s 的控制范围内；Cilium 出口策略和 Multus/SR-IOV 只有清单和单测，没有在真实硬件上跑过。
