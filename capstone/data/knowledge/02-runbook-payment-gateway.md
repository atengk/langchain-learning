---
doc_id: rb-payment-gateway
doc_type: runbook
service: payment-gateway
severity: P0
version: v2.18
title: payment-gateway 连接池耗尽与发布回归应急处置手册
---

# payment-gateway 应急处置手册

## 故障特征与根因判定

当 `payment-gateway` 出现以下组合信号时，可高置信判定为新版本引入数据库连接泄漏或连接池配置回归：

- 遥测指标显示 P99 延迟持续突破 `1200ms`（远超 `400ms` 预算），错误率超过 `5%`；
- 错误日志高频出现 `ERR_PG_POOL_EXHAUSTED` 或 `TimeoutError: connection pool exhausted`；
- 近期发布流水在最近 30 分钟内存在新版本上线记录（例如 `v2.18.4` 替换了长期稳定基线 `v2.18.3`）。

## 连接池耗尽应急回滚步骤

1. **首选止血动作（`rollback_release`）**：当故障紧随新版本发布触发且存在已知稳定基线版本（`target_version: "v2.18.3"`）时，优先执行 `rollback_release` 回滚至 `v2.18.3`，严禁盲目扩大副本数以免打满后端数据库总连接上限。
2. **备选热调动作（`update_pool_config`）**：仅在确认无新版本发布变更、且因业务峰值导致合法连接数不足时，允许在数据库容量冗余内执行 `update_pool_config`（推荐 `pool_size: 160`、`rate_limit_rps: 1200`）。
3. **变更后健康复验标准**：执行受控动作后必须立即调用只读遥测 `get_service_health` 复验，确认服务状态由 `critical` 翻转为 `healthy`、P99 延迟回落至 `400ms` 以内且错误率降至 `0.5%` 以下。
4. **回滚失败应急预案**：若回滚后指标仍未收敛，保留现场快照并升级至支付核心架构组主值班人介入。
