---
title: Lab 12 · 四大官方多智能体协作拓扑与子图隔离
sidebarTitle: Lab 12 · 多智能体协作拓扑
order: 12
description: 基于 LangChain 1.7 与 LangGraph 1.3 官方现代原语，围绕同一技术方案评审微场景横向实证 Subagents-as-Tools、控制权移交（Handoff）、Router + Send 动态并行聚合与 Subgraphs 私有状态零泄漏。
---

# Lab 12 · 四大官方多智能体协作拓扑与子图隔离

## 1. 业务场景与交付目标

当单个 Agent 需要同时兼顾**安全合规**、**高可用架构**与**FinOps 成本容量**三个高专业门槛维度评审复杂技术方案时，把全部规则、检查清单与工具塞进单一提示词会迅速引发三类典型退化：

1. **上下文膨胀与注意力稀释**：各领域长篇检查细节混在同一个消息列表里，模型在顾此失彼的同时推高每轮 Token 开销；
2. **串行阻塞拖慢端到端延迟**：彼此独立的维度评审被迫排队执行，无法按风险标签动态跳过无关专家或并发扇出；
3. **中间推理草稿污染主控状态**：安全审计过程中的原始自检记录与敏感推理草稿（`internal_scratchpad`、`raw_audit_trace`）直接留在父图共享状态中，既有泄密风险又破坏状态契约整洁性。

本**实验单元（Lab）**（`lab-12-multi-agent-patterns`）严格基于 **LangChain 1.7 + LangGraph 1.3 官方现代原语**（不引入旧版编排依赖，旧包替代映射详见 [版本矩阵与迁移避坑](/reference/env-contract)），围绕同一份自包含的《订单服务拆库与异步事件总线迁移方案》（`RFC-2026-ORDER-012`）与 3 位固定专家角色（`security`、`architecture`、`finops`），用统一输入 `ProposalBrief` 与统一终态 `ReviewVerdict` 横向实现并量化对比四大官方协作拓扑：

- **`Subagents-as-Tools`**：Supervisor `create_agent` 将 3 位专家封装为 `@tool`，仅下发精简 `focus` 并收回精简 JSON 摘要，实现中心编排与上下文隔离；
- **控制权移交（Handoff）**：父 `StateGraph` 内由多个 `create_agent` 专家节点通过 `ToolRuntime` 与 `Command(goto=..., graph=Command.PARENT, update=...)` 去中心化接力移交，配自环守卫与 `max_handoffs` 防死循环熔断；
- **`Router + Send` 动态并行聚合**：前置路由按方案 `risk_tags` 筛选专家子集，经 `[Send("expert_review", {...}), ...]` 并发扇出至共享工作节点，并通过 `Annotated[list[...], operator.add]` Reducer 自动汇聚；
- **`Subgraphs` 状态隔离**：将 2 节点安全自检流程（`analyze_checklist → score_risk`）编译为独立子图，经父图显式入参映射与出参投影适配器调用，实证父图终态零私有键泄漏。

### 前置依赖与一键运行命令

- **前置依赖**：Python 3.12+（默认 3.13）、已完成根目录 `uv sync --all-packages`；运行真网对照需在 `.env` 配置 `DASHSCOPE_API_KEY`（详见 [环境配置契约](/reference/env-contract)）。

```bash
# 1. 运行 5 项离线确定性单测（覆盖四拓扑全路径、max_handoffs 熔断与子图零泄漏断言）
uv run pytest labs/lab-12-multi-agent-patterns -v

# 2. 真实百炼实跑：同一方案横向对比全部 4 种官方协作拓扑
uv run lab-12-multi-agent --topology all --tier fast

# 3. 按需单独运行某一种拓扑（subagents / handoffs / send / subgraphs）
uv run lab-12-multi-agent --topology send --tier fast

# 4. 执行阿里云百炼真网四拓扑端到端冒烟测试
uv run pytest labs/lab-12-multi-agent-patterns -m live -v
```

---

## 2. 核心架构图与机制精讲

下图全景对比了同一份 `ProposalBrief` 输入经由四种官方协作拓扑流转并统一收敛至 `ReviewVerdict` 的控制流与状态边界：

<VpImage
  light="/images/lab-12/multi-agent-topologies-light.webp"
  dark="/images/lab-12/multi-agent-topologies-dark.webp"
  alt="Lab 12 四大官方多智能体协作拓扑全景对比图：展示共享评审契约以及 Subagents-as-Tools、Handoffs、Router + Send 并行扇出与 Subgraphs 状态隔离四层架构"
  caption="四大官方多智能体协作拓扑全景对比（原生 LangChain 1.7 + LangGraph 1.3，统一输入与裁决契约）"
/>

### 四大官方协作拓扑工程选型对照表

| 协作拓扑 | 控制权归属 | 并发度 | 私有状态隔离 | 典型适用场景 | 核心避坑点 |
| :--- | :--- | :---: | :---: | :--- | :--- |
| **`Subagents-as-Tools`** | 中央 Supervisor（`create_agent`） | `1x`（或并发工具调用） | 高（仅回传摘要） | 需要中心大脑灵活拆解子任务、保持主对话上下文干净 | 工具返回值必须精简结构化，避免把整段长推理倒灌主控 |
| **控制权移交（Handoff）** | 去中心化专家接力（`Command.PARENT`） | `1x`（顺序接力） | 共享对话历史 | 专家按前置线索动态决定下一棒（如客服转接、链路排查） | **严禁给发出 `Command.PARENT` 的节点加静态出边**；必配防自环与 `max_handoffs` 熔断 |
| **`Router + Send`** | 前置路由动态扇出 + Reducer 汇聚 | **`Nx` 并行** | 高（独立 Worker 载荷） | 多维度独立评审、多源并行检索（如 `OpsPilot` 双路调查） | 聚合通道必须带 `operator.add` Reducer，汇总节点按确定顺序排序消抖 |
| **`Subgraphs` 隔离** | 父图适配器显式入参/出参投影 | 取决于父图编排 | **硬隔离（0 泄漏）** | 含复杂多步私有草稿、内部重试或合规自检的独立领域子域 | 父子图 State Schema 分离定义，绝不在父图声明子图私有键 |

---

## 3. 单一信源分步实现

> 以下核心源码均在文档构建期由 VitePress 从通过 `pytest` 校验的真实 Python 文件切片直引，确保正文与代码 100% 同源。

### 步骤 1：统一评审领域契约（`ProposalBrief` → `ReviewVerdict`）

所有拓扑共用同一套 Pydantic 输入、单专家评估与量化指标契约，保证横向对比中控制权流向、调用次数、并发度与私有键泄漏检测口径完全一致：

<<< @/../labs/lab-12-multi-agent-patterns/src/lab_12_multi_agent_patterns/schemas.py#multi-agent-schemas{python}[labs/lab-12-multi-agent-patterns/src/lab_12_multi_agent_patterns/schemas.py]

### 步骤 2：拓扑 1 — `Subagents-as-Tools` 中心编排

Supervisor 将 3 位专家封装为强契约 `@tool`，下发聚焦该维度的精简 `focus`，仅回收紧凑 JSON 摘要：

<<< @/../labs/lab-12-multi-agent-patterns/src/lab_12_multi_agent_patterns/subagents.py#subagents-as-tools{python}[labs/lab-12-multi-agent-patterns/src/lab_12_multi_agent_patterns/subagents.py]

### 步骤 3：拓扑 2 — 控制权移交（Handoff）与 `max_handoffs` 熔断

父 `StateGraph` 挂载 3 个 `create_agent` 专家节点，交接工具借 `ToolRuntime` 读取累计移交计数：超限时立即熔断转入 `finalize_handoff`，误发同角色自环时自动收敛收口；父图通过 `destinations=` 声明动态去向且**绝不叠加静态出边**：

<<< @/../labs/lab-12-multi-agent-patterns/src/lab_12_multi_agent_patterns/handoffs.py#handoffs-graph{python}[labs/lab-12-multi-agent-patterns/src/lab_12_multi_agent_patterns/handoffs.py]

### 步骤 4：拓扑 3 — `Router + Send` 动态并行扇出与 Reducer 汇聚

`route_reviewers` 依据 `proposal.risk_tags` 裁剪激活专家集合，条件边返回 `list[Send]` 并发派发至共享 `expert_review` 节点，再经 `Annotated[list[dict[str, Any]], operator.add]` 汇聚并按固定角色顺序稳定排序：

<<< @/../labs/lab-12-multi-agent-patterns/src/lab_12_multi_agent_patterns/send_parallel.py#send-parallel-graph{python}[labs/lab-12-multi-agent-patterns/src/lab_12_multi_agent_patterns/send_parallel.py]

### 步骤 5：拓扑 4 — `Subgraphs` 独立子图与私有状态零泄漏

安全审查子图内部维护 `internal_scratchpad` 与 `raw_audit_trace` 两条私有通道，父图适配器节点仅映射公开入参、仅投影 `public_assessment` 回父图，终态核验确保父图键集合零泄漏：

<<< @/../labs/lab-12-multi-agent-patterns/src/lab_12_multi_agent_patterns/subgraphs.py#subgraph-isolation{python}[labs/lab-12-multi-agent-patterns/src/lab_12_multi_agent_patterns/subgraphs.py]

---

## 4. 真实运行与双模视觉实证

下方双模终端图由 `capture.py` 真实调用阿里云百炼 `qwen3.8-flash` 对同一技术方案依次执行全部 4 种拓扑生成，并经**视觉资产流水线（Visual Asset Pipeline）**脱敏导出为 2x 无损 WebP：

<VpImage
  light="/images/lab-12/multi-agent-compare-light.webp"
  dark="/images/lab-12/multi-agent-compare-dark.webp"
  alt="Lab 12 四大官方多智能体协作拓扑横向对比终端图：展示同一订单拆库迁移方案在 Subagents-as-Tools、Handoffs、Router + Send 与 Subgraphs 下的调用次数、并发度、私有隔离与执行轨迹"
  caption="实跑 all：同一订单拆库迁移方案经 4 种官方协作拓扑横向对比（Router + Send 3x 并行，Subgraphs 丢弃 8 条私有记录且 0 泄漏）"
/>

重点剖析上图两组实测数据表揭示的工程规律：

- **调用开销与延迟权衡清晰可见**：`Subagents-as-Tools` 共产生 `5` 次模型调用（Supervisor 规划与汇总 2 次 + 3 位子专家各 1 次），而其余三种基于 `StateGraph` 显式编排的拓扑仅需 `3` 次模型调用；其中 `Router + Send` 将 3 路专家调用直接折叠为 **`3x` 并发执行**，显著压缩端到端耗时。
- **控制权移交（Handoff）的上下文累加效应**：`handoffs` 轨迹完整呈现 `security->architecture → architecture->finops → finops->finalize_handoff` 的链式接力；因为后序专家能直接看到前序识别出的 6 项高/中风险线索并叠加评估，该拓扑给出的综合打分（`60`）比相互独立盲评的 `send` / `subgraphs`（`72`）更严格。
- **子图私有状态硬隔离实证**：`subgraphs` 轨迹明确记录 `subgraph[security] -> 75/medium(丢弃8条私有记录)`——2 节点安全子图内部产生的自检草稿与原始命中轨迹全部被拦截在子图边界内，父图终态检测为 **`0 泄漏`**。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `tests/test_multi_agent_patterns.py` 中，5 项默认离线单测全部通过 `monkeypatch` 隔离宿主机密钥并注入 `ScriptedToolChatModel` 确定性验证四大拓扑的核心外部契约：

- **`Subagents-as-Tools`**：验证 Supervisor 派发 3 个专家工具调用并按统一裁决规则收敛总分与模型调用计数（`5` 次）；
- **控制权移交（Handoff）与熔断**：同时覆盖正常 3 专家接力收口，以及安全与架构专家互相移交触达 `max_handoffs=2` 时精准触发 `FUSE` 熔断；
- **`Router + Send` 动态裁剪**：对完整 6 标签方案断言 `parallel_branches == 3`，对仅含 `["pii", "sharding"]` 的裁剪方案断言仅扇出 2 位专家、完全跳过 `finops`；
- **`Subgraphs` 零泄漏断言**：先直调 `build_security_audit_subgraph` 验证其内部确实写入非空 `internal_scratchpad` 与 `raw_audit_trace`，再经父图调用显式断言父图终态字典完全不包含任一私有键。

### 生产高频避坑清单

1. **严禁为发出 `Command(goto=..., graph=Command.PARENT)` 的节点叠加静态 `add_edge`**：在 LangGraph 1.3 中，静态出边并不会因为节点返回 `Command` 而取消，而是会在同一 superstep 与动态跳转**并行触发**，立即引发 `INVALID_CONCURRENT_GRAPH_UPDATE` 并发写冲突。若需在静态拓扑导出中声明潜在去向，应改用 `builder.add_node(..., destinations=(...))`。
2. **控制权移交（Handoff）必须同时守住“防自环”与“上限熔断”两道闸门**：真实模型在链尾节点偶尔会误把自身作为 `target_expert` 再次调用移交工具。工具层拦截 `target_expert == current_role` 直接收敛收口，并叠加 `handoff_count >= max_handoffs` 硬熔断，才能 100% 消除生产死循环。
3. **`Command.PARENT` 跳出 `create_agent` 子图时父图不一定收到子图末条 `AIMessage`**：当工具直接返回 `Command(graph=Command.PARENT)` 中断子代理循环时，仅 `update` 字典中的消息与字段会合入父图；统计调用次数或审计轨迹应以显式更新的业务列表（如 `assessments`、`handoff_log`）为准，而非仅依赖扫描父图 `AIMessage`。
4. **`Send` 并行汇聚结果务必在下游节点做确定性排序**：并行分支完成先后受网络抖动影响，写入 `operator.add` Reducer 的列表顺序并不固定；在汇总节点按固定角色顺序排序后再呈现或拼装下游提示词，可避免缓存命中率抖动与测试偶发失配。

---

## 6. 动手挑战任务

1. **混合拓扑组合（`Router + Send` 并发驱动多私有子图）**：将拓扑 4 的 2 节点安全审查子图接入拓扑 3 的 `Send` 并行扇出链路中（这正是 Block 6 `OpsPilot` 主图并发调度双调查子图的核心雏形），验证并发加速与私有状态零泄漏同时成立。
2. **动态条件移交（按严重度跳过非必要专家）**：改造 `handoffs.py`，当 `security_agent` 发现 `risk_level == "high"` 且存在严重数据跨境违规时，直接调用 `complete_handoff_review` 一票否决短路后续架构与 FinOps 节点，并补充离线单测验证短路轨迹。
3. **带检查点的多轮增量评审**：为 `build_handoffs_graph` 挂载公共 `open_checkpointer`，在架构专家发现分片热点后触发 Lab 11 的 `interrupt()` 请求方案作者补充压测指标，恢复后再移交 FinOps 完成最终裁决。
