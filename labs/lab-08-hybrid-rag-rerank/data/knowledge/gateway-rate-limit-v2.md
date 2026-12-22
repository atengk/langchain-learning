---
doc_id: gateway-rate-limit-v2
api_version: v2
category: rate-limit
title: 微服务网关限流与退避规范（v2 现行版）
---

# 微服务网关限流与退避规范（v2 现行）

## 令牌桶与突发窗口参数

API v2 网关废弃了 v1 的固定窗口限流，全面升级为分布式令牌桶算法。核心配置键为 `rate_limit.burst_window_ms`（默认 `1000` 毫秒）与 `rate_limit.refill_qps`，允许短时突发流量平滑吸收同时防止整点惊群效应。超限时网关返回 HTTP 429、响应头 `Retry-After` 及标准错误码 `ERR_QUOTA_4291`。

## v2 指数退避与写接口联动保护

当 v2 客户端收到 `ERR_QUOTA_4291` 时，必须优先读取 `Retry-After` 秒数等待；若缺失该响应头，则执行**带随机抖动的指数退避（初始 200ms、倍率 2x、最多重试 3 次）**。对于 POST/PUT/PATCH 等写接口，重试前必须携带同一 `X-Idempotency-Key` 并在 `rate_limit.burst_window_ms` 突发窗口内控制并发，避免重复扣款或创建脏单。

## 降级熔断阈值

当上游依赖错误率连续 30 秒超过 15% 时，v2 网关自动进入半开熔断并返回 `ERR_CIRCUIT_5031`，此时客户端禁止立即重试，应切换本地只读缓存或向调用方返回可恢复提示。
