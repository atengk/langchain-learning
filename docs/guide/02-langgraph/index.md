---
title: 第 2 篇 · LangGraph 状态机内核
sidebarTitle: 第 2 篇 · LangGraph 状态机
order: 20
description: 深入 LangGraph 1.3 状态机编排、Command 动态路由、四通道原生流式输出、双模检查点时间旅行与跨线程长期记忆存储。
---

# 第 2 篇 · LangGraph 状态机内核

本篇下沉到 LangChain 1.7 `create_agent` 之下的核心执行引擎 **LangGraph 1.3**，系统掌握可审计、可恢复、可流式观测且具备跨线程记忆的生产级状态机内核：

1. **[Lab 04 · StateGraph 编排、Command 路由与循环熔断](/guide/02-langgraph/04-stategraph-routing)**：自动化 PR 变更审查与分级修复 6 节点状态机（含双终态收敛节点）、`operator.add` Reducer 历史留痕、`add_conditional_edges` 与 `Command[Literal[...]]` 混合路由分工及 `max_revisions` 循环熔断。
2. **[Lab 05 · 多模式流式输出与自定义事件](/guide/02-langgraph/05-streaming-events)**：生产 API 延迟排障终端、`messages` / `updates` / `tools`（`ToolRuntime.emit_output_delta`） / `custom`（`get_stream_writer`）四通道同步/异步拆流与工具异常降级实证。
3. **[Lab 06 · 检查点持久化、时间旅行与 Functional API](/guide/02-langgraph/06-checkpoints-time-travel)**：复用公共双模 `open_checkpointer`（`SqliteSaver`↔`PostgresSaver`）、`durability="sync"` vs `"exit"` 硬崩溃续跑对照、`get_state_history` + `update_state` 历史分叉重放及 `@entrypoint`/`@task` 紧凑对比。
4. **[Lab 07 · 跨线程长期记忆 Store 与语义回忆](/guide/02-langgraph/07-long-term-memory)**：单图协同挂载公共 `open_checkpointer` 与启用语义检索的 `open_store`（`sqlite-vec`↔`pgvector`）、三层命名空间隔离、`Runtime` 自动语义回忆与 `ToolRuntime.store` 幂等偏好更新。

> 开始前请确认已完成 [环境准备与全景路线](/guide/getting-started) 中的 `uv sync --all-packages` 与 `.env` 配置。
