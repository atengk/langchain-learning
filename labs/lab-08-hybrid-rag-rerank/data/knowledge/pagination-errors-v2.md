---
doc_id: pagination-errors-v2
api_version: v2
category: protocol
title: 游标分页与统一错误体规范（v2 现行版）
---

# 游标分页与统一错误体规范（v2 现行）

## 游标分页契约

API v2 列表接口禁用深翻页 `offset`，统一使用不透明游标 `cursor_token` 与 `page_size`（默认 20，上限 100）。若游标已过期或被篡改，服务端返回 HTTP 400 与错误码 `ERR_CURSOR_4007`，调用方应重置游标重新拉取首页。

## 统一错误响应体结构

所有 v2 错误响应均返回标准 JSON 字段：`error_code`（机器可读错误码）、`message`（面向开发者的中文诊断说明）、`retryable`（布尔值）与 `trace_id`（32 位 W3C 追踪标识）。客户端应严格以 `error_code` 与 `retryable` 决策重试，严禁通过正则匹配自然语言 `message`。
