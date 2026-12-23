---
title: Lab 07 · 跨线程长期记忆 Store 与语义回忆
sidebarTitle: Lab 07 · 跨线程长期记忆
order: 7
description: 在单张 LangGraph 1.3 状态机上协同挂载双模 Checkpointer 与启用向量索引的 Memory Store（sqlite-vec↔pgvector），实战三层命名空间隔离、Runtime 语义回忆与 ToolRuntime 幂等偏好更新。
---

# Lab 07 · 跨线程长期记忆 Store 与语义回忆

## 1. 业务场景与交付目标

研发团队在日常代码评审、脚手架搭建与故障复盘中，常常会反复向 AI 助理强调同一批约束：“团队 Python 服务统一用 `uv` + `ruff`”、“SQL 严禁 `SELECT *`”、“我个人偏好先给结论再给 Pydantic v2 示例”。如果只依赖绑定到单个 `thread_id` 的**检查点（Checkpointer）**，每次新开一条会话线程助理就会彻底失忆；反过来，若把所有人的偏好混写在同一张无隔离键值表里，或者每次偏好变更都不断追加新记录而非覆盖旧值，又会迅速演变成“多用户隐私串台”和“旧偏好与新偏好互相打架”的记忆腐化事故。

本实验单元（`lab-07-long-term-memory`）围绕**记忆规范与偏好的研发助理**微场景，在单张 **LangGraph 1.3 `StateGraph`** 上完整落地短期检查点与跨线程**长期记忆存储（Memory Store）**的双层协同：

- **双模双库协同零冲突**：通过公共**存储工厂（Storage Factory）**同时开启 `open_checkpointer` 与 `open_store(..., embeddings=...)`——本地自动落盘独立 WAL 双库（`checkpoints.sqlite` 与内置 `sqlite-vec` 的 `store.sqlite`），配置 `POSTGRES_URI` 即无缝切换至 `PostgresSaver` + `PostgresStore`（`pgvector`）；
- **三层命名空间租户隔离**：明确划分团队共享规范、个人编码偏好与个人历史排障片段三层命名空间，确保同团队成员共享规范而私有记忆严格隔离；
- **原生运行时依赖注入**：严禁闭包硬绑外部 Store；读路径由推理前节点 `recall_memory` 经 `Runtime[AssistantContext]` 自动执行向量语义回忆，写路径由 3 个工具（`remember_preference`、`forget_memory`、`list_memories`）经 `ToolRuntime.store` 驱动；
- **稳定逻辑 Key 幂等 Upsert**：写入前按规范化 `key` 检查存量，重复写入直接覆写旧条目并返回 `updated`，根治长期记忆重复堆积与自相矛盾；
- **双模视觉与全离线回归**：离线注入 `DeterministicEmbeddings(16)` 跑通真实 `sqlite-vec` 语义检索回归，真网对接阿里云百炼 `qwen3.8-flash` + `text-embedding-v4` 实跑采集双模终端实证。

### 一键运行命令

```bash
# 1. 运行离线确定性回归测试（本地双库 WAL SQLite + sqlite-vec + DeterministicEmbeddings）
uv run pytest labs/lab-07-long-term-memory -v

# 2. 真实百炼实跑：Thread-A 写入 -> Thread-B 跨线程回忆并同 Key 覆写 -> Thread-C 复验
uv run lab-07-memory-assistant --scenario cross-thread --tier fast

# 3. 真实百炼实跑：同团队 Alice 与 Bob 共享团队规范、私有偏好与历史片段严格隔离
uv run lab-07-memory-assistant --scenario isolation --tier fast

# 4. 执行阿里云百炼 qwen3.8-flash + text-embedding-v4 真网冒烟测试
uv run pytest labs/lab-07-long-term-memory -m live -v
```

---

## 2. 核心架构图与机制精讲

在同一张编译图（`builder.compile(checkpointer=cp, store=store)`）中，**检查点（Checkpointer）**负责按 `thread_id` 管好当前对话的“工作记忆”，**长期记忆存储（Memory Store）**负责按 `(team_id, user_id)` 命名空间管好跨线程的“语义档案”：

```mermaid
flowchart TB
    Start(["START (thread_id + AssistantContext)"]) --> Recall["1. recall_memory<br/>Runtime[AssistantContext].store.search()"]
    Recall --> Agent["2. assistant_agent<br/>注入三层语义回忆至 SystemMessage"]
    Agent -->|"含 tool_calls"| Tools["3. ToolNode (ToolRuntime.store)<br/>remember_preference / forget_memory / list_memories"]
    Tools --> Agent
    Agent -->|"无 tool_calls"| EndNode(["END"])

    subgraph DualStorage["公共存储工厂双库底座（ADR-0002 WAL 隔离）"]
        CP["open_checkpointer()<br/>checkpoints.sqlite ↔ PostgresSaver<br/>按 thread_id 隔离短期会话"]
        Store["open_store(embeddings=...)<br/>store.sqlite(sqlite-vec) ↔ PostgresStore(pgvector)<br/>team/standards · user/preferences · user/episodes"]
    end

    Agent -.->|"短期对话快照"| CP
    Recall -.->|"向量语义读路径"| Store
    Tools -.->|"稳定 Key 幂等写路径"| Store
```

### 短期检查点 vs 长期记忆存储与三层命名空间对照

| 记忆层次 | 承载原语 | 作用域与生命周期 | 本实验存储落位 |
| :--- | :--- | :--- | :--- |
| **短期会话状态** | `Checkpointer`（`open_checkpointer`） | 严格绑定单个 `thread_id`，新开会话从零开始 | `checkpoints.sqlite`（WAL）↔ `PostgresSaver` |
| **团队共享规范** | `Memory Store`（`open_store`） | `("lc_learn", "lab07", "team", team_id, "standards")` | `store.sqlite`（`sqlite-vec`）↔ `PostgresStore`（`pgvector`） |
| **个人偏好档案** | `Memory Store`（`open_store`） | `("lc_learn", "lab07", "user", user_id, "preferences")` | 同上，按稳定逻辑 `key` 幂等 Upsert |
| **个人历史片段** | `Memory Store`（`open_store`） | `("lc_learn", "lab07", "user", user_id, "episodes")` | 同上，跨线程按向量余弦相似度按需召回 |

---

## 3. 单一信源分步实现

> 以下全部核心代码均经 VitePress 构建期从通过 `pytest` 校验的真实源码切片直引，确保文档与代码零漂移。

### 步骤 1：定义不可变身份上下文与三层命名空间契约

将 `AssistantContext(team_id, user_id)` 声明为冻结数据类并由专用构造函数生成三层命名空间元组，避免在业务节点和工具中散落硬编码前缀导致多租户串台：

<<< @/../labs/lab-07-long-term-memory/src/lab_07_long_term_memory/schemas.py#memory-namespaces{python}[labs/lab-07-long-term-memory/src/lab_07_long_term_memory/schemas.py]

### 步骤 2：基于 `ToolRuntime.store` 实现零闭包幂等记忆工具集

三个 `@tool` 均通过 `runtime: ToolRuntime[AssistantContext, Any]` 动态获取当前图绑定的 `store` 与身份上下文——`remember_preference` 先规整 `key` 再查存量返回 `created`/`updated`，`forget_memory` 精准删除指定条目，`list_memories` 仅列举当前团队与当前用户可见作用域：

<<< @/../labs/lab-07-long-term-memory/src/lab_07_long_term_memory/tools.py#memory-tools{python}[labs/lab-07-long-term-memory/src/lab_07_long_term_memory/tools.py]

### 步骤 3：组装双存储状态机并落地 `Runtime[AssistantContext]` 自动语义回忆

`build_memory_assistant_graph` 在编译期同时挂载 `checkpointer` 与 `store`；每轮请求先经过 `recall_memory` 节点对三层命名空间执行向量语义检索并按相似度排序，再由 `assistant_agent` 注入系统提示上下文：

<<< @/../labs/lab-07-long-term-memory/src/lab_07_long_term_memory/graph.py#build-graph{python}[labs/lab-07-long-term-memory/src/lab_07_long_term_memory/graph.py]

### 步骤 4：通过成对上下文管理器驱动跨线程回忆与多用户隔离实证

`run_cross_thread_demo` 与 `run_isolation_demo` 在同一 `with open_checkpointer(...) as cp, open_store(...) as store:` 作用域内验证双库协同，实网自动经**模型工厂（Model Factory）**注入 `text-embedding-v4`，离线测试无缝切换为 `DeterministicEmbeddings(16)`：

<<< @/../labs/lab-07-long-term-memory/src/lab_07_long_term_memory/graph.py#run-demos{python}[labs/lab-07-long-term-memory/src/lab_07_long_term_memory/graph.py]

---

## 4. 真实运行与双模视觉实证

以下两组终端图均由 `capture.py` 真实调用阿里云百炼 `qwen3.8-flash` + `text-embedding-v4` 配合本地 WAL `SqliteSaver` + `SqliteStore`（`sqlite-vec`）产出，经**视觉资产流水线（Visual Asset Pipeline）**脱敏渲染为浅/暗双模 2x 无损 WebP。

### 实证 1：跨线程语义回忆与同 Key 幂等覆写更新（`cross-thread`）

<VpImage
  light="/images/lab-07/memory-cross-thread-light.webp"
  dark="/images/lab-07/memory-cross-thread-dark.webp"
  alt="Lab 07 cross-thread 场景终端图：展示 Thread-A 写入、Thread-B 跨线程语义回忆与同 Key 覆写更新、Thread-C 新线程复验及终态 2 条快照"
  caption="实跑 cross-thread：Thread-A 沉淀的规范与偏好在全新 Thread-B 自动语义召回，按原 key=code_style 覆写后终态仅保留 2 条零重复记录"
/>

重点剖析上图 3 处关键实证：

1. **跨线程零失忆**：`Thread-A` 从空库写入 `python_toolchain` 与 `code_style` 后，开启全新空线程 `Thread-B#1` 提问订单服务数据模型时，`recall_memory` 立即通过 `text-embedding-v4` + `sqlite-vec` 语义召回两条记忆（相似度 `0.62` / `0.56`）。
2. **同 Key 幂等覆写防腐化**：`Thread-B#2` 要求改用 Pydantic v2 BaseModel，`remember_preference` 命中存量 `code_style` 并返回 `updated(pref/code_style)`；底部终态 Store 快照证实 `user_preferences` 严格只有 **1 条**最新记录，彻底避免新旧偏好共存冲突。
3. **无工具直达复验**：全新会话 `Thread-C` 无需任何额外工具调用（动作列 `-`），仅凭前置自动语义回忆即精准按 Pydantic v2 + `uv`/`ruff` 规范作答。

### 实证 2：三层命名空间团队共享与多用户隔离（`isolation`）

<VpImage
  light="/images/lab-07/memory-isolation-light.webp"
  dark="/images/lab-07/memory-isolation-dark.webp"
  alt="Lab 07 isolation 场景终端图：同团队 Alice 与 Bob 提问同一研发问题，团队规范双向共享且 Alice 私有偏好与历史片段对 Bob 零泄露"
  caption="实跑 isolation：同一问题下 Alice 召回团队规范+私有偏好+历史排障共 4 条，Bob 仅召回 2 条团队规范，多用户隔离核验 PASS"
/>

重点剖析隔离边界：

- `alice` 同时召回 2 条团队共享规范（`sql_safety` `0.67`、`python_toolchain` `0.40`）与 2 条个人私有记忆（`review_style` `0.51`、`pool_incident` `0.46`），回答中精准融入了“先给结论再配 Pydantic v2 示例”和“检查 orders 联合索引防连接池耗尽”；
- 切换为同团队 `bob` 后，仅召回 2 条团队共享规范，对 `alice` 的私有偏好与历史排障片段实现 **100% 命名空间硬隔离**，助理如实提示“你暂无个人偏好记录”。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `tests/test_memory_assistant.py` 中，全部 4 项离线单测借助 `DeterministicEmbeddings(16)` + `ScriptedToolChatModel` 与 pytest `tmp_path` 独立双库路径，100% 离线验证真实 `SqliteSaver` + `SqliteStore`（`sqlite-vec`）协同链路：

- **跨线程回忆与同 Key 覆写断言**：断言独立双库文件落盘、`thread-B` 跨线程召回 `python_toolchain`/`code_style`、更新返回 `updated` 且终态 `user_preferences` 严格保持单条最新记录；
- **遗忘与列举闭环断言**：验证 `forget_memory` 删除临时偏好后，后续新线程语义检索不再召回该条目；
- **三层命名空间与双向隔离断言**：验证命名空间元组格式严格符合规范、同团队下 `bob` 仅命中 `team_standards` 且对 `alice` 私有空间零泄露，以及双方均持有私有偏好时彼此严格隔离不串台。

### 生产高频避坑清单

1. **同一张图让 Checkpointer 与 Store 共用单个 SQLite 文件**：上游 `SqliteSaver` 与 `SqliteStore` 各自持有独立连接，单文件并发写入极易报 `database is locked`；必须遵循 ADR-0002 默认拆分 `checkpoints.sqlite` 与 `store.sqlite` 双库并开启 WAL 与 `busy_timeout`。
2. **在工具函数里通过闭包硬绑外部 `store` 实例**：闭包硬绑不仅破坏函数无状态复用，还容易在多用户并发请求中绕过 `context_schema` 造成越权读写；务必使用 LangGraph 1.3 原生 `ToolRuntime.store` 与 `ToolRuntime.context`。
3. **用随机 UUID 作为偏好记忆的 `key`**：若每次模型调用 `remember_preference` 都自动生成新 UUID，用户修改偏好后旧偏好仍留在向量库里，下次语义检索会把相互矛盾的新旧两条一起塞进 Prompt；必须为同类偏好约定稳定逻辑 `key` 执行幂等 Upsert。
4. **遗漏 `index_fields` 或混用不同维度嵌入模型**：向已有 `store_vectors` 写入维度不一致的向量会触发维度校验异常；务必在 `open_store(..., embeddings=..., index_fields=["text"])` 保持同一库内嵌入模型与维度一致，离线测试与真网运行严格分离数据库文件。

---

## 6. 动手挑战任务

1. **引入置信度阈值过滤低相关噪音**：当前 `recall_memory` 会返回各命名空间的 Top-K 命中，即使提问与某条记忆完全无关；尝试在 `recall_memory` 中加入 `min_score` 阈值过滤（思考离线 16 维伪向量与实网 1024 维 `text-embedding-v4` 分数分布的差异），并补充离线单测。
2. **新增后台自动沉淀排障片段节点**：在 `assistant_agent` 收口后增加一个条件触发的 `extract_episode` 节点，当用户消息包含“复盘/教训/根因”关键词时自动提炼一条 `user_episodes` 记忆写入 `runtime.store`，对比“显式工具写入”与“后台隐式提取”的工程优缺点。
3. **切换外部 PostgreSQL + `pgvector` 验证**：拉起 `docker compose -f deploy/docker-compose.yml up -d postgres` 并在 `.env` 配置 `POSTGRES_URI`，零改动运行 `uv run lab-07-memory-assistant --scenario cross-thread`，观察 `store` 与 `store_vectors` 两张表的自动建表与检索行为。
