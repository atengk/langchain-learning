---
title: 01 · 架构全景、运维语料与双传输 MCP 底座
sidebarTitle: 01 · 架构全景与双 MCP 底座
order: 1
description: 确立 OpsPilot 综合实战四层架构与强类型领域契约，落地 7 篇运维语料入库 Milvus 混合精排向量知识库，以及共享 WAL SQLite 运行态的 Streamable HTTP 与本地 stdio 双传输 FastMCP 自举闭环。
---

# 01 · 架构全景、运维语料与双传输 MCP 底座

## 1. 业务场景与交付目标

将前 5 篇的 16 个**实验单元（Lab）**能力收敛为一个生产级多智能体系统时，工程团队往往卡在两道现实门槛上：

1. **模拟系统缺乏真实状态闭环**：若“只读遥测”与“变更执行”各用互不相通的静态桩，根本无法在本地复验“批准变更落地 → 指标与健康状态由 `critical` 翻转为 `healthy`”的闭环；而强制手工预启多套外部服务又会抬高教学与 CI 回归门槛。
2. **协议安全与检索精度缺乏统一地基**：本地 `stdio` MCP 工具若未严守 `Path` 校验与受控动作白名单，极易留下越权执行隐患；运维手册与历史复盘若无结构化元数据过滤和二阶段精排，多服务排障很容易串用错误版本的处置步骤。

本章作为 `OpsPilot` **综合实战（Capstone）** 的第一块基石，交付 100% 仓库自包含的领域模型、语料检索与双传输 MCP 自举底座：

- **强类型领域与状态契约**：统一定义告警、分诊、隔离专家结论、应急计划、三态审批、幂等回执与复盘报告，全部复合字段以 JSON 安全字典落盘**检查点（Checkpointer）**。
- **7 篇结构化运维语料与 Milvus 混合精排**：覆盖 `payment-gateway`、`order-dispatch`、`inventory-service` 三大微服务与平台 SLO 规范，幂等写入带前缀隔离的 Milvus **向量知识库（Vector Knowledge Base）**，支持防注入标量过滤、RRF 混合召回与二阶段精排。
- **共享 WAL SQLite 双传输 FastMCP 与一键自举运行时**：`telemetry-mcp`（Streamable HTTP 只读遥测）与 `changeops-mcp`（本地 `stdio` 仅放行 4 类白名单动作并持久化幂等账本）共享同一份 WAL SQLite 运行态，经 `open_opspilot_runtime` 默认一键拉起并闭环销毁，也支持独立命令行启动与外部地址覆写。

### 一键运行命令

```bash
# 1. 同步根 uv 工作区并查看脱敏底座状态（默认零 Docker 本地回退）
uv sync --all-packages
uv run lc-doctor

# 2. 一键自举运行领域底座端到端探活（默认优先走真实向量与精排；加 --offline 零外网离线运行）
uv run opspilot-cli --mode probe
uv run opspilot-cli --mode probe --offline

# 3. 如需演练独立进程部署，也可分终端启动两套 FastMCP 并通过 --telemetry-url 覆写接入
uv run opspilot-telemetry-mcp --host 127.0.0.1 --port 8781
uv run opspilot-changeops-mcp --db-path .local-data/opspilot/ops_state.sqlite
```

---

## 2. 核心架构图与机制精讲

<VpImage
  light="/images/capstone/opspilot-arch-light.webp"
  dark="/images/capstone/opspilot-arch-dark.webp"
  alt="OpsPilot 企业级研发故障应急与变更审批多智能体平台四层全景架构图"
  caption="OpsPilot 四层全景架构：多端交互接入 -> 5 节点与双隔离子图编排 -> 双传输 MCP 与 Milvus 精排 -> 共享 WAL 与双模基础设施"
/>

### 关键架构取舍速查（对应 ADR-0005）

| 设计维度 | 工程选型 | 放弃方案与取舍原因 |
| :--- | :--- | :--- |
| **双 MCP 状态闭环** | 共享开启 `WAL + busy_timeout` 的本地 SQLite，读写短连接与 `BEGIN IMMEDIATE` 单写事务 | 放弃两套独立静态桩：跨进程实时可见 WAL 提交才能实证变更后遥测健康翻转 |
| **主图技术栈边界** | LangGraph 5 节点主干 + 2 个全异步状态隔离编译子图，原生契合 `langchain[mcp]` | 放弃强行嵌套**深度智能体（Deep Agent）**：应急审批重在可控状态机、强校验中断与低延迟，而非长周期开放式虚拟文件系统 |
| **变更安全与幂等** | 4 类声明式动作白名单（`rollback_release` / `scale_replicas` / `update_pool_config` / `drain_canary`）+ 主键幂等账本 | 放弃通用 shell 执行与无账本直写：彻底阻断越权命令，保证并发重放或检查点重演下真实副作用次数恒为 `1` |
| **运行时生命周期** | `open_opspilot_runtime` 默认以 `AsyncExitStack` 一键自举，支持 `--telemetry-url` 覆写 | 放弃强制多终端手工预启：兼顾读者零门槛一键运行、离线 CI 隔离测试与生产独立部署 |

---

## 3. 单一信源分步实现

### 3.1 强类型领域模型与 JSON 安全图状态

`RemediationPlan` 与 `ApprovalDecision` 在边界层直接把“需要执行时必选白名单动作”、“驳回必填理由”以及“编辑仅放行受控参数键”编码为 Pydantic 模型校验；`OpsPilotState` 将复合领域对象统一序列化为 JSON 安全字典，兼容严格 msgpack 检查点反序列化：

<<< @/../capstone/src/opspilot/schemas.py#opspilot-schemas{python}[capstone/src/opspilot/schemas.py]

<<< @/../capstone/src/opspilot/schemas.py#opspilot-state{python}[capstone/src/opspilot/schemas.py]

### 3.2 7 篇运维语料切分与 Milvus 二阶段混合精排

语料入库管线先解析每篇文档的 YAML Frontmatter 元数据（`doc_id`、`doc_type`、`service`、`severity`、`version`），再经 Markdown 标题切分与递归字符切分生成确定性 `chunk_id` 并幂等写入公共 `MilvusVectorKnowledgeBase`；检索阶段先经白名单过滤防表达式注入，再执行稠密+双语稀疏 RRF 混合召回与二阶段精排：

<<< @/../capstone/src/opspilot/knowledge.py#knowledge-ingestion{python}[capstone/src/opspilot/knowledge.py]

<<< @/../capstone/src/opspilot/knowledge.py#knowledge-search{python}[capstone/src/opspilot/knowledge.py]

### 3.3 共享 WAL SQLite 运行态与双传输 FastMCP

`SharedOpsStateStore` 在所有读写路径启用 WAL 与短连接，确保独立 `stdio` 子进程提交的变更与健康翻转在下一毫秒即对 Streamable HTTP 遥测服务可见；`telemetry-mcp` 严格以只读连接开放指标/日志/发布/健康探针，`changeops-mcp` 严格校验动作白名单与幂等键并将所有业务违规转为标准 MCP `ToolError`：

<<< @/../capstone/src/opspilot/telemetry_mcp.py#telemetry-http-mcp{python}[capstone/src/opspilot/telemetry_mcp.py]

<<< @/../capstone/src/opspilot/changeops_mcp.py#changeops-stdio-mcp{python}[capstone/src/opspilot/changeops_mcp.py]

### 3.4 统一异步运行时自举与安全红线探活

`open_opspilot_runtime` 通过单一 `AsyncExitStack` 闭环托管双模检查点、长期记忆存储、缓存限流后端、Milvus 向量知识库以及双传输 FastMCP（`MCPConfig` 自动给工具附加 `telemetry_` / `changeops_` 命名空间防冲突），退出上下文时自动回收 Uvicorn、子进程与本地 Milvus Lite 文件锁：

<<< @/../capstone/src/opspilot/runtime.py#opspilot-runtime{python}[capstone/src/opspilot/runtime.py]

---

## 4. 真实运行与双模视觉实证

执行 `uv run opspilot-cli --mode probe` 后，系统自动完成语料幂等入库、Milvus 标量过滤混合精排、裸字符串 `stdio` 路径拒接、非白名单动作拦截、幂等键重放以及跨进程遥测健康翻转复验：

<VpImage
  light="/images/capstone/foundation-probe-light.webp"
  dark="/images/capstone/foundation-probe-dark.webp"
  alt="OpsPilot 领域底座与双传输 MCP 闭环探活终端双模实跑截图"
  caption="OpsPilot 底座探活输出：7 篇语料混合精排命中、双安全红线拦截、同键重放计数恒为 1 且健康态由 critical 翻转为 healthy"
/>

重点观察输出中的四项实证信号：

1. **前缀隔离与幂等入库**：集合名经 `resolve_milvus_collection_name` 自动附加全局前缀（如 `lc_learn_opspilot_runbooks`），7 篇语料稳定切分并按确定性 `chunk_id` 幂等覆盖，重复启动不会产生重复块。
2. **安全边界双拦截**：`MCPAdapter(str(script_path))` 直接触发 `ValueError` 拒绝本地脚本裸字符串路径；向 `changeops-mcp` 传入未注册动作 `exec_shell` 立即被服务端以白名单错误拦回。
3. **命名空间隔离与跨进程健康翻转**：`MCPConfig` 将 6 个异步工具清晰区分为 `telemetry_*` 与 `changeops_*`；执行 `rollback_release` 后，通过 `telemetry_get_service_health` 立即观测到 `payment-gateway` 由 `critical` 翻转为 `healthy`。
4. **持久幂等防重**：携带同一 `idempotency_key` 第二次调用 `changeops_execute_controlled_change` 时，`deduplicated=True` 且真实执行次数严格保持为 `1`。

---

## 5. 离线回归测试与生产避坑

### 离线测试接缝设计

本阶段测试覆盖 `capstone/tests/test_foundation.py` 与 `capstone/tests/test_runtime_mcp.py`，全部在公共入口接缝处验证外部契约而非私有内部实现：

- **环境变量完全隔离**：通过 `monkeypatch` 清除宿主机潜在的密钥与外部中间件连接串，强制指向 `tmp_path`，杜绝本地 `.env` 干扰 CI 断言。
- **零外网实跑真实本地引擎**：注入 `DeterministicEmbeddings` 与 `LocalLexicalReranker` 等**离线测试替身（Offline Test Double）**，直接驱动真实本地 `Milvus Lite`、WAL SQLite 与真实双传输 FastMCP 子进程/本地回环服务完成全链路闭环回归，同时额外验证了预启外部 `telemetry-mcp` URL 覆写场景。

```bash
# 运行 OpsPilot 离线确定性回归套件（零 API Key、零外网）
uv run pytest capstone/tests -v

# 按需显式执行真实百炼向量与精排冒烟测试
uv run pytest capstone/tests -m live -v
```

### 高频生产避坑清单

1. **Python `sqlite3.executescript` 隐式提交事务**：在已开启 `BEGIN IMMEDIATE` 的连接上调用 `executescript()` 会静默提前 `COMMIT`，导致后续手动 `COMMIT`/`ROLLBACK` 报 `no transaction is active`；建表与种子写入应逐条使用 `conn.execute()` 保持在同一原子事务内。
2. **跨进程 WAL 读快照滞后**：若 `telemetry-mcp` 长期复用未结束事务的常驻连接，`changeops-mcp` 子进程写入的健康翻转可能无法立即可见；采用 WAL 模式配合短生命周期只读连接（`mode=ro` + `PRAGMA query_only=ON`）即可同时守住只读边界与实时可见性。
3. **Windows 下本地 `milvus-lite` 文件锁残留**：务必始终通过公共底座 `open_milvus_client` 进入与退出上下文，依赖其引用计数与 `release_server(...)` 自动卸载本地服务实例，防止 `tmp_path` 清理触发 `WinError 32`。

---

## 6. 动手挑战任务

1. **扩展第 4 个受管微服务**：在 `schemas.py`、`ops_store.py` 与 `capstone/data/knowledge/` 中新增一个 `settlement-ledger` 服务及其专属 Runbook，并为它设计一条新的故障种子与恢复验证测试（提示：关注白名单校验与标量过滤同步生效）。
2. **增加只读演练开关（`dry_run`）**：为 `changeops_mcp.py` 的 `execute_controlled_change` 增加可选 `dry_run: bool = False` 参数，在不写入 `change_ledger` 也不翻转运行态的前提下返回参数合法性与预期影响预览，并补充对应的离线单测。
3. **演练外部中间件切换**：配置 `.env` 中的 `MILVUS_URI` 或启动仓库参考容器后重跑 `uv run opspilot-cli --mode probe`，对比 `Milvus=milvus_lite` 与 `Milvus=milvus` 的探活输出，验证集合前缀隔离与 `STORAGE_BACKEND_MODE=local` 一键本地回退。
