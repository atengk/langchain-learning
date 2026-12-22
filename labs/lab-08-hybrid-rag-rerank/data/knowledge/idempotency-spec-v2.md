---
doc_id: idempotency-spec-v2
api_version: v2
category: idempotency
title: 写接口幂等键与冲突治理规范（v2 现行版）
---

# 写接口幂等键与冲突治理规范（v2 现行）

## X-Idempotency-Key 请求头契约

API v2 强制要求所有变更类写接口（创建订单、扣减额度、发起变更审批）携带请求头 `X-Idempotency-Key`（UUIDv7 或 `业务前缀:唯一流水号`，长度 16–64 字符）。服务端按 `tenant_id + endpoint + X-Idempotency-Key` 组合维度缓存首次执行结果，默认 TTL 为 **24 小时**，并记录原始请求负载的 SHA-256 指纹。

## ERR_IDEMPOTENCY_4092 冲突错误码与排查

若客户端复用同一个 `X-Idempotency-Key` 但修改了请求体关键参数（如金额、目标资源 ID），服务端将比对 SHA-256 指纹不一致并立即拒绝执行，返回 HTTP 409 与错误码 `ERR_IDEMPOTENCY_4092`。排查 `ERR_IDEMPOTENCY_4092` 时，应核对网关日志中的 `idempotency_fingerprint_mismatch` 字段，切勿在参数已变更后复用旧幂等键；仅当网络超时或遇到 `ERR_QUOTA_4291` 触发原样重试时，才允许复用同一 `X-Idempotency-Key`。

## 进行中并发锁返回码

若前序请求尚未执行完毕而同键重试已到达，v2 服务端返回 HTTP 409 与 `ERR_IDEMPOTENCY_4091`（表示 `in_progress`），客户端应在 300ms 后重试查询原结果，避免并发穿透落库。
