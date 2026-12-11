---
status: accepted
date: 2026-12-09
---

# 弹性伸缩：先确认能买齐再准入（Kueue ProvisioningRequest），不按 Pending Pod 扩容

## 背景与问题

GPU 机器贵、开机慢，库存有限。经典 cluster-autoscaler 的触发方式是"有 Pod Pending 且模拟后放不下就加机器"。
它只看得到 Pod，看不到"这 4 个 Pod 是一个整体"。所以一个 4x8 的作业遇到库存只剩 3 台的区域时，
它会买 3 台、跑起 3 个 rank，第 4 个永远等不到，24 张刚买的卡在空转烧钱。

## 候选方案

| | 谁决定买机器 | 能否原子 | 等待期间 |
|---|---|---|---|
| 按 Pod 扩容（cluster-autoscaler 默认） | Pending Pod | 否 | Pod 已建，部分 rank 占着新机器空转 |
| Karpenter | Pending Pod（批量合并） | 尽力而为，不保证整组 | 同上，窗口内合并能缓解但不能保证 |
| **Kueue ProvisioningRequest 准入检查（选用）** | Kueue 在准入前发出 ProvisioningRequest | 是：`best-effort-atomic-scale-up` 类要么全给要么不给 | Job 保持 suspend，不建 Pod；配额在供给期间被预留 |
| GKE DWS（queued-provisioning） | 同上，云厂商排队 | 是 | 可以排队数小时等库存 |

## 决策

- 弹性池（`deploy/cluster/autoscaling/elastic.yaml`）：ResourceFlavor `h800-elastic`（节点开始时一台都没有），
  ClusterQueue `research-burst` 挂 AdmissionCheck `atomic-scale-up`（ProvisioningRequestConfig，类名
  `best-effort-atomic-scale-up.autoscaling.x-k8s.io`，`managedResources: [nvidia.com/gpu]`，失败退避重试）。
- 实验室没有云：`miniai_ext.lab.autoscaler.FakeCloud` 扮演 autoscaler，有"库存"概念，两种模式都实现，
  `pod-driven`（经典）和 `atomic`（回答 ProvisioningRequest），KWOK 节点就是"买来的机器"，空闲后缩容。
- ProvisioningRequest CRD 固定到 Kueue v0.21.0 构建时用的 autoscaler 提交；Kueue 启动时 CRD 必须已存在，否则不启用这个检查。

## 证据（`make demo DEMO=elastic`，CI 同跑）

- 按 Pod 扩容：买 3 台，3/4 rank 运行，24 卡空转。
- ProvisioningRequest：库存 3 台时回复 Failed（一台没买），Job 没有 Pod，Kueue 退回配额并按退避重试；
  库存补到 4 台后第二次请求一次买齐 4 台，Provisioned 后才解除 suspend，4 个 rank 同时起来；训练结束后 4 台缩容。

## 后果

- 准入延迟 = 买机器 + 开机。小作业也要走一遍请求，所以只对 GPU（`managedResources`）触发。
- 供给期间配额被占（QuotaReserved），别的作业看到的可用配额变少；失败时退回。
- 真集群里 FakeCloud 换成 cluster-autoscaler（需要开 ProvisioningRequest 支持）或 GKE DWS，Kueue 侧配置不变。
