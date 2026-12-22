---
doc_id: auth-signing-v2
api_version: v2
category: security
title: 认证鉴权与请求防重放规范（v2 现行版）
---

# 认证鉴权与请求防重放规范（v2 现行）

## 短期令牌与签名头

API v2 统一采用 OAuth2 Bearer 短期访问令牌（有效期 15 分钟），对高危写接口叠加 `X-Request-Timestamp` 与 `X-Signature-256`（基于 HMAC-SHA256 对方法、路径、时间戳与请求体摘要签名）。

## 时钟偏移与错误码 ERR_AUTH_4013

网关仅接受与服务器时钟偏差在正负 300 秒内的签名请求；超出时间窗或签名校验失败时返回 HTTP 401 与错误码 `ERR_AUTH_4013`。客户端遇到 `ERR_AUTH_4013` 时严禁盲目重试，必须先检查本机 NTP 时钟同步与令牌刷新逻辑。
