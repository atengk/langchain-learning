---
title: Lab 11 · 人工介入（HITL）审批门控与幂等执行
sidebarTitle: Lab 11 · 人工介入审批流
order: 11
description: 基于 LangGraph 1.3 原生 interrupt(response_schema) 强校验重填、独立幂等执行节点拆分与 LangChain 1.7 HumanInTheLoopMiddleware 条件门控，构建生产变更与高危操作审批闭环。
---

# Lab 11 · 人工介入（HITL）审批门控与幂等执行

## 1. 业务场景与交付目标

进入第 4 篇生产多智能体与长周期执行体系前，必须先守住企业自动化落地的第一道安全闸门——**人工介入（Human-in-the-Loop）**。面对生产服务扩容、灰度放量与核心集群配置变更，直接放任 Agent 执行外部副作用会引发灾难性故障；但工程团队在引入图中断机制时，又极易踩中三类高频线上陷阱：

1. **审批与执行混写触发重复副作用**：LangGraph 的 `interrupt()` 在收到 `Command(resume=...)` 恢复时，会**从当前节点首行重新执行**。如果把审批门控与下游变更 API 写在同一个节点里，任何一次重入或恢复重放都可能重复触发扩容与发布；
2. **弱类型恢复载荷污染状态或难以重试**：审批前端或 CLI 提交缺失必填字段（如驳回变更却漏填 `reason`）或非法枚举值时，若未启用强 Schema 校验，非法数据会直接进入下游路由甚至破坏**检查点（Checkpointer）**快照；
3. **全量工具“一刀切”阻塞拖垮效率**：日常排查中只读健康检查与预发环境变更本可自动放行，若不加区分地对所有工具弹窗暂停，值班工程师很快会陷入“审批疲劳”。

本**实验单元（Lab）**（`lab-11-human-in-the-loop`）围绕**生产变更与高危操作审批修正**微场景，在同一业务域下落地**双轨对照架构**（均复用 Block 2 公共 `open_checkpointer` 持久化中断快照）：

- **主轨（LangGraph 1.3 原生 `StateGraph` + 独立幂等执行节点）**：以 4 节点状态机演示 `interrupt(payload, response_schema=ChangeApprovalDecision)` 强校验、`is_invalid_resume` 无损同线程重填、`approve` / `edit` / `reject`（含 `max_replan=2` 重规划熔断）三态流转，以及由独立 `execute_change` 节点叠加 `ChangeExecutionLedger` 幂等键账本守住“重放零重复副作用”铁律；
- **对照轨（LangChain 1.7 `create_agent` + `HumanInTheLoopMiddleware`）**：以 `interrupt_mode="per_call"` 配合纯确定性 `when=` 条件谓词，实证只读与 `staging` 零中断放行、仅对 `prod` 写工具触发带 `response_schema` 的 `ToolApprovalRequest`，并按中断 ID 映射提交 `edit` / `reject` / `respond` 决策。

### 前置依赖与一键运行命令

- **前置依赖**：Python 3.12+（默认 3.13）、已完成根目录 `uv sync --all-packages`；默认回退本地 WAL SQLite 检查点无需 Docker，运行真网实证需在 `.env` 配置 `DASHSCOPE_API_KEY`（详见 [环境配置契约](/reference/env-contract)）。

```bash
# 1. 运行 7 项离线确定性单测（含 LANGGRAPH_STRICT_MSGPACK 严格反序列化与全部决策路径）
uv run pytest labs/lab-11-human-in-the-loop -v

# 2. 真实百炼实跑主轨（内置审批剧本：强校验重填 → 驳回重拟 → edit 修正 → 幂等重放）
uv run lab-11-hitl --scenario native --tier fast

# 3. 真实百炼实跑对照轨（HumanInTheLoopMiddleware per_call + when 条件门控）
uv run lab-11-hitl --scenario middleware --tier fast

# 4. 在终端亲手输入审批决策（可选交互模式）
uv run lab-11-hitl --scenario all --tier fast --interactive

# 5. 执行阿里云百炼双轨真网冒烟测试
uv run pytest labs/lab-11-human-in-the-loop -m live -v
```

---

## 2. 核心架构图与机制精讲

下方时序图展示了主轨 4 节点状态机从暂停、非法恢复拦截到原线程无损恢复与独立幂等执行的完整闭环：

```mermaid
sequenceDiagram
    autonumber
    participant Client as 审批端 / CLI
    participant Graph as StateGraph + Checkpointer
    participant Gate as approval_gate (纯审批节点)
    participant Exec as execute_change (独立副作用节点)
    participant Ledger as ChangeExecutionLedger

    Client->>Graph: invoke(初始变更诉求, thread_id)
    Graph->>Gate: draft_change_plan 产 v1 → 进入 approval_gate
    Gate-->>Client: interrupt(payload, response_schema=ChangeApprovalDecision)
    Client->>Graph: Command(resume=非法载荷: reject 缺 reason)
    Graph-->>Client: ValidationError (is_invalid_resume=True, 检查点零污染)
    Client->>Graph: 同 thread_id 重提合法 reject(reason=...)
    Graph->>Gate: 回退 draft_change_plan 重拟 v2 → 再次暂停
    Gate-->>Client: interrupt(v2 payload, response_schema)
    Client->>Graph: Command(resume=edit: 6 副本 / 10% 灰度)
    Gate->>Exec: Command(goto="execute_change", update=edited_plan)
    Exec->>Ledger: execute_once(idempotency_key="CHG-2026-1101:v2")
    Ledger-->>Exec: ExecutionReceipt(execution_count=1, deduplicated=False)
    Exec-->>Client: finalize_change(status="executed")
    Client->>Ledger: 模拟重复投递同幂等键
    Ledger-->>Client: ExecutionReceipt(execution_count=1, deduplicated=True)
```

### 双层人工介入抽象选型对照表

| 对比维度 | 主轨：LangGraph 1.3 原生 `interrupt(response_schema)` | 对照轨：LangChain 1.7 `HumanInTheLoopMiddleware` |
| :--- | :--- | :--- |
| **适用抽象层** | 定制状态机、多阶段重规划与强审计业务节点（如 `OpsPilot` `approval_gate`） | `create_agent` 工具调用前的开箱即用风险拦截 |
| **暂停与恢复载荷** | 自定义任意业务载荷 + Pydantic `response_schema`，直接 `Command(resume=...)` | `per_call` 产出 `ToolApprovalRequest`（自带工具 Schema），按 `{interrupt_id: Decision}` 恢复 |
| **非法输入容错** | 自动触发 `ValidationError`（`is_invalid_resume(exc) == True`），检查点保持原位可原线程重填 | `per_call` 同样受 `response_schema` 校验；`batched` 模式则一次性批处理多工具 `decisions` |
| **条件放行能力** | 在节点路由代码中自由编写任意状态判断 | 通过纯确定性 `when=lambda req: ...` 谓词按工具参数动态放行或拦截 |
| **幂等与防重入** | **强制将副作用拆到下游独立节点** + `idempotency_key` 账本去重 | 中间件在工具真正执行前拦截，`reject` / `respond` 完全跳过工具函数执行 |

---

## 3. 单一信源分步实现

> 以下核心源码均在文档构建期从通过 `pytest` 校验的真实 Python 文件切片直引，确保正文与代码 100% 一致。

### 步骤 1：强类型决策 Schema 与严格 Msgpack 兼容状态

`ChangeApprovalDecision` 通过 `@model_validator` 将业务规则（驳回必填 `reason`、修正必含改动参数）直接编码进 `response_schema`；持久化进**检查点（Checkpointer）**的 `ChangeApprovalState` 统一存储 JSON 安全 `dict`，避免在 `LANGGRAPH_STRICT_MSGPACK=true` 生产模式下触发未注册类反序列化告警：

<<< @/../labs/lab-11-human-in-the-loop/src/lab_11_human_in_the_loop/schemas.py#hitl-schemas{python}[labs/lab-11-human-in-the-loop/src/lab_11_human_in_the_loop/schemas.py]

### 步骤 2：基于 `idempotency_key` 的独立幂等执行账本

真实生产变更必须以变更单版本幂等键作为唯一执行凭据；重复投递时直接返回 `deduplicated=True` 回执，绝不二次触碰集群 API：

<<< @/../labs/lab-11-human-in-the-loop/src/lab_11_human_in_the_loop/ledger.py#idempotent-ledger{python}[labs/lab-11-human-in-the-loop/src/lab_11_human_in_the_loop/ledger.py]

### 步骤 3：4 节点 `StateGraph` 与纯审批 / 副作用彻底拆分

`approval_gate` 节点内不含任何外部写调用，仅调用 `interrupt(payload, response_schema=ChangeApprovalDecision)` 并通过 `Command[Literal[...]]` 精确分流至独立 `execute_change`、回退 `draft_change_plan`（受 `max_replan` 硬熔断）或终止收口：

<<< @/../labs/lab-11-human-in-the-loop/src/lab_11_human_in_the_loop/approval_graph.py#native-approval-graph{python}[labs/lab-11-human-in-the-loop/src/lab_11_human_in_the_loop/approval_graph.py]

### 步骤 4：对照轨 `HumanInTheLoopMiddleware(interrupt_mode="per_call", when=...)`

高层 `create_agent` 场景下，只需声明纯确定性谓词 `should_interrupt_release` 并配置 `interrupt_mode="per_call"`，即可让只读查询与预发变更零阻塞通过，仅对生产写操作按工具粒度暂停审批：

<<< @/../labs/lab-11-human-in-the-loop/src/lab_11_human_in_the_loop/middleware_hitl.py#middleware-hitl-agent{python}[labs/lab-11-human-in-the-loop/src/lab_11_human_in_the_loop/middleware_hitl.py]

---

## 4. 真实运行与双模视觉实证

以下两组双模终端图均由 `capture.py` 真实调用阿里云百炼 `qwen3.8-flash` 搭配本地 SQLite **检查点（Checkpointer）**运行产出，并经**视觉资产流水线（Visual Asset Pipeline）**脱敏导出为 2x 无损 WebP。

### 实证 1：主轨强校验重填、驳回重拟、参数修正与幂等重放（`native`）

<VpImage
  light="/images/lab-11/hitl-native-light.webp"
  dark="/images/lab-11/hitl-native-dark.webp"
  alt="Lab 11 主轨原生 interrupt 终端图：展示 v1 暂停、非法载荷 is_invalid_resume 拦截、原线程合法 reject 重拟 v2、edit 修正为 6 副本 10% 灰度执行以及同幂等键重放 deduplicated=True"
  caption="实跑 native：6 步完整闭环实证 response_schema 强校验拦截、驳回重拟 v2、edit 修正上线与 CHG-2026-1101:v2 重放去重（真实执行恒为 1 次）"
/>

重点剖析上图 6 步真实运行轨迹：

- **步骤 1–3（强校验拦截与检查点零污染）**：`draft_change_plan` 首版拟定 `order-api 16 副本 / 5% 灰度` 后在 `approval_gate` 暂停并暴露 `response_schema=ChangeApprovalDecision`；审批脚本故意提交缺少 `reason` 的非法 `reject` 载荷，LangGraph 1.3 立即抛出带 `is_invalid_resume=True` 标记的 `ValidationError`（`"驳回变更（reject）时必须填写 reason 说明驳回理由。"`）并保持检查点原位不动，紧接着在同一 `thread_id` 上重新提交合法 `reject` 即顺利触发重拟 `v2`。
- **步骤 4–6（参数修正与独立幂等收口）**：`v2` 方案自动收敛至 `12 副本 / 5% 灰度` 后再次暂停；审批人通过 `edit` 进一步压低为 `6 副本 / 10% 灰度` 并路由至独立 `execute_change` 节点执行；最后模拟重复投递同一幂等键 `CHG-2026-1101:v2`，账本返回 `deduplicated=True` 且真实执行计数严格保持 `1 次`。

### 实证 2：对照轨 `HumanInTheLoopMiddleware` 条件门控（`middleware`）

<VpImage
  light="/images/lab-11/hitl-middleware-light.webp"
  dark="/images/lab-11/hitl-middleware-dark.webp"
  alt="Lab 11 对照轨 HumanInTheLoopMiddleware 终端图：展示只读检查与 staging 预发变更 PASS 自动放行、order-api 生产扩容 PAUSED 经 edit(12→4) 生效、payment-core 生产扩容 PAUSED 经 reject 拦截零副作用"
  caption="实跑 middleware：when= 谓词精准放行 staging（PASS），仅拦截 prod 高危写工具（PAUSED + Schema=YES），最终仅 staging:4 与修正后的 prod:4 真实生效"
/>

重点剖析上图三轮门控差异：

- **轮次 1（`PASS` / `auto_approved`）**：`inspect_service_health` 未在 `interrupt_on` 名单中，`apply_release_change(environment="staging")` 经 `should_interrupt_release` 求值为 `False`，两者零中断连续完成并返回 `order-api:staging:4`。
- **轮次 2（`PAUSED` / `edit (12→4)`）**：生产环境请求触发 `per_call` 暂停（`Schema=YES`），审批人按中断 ID 提交 `edit` 覆盖 `replicas=4`，中间件以修正参数执行并自动向模型注入变更提示，防止模型再次重复发起原 `12` 副本调用。
- **轮次 3（`PAUSED` / `reject`）**：核心支付生产扩容被人工驳回后，工具函数完全跳过执行，最终真实生效清单严格收敛为 `['order-api:staging:4', 'order-api:prod:4']`。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `tests/test_human_in_the_loop.py` 中，7 项默认离线单测全部通过 `monkeypatch` 隔离宿主机 `.env` 并在 `tmp_path` 下实跑真实本地 WAL SQLite **检查点（Checkpointer）**与 `ScriptedToolChatModel`（同时在 `LANGGRAPH_STRICT_MSGPACK=true` 严格反序列化下零警告通过）：

- **账本幂等边界**：断言同一 `idempotency_key` 连续提交返回 `deduplicated=False` → `True`，累计真实执行计数恒为 `1`；
- **主轨全路径**：覆盖 `interrupt.response_schema` 校验、`ValidationError` + `is_invalid_resume(exc) is True` 无损同线程重填、`approve` / `edit` 参数改写生效、`reject` 连续 3 次触达 `max_replan=2` 熔断 `status="aborted"` 且零执行副作用；
- **对照轨四态全覆盖**：验证 `when=` 对只读/预发零中断放行，以及生产环境 `per_call` 中断下 `edit`、`reject` 与 `respond`（人工代答跳过工具执行并向模型注入合成成功 `ToolMessage`）全部行为契约。

### 生产高频避坑清单

1. **严禁把外部副作用写在调用 `interrupt()` 的同一节点内**：恢复时 LangGraph 会从该节点第 1 行重跑。任何数据库写入、发版 API 或告警通知都必须拆到审批节点的下游独立节点，并配合 `idempotency_key` 兜底网络重试。
2. **`is_invalid_resume` 位于 `langgraph.errors` 而非 `langgraph.types`**：捕获 `pydantic.ValidationError` 后应结合 `from langgraph.errors import is_invalid_resume` 精准区分“审批载荷不合法（可原线程重填）”与“业务代码自身模型校验 bug”，避免误吞程序缺陷。
3. **持久化进检查点的状态尽量只存 JSON 安全原语或 `dict`**：LangGraph 1.3 在开启 `LANGGRAPH_STRICT_MSGPACK=true` 时会拒绝反序列化未显式注册的自定义 Python/Pydantic 类；在状态边界做 `.model_dump()` / `.model_validate()` 既零警告又天然兼容结构字段演进。
4. **`HumanInTheLoopMiddleware` 的 `when=` 谓词必须纯确定性**：中间件在**暂停前**与**恢复时**都会各调用一次 `when=` 谓词；如果谓词依赖当前时间、随机值或外部易变状态，一旦恢复期返回值从 `True` 翻转为 `False`，审批人的 `reject` 决策将被直接跳过而意外执行高危工具。

---

## 6. 动手挑战任务

1. **双人复核（Two-Person Rule）串联门控**：在主轨 `approval_gate` 中为 `risk_level == "high"` 的生产变更增加第二道安全负责人 `interrupt`（校验第二位 `reviewer != 第一位 reviewer`），并用离线单测验证同一节点内顺序两次 `interrupt()` 的检查点恢复语义。
2. **自定义 `batched` vs `per_call` 批量工具审批对照**：在对照轨中构造模型单轮同时发起 2 个生产环境写工具调用，分别在 `interrupt_mode="batched"`（一次 `HITLRequest` + 位置对齐 `HITLResponse(decisions=[...])`）与 `interrupt_mode="per_call"`（按中断 ID 逐项决策）下验证“一个 `approve` + 一个 `reject`”的差异。
3. **跨进程 PostgreSQL 检查点断点审批**：配置本地 `.env` 中的 `POSTGRES_URI`（或启用 `docker compose up -d postgres`），在一个终端进程启动主轨暂停后退出进程，再用第二个独立进程传入同一 `--thread-id` 恢复审批并验证审批审计轨迹完整续接。
