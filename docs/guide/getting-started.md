---
title: 环境准备与全景路线
order: 1
sidebar: false
description: 配置 Python uv 与 VitePress 双栈开发环境，一图掌握 LangChain 大家族 16 个实验单元与 OpsPilot 综合实战路线。
---

# 环境准备与全景路线

本教程采用**单仓一体**架构：顶栏按学习阶段划分为 **核心基础**、**检索与协作**、**生产部署** 与 **综合实战** 四个独立导航域，切入任一阶段后左侧仅展示该阶段的精简目录；每个实验单元（Lab）均对应仓库 `labs/` 下独立可运行的 Python 工程，文档中的所有核心代码均直接切片引用自实测通过的源码文件。

## 分域课程入口

<VpCardGrid cols="2">
  <VpCard
    title="第 1 篇 · 单 Agent 与原语"
    desc="Lab 01–03：模型工厂、强契约工具、中间件护栏与动态路由。"
    icon="i-lucide-cpu"
    badge="核心基础"
    link="/guide/01-foundations/"
  />
  <VpCard
    title="第 2 篇 · LangGraph 状态机"
    desc="Lab 04–07：StateGraph 编排、多模式流式、检查点时间旅行与长期记忆。"
    icon="i-lucide-git-branch"
    badge="核心基础"
    link="/guide/02-langgraph/"
  />
  <VpCard
    title="第 3 篇 · RAG 与 MCP 生态"
    desc="Lab 08–10：Milvus 混合精排、自反思检索拒答与内置双传输 MCP。"
    icon="i-lucide-database"
    badge="检索与协作"
    link="/guide/03-rag-and-mcp/"
  />
  <VpCard
    title="第 4 篇 · 多智能体与 Deep Agents"
    desc="Lab 11–13：人工介入审批、四大协作拓扑与深度智能体沙箱规划。"
    icon="i-lucide-network"
    badge="检索与协作"
    link="/guide/04-multi-agent/"
  />
  <VpCard
    title="第 5 篇 · 观测、评测与服务化"
    desc="Lab 14–16：Phoenix / Langfuse 追踪、四维评测裁判与 FastAPI SSE 网关。"
    icon="i-lucide-activity"
    badge="生产部署"
    link="/guide/05-production/"
  />
  <VpCard
    title="第 6 篇 · 综合实战 OpsPilot"
    desc="Capstone 01–04：企业级研发故障应急与变更审批多智能体平台全栈交付。"
    icon="i-lucide-rocket"
    badge="综合实战"
    badgeType="info"
    link="/guide/06-capstone/"
  />
</VpCardGrid>

## 课程全景思维导图

```markmap height=420px
# LangChain Learning 实战路线
## 第 1 篇 · LangChain v1 原语与单 Agent
- Lab 01 · 工单分诊与结构化工具 Agent
- Lab 02 · Middleware 护栏与上下文压缩
- Lab 03 · 海量工具检索与模型智能路由
## 第 2 篇 · LangGraph 状态机内核
- Lab 04 · StateGraph 编排与 Command 路由
- Lab 05 · 多模式流式输出与自定义事件
- Lab 06 · 检查点、时间旅行与 Functional API
- Lab 07 · 跨线程长期记忆 Store 与语义回忆
## 第 3 篇 · Agentic RAG 与 MCP 生态
- Lab 08 · Milvus 混合检索与百炼精排
- Lab 09 · 自反思 Agentic RAG 状态机
- Lab 10 · 内置 langchain[mcp] 与双传输 Server
## 第 4 篇 · HITL、多智能体与 Deep Agents
- Lab 11 · Human-in-the-Loop 审批流与幂等铁律
- Lab 12 · 四大多智能体协作拓扑与子图隔离
- Lab 13 · Deep Agents 规划、文件系统与 Skills
## 第 5 篇 · 可观测性、评测与服务化
- Lab 14 · Arize Phoenix / Langfuse 全链路追踪
- Lab 15 · Agent 多维自动化 Eval 与回归
- Lab 16 · Agent 服务化、SSE 网关与韧性加固
## 第 6 篇 · 综合实战 OpsPilot
- 企业级研发故障应急与变更审批多智能体平台
```

## 单仓双栈协作链路

```mermaid
flowchart LR
    Doc["VitePress 文档底座 (docs/)"] -->|<<< 单一信源切片| Shared["公共底座包 (packages/shared)"]
    Doc -->|<<< 单一信源切片| Labs["实验单元 (labs/lab-01..16)"]
    Shared --> Labs
    Shared --> Capstone["综合实战 (capstone/OpsPilot)"]
    Labs -->|pytest 离线+真网校验| CI["双栈自动化 CI 门禁"]
```

<VpImage
  light="/images/smoke/architecture-light.svg"
  dark="/images/smoke/architecture-dark.svg"
  alt="单仓双栈架构双模图"
  caption="单仓双栈架构示意图（随右上角深浅主题切换自动无缝交替）"
  width="640px"
/>

## 快速启动与环境自检

```bash
# 1. 复制环境配置契约（仅填 DASHSCOPE_API_KEY 即可开箱直连百炼全系列模型）
cp .env.example .env

# 2. 同步 Python uv 工作区依赖并执行脱敏环境自检
uv sync --all-packages
uv run lc-doctor

# 3. 运行离线确定性单元测试（无需 API Key 与外网）
uv run pytest

# 4. 启动本地文档站点实时预览
pnpm install
pnpm docs:dev
```

## 单一信源配置契约源码预览

下方代码块直接引用自仓库公共底座包 `packages/shared/src/langchain_learning/config.py`，一旦源码变更，文档将在开发期热重载并在构建期同步校验：

<<< @/../packages/shared/src/langchain_learning/config.py#settings-preview{1-10 python}[packages/shared/src/langchain_learning/config.py]

更多环境变量明细与外部中间件回退规则，请参阅 [环境配置契约速查](/reference/env-contract)。
