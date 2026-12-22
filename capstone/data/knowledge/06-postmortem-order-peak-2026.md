---
doc_id: pm-order-peak-2026
doc_type: postmortem
service: order-dispatch
severity: P1
version: v4.4
title: 历史复盘 PM-ORD-2026-02：order-dispatch 激进扩容引发下游雪崩
---

# 历史复盘 PM-ORD-2026-02：order-dispatch 激进扩容复盘

## 事件经过与根因

大促零点流量突发导致 `order-dispatch` 出现 `ERR_QUEUE_LAG_HIGH` 消费积压。首版处置方案一次性将副本数拉升至 `24` 且采用 `100%` 全量切换，导致瞬间并发请求击穿下游库存服务连接上限。

## 关键经验与审批红线

- **收敛扩容步长与小比例灰度**：后续改为先将副本数控制在 `6–10` 之间并维持 `20%` 灰度观察（`scale_replicas`），积压平稳消化且零下游抖动。
- **强化人工审批修正机制**：涉及大促扩缩容的 P1 方案若副本数超过 `12` 或灰度比例高于 `30%`，审批人应予以驳回重规划或通过 `edit` 收敛参数后再放行。
