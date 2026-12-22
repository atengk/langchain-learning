# 分块实施路线与工作流衔接指南（Implementation Roadmap）

当准备按块推进 **Lab 02–16** 或 **`OpsPilot` 综合实战**（执行 `/grill-with-docs → /to-spec → /to-tickets → 逐个 /implement`）时查阅本文件。各实验单元的详细技术栈与 6 段式正文规范见 [`authoring-playbook.md`](./authoring-playbook.md)，共享工厂与降级契约见 [`ADR-0001`](../adr/0001-model-storage-factory-and-fallback-contract.md)。

## 1. 交付切块与前置依赖总表

每块（Block）对应 **1 次 `/grill-with-docs` 访谈 → 1 份 GitHub Spec Issue → 2–5 张垂直切片 Ticket**，严禁把多篇混入单份超大 Spec 或按“代码/文档/画图”横切拆票：

| 交付块 | 范围 | 前置共享底座依赖（必要时拆为首张阻塞 Ticket） | 建议垂直切片数 | Spec Issue | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Block 0 · 黄金样板** | 双栈底座 + 视觉流水线 + **Lab 01** | 模型工厂、五层脱敏、离线测试替身（已完成） | — | [#1](https://github.com/atengk/langchain-learning/issues/1) / [#9](https://github.com/atengk/langchain-learning/issues/9) | ✅ 已合入 `main`（`db4e3b3`） |
| **Block 1 · 第 1 篇收尾** | **Lab 02**（Middleware 护栏）+ **Lab 03**（动态工具检索与路由） | 无（直接复用现有模型工厂） | 2 张（1 Lab = 1 票） | [#14](https://github.com/atengk/langchain-learning/issues/14) | ✅ 已合入 `main`（`#15`、`#16` 已收口） |
| **Block 2 · 第 2 篇 LangGraph 内核** | **Lab 04–07**（StateGraph / 流式 / 检查点 / 长期记忆） | `packages/shared` 落地 `Checkpointer`（`SqliteSaver`↔`PostgresSaver`）与 `Store`（`SqliteStore`↔`PostgresStore`）工厂 | 5 张（1 底座 + 4 Lab） | [#17](https://github.com/atengk/langchain-learning/issues/17) | ✅ 已合入 `main`（`#18`–`#22` 已收口） |
| **Block 3 · 第 3 篇 RAG 与 MCP** | **Lab 08–10**（Milvus 混合精排 / Agentic RAG / 内置 MCP） | `packages/shared` 落地 `Milvus` 向量库工厂；引入 `milvus-lite>=3.2.0`、`langchain[mcp]`、`fastmcp` | 4 张（1 底座 + 3 Lab） | [#23](https://github.com/atengk/langchain-learning/issues/23) | ✅ 已合入 `main`（`#24`–`#27` 已收口） |
| **Block 4 · 第 4 篇多智能体与 Deep Agents** | **Lab 11–13**（HITL 审批 / 四大协作拓扑 / Deep Agents） | 依赖 Block 2 `Checkpointer`；仅 Lab 13 引入 `deepagents` 依赖 | 3 张（1 Lab = 1 票） | [#28](https://github.com/atengk/langchain-learning/issues/28) | ✅ 已合入 `main`（`#29`–`#31` 已收口） |
| **Block 5 · 第 5 篇可观测、评测与服务化** | **Lab 14–16**（Phoenix+Langfuse / Eval / FastAPI SSE+Redis） | `packages/shared` 落地 `Redis` 缓存限流工厂与 OTel/Phoenix/Langfuse 挂载点；引入 `fastapi`、`langgraph-cli[inmem]` | 4 张（1 底座 + 3 Lab） | [#32](https://github.com/atengk/langchain-learning/issues/32) | ✅ 已合入 `main`（`#33`–`#36` 已收口） |
| **Block 6 · 第 6 篇综合实战 `OpsPilot`** | `capstone/` 全栈平台 + `docs/guide/06-capstone/` 4 篇递进文档 | 依赖 Block 1–5 全部底座；按“领域底座+双 FastMCP+文档 01 → 5 节点主图+双并行子图+文档 02 → HITL 审批+双重幂等+Rich CLI → 两段式 SSE+内嵌 Web 控制台+文档 03 → 观测评测门禁+文档 04 收官”纵向切片 | 5 张 | [#37](https://github.com/atengk/langchain-learning/issues/37) | ✅ 已合入 `main`（`#38`–`#42` 已收口） |

> 每当某块产出 Spec Issue 或交付合入 `main` 时，同步更新上表的 `Spec Issue` 与 `状态` 列。

## 2. 垂直切片口径与预置测试接缝（供 `/to-spec` 与 `/to-tickets` 直接复用）

### 活样板唯一锚点

每张 Lab 切片交付形态严格对齐 **Lab 01 黄金样板**：
- 工程目录：[`labs/lab-01-structured-agent/`](../../labs/lab-01-structured-agent/)（`pyproject.toml` + 带 `# region` 源码 + 离线/`@pytest.mark.live` 双层测试 + `capture.py`）
- 视觉资产：[`docs/diagrams/lab-01/triage-arch.drawio`](../diagrams/lab-01/triage-arch.drawio) + `docs/public/images/lab-XX/*-{light,dark}.webp`
- 教程正文：[`docs/guide/01-foundations/01-structured-agent.md`](../guide/01-foundations/01-structured-agent.md)（6 段式结构、理论 ≤ 25%、核心代码 100% 经 `<<<` 切片引用）

### 切片拆分红线

1. **共享底座前置阻塞**：若同块多个 Lab 共用新的 `Storage Factory` 或观测原语，将其拆为本块第 1 张独立 Ticket（TDD + 离线单测 + 必要时真实容器/外部实例 `@pytest.mark.live` 冒烟），用原生 `blocked-by` 阻塞下游 Lab Ticket。
2. **单 Lab 端到端闭环**：每张 Lab Ticket 必须是一条完整垂直切片（代码 → 单测 → `capture.py` 实跑双模出图 → 6 段式文档 → 双栈门禁与子路径页面巡检），单票体量控制在单个全新上下文窗口内可一次交付。

### 推荐最高测试接缝（Testing Seams）

在 `/to-spec` 确认测试接缝时，优先复用以下三层既有边界，避免为内部私有实现写脆弱白盒单测：
1. **公共工厂接缝（`packages/shared`）**：`get_chat_model` / `get_embeddings` / `get_reranker` 与各 `Storage Factory` 上下文管理器（通过 `monkeypatch` 隔离环境变量，验证默认本地回退、Fail-Fast 与前缀隔离）。
2. **实验单元公开入口接缝（`labs/lab-XX`）**：`build_*_agent(model=ScriptedToolChatModel(...))` 或顶层 `run_*` / 编译后 `graph.invoke`（离线注入测试替身验证工具轨迹、状态流转、中断恢复与强类型终态；`@pytest.mark.live` 跑阿里云百炼真网冒烟）。
3. **文档与视觉交付接缝（`docs/`）**：`pnpm run typecheck` + `BASE_PATH=/langchain-learning/ pnpm run build` + `scripts/visual_pipeline.py` 双模出图与目视复核。

## 3. 按块执行标准节奏与启动模板

### 块级推进四步法

1. **定案（同一会话）**：新开会话发起 `/grill-with-docs`，仅聚焦当前 1 个 Block 的边界、微场景细节与新术语（新术语即时写入 `CONTEXT.md`，不可逆权衡沉淀为新 ADR）；访谈结束后**在同一会话直接执行 `/to-spec`** 发布 Spec Issue（带 `ready-for-agent` 标签）。
2. **拆票（同一会话或新会话）**：对刚生成的 Spec Issue 执行 `/to-tickets #<Spec号>`，按上文垂直切片口径产出带 `blocked-by` 依赖边的子 Issue。
3. **逐票实施（每票新开会话）**：按依赖前沿每次清理上下文并执行 `/implement #<Ticket号>`（建议传完整 `atengk/langchain-learning#<号>` 防编号歧义）。
4. **单票收口与解锁（必做人工/确认检查）**：
   - `/implement` **不会自动关闭 GitHub Issue 或勾选 `- [ ]`**，也不会自动消化 `code-review` 全部建议；
   - 每张 Ticket 完成后核验双栈门禁与双模视觉成品、按需执行代码评审修复并提交推送，**随后显式关闭该 Issue**，下游被 `blocked-by` 阻塞的 Ticket 才会解锁进入下一轮实施。

### 推荐块级启动话术

```text
/grill-with-docs 准备启动 Block 1（第 1 篇收尾：Lab 02 Middleware 生产护栏与上下文工程 + Lab 03 海量工具动态检索与模型智能路由）。请先阅读 AGENTS.md、docs/agents/roadmap.md 与 docs/agents/authoring-playbook.md，对照 Lab 01 黄金样板逐项敲定两个实验单元的工程微场景、关键接口与测试接缝。
```
