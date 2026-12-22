---
doc_id: rb-inventory-service
doc_type: runbook
service: inventory-service
severity: P1
version: v1.9
title: inventory-service 热点缓存击穿与低置信升级处置手册
---

# inventory-service 应急处置手册

## 热点 SKU 缓存击穿处置

当 `inventory-service` 触发 `ERR_CACHE_STAMPEDE` 或 `singleflight wait timeout` 告警，且遥测显示错误率维持在 `1%–5%`、P99 延迟在 `500ms–900ms` 区间时：

- **确认缓存穿透特征**：核查最近发布无代码变更，且错误日志集中在热点库存键重建超时；
- **执行连接池与限流保护（`update_pool_config`）**：通过 `update_pool_config` 将上游突发请求限流阈值与并发连接池收敛至安全区间（推荐 `pool_size: 120`、`rate_limit_rps: 800`），避免缓存重建风暴传导至主库存库；
- **健康复验标准**：复验 P99 延迟回落至 `350ms` 以内且状态恢复 `healthy`。

## 证据不足与未知异常升级准则

若告警日志中出现 Runbook 未收录的未知内核报错（如底层存储协议校验异常、未知第三方网关证书错配或跨数据中心时钟漂移），且向量检索与历史复盘均无法定位确定性受控动作时：

- 严禁猜测性触发版本回滚或盲目扩容；
- 规划节点必须设置 `requires_execution=False` 与 `action=None`，保留完整遥测快照与引用依据，直接转入只读升级路径并生成审计报告通知人工值班专家接管。
