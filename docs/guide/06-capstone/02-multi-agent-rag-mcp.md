---
title: 02 · 5 节点主图与 Send 双并行隔离专家子图
sidebarTitle: 02 · 主图编排与双并行子图
order: 2
description: 落地 OpsPilot 全异步 5 节点主干状态机、跨线程历史复盘语义回忆、Send 并行扇出双状态隔离编译子图（遥测 MCP+Middleware 与 Milvus 自反思 Agentic RAG），以及高能力档位受控应急方案规划。
---

# 02 · 5 节点主图与 Send 双并行隔离专家子图

## 1. 业务场景与交付目标

拥有 Milvus **向量知识库（Vector Knowledge Base）**与共享 WAL 双传输 MCP 底座（[01 · 架构全景与底座](/guide/06-capstone/01-architecture-and-domain)）后，下一步核心挑战在于如何将“历史复盘回忆 + 实时遥测排查 + 手册自反思检索 + 受控变更规划”编排成一条低延迟、防污染、可审计的异步多智能体流水线：

1. **避免原始日志与检索草稿撑爆主上下文**：遥测工具会吐出多条原始错误堆栈与发布流水，RAG 调研也可能经历多轮粗排与改写。若把所有中间消息直接塞回主图共享状态，下游规划节点不仅 Token 成本激增，还容易被噪音干扰产生幻觉。
2. **阻断低置信场景下的猜测性生产变更**：当告警属于运维手册未收录的未知异常（如跨机房时钟漂移或未知第三方证书错配）时，系统必须诚实收口为 `grounded=False` 与 `requires_execution=False`，严禁凭空猜测高危回滚或扩容。

本章在 `capstone/src/opspilot/` 中交付完整的编排核心：

- **5 节点全异步主干状态机骨架**：完整注册 `triage_supervisor`、`remediation_planner`、`approval_gate`、`change_executor` 与 `postmortem_writer` 五大主干节点，并在分诊、双子图与规划阶段通过 `get_stream_writer()` 发射规范化 `custom` 进度流。
- **跨线程语义回忆 + `Send` 双并行隔离专家子图**：`triage_supervisor`（`fast` 档位）先从**长期记忆存储（Memory Store）**命名空间 `("opspilot", "postmortems", service)` 召回历史成功复盘，再通过 `Send` 并行扇出至 `telemetry_investigator`（`create_agent` + `ToolCallLimitMiddleware` 熔断 + 异步日志脱敏中间件）与 `runbook_researcher`（Milvus 混合精排 + 相关性评判 + 至多 1 次查询改写）两路独立编译子图。
- **版本化应急方案规划与低置信安全兜底**：`remediation_planner`（`smart` 档位）综合双专家投影结论与可选上轮驳回理由，输出带递增版本号与 `{incident_id}:v{plan_version}` 幂等键的强类型 `RemediationPlan`。

### 一键运行命令

```bash
# 1. 使用真实阿里云百炼（qwen3.8-flash + qwen4-max）端到端实跑并行排障与规划
uv run opspilot-cli --mode plan --scenario standard-rollback

# 2. 零外网离线测试替身模式演练全部 3 条内置故障剧本
uv run opspilot-cli --mode plan --scenario standard-rollback --offline
uv run opspilot-cli --mode plan --scenario replan-and-edit --offline
uv run opspilot-cli --mode plan --scenario memory-and-escalate --offline
```

---

## 2. 核心架构图与机制精讲

<VpImage
  light="/images/capstone/opspilot-graph-light.webp"
  dark="/images/capstone/opspilot-graph-dark.webp"
  alt="OpsPilot 5 节点全异步主图与 Send 双并行状态隔离专家子图拓扑图"
  caption="OpsPilot 编排拓扑：跨线程记忆回忆 -> Send 并发双隔离子图 -> 公开结论投影汇聚 -> 版本化应急规划与下游审批门控"
/>

### 主图与双子图状态隔离边界对照

| 编排单元 | 模型档位 / 核心引擎 | 内部私有状态（零泄漏至父图） | 归并回主图的公开投影契约 |
| :--- | :--- | :--- | :--- |
| **`triage_supervisor`** | `fast` + `Memory Store` | 无（按 `("opspilot", "postmortems", service)` 只读检索） | `triage`（`TriageBrief`，确定性并入真实召回的历史复盘键） |
| **`telemetry_investigator`** | `fast` + `create_agent` + `telemetry-mcp` + 熔断/脱敏 MW | `telemetry_private_messages`、`raw_tool_logs`、`tool_calls_executed`、`tool_limit_hit`、`middleware_events` | 仅归并 `telemetry`（`TelemetryFinding`）与单行 `trace_log` |
| **`runbook_researcher`** | `fast` + `Milvus` RRF 精排 + 自反思循环（`max_rewrites=1`） | `current_query`、`tried_queries`、`rewrite_count`、`raw_candidate_docs`、`grade_feedback` | 仅归并 `runbook`（`RunbookEvidence` 含 `grounded` 与引用）与单行 `trace_log` |
| **`remediation_planner`** | `smart` 结构化输出 + 确定性版本/幂等键注入 | 无（消费双专家投影与可选 `last_rejection_reason`） | `plan`（`RemediationPlan`）与递增 `plan_version`；无依据强制 `requires_execution=False` |

---

## 3. 单一信源分步实现

### 3.1 遥测调查隔离编译子图（MCP + 熔断与脱敏护栏）

`telemetry_investigator` 通过自定义 `TelemetryRedactionMiddleware`（同步/异步对称拦截工具返回并调用 `redact_text`）叠加官方 `ToolCallLimitMiddleware(run_limit=..., exit_behavior="continue")` 防止模型无限调用只读工具，最后经独立归纳节点将私有日志收敛为强类型 `TelemetryFinding`：

<<< @/../capstone/src/opspilot/subgraphs.py#telemetry-subgraph{python}[capstone/src/opspilot/subgraphs.py]

### 3.2 处置手册自反思 Agentic RAG 编译子图

`runbook_researcher` 维护独立的检索与改写状态：先以标量过滤 `service in [target, "platform"]` 执行异步 Milvus 混合精排，再由评分节点严格判定证据相关性；仅在 `relevant=False` 且未达 `max_rewrites` 上限时执行 1 次查询改写重试，若依然缺乏权威依据则清空推荐动作并诚实输出 `grounded=False`：

<<< @/../capstone/src/opspilot/subgraphs.py#runbook-subgraph{python}[capstone/src/opspilot/subgraphs.py]

### 3.3 5 节点主干与 `Send` 并发扇出显式投影

主图 `triage_supervisor` 优先向 `runtime.store` 执行跨线程语义回忆，随后经条件边返回 `[Send("telemetry_investigator", ...), Send("runbook_researcher", ...)]` 并发执行两路编译子图。两条并行适配节点各自只写入互不冲突的主图字段（`telemetry` / `runbook`）以及带 `operator.add` Reducer 的 `trace_log`，既杜绝并发写冲突又实现私有状态零泄漏：

<<< @/../capstone/src/opspilot/graph.py#opspilot-main-graph{python}[capstone/src/opspilot/graph.py]

### 3.4 高能力应急规划与低置信安全兜底

`remediation_planner` 由 `smart` 档位模型汇总全量上下文生成版本前草案 `RemediationDraft`，再由确定性代码强制叠加递增 `plan_version`、`idempotency_key` 与低置信兜底红线（`requires_execution = draft.requires_execution and runbook.grounded`），同时完整承接来自人工审批驳回的 `last_rejection_reason`：

<<< @/../capstone/src/opspilot/graph.py#remediation-planner{python}[capstone/src/opspilot/graph.py]

---

## 4. 真实运行与双模视觉实证

执行 `uv run opspilot-cli --mode plan --scenario standard-rollback`，以真实阿里云百炼 `qwen3.8-flash`（分诊与双隔离专家子图）和 `qwen4-max`（应急规划）实跑完整并行排障与规划链路：

<VpImage
  light="/images/capstone/orchestration-plan-light.webp"
  dark="/images/capstone/orchestration-plan-dark.webp"
  alt="OpsPilot 5 节点主图与 Send 双隔离子图并行规划终端双模实跑截图"
  caption="真实百炼双档模型实跑：跨线程回忆 PM-PAY-2026-01 -> 双隔离子图并发查遥测与 Runbook -> smart 模型输出 v1 回滚方案并零副作用等待审批"
/>

重点剖析输出中的四项关键实证：

1. **跨线程记忆召回生效**：`01 分诊与长期记忆` 在调用任何外部工具前即从**长期记忆存储（Memory Store）**语义召回历史复盘 `PM-PAY-2026-01`，并将历史线索透传给下游规划节点。
2. **双专家子图并发收敛**：`02A 遥测调查子图` 经 `telemetry-mcp` 实测获取 `v2.18.4`、`critical`、`P99=1920ms` 与 `ERR_PG_POOL_EXHAUSTED`；`02B 处置手册子图` 经 Milvus 混合精排锁定权威引用并标定 `grounded=True`。
3. **版本化幂等计划与零副作用停靠**：`03 应急方案规划` 结合双路证据生成 `INC-2026-0101:v1` 回滚方案（`rollback_release -> v2.18.3`），在到达 `approval_gate` 时零副作用停靠在 `awaiting_approval` 状态（下一章将接入强校验三态人工审批与双重幂等执行）。
4. **原生 `custom` 进度流完整串联**：底栏完整记录了从 `triage_supervisor(15%)` 经双并行子图到 `remediation_planner(65%)` 与 `approval_gate(80%)` 的单调递增阶段事件，为后续 FastAPI 原生 SSE 网关直接桥接做好准备。

---

## 5. 离线回归测试与生产避坑

### 离线测试接缝设计

`capstone/tests/test_orchestration.py` 全部在子图与主图公开接缝处注入**离线测试替身（Offline Test Double）**并驱动真实本地 `Milvus Lite`、`SqliteStore` 与自举 `telemetry-mcp`：

- **子图边界测试**：显式验证 `ToolCallLimitMiddleware` 在第 3 次工具调用前精确熔断（`tool_calls_executed == 2`、`tool_limit_hit is True`），以及 `runbook_researcher` 的“首轮不相关 → 1 次改写命中”与“达改写上限 → `grounded=False`”双路径。
- **主图公开契约测试**：断言 `EXPECTED_GRAPH_NODES` 全部 7 个节点存在、预写历史复盘被准确召回、`TELEMETRY_PRIVATE_KEYS` 与 `RUNBOOK_PRIVATE_KEYS` 零键泄漏至父图终态、`custom` 流事件覆盖全部阶段、未知故障自动分流 `escalated` 以及携带 `last_rejection_reason` 时版本号确定性递增至 `v2`。

```bash
# 运行编排层全部离线确定性回归测试
uv run pytest capstone/tests/test_orchestration.py -v

# 按需显式执行真实百炼双档模型（fast + smart）端到端排查冒烟
uv run pytest capstone/tests/test_orchestration.py -m live -v
```

### 高频生产避坑清单

1. **同一 `ScriptedToolChatModel` 跨多 Schema 绑定时的游标陷阱**：当单个子图对同一模型实例多次调用 `.with_structured_output(SchemaA)` / `.with_structured_output(SchemaB)` 时，静态列表副本各自从索引 0 开始消费；应使用共享 `cursor` 的时序 `AIMessage` JSON 序列，确保多节点按真实执行顺序消费对应 Schema。
2. **自定义 Middleware 必须同时实现异步 `awrap_tool_call`**：`langchain[mcp]` 产出的工具为纯异步，主图使用 `ainvoke`/`astream` 驱动 `create_agent` 时，若仅覆盖同步 `wrap_tool_call` 会在异步执行路径上静默绕过或触发未实现错误。
3. **`Send` 并行分支严禁同时覆写同一无 Reducer 键**：两个并发专家节点各自仅返回专属键（`telemetry` vs `runbook`），公共日志 `trace_log` 必须标注 `Annotated[list[str], operator.add]`，否则 LangGraph 汇聚时会抛出 `InvalidUpdateError`。

---

## 6. 动手挑战任务

1. **增加遥测重试护栏**：参照 Lab 02 在 `build_telemetry_investigator_subgraph` 中于 `TelemetryRedactionMiddleware` 之后叠加 `ToolRetryMiddleware`，并编写一条模拟 `telemetry-mcp` 瞬态异常的离线单测验证自动重试与日志脱敏协同生效。
2. **动态裁剪专家子图**：扩展 `fanout_investigators`，当告警标记为纯文档咨询且无服务运行态异常时仅 `Send` 派发 `runbook_researcher`，跳过遥测子图调用并验证下游规划节点在 `telemetry=None` 下稳健降级。
3. **验证外部存储模式下的跨线程回忆**：在 `.env` 配置 `POSTGRES_URI` 后连续运行两次 `opspilot-cli --mode plan`，验证 `SqliteStore ↔ PostgresStore` 命名空间语义回忆行为 100% 一致。
