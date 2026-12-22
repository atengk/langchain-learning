---
doc_id: pm-inventory-cache-2026
doc_type: postmortem
service: inventory-service
severity: P2
version: v1.8
title: 历史复盘 PM-INV-2026-03：inventory-service 缓存击穿与限流保护经验
---

# 历史复盘 PM-INV-2026-03：inventory-service 热点缓存抖动复盘

## 事件经过与根因

营销活动开启后多个爆款 SKU 缓存同时失效，触发 `ERR_CACHE_STAMPEDE` 重建风暴，导致 `inventory-service` P99 延迟短暂升至 `720ms`。

## 关键经验与复用结论

- **优先热调连接池与限流阈值**：通过 `update_pool_config`（`pool_size: 120`、`rate_limit_rps: 800`）可在不重启进程、不丢热点本地缓存的前提下快速稳住延迟并恢复 `healthy`。
- **复用记忆加速研判**：相同特征的 `ERR_CACHE_STAMPEDE` 复发时，可借助跨线程历史复盘回忆直接锁定 `update_pool_config` 方向，大幅缩短人工研判时间。
