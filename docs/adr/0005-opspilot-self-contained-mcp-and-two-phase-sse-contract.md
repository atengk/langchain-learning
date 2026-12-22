# 0005：OpsPilot 综合实战自举双传输 MCP、防污染记忆闭环与两段式 SSE 契约

status: accepted

在 [ADR-0001](./0001-model-storage-factory-and-fallback-contract.md) 至 [ADR-0004](./0004-observability-isolation-and-redis-cache-contract.md) 确立全仓**模型工厂（Model Factory）**、**存储工厂（Storage Factory）**与**观测上下文（Observability Context）**契约的基础上，我们对第 6 篇 `OpsPilot` **综合实战（Capstone）**确立四项核心架构边界：本地双传输 FastMCP 共享单份 WAL SQLite 运行态并由统一异步运行时默认一键自举；主图采用 5 节点主干加 2 个状态隔离全异步专家子图而不强行嵌套**深度智能体（Deep Agent）**；所有终态统一经复盘节点留痕但仅成功复验的终态允许回写**长期记忆存储（Memory Store）**；Web 服务化采用“命中中断即优雅收束 + 审批恢复原线程续流”的两段式原生 SSE 协议，并由 FastAPI 直接交付零构建单文件内嵌亮/暗双模控制台。

## Considered Options

- **双传输 MCP 共享 WAL SQLite 运行态并默认自举 vs 各自独立静态桩 / 手工多终端预启**：`telemetry-mcp`（Streamable HTTP 只读遥测）与 `changeops-mcp`（本地 `stdio` 受控变更与幂等账本）若各自维护互不相通的模拟数据，无法真实验证变更执行后服务健康状态从 `critical/degraded` 翻转为 `healthy` 的闭环；而强制用户手工预启多个服务端又会破坏零门槛开箱体验与 CI 自动化。改为两者共享同一份本地 WAL SQLite 运行态数据库，提供 `open_opspilot_runtime(...)` 默认自动拉起本地回环服务并通过 `MCPConfig` + `Path(...)` 启动 `stdio` 子进程，同时保留独立启动脚本与外部 URL 覆写能力。
- **5 节点主干 + 2 个状态隔离全异步子图 vs 强行嵌套 `create_deep_agent` 或新增第 6 节点**：`langchain[mcp]` 产出的工具为纯异步，且 `OpsPilot` 的核心目标是把第 1–5 篇主线能力（Middleware、StateGraph、`Send` 并行子图、Checkpointer/Store、Milvus Agentic RAG、双传输 MCP、HITL、观测、Eval 与 SSE 服务化）无缝串联。排除在 `postmortem_writer` 强行引入 `deepagents` 依赖增加冗余抽象与延迟，并排除拆分独立 `verify_health` 第 6 节点；改为保持 5 节点主干，由 `change_executor` 在 Redis/内存并发锁与 SQLite 持久幂等账本双重护航下执行变更，并在同节点尾段调用只读 `telemetry-mcp` 复验健康翻转。
- **全终态统一经 `postmortem_writer` 留痕 + 仅 `resolved` 回写长期记忆 vs 熔断直跳 `END` 或全量回写**：当审批达到 `replan_count >= 2` 熔断（`aborted`）或证据不足判定只读升级（`escalated`）时，直接跳至 `END` 会缺失生产必需的审计复盘记录；但若将未验证或被驳回的方案一并写入**长期记忆存储（Memory Store）**，会污染后续线程的语义回忆并诱导自增强幻觉。改为所有终态统一流向 `postmortem_writer` 生成结构化审计报告，严格限定仅当终态为 `resolved`（执行成功且遥测复验健康）时才写入 `("opspilot", "postmortems", service)` 命名空间。
- **两段式原生 SSE + 零构建内嵌单页控制台 vs 单条 WebSocket 长连接 + 独立前端子项目**：**人工介入（Human-in-the-Loop）**审批可能持续数分钟至数小时，保持单条 HTTP/SSE 或 WebSocket 长连接等待极易受网关超时与代理断连影响；另建独立 Node/Vite 前端工程也会污染单仓 Python 主线与根 `pnpm` **文档底座（Doc Site）**。改为复用 FastAPI 原生 `EventSourceResponse`：`POST /api/v1/incidents/stream` 在到达 `approval_gate` 推送 `interrupt` 事件后优雅结束连接，前端展示审批表单并在提交时调用 `POST /api/v1/incidents/{thread_id}/resume` 以原线程 SSE 续流（配合 `GET /api/v1/incidents/{thread_id}` 支持刷新恢复），控制台则以单文件原生 HTML/CSS/ES Module 由 `GET /` 内嵌交付并内置亮/暗双模主题切换。

## Consequences

- `capstone/pyproject.toml` 独立声明 `fastmcp`、`fastapi`、`uvicorn`、`httpx`、`rich`、`agentevals`、`openevals` 与 `langgraph-cli[inmem]` 依赖，严禁反向耦合至 `packages/shared`，且不引入 `deepagents` 或独立前端构建工具链。
- `capstone/langgraph.json` 必须导出与生产网关完全同源的主图工厂（不传入自定义 Checkpointer/Store，交由 `langgraph-cli[inmem]` 托管持久化并在内部懒自举本地仿真 MCP 与 Milvus 语料库），杜绝研发图与生产图分叉。
- 全部**检查点（Checkpointer）**、**长期记忆存储（Memory Store）**、**向量知识库（Vector Knowledge Base）**与 Redis 缓存/限流/幂等键继续严格遵守 `opspilot` 逻辑前缀隔离、全链路 `redact_text` 脱敏及 [ADR-0001](./0001-model-storage-factory-and-fallback-contract.md)–[ADR-0004](./0004-observability-isolation-and-redis-cache-contract.md) 的本地回退与 Fail-Fast 契约。
