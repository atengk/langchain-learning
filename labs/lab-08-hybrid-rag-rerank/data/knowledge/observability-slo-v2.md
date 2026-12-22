---
doc_id: observability-slo-v2
api_version: v2
category: observability
title: 网关可观测性与 SLO 治理规范（v2 现行版）
---

# 网关可观测性与 SLO 治理规范（v2 现行）

## 全链路上下文透传

API v2 要求所有上游服务透传标准 W3C `traceparent` 与 `tracestate` 请求头，并将 `X-Tenant-Id` 写入 OpenTelemetry Span 属性以便按租户聚合慢查询与错误分布。

## 延迟 SLO 与超时预算

网关读取接口 P99 延迟 SLO 为 120ms，写接口 P99 延迟 SLO 为 350ms。下游 RPC 调用必须继承剩余超时预算（Deadline Propagation），禁止在内部服务中硬编码大于 5 秒的无界阻塞超时，防止雪崩拖垮线程池。
