---
title: Lab 06 · 检查点持久化、时间旅行与 Functional API
sidebarTitle: Lab 06 · 检查点与时间旅行
order: 6
description: 复用公共双模存储工厂 open_checkpointer（SqliteSaver↔PostgresSaver），实证 LangGraph 1.3 Durability 策略差异、get_state_history 与 update_state 历史分叉重放，并紧凑对照 Functional API（@entrypoint/@task）选型边界。
---

# Lab 06 · 检查点持久化、时间旅行与 Functional API

## 1. 业务场景与交付目标

数据平台的定时巡检 Agent 往往需要串联“全量数仓快照拉取（耗时长、成本高）→ 规则阈值校验 → 大模型风险研判 → 出具审计单”四阶段任务。若缺少持久化**检查点（Checkpointer）**，一旦巡检进程在校验阶段遭遇容器 OOM Kill 或下游 504 超时，重启后就只能从头重跑耗时拉数；更棘手的是，当值班工程师事后发现大促期间误配了过严告警阈值（2.0%）导致误报时，若无不可变时间线快照与分叉重放机制，就既无法保留原始误报审计证据，也无法跳过上游拉数直接按新阈值（5.0%）重演下游研判。

本实验单元（`lab-06-checkpoints-time-travel`）围绕**长耗时数据巡检故障回溯**微场景，复用公共底座包 `langchain_learning` 的双模**存储工厂（Storage Factory）** `open_checkpointer`，一站式实证 LangGraph 1.3 三大持久化内核能力：

- **双模检查点零改动切换**：通过 `with open_checkpointer(...) as cp:` 自动管理连接与幂等 `.setup()`——默认落盘本地 WAL `checkpoints.sqlite`，在 `.env` 配置单一 `POSTGRES_URI` 即无缝切换生产 `PostgresSaver`（连接失败脱敏 Fail-Fast）；
- **`Durability` 硬崩溃对比（`crash-resume`）**：由隔离 Worker 进程模拟容器 OOM Kill（`os._exit(137)`），实证 `durability="sync"` 崩溃后保留全部检查点、重启精准从 `validate_rules` 续跑（上游拉数 `1` 次），而 `durability="exit"` 运行期间零刷盘、硬崩溃后检查点为空（上游被迫重算为 `2` 次）；
- **不可变时间旅行分叉重放（`time-travel`）**：通过 `get_state_history()` 遍历完整父子快照链，定位 `validate_rules` 前的锚点并用 `update_state(..., as_node="validate_rules")` 注入修正阈值，再以 `graph.invoke(None, config=forked_cfg)` 零重算上游重放下游，并核验原主分支终态完好保留；
- **Functional API 紧凑对照（`functional-compare`）**：在同一巡检任务上以 `@entrypoint(checkpointer=...)` + `@task` 实现纯 Python 编排版，实证 `@task` 跨故障续跑自动命中缓存并明确与 `StateGraph` 的工程选型边界。

### 一键运行命令

```bash
# 1. 运行离线确定性回归测试（覆盖 sync/exit 硬崩溃、一次性故障钩子、分叉重放与 Functional API）
uv run pytest labs/lab-06-checkpoints-time-travel -v

# 2. 真实百炼实跑：durability="sync" vs "exit" 硬崩溃断点续跑对照
uv run lab-06-time-travel --scenario crash-resume --tier fast

# 3. 真实百炼实跑：检查点时间线回溯与 update_state 历史分叉重放
uv run lab-06-time-travel --scenario time-travel --tier fast

# 4. 真实百炼实跑：Functional API (@entrypoint/@task) 故障续跑与任务缓存对照
uv run lab-06-time-travel --scenario functional-compare --tier fast

# 5. 执行阿里云百炼 qwen3.8-flash 真网冒烟测试
uv run pytest labs/lab-06-checkpoints-time-travel -m live -v
```

---

## 2. 核心架构图与机制精讲

下图完整呈现主分支检查点链、历史分叉重放、`Durability` 策略差异、Functional API 以及公共 `open_checkpointer()` 双模底座四层协同关系（可切换右上角主题实时对比双模清晰度）：

<VpImage
  light="/images/lab-06/time-travel-timeline-light.webp"
  dark="/images/lab-06/time-travel-timeline-dark.webp"
  alt="Lab 06 检查点时间线与历史分叉重放四层架构图"
  caption="LangGraph 1.3 主分支检查点链、update_state 历史分叉重放、Durability 容错对照与双模存储工厂全景"
/>

### `Durability` 三档模式与 `StateGraph` vs Functional API 选型对照

| `durability` 模式 | 写盘时机 | 进程硬崩溃（OOM / `SIGKILL`）表现 | 典型适用场景 |
| :--- | :--- | :--- | :--- |
| **`"sync"`（强一致）** | 每步 superstep 结束同步阻塞刷盘 | 保留全部已完成步骤快照，支持精准断点续跑与时间旅行 | 金融/审批/长耗时巡检等容错与审计优先任务 |
| **`"async"`（默认）** | 异步后台写入下一节点并行执行 | 吞吐高于 `sync`，但在极窄并发窗口内可能丢失最新 1 步 | 高并发在线交互对话，兼顾性能与可恢复性 |
| **`"exit"`（最低开销）** | 运行期间零写盘，仅退出清理时刷 1 条末态 | **无法执行退出清理时检查点完全为空（0 条）**，且无中间步骤历史 | 极速短链任务或仅需最终态留痕、可廉价重跑的批处理 |

| 对比维度 | `StateGraph`（显式图状态机） | Functional API（`@entrypoint` + `@task`） |
| :--- | :--- | :--- |
| **状态与控制流** | 显式 `TypedDict` + Reducer + 声明式边表 / `Command` | 标准 Python `if` / `for` / `try` 与局部变量 |
| **持久化粒度** | 按图节点 superstep 落盘完整状态快照 | 按 `@task` 函数返回值自动写入检查点缓存 |
| **时间旅行与可视化** | 原生支持 `get_state_history`、`update_state` 分叉与 Mermaid 导出 | 侧重断点续跑与人工恢复，无显式图拓扑可视化 |
| **工程选型建议** | 多分支回环、多智能体拓扑、合规审计与分叉回溯首选 | 已有复杂 Python 业务流程希望零重构补齐断点续跑首选 |

---

## 3. 单一信源分步实现

> 以下核心源码均由 VitePress 构建期从通过 `pytest` 校验的真实 Python 工程切片直引，确保正文与源码零漂移。

### 步骤 1：定义巡检状态模型与三组实证报告契约

通过 `InspectionState` 管理 4 节点共享状态，并以 `CheckpointNodeRecord`、`BranchSummary` 与三类报告结构把检查点父子链、上游拉数计数和保真核验显式暴露给 CLI 与离线测试接缝：

<<< @/../labs/lab-06-checkpoints-time-travel/src/lab_06_checkpoints_time_travel/schemas.py#inspection-schemas{python}[labs/lab-06-checkpoints-time-travel/src/lab_06_checkpoints_time_travel/schemas.py]

### 步骤 2：构建挂载 `open_checkpointer` 的 4 节点巡检状态机

`build_inspection_graph` 接受公共 `open_checkpointer` 产出的检查点对象，在 `extract_snapshot` 内维护执行计数器、在 `validate_rules` 预留可注入故障钩子 `on_validate_hook`，并在 `llm_risk_assess` 延迟按需向**模型工厂（Model Factory）**获取结构化研判模型：

<<< @/../labs/lab-06-checkpoints-time-travel/src/lab_06_checkpoints_time_travel/graph.py#build-graph{python}[labs/lab-06-checkpoints-time-travel/src/lab_06_checkpoints_time_travel/graph.py]

### 步骤 3：实证 `durability="sync"` vs `"exit"` 硬崩溃续跑对照

`run_crash_resume_demo` 借助隔离 Worker 进程在同一检查点库上分别以 `sync` 与 `exit` 跑完 `extract_snapshot` 并在 `validate_rules` 触发 `os._exit(137)`（模拟真实容器 OOM Kill），再由主进程重新打开检查点库核验快照数并尝试 `graph.invoke(None, ...)` 恢复：

<<< @/../labs/lab-06-checkpoints-time-travel/src/lab_06_checkpoints_time_travel/graph.py#crash-resume{python}[labs/lab-06-checkpoints-time-travel/src/lab_06_checkpoints_time_travel/graph.py]

### 步骤 4：遍历时间线并用 `update_state(..., as_node="validate_rules")` 分叉重放

`run_time_travel_demo` 先以偏严阈值（`2.0%`）跑完原主分支，随后在 `get_state_history()` 中定位 `next == ("validate_rules",)` 的历史检查点，调用 `update_state(..., as_node="validate_rules")` 写入放宽至 `5.0%` 后的校验结果生成新分叉 `checkpoint_id`，最后调用 `graph.invoke(None, config=forked_cfg)` 重放下游并回查原终态快照证明历史不可变：

<<< @/../labs/lab-06-checkpoints-time-travel/src/lab_06_checkpoints_time_travel/graph.py#time-travel{python}[labs/lab-06-checkpoints-time-travel/src/lab_06_checkpoints_time_travel/graph.py]

### 步骤 5：用 Functional API（`@entrypoint` + `@task`）实现同任务紧凑对照

将 `extract_snapshot_task`、`validate_rules_task` 与 `assess_risk_task` 封装为 `@task`，在 `validate_rules_task` 抛出一次性 504 超时中断后，调用 `workflow.invoke(None, config=run_cfg)` 续跑即可直接复用已持久化的快照任务缓存，无需重算上游：

<<< @/../labs/lab-06-checkpoints-time-travel/src/lab_06_checkpoints_time_travel/functional.py#functional-api{python}[labs/lab-06-checkpoints-time-travel/src/lab_06_checkpoints_time_travel/functional.py]

---

## 4. 真实运行与双模视觉实证

以下三组终端图均由 `capture.py` 真实调用阿里云百炼 `qwen3.8-flash` 并配合本地 WAL `SqliteSaver` 产出，经**视觉资产流水线（Visual Asset Pipeline）**脱敏渲染为浅/暗双模 2x 无损 WebP。

### 实证 1：`durability="sync"` vs `"exit"` 硬崩溃续跑对照（`crash-resume`）

<VpImage
  light="/images/lab-06/crash-resume-light.webp"
  dark="/images/lab-06/crash-resume-dark.webp"
  alt="Lab 06 crash-resume 场景终端图：对比 sync 模式硬崩溃保留 3 条检查点零重算续跑与 exit 模式 0 条检查点被迫从头重跑"
  caption="实跑 crash-resume：同一 OOM 硬崩溃（exit=137）下，sync 保留 3 条检查点上游拉数仅 1 次，exit 落盘为 0 被迫重算为 2 次"
/>

重点剖析上图数据：

- `"sync"` 行在 Worker 硬退出后，SQLite 中依然完好保留 **3 条**检查点（`Step -1 / 0 / 1`），待续跑节点精准指向 `validate_rules`，重启后通过 `invoke(None)` 直接接力完成研判，上游 `extract_snapshot` 全程仅执行 **1 次（零重算）**；
- `"exit"` 行因运行期间不写盘且硬崩溃跳过 `__exit__` 清理块，崩溃后检查点为 **0 条（空）**，重启无法续跑只能重新拉取快照，上游被迫执行 **2 次**。

### 实证 2：检查点时间线与 `update_state` 历史分叉重放（`time-travel`）

<VpImage
  light="/images/lab-06/time-travel-light.webp"
  dark="/images/lab-06/time-travel-dark.webp"
  alt="Lab 06 time-travel 场景终端图：展示完整父子 Checkpoint ID 时间线、原主分支 alert/HIGH 与分叉分支 passed/LOW 对照"
  caption="实跑 time-travel：基于 Step 1 锚点 8108-6686* 分叉出 8e5c-6591+ 重放为 LOW 风险放行，上游拉数总计仅 1 次且原分支终态完好保留"
/>

重点剖析父子时间线指针：

- **清晰的树状分叉链路**：原主分支 Step 2（`810c-6a28`）与时间旅行新分叉 Step 2（`8e5c-6591+`）共享同一个 `Parent CP`（Step 1 锚点 `8108-6686*`），上游耗时拉数总计严格保持 **1 次**；
- **不可变审计核验**：原主分支终态（`8e4f-6164`：`2.0%` / `alert / HIGH`）与分叉终态（`9e08-6cb6`：`5.0%` / `passed / LOW`）并存于同一 `thread_id` 检查点库中，回查原分支终态快照确认 **100% 未被分叉篡改**。

### 实证 3：Functional API（`@entrypoint` + `@task`）任务缓存续跑（`functional-compare`）

<VpImage
  light="/images/lab-06/functional-compare-light.webp"
  dark="/images/lab-06/functional-compare-dark.webp"
  alt="Lab 06 functional-compare 场景终端图：展示 Functional API 504 中断后 invoke(None) 命中 @task 缓存续跑与选型对照表"
  caption="实跑 functional-compare：validate_rules_task 触发 504 中断后，invoke(None) 直接命中 extract_snapshot_task 检查点缓存（计数恒为 1）"
/>

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `tests/test_time_travel.py` 中，全部 4 项离线单测使用 `monkeypatch` 隔离宿主机存储配置并把 SQLite 落盘至 pytest `tmp_path`（零污染仓库 `.local-data/`），通过注入 `ScriptedToolChatModel` 确定性验证：

- **硬崩溃与一次性钩子双覆盖**：既验证跨进程 OOM Kill 下 `sync`（`extract_executions == 1`）与 `exit`（`checkpoints_after_crash == 0, extract_executions == 2`）的持久化差异，也验证单进程注入一次性 `TimeoutError` 钩子的精确断点续跑；
- **分叉与不可变性断言**：断言原主分支与分叉分支产出截然不同的终态风险结论、`checkpoint_id` 互异、`extract_executions == 1`，且原分支快照回查 100% 保持原值；
- **Functional API 缓存断言**：断言首次崩溃前与 `invoke(None)` 续跑后 `extract_snapshot_task` 执行计数均为 `1`（`task_cache_hit is True`）。

### 生产高频避坑清单

1. **续跑误传原始 `input` 而非 `None` 导致从头重跑**：无论 `StateGraph` 还是 Functional API（`@entrypoint`），对已中断的 `thread_id` 再次传入非空业务输入对象都会开启一轮新执行、重跑上游节点并跳过 `@task` 缓存；从检查点恢复必须调用 `invoke(None, config=run_cfg)`。
2. **混淆 `update_state` 的 `as_node` 语义**：当回溯到 `next == ("validate_rules",)` 的历史快照时，传 `as_node="extract_snapshot"` 会保持 `next == ("validate_rules",)` 并在重放时重新运行 `validate_rules` 节点；传 `as_node="validate_rules"` 则表示“以该节点身份直接写入校验结果并推进 `next` 至下游 `llm_risk_assess`”。按需选对 `as_node` 才能避免漏算或重算。
3. **误以为 `durability="exit"` 在普通异常下也能验证丢检查点**：LangGraph 1.3 的 `durability="exit"` 仅在运行期间零刷盘，遇到普通 Python 异常退出时其 `__exit__` 清理块仍会抢救性写入 1 条末态快照（但丢失所有中间步骤历史）；真正导致 0 检查点的是容器 OOM Kill / `SIGKILL` / 断电等跳过 `__exit__` 的硬崩溃。核心长任务生产务必使用 `"sync"` 或 `"async"`。
4. **单线程多分支下对 `get_state(base_cfg)` 的误解**：时间旅行分叉重放完成后，仅含 `thread_id` 的 `base_cfg` 会指向**最新落盘的分叉分支终态**；若要审计原主分支历史结果，必须携带原终态的 `checkpoint_id` 调用 `get_state(orig_final_cfg)`。

---

## 6. 动手挑战任务

1. **对比 `as_node="extract_snapshot"` 与 `as_node="validate_rules"` 的重放差异**：在 `run_time_travel_demo` 中新增一个分支，对同一历史锚点调用 `graph.update_state(before_validate.config, {"error_rate_threshold": 0.05}, as_node="extract_snapshot")`（不手工计算 `anomalies`），再执行 `invoke(None, config=...)`，观察时间线里是否自动多出一次真正的 `validate_rules` 执行节点并补一条离线单测。
2. **演练外部 PostgreSQL 无缝切换**：使用 `docker compose -f deploy/docker-compose.yml up -d postgres` 启动本地 PostgreSQL，在 `.env` 配置 `POSTGRES_URI` 后再次运行 `uv run lab-06-time-travel --scenario time-travel`，确认无需改动一行业务代码即显示 `存储后端：postgres` 并落盘至 `checkpoints` 表。
3. **为 Functional API 增加自定义 `@task(retry_policy=...)`**：给 `validate_rules_task` 挂上 LangGraph 原生 `RetryPolicy(max_attempts=2)`，对比“任务内自动退避重试”与“中断落盘后由外部调度器 `invoke(None)` 续跑”两种容错模式的适用边界。
