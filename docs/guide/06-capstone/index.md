---
title: 第 6 篇 · 综合实战 OpsPilot
sidebarTitle: 第 6 篇 · 综合实战 OpsPilot
order: 60
description: 将第 1–5 篇全部工程模式串联为 100% 仓库自包含的企业级研发故障应急与变更审批多智能体平台 OpsPilot，涵盖 Milvus 混合精排、共享 WAL 双传输 MCP、并行隔离子图、三态 HITL 审批、两段式 SSE 服务化与四维评测门禁。
---

# 第 6 篇 · 综合实战 OpsPilot

完成单智能体护栏（第 1 篇）、LangGraph 持久状态机内核（第 2 篇）、Agentic RAG 与内置 MCP 生态（第 3 篇）、**人工介入（Human-in-the-Loop）**与多智能体协作（第 4 篇）以及可观测、评测与服务化（第 5 篇）后，本篇将全部 16 个**实验单元（Lab）**的工程能力收束为一套端到端、100% 仓库自包含的企业级研发故障应急与变更审批多智能体平台——**`OpsPilot`**。

## 四篇递进实战路线

1. **[01 · 架构全景、运维语料与双传输 MCP 底座](/guide/06-capstone/01-architecture-and-domain)**：确立 `OpsPilot` 四层全景架构与强类型领域契约，落地 7 篇运维语料入库 Milvus **向量知识库（Vector Knowledge Base）**混合精排，以及共享 WAL SQLite 运行态的 `telemetry-mcp`（Streamable HTTP）与 `changeops-mcp`（本地 `stdio`）闭环联动与统一异步运行时自举。
2. **[02 · 5 节点主图与 Send 双并行隔离专家子图](/guide/06-capstone/02-multi-agent-rag-mcp)**：构建全异步主干状态机、跨线程历史复盘语义回忆、遥测调查与处置手册调研双状态隔离编译子图，以及高能力档位应急方案规划。
3. **[03 · 三态人工审批、双重幂等与两段式 SSE 服务化](/guide/06-capstone/03-hitl-streaming-serving)**：落地强校验三态审批与重规划熔断、Redis/内存并发锁加 SQLite 持久账本双重幂等、防污染长期记忆闭环、Rich 流式终端、FastAPI 原生两段式 SSE 网关、零构建内嵌双模 Web 控制台以及同源 `langgraph dev` 入口。
4. **[04 · 跨中断追踪、四维评测 CI 门禁与双模切换交付](/guide/06-capstone/04-observability-eval-delivery)**：打通 Arize Phoenix 与 Langfuse v5 跨审批中断单 Trace 串联、`opspilot-eval` 六用例四维评测门禁，以及本地零依赖与外部 PostgreSQL / Milvus / Redis 8 的生产切换交付清单。

> 开始前请确认已在仓库根目录执行 `uv sync --all-packages` 与 `uv run lc-doctor`，详见 [环境配置契约](/reference/env-contract)。
