---
doc_id: rb-order-dispatch
doc_type: runbook
service: order-dispatch
severity: P1
version: v4.5
title: order-dispatch 大促消费积压与灰度异常处置手册
---

# order-dispatch 应急处置手册

## 消费积压与分片拥塞识别

当 `order-dispatch` 在流量洪峰期出现以下异常时，判定为消费者算力不足或激进灰度实例拖慢整体吞吐：

- 错误日志密集输出 `ERR_QUEUE_LAG_HIGH` 或 `partition consumer lag exceeded 15000`；
- P99 调度延迟升至 `800ms–1500ms`，服务健康状态降至 `degraded`，错误率在 `2%–8%` 之间。

## 渐进式扩缩容与灰度止血规范

1. **受控扩容（`scale_replicas`）**：优先采用平滑渐进扩容，将目标副本数调整至 `6–12` 之间（例如 `replicas: 8`），同时将首批验证灰度比例收敛至 `canary_percent: 20`（严禁超过 `30%`，单次副本数禁止一步拉升至 `15` 以上以免下游库存连接被打满）。
2. **异常灰度摘除（`drain_canary`）**：若近期发布记录显示存在新灰度版本且仅灰度分组错误率飙升，优先执行 `drain_canary`（`canary_percent: 0`）将流量切回稳定主干，再评估是否扩容。
3. **验证与复盘要求**：变更完成后通过只读遥测核验 P99 延迟回落至 `600ms` 以下且健康状态恢复 `healthy`；若审批人基于下游容量考虑通过 `edit` 下调副本数或灰度比例，应严格按修正后参数幂等落地。
