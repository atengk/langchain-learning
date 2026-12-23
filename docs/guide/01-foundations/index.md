---
title: 第 1 篇 · LangChain v1 工程原语与单 Agent
sidebarTitle: 第 1 篇 · 单 Agent 与原语
order: 10
description: 基于 LangChain 1.7 create_agent、强契约工具、结构化输出与 Middleware 构建可测试、可容错的生产级单智能体。
---

# 第 1 篇 · LangChain v1 工程原语与单 Agent

本篇聚焦 **LangChain 1.7** 构建在 LangGraph 运行时之上的高内聚单智能体范式，跳过过时的 `AgentExecutor` 与旧版链，直奔真实业务系统最先遇到的三大工程命题：

1. **[Lab 01 · 工单智能分诊与工具调用 Agent](/guide/01-foundations/01-structured-agent)**：统一模型工厂、`create_agent` + `ToolStrategy` 强类型结构化输出、工具可恢复错误契约与离线确定性单测。
2. **[Lab 02 · Middleware 生产护栏与上下文工程](/guide/01-foundations/02-middleware-guardrails)**：洋葱中间件栈、三向 PII 脱敏与身份证硬阻断、工具/模型重试与主备降级、长对话摘要与交易流水裁剪。
3. **[Lab 03 · 海量工具动态检索与模型智能路由](/guide/01-foundations/03-dynamic-tools-routing)**：96 工具 8 域运维目录、`ToolSearchMiddleware` 中英双语/语义动态检索、`ModelRouterMiddleware` 百炼双档路由与三层 RBAC 纵深隔离。

> 开始前请确认已完成 [环境准备与全景路线](/guide/getting-started) 中的 `uv sync --all-packages` 与 `.env` 配置。
