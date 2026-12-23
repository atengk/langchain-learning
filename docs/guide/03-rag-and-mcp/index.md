---
title: 第 3 篇 · Agentic RAG 与 MCP 生态
sidebarTitle: 第 3 篇 · RAG 与 MCP 生态
order: 30
description: 从 Milvus 标量过滤混合检索与百炼二阶段精排，到 LangGraph 自反思零幻觉 Agentic RAG 状态机，再到 LangChain 1.7 内置 langchain[mcp] 双传输工具桥接。
---

# 第 3 篇 · Agentic RAG 与 MCP 生态

在掌握单智能体护栏（第 1 篇）与 LangGraph 状态机内核（第 2 篇）后，本篇聚焦生产级外部知识检索与标准协议工具生态，帮助工程团队打通**向量知识库（Vector Knowledge Base）**与企业跨系统能力桥接：

1. **[Lab 08 · Milvus 混合检索与百炼二阶段精排](/guide/03-rag-and-mcp/08-hybrid-rag-rerank)**：基于公共双模 Milvus **存储工厂（Storage Factory）**（`milvus-lite` ↔ Milvus `v2.4~v2.6+`），落地多版本 API 规范 Markdown 两段式切分、标量元数据过滤（`api_version == "v2"`）、稠密 + 双语稀疏原生 `hybrid_search(RRFRanker)` 对照与百炼 `gte-rerank-v2` 二阶段精排溯源合成。
2. **[Lab 09 · 自反思 Agentic RAG 状态机与零幻觉拒答](/guide/03-rag-and-mcp/09-agentic-rag)**：基于独立《企业数据合规与生产故障处置手册》语料与公共 Milvus 混合检索底座，以 6 节点 LangGraph `StateGraph` 串联混合检索、结构化相关性评分、有界查询改写、纯确定性引用核验与越界提问诚实拒答熔断。
3. **[Lab 10 · 内置 `langchain[mcp]` 与双传输 FastMCP 桥接](/guide/03-rag-and-mcp/10-mcp-integration)**：严格使用 LangChain 1.7 主包内置 `MCPAdapter` / `MCPToolArtifact`，自建本地 `stdio` 只读 SQLite 资产库与网络 `Streamable HTTP` 故障工单 FastMCP 服务端，实证路径安全校验、纯异步跨服务工具聚合、`MCPConfig` 命名空间前缀隔离与协议级 `status="error"` 容错自愈。

> 开始前请确认已完成 [环境准备与全景路线](/guide/getting-started) 中的 `uv sync --all-packages` 与 `.env` 配置。
