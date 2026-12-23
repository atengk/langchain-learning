---
title: 第 5 篇 · 生产级可观测性、评测与服务化
sidebarTitle: 第 5 篇 · 观测、评测与服务化
order: 50
description: 从 Arize Phoenix 与 Langfuse v5 双隔离观测上下文与跨中断单 Trace 串联，到四维自动化基准评测与 CI 门禁，再到 FastAPI 原生 SSE 流式网关与 Redis 8 高并发弹性护栏。
---

# 第 5 篇 · 生产级可观测性、评测与服务化

完成单智能体护栏（第 1 篇）、LangGraph 状态机与持久化内核（第 2 篇）、Agentic RAG 与 MCP 生态（第 3 篇）以及多智能体与 Deep Agents（第 4 篇）后，本篇聚焦将 AI Agent 真正推向生产运维与高并发线上服务的三块核心基石：

1. **[Lab 14 · Arize Phoenix、Langfuse v5 断点串联与 OTel 可观测](/guide/05-production/14-observability-tracing)**：基于公共底座的双隔离**观测上下文（Observability Context）**，以“发布前变更巡检与人工审批”微场景串联 OpenInference 慢节点耗时火焰图、Langfuse v5 基于确定性 `trace_id` 的跨中断单 Trace 归并，以及零外网 OTel 内存 Span 树与脱敏回归断言。
2. **[Lab 15 · 四维自动化评测与模型 / Prompt A/B 基准](/guide/05-production/15-agent-evaluation)**：基于官方 `agentevals` 四模式**执行轨迹（Trajectory）**匹配、Pydantic 终态安全断言、固定高能力档位结构化 Rubric **评测裁判（LLM-as-a-Judge）**与延迟/Token 统计，真实对比 `qwen4-max` ↔ `qwen3.8-flash` 及 Prompt v1/v2 并构建 `--min-pass-rate` CI 质量门禁。
3. **[Lab 16 · FastAPI 原生 SSE 流式网关与 Redis 8 弹性护栏](/guide/05-production/16-serving-and-resilience)**：结合 `langgraph dev` 本地研发入口与 FastAPI 原生 `fastapi.sse.EventSourceResponse`，接入公共 Redis 8 双模工厂落地规范化响应缓存、原子 Lua 滑动窗口限流、`Idempotency-Key` 并发防重与边界鉴权超时加固。

> 开始前请确认已完成 [环境准备与全景路线](/guide/getting-started) 中的 `uv sync --all-packages` 与 `.env` 配置，并可执行 `uv run lc-doctor` 查看 `phoenix_observability`、`langfuse_observability` 与 `cache_backend` 脱敏状态位。
