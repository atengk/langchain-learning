---
doc_id: arch-platform-slo
doc_type: architecture
service: platform
severity: P0
version: v3.2
title: OpsPilot 企业微服务拓扑、SLO 预算与生产变更审批规范
---

# OpsPilot 企业微服务拓扑与 SLO 预算规范

## 核心微服务拓扑与 SLO 阈值

交易核心域由三个独立微服务协同承接在线流量，统一纳入 OpsPilot 故障应急平台：

- **payment-gateway（支付网关，Tier-0）**：承接全渠道支付扣款与回调校验，SLO 可用率目标 99.99%，P99 延迟预算 `<= 400ms`，错误率红线 `< 0.5%`，上游依赖 `pg-payment-primary` 连接池与清结算总线。
- **order-dispatch（订单调度引擎，Tier-1）**：消费订单事件并完成分仓调度，SLO 可用率目标 99.95%，P99 延迟预算 `<= 600ms`，错误率红线 `< 1.0%`，依赖消息队列分区与下游库存服务。
- **inventory-service（库存缓存服务，Tier-1）**：承担热点 SKU 扣减校验与缓存穿透防护，SLO 可用率目标 99.95%，P99 延迟预算 `<= 350ms`，错误率红线 `< 0.8%`。

## 受控变更动作白名单与审批红线

所有生产变更必须经由**人工介入（Human-in-the-Loop）**审批门控放行，并在独立变更执行节点通过幂等账本落地，严格限定以下 4 类受控动作：

1. `rollback_release`：将目标服务版本回滚至最近经验证稳定版本，适用于发布后立即爆发的 P0/P1 回归故障。
2. `scale_replicas`：调整副本数与首批灰度比例，大促扩容单次步长禁止超过 12 副本，灰度比例推荐 `15%–30%`。
3. `update_pool_config`：热调数据库连接池上限（范围 `10–500`）或限流速率（`rate_limit_rps`），用于缓解连接饥饿或突发热点击穿。
4. `drain_canary`：立即摘除异常灰度实例流量，将全部流量切回基线稳定集群。

任何未在白名单登记的动作（如直接执行 shell 命令、手工改库或跳过审批）均属越权操作，必须无条件阻断；若检索证据不足或无法确认根因，须标记 `requires_execution=False` 转交值班负责人只读升级排查。
