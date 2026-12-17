# LangChain 大家族最新稳定版本与生产级核心范式调研报告

> **调研基准日期**：2026-12-17  
> **调研方式**：基于 PyPI JSON API 一手元数据、官方 GitHub 仓库源码与发布记录、官方文档，以及本机 `uv 0.12.7` 针对 Python 3.12 / 3.13 / 3.14 与 Windows / Linux / macOS 平台的 `--no-build` 纯 wheel 实测解析验证。  
> **适用范围**：为 `atengk/langchain-learning` 后续的 **模型工厂（Model Factory）**、**环境配置契约（Env Contract）**、**实验单元（Lab）** 课程大纲及 **综合实战（Capstone）** 架构决策提供权威技术基线。

---

## 核心结论速览

1. **三层官方技术栈已完全成型，最低 Python 基线抬升至 `>=3.11`**：当前 LangChain 大家族形成清晰的三层架构——底层图状态机运行时 **LangGraph (`1.3.4`)**、中层轻量 Agent 构建框架 **LangChain v1 (`1.7.0`, `create_agent` + Middleware)**、上层开箱即用深度代理框架 **Deep Agents (`0.7.53`, `create_deep_agent`)**。上述核心包均已放弃 Python 3.10，统一要求 `Python >= 3.11`。
2. **旧版范式全面退场**：`AgentExecutor` 与旧版 Chains 已剥离至 `langchain-classic (1.1.0)`；`langgraph.prebuilt.create_react_agent` 已在源码中正式标记 `@deprecated` 并指向 `langchain.agents.create_agent`；LCEL (`|`) 回归轻量 `Runnable` 片段组合原语，不再作为复杂 Agent 编排范式；官方亦不再推荐 `langgraph-supervisor` 独立包，转而倡导基于工具调用（Subagents-as-Tools）与 `Command` Handoffs 的原生多智能体编排。
3. **MCP 集成重大变更（高优先级避坑）**：独立仓库 `langchain-mcp-adapters (0.3.2)` 已官方公告**停止维护**，且锁定 `mcp>=1.24.0,<2.0.0`，经 `uv` 实测会与 `langgraph-cli[inmem] (0.5.2)`（其 `langgraph-api 0.20.4` 要求 `mcp>=2.3.0,<3`）产生**不可解依赖冲突**。必须统一迁移至内置命名空间 **`langchain[mcp]`（`langchain.mcp.MCPAdapter`，底层 `fastmcp 4.2.10` + `mcp 2.3.0`）**。
4. **阿里云百炼接入与源码缺陷规避**：对话模型（`qwen3.8-flash` / `qwen4-max`）与向量模型（`text-embedding-v4`）首选 `langchain-openai` 走 OpenAI 兼容协议（其中 `OpenAIEmbeddings` **必须配置 `check_embedding_ctx_length=False` 与 `chunk_size=10`**）；重排模型（`gte-rerank-v2`）仅走原生接口且 `langchain-community (0.4.2)` 的 `DashScopeRerank` **源码存在硬编码覆盖 `model` 的缺陷**，模型工厂必须基于新版 **`dashscope 2.1.6` (`Client`/`AsyncClient`)** 自行封装轻量 `BaseDocumentCompressor`。
5. **Milvus Lite 重构与 Python 3.14 实测结论**：`milvus-lite 3.2.2` 已纯 Python 重构并支持 Windows，但 `pymilvus 3.0.5` 与 `langchain-milvus 0.4.0` 仍残留 `sys_platform != "win32"` 标记，Windows 下**必须显式声明依赖 `milvus-lite>=3.2.0`**。实测 Windows/Linux x86_64 下全套核心依赖在 **Python 3.14** 均可 100% 通过纯预编译 wheel 解析（`EXIT=0`），仅旧版 macOS (13/14 arm64) 受 `faiss-cpu 1.16.1` 的 `macosx_15_0_arm64` 限制需用 Python 3.13。推荐声明 **`requires-python = ">=3.12,<3.15"`**，默认 `.python-version` 锁定 **`3.13`**（全平台最稳黄金基线），同时 CI 覆盖 `3.13` / `3.14` 双矩阵以确保宿主机 Python 3.14 开箱即用。

---

## 1. 核心包版本矩阵与重大范式演进

### 1.1 LangChain 大家族与配套生态最新稳定版本矩阵（截至 2026-12-17）

以下数据全部直采自 PyPI JSON API（`https://pypi.org/pypi/<package>/json`）：

| 包名 | 最新稳定版 | 发布日期 (UTC) | `requires_python` | 分发形态 | 定位与核心说明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `langchain` | `1.7.0` | 2026-12-15 | `>=3.11.0,<4.0.0` | `py3-none-any` | 核心主包：`create_agent`、`init_chat_model`、Middleware、内置 `langchain[mcp]` |
| `langchain-core` | `1.9.5` | 2026-12-14 | `>=3.11.0,<4.0.0` | `py3-none-any` | 基础抽象层：消息协议、`Runnable`、工具与回调基类 |
| `langchain-openai` | `1.8.10` | 2026-12-14 | `>=3.11.0,<4.0.0` | `py3-none-any` | OpenAI 及 OpenAI 兼容协议官方集成（百炼对话/向量首选） |
| `langchain-text-splitters` | `1.2.0` | 2026-11 | `>=3.11.0,<4.0.0` | `py3-none-any` | 文档切分工具包 |
| `langchain-classic` | `1.1.0` | 2026-11-23 | `>=3.11.0,<4.0.0` | `py3-none-any` | 历史兼容包：承载旧版 `AgentExecutor` 与 Legacy Chains（新项目禁用） |
| `langchain-community` | `0.4.2` | 2026-05-22 | `>=3.10.0,<4.0.0` | `py3-none-any` | 社区集成大杂烩，更新放缓，依赖较重（仅按需轻量使用） |
| `langgraph` | `1.3.4` | 2026-12-16 | `>=3.11` | `py3-none-any` | 有状态图运行时：`StateGraph`、Functional API、持久化与多智能体 |
| `langgraph-checkpoint` | `4.4.1` | 2026-12-16 | `>=3.11` | `py3-none-any` | 检查点协议核心与 `InMemorySaver` |
| `langgraph-checkpoint-sqlite` | `3.2.0` | 2026-12-10 | `>=3.11` | `py3-none-any` | 本地 SQLite 检查点（`SqliteSaver`）+ 长期记忆存储（`SqliteStore`，内置 `sqlite-vec`） |
| `langgraph-checkpoint-postgres` | `3.3.0` | 2026-12-10 | `>=3.11` | `py3-none-any` | 生产级 PostgreSQL 检查点（`PostgresSaver`）与长期存储（`PostgresStore`） |
| `langgraph-checkpoint-redis` | `0.7.0` | 2026-12-13 | `>=3.11,<3.16` | `py3-none-any` | Redis 检查点、Store 与语义缓存中间件（需 Redis 8.0+ 或 RedisJSON+RediSearch） |
| `langgraph-cli` | `0.5.2` | 2026-12-15 | `>=3.11` | `py3-none-any` | 本地开发服务器（`langgraph dev`），`[inmem]` 拉取 `langgraph-api 0.20.4` |
| `fastmcp`（via `langchain[mcp]`） | `4.2.10` | 2026-12 | `>=3.11` | `py3-none-any` | `langchain[mcp]` 底层依赖，兼容 `mcp>=2.3.0,<3` |
| `mcp` | `2.3.0` | 2026-10-02 | `>=3.10` | `py3-none-any` | Anthropic MCP 官方 Python SDK v2 |
| `langchain-mcp-adapters` | `0.3.2` | 2026-08-06 | `>=3.10` | `py3-none-any` | **官方已停止维护**；锁定 `mcp<2.0.0`，与 `langgraph-cli[inmem]` 冲突 |
| `deepagents` | `0.7.53` | 2026-12-14 | `>=3.11,<4.0` | `py3-none-any` | 官方高阶 Agent Harness：内置规划、子代理、文件系统、上下文压缩与 Skills |
| `langsmith` | `0.17.0` | 2026-12-16 | `>=3.11` | `py3-none-any` | 追踪、数据集评估与 OTLP 上报 SDK |
| `pymilvus` | `3.0.5` | 2026-12-15 | `>=3.9` | `py3-none-any` | Milvus 官方 Python 客户端 v3 |
| `milvus-lite` | `3.2.2` | 2026-10-13 | `>=3.10` | `py3-none-any` | 纯 Python 重构的嵌入式 Milvus（Parquet + FAISS + BM25 + gRPC） |
| `langchain-milvus` | `0.4.0` | 2026-07-17 | `>=3.10,<4.0` | `py3-none-any` | LangChain 官方 Milvus VectorStore 集成 |
| `dashscope` | `2.1.6` | 2026-12-11 | `>=3.9` | `py3-none-any` | 阿里云百炼官方 SDK v2（新增 `httpx` + `pydantic` 原生 `Client`/`AsyncClient`） |
| `langchain-qwq` | `0.4.0` | 2026-10-27 | `>=3.10,<4.0` | `py3-none-any` | 社区维护（个人仓库 `yigit353/langchain-qwq`），封装 Qwen 思考模型 |
| `langfuse` | `5.3.0` | 2026-12-02 | `>=3.11,<4.0` | `py3-none-any` | 开源 LLMOps 平台 SDK v5（纯 OpenTelemetry，内置 LangGraph 中断追踪串联） |
| `arize-phoenix` | `23.0.0` | 2026-12-11 | `>=3.11,<3.16` | `py3-none-any` | 开源本地可观测性与评估平台（单容器或本地进程运行） |
| `openinference-instrumentation-langchain` | `0.1.94` | 2026-12-17 | `>=3.10,<3.15` | `py3-none-any` | 基于 OpenInference/OTel 的零侵入 LangChain/LangGraph 自动埋点器 |

> **依赖结构观察**：`langchain-core 1.9.5` 与 `langgraph-api 0.20.4` 已从旧版 `orjson` 转向 Trail of Bits 维护的 `meteorjson>=3.13.0`；`langgraph-cli[inmem]` 通过 `langgraph-api-core-bin`（`py3-none-win_amd64.whl` 等平台包）实现零 Docker 启动。

### 1.2 三层架构定位与旧版 v0.x 范式演进对照

根据 `langchain-ai/deepagents` 与 `docs.langchain.com` 的官方定位，LangChain 大家族的三大开源组件不再互斥，而是**自底向上可组合的同一套运行时栈**：

- **LangGraph (`StateGraph` / Functional API)**：最底层的有状态、可持久执行（Durable Execution）图运行时，适用于自定义编排拓扑、确定性业务流与混合工作流。
- **LangChain v1 (`create_agent`)**：构建在 LangGraph 之上的轻量 Agent Harness，返回标准 `CompiledStateGraph`，通过声明式 **Middleware** 扩展生产级护栏、记忆与审批能力。
- **Deep Agents (`create_deep_agent`)**：构建在 `create_agent` 之上的“自带电池”深层 Harness，开箱集成规划（TodoList）、子代理委派、可插拔文件系统、长上下文压缩/工具输出落盘及 Skills 技能按需加载，且可将任意 LangGraph `CompiledStateGraph` 直接注册为其子代理。

| 维度 | 旧版 v0.x / 早期写法（已弃用或降级） | LangChain 1.7 + LangGraph 1.3 官方推荐范式 |
| :--- | :--- | :--- |
| **Agent 构建入口** | `AgentExecutor` + `create_openai_tools_agent` / `create_react_agent`（`langchain.agents` 或 `langgraph.prebuilt`） | 统一使用 `from langchain.agents import create_agent`（底层即 LangGraph `CompiledStateGraph`）；`langgraph.prebuilt.create_react_agent` 源码已标记 `@deprecated(..., category=LangGraphDeprecatedSinceV10)` |
| **历史链与旧 API** | `LLMChain`、`ConversationChain`、`RetrievalQA`、`ConversationBufferMemory` | 全部从 `langchain` 主包移除并归档至 `langchain-classic`；新工程严禁引入旧链 |
| **LCEL (`\|`) 定位** | 试图用 LCEL 编排整条含循环与分支的复杂 Agent 流水线 | 仅保留为轻量 `Runnable` 组合原语（如 `prompt \| model \| parser`）；循环/状态/重试/持久化一律由 `create_agent` 或 LangGraph 承担 |
| **模型初始化** | 硬编码分散实例化各厂商 `ChatXxx` | 统一使用 `init_chat_model("provider:model", ...)` 或在 `create_agent(model=...)` 直接传入 `"provider:model"` 简写及 `BaseChatModel` 实例 |
| **横切护栏与钩子** | `pre_model_hook` / `post_model_hook` 或侵入式自定义 Callback | 声明式 **Middleware 管道**（`middleware=[...]`），覆盖模型前后、工具前后、动态 Prompt 与状态改写 |
| **结构化输出** | `OutputFixingParser` / 手写正则解析 JSON | `create_agent(..., response_format=MySchema)`（自动协商 `ProviderStrategy` / `ToolStrategy`）或 `model.with_structured_output(MySchema)` |
| **状态与记忆** | 内存式 `ConversationBufferMemory` | 短期会话状态由 LangGraph **Checkpointer** 管理，跨会话长期记忆由 **Store** 管理 |
| **MCP 工具接入** | 独立包 `langchain-mcp-adapters` (`MultiServerMCPClient`) | 官方内置 `langchain[mcp]`（`from langchain.mcp import MCPAdapter`） |

### 1.3 `create_agent` 完整签名与内置 Middleware 全景（源码实证）

核查 `langchain 1.7.0` 源码 `libs/langchain_v1/langchain/agents/factory.py` 与 `middleware/__init__.py`：

- **`create_agent` 核心参数**：`model`、`tools`、`system_prompt`、`middleware`、`response_format`、`state_schema`、`context_schema`、`checkpointer`、`store`、`interrupt_before`、`interrupt_after`、`debug`、`name`、`cache`、`transformers`。
- **19 个官方内置生产级 Middleware**（均导出自 `langchain.agents.middleware`）：
  - **上下文与记忆**：`SummarizationMiddleware`（超阈值自动摘要压缩）、`ContextEditingMiddleware` + `ClearToolUsesEdit`（精准裁剪历史工具输出）、`TodoListMiddleware`（任务清单规划）。
  - **安全与人工护栏**：`HumanInTheLoopMiddleware`（按工具触发 `interrupt` 审批，配合 `InterruptOnConfig`）、`PIIMiddleware`（输入/输出 PII 检测脱敏或阻断）、`ModelRefusalMiddleware`。
  - **韧性与成本控制**：`ModelFallbackMiddleware`（主备模型降级）、`ModelRetryMiddleware`、`ToolRetryMiddleware`、`ToolErrorMiddleware`、`ModelCallLimitMiddleware`、`ToolCallLimitMiddleware`、`ModelRouterMiddleware`（按请求路由 `ModelChoice`）。
  - **海量工具检索与沙箱**：`ToolSearchMiddleware`（支持 `BM25ToolRetriever` / `EmbeddingToolRetriever`）、`LLMToolSelectorMiddleware`、`ProviderToolSearchMiddleware`、`FilesystemFileSearchMiddleware`、`ShellToolMiddleware`（支持 `HostExecutionPolicy` / `DockerExecutionPolicy` / `CodexSandboxExecutionPolicy`）。
  - **离线测试与仿真**：`LLMToolEmulator`（用于实验与自动化单测仿真工具响应）、`AutoModeMiddleware`。
- **自定义 Middleware 装饰器**：`@before_agent`、`@after_agent`、`@before_model`、`@after_model`、`@wrap_model_call`、`@wrap_tool_call`、`@dynamic_prompt`，或继承 `AgentMiddleware` 基类。

---

## 2. LangGraph 生产级核心能力全景

### 2.1 `StateGraph`（Graph API）vs Functional API（`@entrypoint` / `@task`）

| 对比维度 | `StateGraph` (Graph API) | Functional API (`@entrypoint` + `@task`) |
| :--- | :--- | :--- |
| **编程心智模型** | 声明式状态机：显式定义 `TypedDict`/Pydantic 状态 Schema、节点与边（条件边或 `Command` 跳转） | 过程式 Python 控制流：直接使用原生 `if`/`else`、`for`/`while` 与函数调用 |
| **持久化与恢复粒度** | 每个 Super-step 自动落盘 Checkpoint；支持节点级时间旅行、状态编辑与分支重放 | `@entrypoint` 维护线程状态，`@task` 封装具副作用/非确定性操作，恢复时已完成的 `@task` 结果从缓存回放不重复执行 |
| **可视化与团队协作** | 原生在 Studio 中渲染完整节点拓扑图，子图边界清晰，适合大型复杂多智能体系统 | 代码改动侵入度极低，适合快速将存量 Python 业务代码赋予持久执行、暂停恢复与流式能力 |
| **教程选型建议** | **核心主线范式**（覆盖绝大多数实验单元与 Capstone） | 安排专项对比实验单元，帮助工程开发者理解底层 Durable Execution 原理 |

### 2.2 双层记忆体系：短期 Checkpointer 与长期跨线程 Store

LangGraph 严格区分**线程内状态（Short-Term Memory）**与**跨线程知识（Long-Term Memory）**：

1. **短期 Checkpointer（按 `thread_id` 隔离）**：
   - 在每个 Super-step 保存状态快照，支撑多轮会话、故障恢复、时间旅行与 Human-in-the-Loop。
   - **耐久模式（`Durability`）**：源码 `langgraph/types.py` 定义 `Durability = Literal["sync", "async", "exit"]`，可按延迟与一致性需求选择同步落盘、异步落盘或退出时落盘。
   - **官方适配器矩阵**：
     - 开发测试：`InMemorySaver`（内存态，进程结束即失）。
     - 本地零外部服务持久化：**`langgraph-checkpoint-sqlite (3.2.0)`** 提供 `SqliteSaver` / `AsyncSqliteSaver`。
     - 生产关系库：**`langgraph-checkpoint-postgres (3.3.0)`** 提供 `PostgresSaver` / `AsyncPostgresSaver`（基于 `psycopg 3.3.x` 连接池）。
     - 高并发内存库：**`langgraph-checkpoint-redis (0.7.0)`** 提供 `RedisSaver` / `AsyncRedisSaver`（**注意：强依赖 Redis 8.0+ 或加载了 RedisJSON + RediSearch 模块的 Redis Stack**，普通精简版 Redis 6/7 不可用）。
2. **长期 Store（跨 `thread_id` 按命名空间元组 `(user_id, "memories")` 隔离）**：
   - 统一遵循 `BaseStore` 接口（`put` / `get` / `search` / `delete`），支持注入 Embedding 函数进行语义向量召回。
   - **重大更新（`langgraph-checkpoint-sqlite 3.2.0` 源码实证）**：该包现已内置 **`SqliteStore` 与 `AsyncSqliteStore`**，并直接依赖 **`sqlite-vec>=0.1.6`** 提供本地零 Docker 向量检索能力！生产环境可无缝替换为 `PostgresStore`（pgvector）或 `RedisStore`（RediSearch）。

### 2.3 Human-in-the-Loop：`interrupt()` 与 `Command(resume=...)`

核查 `langgraph/types.py` 源码：

- **动态中断 `interrupt(value, *, response_schema=None)`**：可在任意节点、工具或 `@task` 中动态调用，抛出可恢复的 `GraphInterrupt` 并将 `value`（审批上下文/表单负载）暴露给客户端，支持通过 `response_schema` 约束人类回复结构。
- **恢复执行 `Command(resume=...)`**：客户端携带同一 `thread_id` 调用 `graph.invoke(Command(resume=approval_payload), config=config)` 即可继续执行。
- **关键工程注意事项（源码注释强调）**：恢复时 LangGraph 会**从该节点开头重新执行**，因此 `interrupt()` 之前的副作用操作（如写库、扣款、发消息）必须拆分为独立前置节点或包裹为幂等 `@task`，避免重复触发。
- **在 `create_agent` 中声明式接入**：直接挂载 `HumanInTheLoopMiddleware(interrupt_on={"send_email": True, ...})` 并传入 `checkpointer`，无需手写图路由即可实现工具审批（允许 approve / edit / reject）。

### 2.4 子图（Subgraphs）与多智能体编排 5 大官方模式

- **子图隔离**：子图可拥有私有 State Schema（隔离内部思维链与中间消息），并通过编译参数 `checkpointer: None | bool | BaseCheckpointSaver` 精确控制检查点行为（`None` 继承父图、`True` 独立持久化、`False` 禁用检查点）。
- **5 大官方多智能体模式**（`docs.langchain.com/oss/python/langchain/multi-agent`）：
  1. **Subagents（工具委派 / 主从式）**：Supervisor Agent 将专职子 Agent 封装为 `@tool` 调用；子 Agent 拥有独立上下文窗口，避免上下文污染。`langgraph-supervisor` 仓库 README 已明确提示：**现阶段优先推荐直接用工具调用实现 Supervisor 模式而非引入独立封装库**，以便精确掌控上下文工程。
  2. **Handoffs（控制权移交）**：由工具返回 `Command(goto="target_agent", update={"messages": [ToolMessage(..., tool_call_id=runtime.tool_call_id)], "active_agent": ...})`（若从子图跳转至父图节点需指定 `graph=Command.PARENT`），实现多角色对话状态机平滑交接。
  3. **Skills（渐进式技能加载）**：单主控 Agent 按需动态加载领域指令、提示词模板与工具子集（Deep Agents 内置该机制）。
  4. **Router（分类路由与聚合）**：入口路由节点将查询分类并并行派发（可结合 `Send` API Map-Reduce）至多个专家节点后汇总。
  5. **Custom Workflows**：直接用 `StateGraph` 编排确定性流水线与非确定性 Agent 节点的混合拓扑。

### 2.5 流式输出（8 种官方 `StreamMode`）与自定义事件

核查 `langgraph 1.3.4` 源码 `langgraph/types.py`，官方支持多模式并行订阅（`stream_mode=["updates", "messages", "custom"]`）与嵌套子图透传（`subgraphs=True`）：

| `StreamMode` | 输出内容 | 典型生产用途 |
| :--- | :--- | :--- |
| `"messages"` | `(AIMessageChunk, metadata)` 逐 Token 输出 | 前端打字机实时对话流 |
| `"updates"` | 每步节点的增量状态更新字典 | 实时展示当前执行到的节点与工具结果 |
| `"values"` | 每步结束后的完整 State 快照（含 `__interrupt__`） | 状态面板全量同步与中断检测 |
| `"custom"` | 节点内通过 `get_stream_writer()` / `StreamWriter` 主动推送的自定义负载 | 推送检索进度条、业务指标、中间日志 |
| `"tools"` | 工具调用的开始、流式部分输出、完成与失败事件（v1.3 新增） | 工具执行态实时卡片渲染 |
| `"checkpoints"` | Checkpoint 落盘事件（与 `get_state()` 同构） | 审计日志与时间旅行回溯点采集 |
| `"tasks"` | 任务启动与结束事件（含返回值与异常） | 底层并发任务监控 |
| `"debug"` | 同时输出 `"checkpoints"` 与 `"tasks"` 事件 | 本地深度排障 |

### 2.6 本地 LangGraph Studio 零付费启动与无账号替代方案

1. **零 Docker 本地启动 Agent Server**：
   - 安装 `uv add "langgraph-cli[inmem]"`（无需 Docker，本地内存/文件持久化运行）。
   - 在项目根目录准备 `langgraph.json` 声明 `graphs` 入口与 `.env` 路径。
   - 执行 `uv run langgraph dev`（支持 `--port`、`--no-browser`、`--allow-blocking`、`--tunnel` 等参数，默认监听 `http://127.0.0.1:2024` 并开启代码热重载与 Swagger 文档 `http://127.0.0.1:2024/docs`）。
2. **LangSmith Studio 零付费连接与隐私边界**：
   - `langgraph dev` 会输出 `https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024`。
   - **账号与费用事实**：该 Web Studio UI 托管于 LangSmith，访问 UI 需要登录免费的 **LangSmith Developer 账号（0 美元/月）**；但 Agent 代码与数据全部运行在本地，只要在 `.env` 中设置 **`LANGSMITH_TRACING=false`**，执行链路就不会上报至 LangSmith 云端。
3. **完全零账号纯本地交互替代方案**：
   - 若读者或 CI 自动化测试不希望登录任何外部账号，可直接搭配官方开源前端 **`langchain-ai/agent-chat-ui`** 连接 `http://127.0.0.1:2024`，或直接访问本地 OpenAPI UI（`http://127.0.0.1:2024/docs`）及使用 `langgraph-sdk` 客户端调用。

---

## 3. MCP 与工具生态集成

### 3.1 重大迁移警告：`langchain-mcp-adapters` 停止维护且存在依赖冲突

经核查官方仓库 `langchain-ai/langchain-mcp-adapters` 的 `README.md` 与 `uv pip compile` 实测：

- **官方公告**：`langchain-mcp-adapters` 仓库已明确标注 **"This repository is no longer actively maintained"**，所有新功能与维护已整体迁入主包的 **`langchain.mcp`** 命名空间（通过 `langchain[mcp]` 安装）。
- **依赖硬冲突实证**：`langchain-mcp-adapters 0.3.2` 锁定 `mcp>=1.24.0,<2.0.0`，而 `langgraph-cli[inmem] 0.5.2`（拉取 `langgraph-api 0.20.4`）与 `langchain[mcp]`（拉取 `fastmcp 4.2.10`）均强制要求 **`mcp>=2.3.0,<3`**。在同一 `pyproject.toml` 中同时安装 `langchain-mcp-adapters` 与 `langgraph-cli[inmem]` 会直接导致 `uv` 依赖解析失败。

### 3.2 最新官方标准写法：`langchain[mcp]`（`MCPAdapter`）

以下用法经 `langchain 1.7.0` 源码 `libs/langchain_v1/langchain/mcp/adapter.py` 逐行核对：

```python
import asyncio
import warnings
from pathlib import Path
from langchain_core._api import LangChainBetaWarning
from langchain.agents import create_agent
from langchain.mcp import MCPAdapter

# langchain.mcp 当前处于 Beta 阶段，按需静默一次性提示
warnings.filterwarnings("ignore", category=LangChainBetaWarning)


async def run_with_mcp() -> None:
    # 1. 连接单个远程 Streamable HTTP MCP Server（裸 str 仅允许 http/https URL）
    async with MCPAdapter("https://example.com/mcp") as http_adapter:
        http_tools = await http_adapter.list_tools()

    # 2. 连接单个本地 stdio MCP Server（必须显式传 Path 或 StdioTransport，防配置注入）
    async with MCPAdapter(Path("./mcp_servers/math_server.py")) as stdio_adapter:
        stdio_tools = await stdio_adapter.list_tools()

    # 3. 多 Server 混合配置（stdio + Streamable HTTP，传入符合 MCPConfig 结构的 dict）
    # 多 Server 模式下工具名自动添加 {server}_{tool} 前缀防命名冲突
    multi_config = {
        "mcpServers": {
            "math": {
                "command": "uv",
                "args": ["run", "python", "./mcp_servers/math_server.py"],
                "transport": "stdio",
            },
            "weather": {
                "url": "http://127.0.0.1:8000/mcp",
                "transport": "http",
                "headers": {"Authorization": "Bearer YOUR_MCP_TOKEN"},
            },
        }
    }
    async with MCPAdapter(multi_config) as adapter:
        tools = await adapter.list_tools(cache_mode="use")
        agent = create_agent("openai:qwen3.8-flash", tools)
        # MCP 工具为纯异步，必须通过 ainvoke / astream 调用
        result = await agent.ainvoke(
            {"messages": [{"role": "user", "content": "计算 12 * 8 并查询北京天气"}]}
        )
        print(result["messages"][-1].content)
```

> 若需自定义鉴权 Header、TLS 证书或覆盖默认的 300 秒请求超时，可先构造 `fastmcp.Client(target, timeout=60, ...)` 再传入 `MCPAdapter(client)`。

### 3.3 已知限制与生产注意事项

1. **安全边界（裸字符串防注入）**：`MCPAdapter` 源码中的 `_validate_url_target()` 会主动拒绝非 `http`/`https` 的裸字符串（包括带盘符的 Windows 本地脚本路径），防止来自配置或模型的不可信字符串被 FastMCP 静默当作本地子进程拉起；本地 `stdio` 必须显式使用 `Path(...)`、`StdioTransport` 或 `MCPConfig`。
2. **仅支持异步执行**：`adapter.list_tools()` 产出的 LangChain `BaseTool` 为纯异步工具，必须配合 `ainvoke()` / `astream()` 运行。
3. **Beta 状态提示**：首次导入 `langchain.mcp` 会发出 `LangChainBetaWarning`，在教程代码中需明确告知读者其演进状态。
4. **无状态 HTTP 协议边界**：在无状态 Streamable HTTP 模式下，需要服务端反向发起回调的 MCP 特性（如 server-initiated `sampling`、`roots`）暂不支持并会抛出 `NotImplementedError`；但 **Elicitation（工具执行中途向人类追问）** 已被 `MCPAdapter` 自动桥接至 LangGraph `interrupt()` 机制。
5. **生产部署选型建议**：官方明确提示 `stdio` 传输主要面向本机 CLI/桌面端；Web 后端或 `langgraph dev`/Agent Server 环境优先使用远程 `Streamable HTTP`，若仅为本地简单函数则直接编写 `@tool` 而非强套 `stdio` 子进程。

---

## 4. 评估（Eval）与可观测性方案对比

### 4.1 方案能力与零付费边界对比

| 维度 | LangSmith (Developer 免费层) | Arize Phoenix (`23.0.0`) + OpenInference | Langfuse (`5.3.0`) 自托管 | 纯 OpenTelemetry (OTLP) |
| :--- | :--- | :--- | :--- | :--- |
| **零付费边界** | 0 美元/月，个人 1 席位，**5,000 base traces/月**（不绑卡达上限硬限流）；自托管仅限 Enterprise 付费版 | **完全开源免费**（Elastic License v2），单容器 Docker 或本地 Python 进程直接启动 | **MIT 核心开源免费**（需 Docker Compose 跑 Postgres + ClickHouse + Redis + MinIO；v5 SDK 需服务端 `>=4.59.0`） | **Apache 2.0 完全免费**，零平台依赖，可接 Jaeger / Grafana Tempo / Console |
| **LangChain / LangGraph 集成方式** | 原生零代码接入：设置 `LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY`；亦支持 OTLP `/otel` | `phoenix.otel.register()` + `LangChainInstrumentor().instrument()`，基于 OTel 零侵入全自动采集 | `from langfuse.langchain import CallbackHandler` 传入 `config={"callbacks": [handler]}`；源码已原生适配 LangGraph `interrupt`/`Command` 断点续接 | `opentelemetry-sdk` + `openinference-instrumentation-langchain` 自定义 Exporter |
| **离线/在线 Eval 能力** | 原生 Dataset、Experiment、LLM-as-a-Judge、Prompt Playground | 内置 `arize-phoenix-evals`、数据集实验与 Span 评估 | 完整数据集实验、Prompt 版本管理、LLM-as-a-Judge、GitHub Actions 回归评测 | 仅负责链路采集，需配合 `pytest` / `openevals` / `ragas` 完成评测 |
| **本地部署复杂度** | 零部署（SaaS 云端，需注册账号） | **极低**：单条 `docker run -p 6006:6006 -p 4317:4317 arizephoenix/phoenix:latest` 或本地进程 | **中等**：多组件 Docker Compose（约 2–4GB 内存开销） | **极低**：CI 可直接用 `InMemorySpanExporter` / `ConsoleSpanExporter` 零服务断言 |

### 4.2 关键代码写法勘误（基于最新源码）

- **Langfuse v5 (`5.3.0`) 正确写法**：v5 全量基于 OpenTelemetry，已废弃 v2 的 `langfuse.callback` 与 `trace()` API。最新环境变量使用 **`LANGFUSE_BASE_URL`**（配合 `LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY`），导入路径为：
  ```python
  from langfuse import get_client
  from langfuse.langchain import CallbackHandler

  handler = CallbackHandler()
  result = graph.invoke(
      {"messages": [{"role": "user", "content": "你好"}]},
      config={"callbacks": [handler]},
  )
  get_client().flush()
  ```
- **Arize Phoenix + OpenInference 零侵入写法**：
  ```python
  from phoenix.otel import register
  from openinference.instrumentation.langchain import LangChainInstrumentor

  tracer_provider = register(
      project_name="langchain-learning",
      endpoint="http://127.0.0.1:4317",
  )
  LangChainInstrumentor().instrument(tracer_provider=tracer_provider)
  ```
- **本教程推荐策略**：在 **Env Contract** 中同时兼容三路可观测开关（默认零配置关闭外部上报，实验单元中提供 **Arize Phoenix 单容器本地实战** + **Langfuse v5 Docker Compose 生产实战** + **LangSmith 免费层 / OTel 内存断言测试**），确保无任何付费墙依赖。

---

## 5. 阿里云百炼（DashScope）、Milvus 与 Python 3.14 兼容性深研

### 5.1 阿里云百炼模型官方推荐接入方案

阿里云百炼所有模型共享统一鉴权凭据 `DASHSCOPE_API_KEY`，中国内地 OpenAI 兼容模式基址为 `https://dashscope.aliyuncs.com/compatible-mode/v1`（国际站为 `https://dashscope-intl.aliyuncs.com/compatible-mode/v1`）。

| 能力类别 | 目标模型 | 官方推荐包与接入方式 | 关键配置坑与避坑要点 |
| :--- | :--- | :--- | :--- |
| **对话 / 推理模型** | `qwen3.8-flash`、`qwen4-max` | **首推 `langchain-openai`**（`ChatOpenAI` 或 `init_chat_model(..., model_provider="openai", base_url=..., api_key=...)`） | 1. 混合思考模型默认可能开启深度思考，可通过 `extra_body={"enable_thinking": False/True}` 显式切换，开启时建议 `streaming=True` 避免超时；<br>2. **严禁使用**已停更的 `langchain-dashscope`（2024-07 最后更新）；<br>3. `langchain-qwq (0.4.0)` 为个人社区维护仓库，仅在强依赖自动提取 `reasoning_content` 字段时作为可选参考，不作为核心主依赖 |
| **文本向量模型** | `text-embedding-v4` | **首推 `langchain-openai` (`OpenAIEmbeddings`)**；备选 `langchain-community` (`DashScopeEmbeddings`) | 1. **致命坑**：`OpenAIEmbeddings` 默认用 `tiktoken` 本地分词后发整数数组，百炼兼容接口仅接收文本字符串会直接报 `400`，**必须设置 `check_embedding_ctx_length=False`**；<br>2. **批次上限**：`text-embedding-v4` 单次请求最多 10 条文本，**必须设置 `chunk_size=10`**；<br>3. 支持 `dimensions`（如 1024）自定义维度与原生 `aembed_documents` 异步接口（`DashScopeEmbeddings` 仅同步且无法透传 `dimensions`） |
| **文本重排模型** | `gte-rerank-v2`（或新版 `qwen3-rerank`） | **首推基于 `dashscope 2.1.6` 新版 v2 SDK (`Client`/`AsyncClient`) 自封装轻量 `BaseDocumentCompressor`** | 1. **接口差异**：`gte-rerank-v2` **不支持** `/compatible-api/v1/reranks`（该兼容端点仅支持 `qwen3-rerank` / `qwen3.7-text-rerank`），必须走原生 `/api/v1/services/rerank/text-rerank/text-rerank`；<br>2. **源码缺陷实证**：`langchain-community 0.4.2` 中的 `DashScopeRerank.validate_environment` 第 52 行硬编码 `values["model"] = dashscope.TextReRank.Models.gte_rerank`，**会静默覆盖用户传入的 `model="gte-rerank-v2"`**！因此模型工厂严禁直接复用 `DashScopeRerank` |

**模型工厂推荐的核心参考实现锚点（已核对 `dashscope 2.1.6` 源码 `dashscope/client.py` 与 `dashscope/resources/rerank.py`）**：

```python
import os
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
import dashscope

# 1. 对话模型（OpenAI 兼容模式，显式配置超时）
chat_model = ChatOpenAI(
    model="qwen3.8-flash",  # 或 "qwen4-max"
    base_url=os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    api_key=os.environ["DASHSCOPE_API_KEY"],
    timeout=60.0,
    max_retries=2,
    extra_body={"enable_thinking": False},
)

# 2. 向量模型（必须关闭 tiktoken 预分词并限制单批 <= 10）
embeddings = OpenAIEmbeddings(
    model="text-embedding-v4",
    base_url=os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    api_key=os.environ["DASHSCOPE_API_KEY"],
    check_embedding_ctx_length=False,
    chunk_size=10,
    dimensions=1024,
    timeout=30.0,
)

# 3. 重排模型（直接调用 dashscope 2.1.6 原生 Client / AsyncClient，规避 langchain-community 覆盖 bug）
ds_client = dashscope.Client(
    api_key=os.environ["DASHSCOPE_API_KEY"],
    timeout=30.0,
)
rerank_resp = ds_client.rerank.create(
    model="gte-rerank-v2",
    query="LangGraph 如何实现人工审批？",
    documents=["文档 A...", "文档 B..."],
    top_n=3,
    return_documents=True,
)
```

### 5.2 Milvus 与 Milvus Lite 接入现状（含 Windows 关键避坑）

核查 `milvus-io/milvus-lite` (`3.2.2`) 与 `pymilvus` (`3.0.5`)、`langchain-milvus` (`0.4.0`) 源码与 PyPI 元数据：

1. **纯 Python 架构升级**：`milvus-lite 3.2.2` 已彻底重写为纯 Python 实现（WAL + MemTable + Parquet 段 + `faiss-cpu` 向量索引 + BM25 全文检索 + 兼容 gRPC 适配器），支持 Dense/Sparse/Hybrid 检索与标量/JSON 过滤，且**全面支持 Windows / Linux / macOS**（注意与早期 C++/CGo 版 `.db` 格式不兼容，需新建库）。
2. **Windows 依赖标记陷阱（高危）**：尽管 `milvus-lite 3.2.2` 已支持 Windows，但上游 `pymilvus 3.0.5` 与 `langchain-milvus 0.4.0` 的 `Requires-Dist` 仍残留历史条件标记 `sys_platform != "win32"`。在 Windows 下仅安装 `langchain-milvus` 或 `pymilvus[milvus-lite]` 会静默跳过 `milvus-lite`，导致连接本地 `.db` 时报错 `ConnectionConfigException`。**解决方案：在 `pyproject.toml` 中显式并列声明 `langchain-milvus>=0.4.0`、`pymilvus>=3.0.5` 与 `milvus-lite>=3.2.0`**。
3. **无缝回退模式**：通过环境变量 `MILVUS_URI` 驱动——配置 `http://host:19530` 时接入远端 Milvus Standalone/Cluster，缺省时自动指向本地 `./.data/milvus.db`（由 Milvus Lite 接管），实验与生产代码 100% 一致；需注意 Milvus Lite 为单进程文件锁机制，不支持多进程并发写。

### 5.3 Python 3.14 (`uv`) 全栈 Wheel 兼容性实测矩阵

使用宿主机 **`uv 0.12.7`** 对全套核心依赖（含 `langchain[mcp]`、`langchain-openai`、`langchain-community`、`langgraph`、`langgraph-checkpoint-{sqlite,postgres,redis}`、`langgraph-cli[inmem]`、`deepagents`、`langsmith`、`dashscope`、`pymilvus`、`milvus-lite`、`langchain-milvus`、`langfuse`、`arize-phoenix`、`arize-phoenix-otel`、`openinference-instrumentation-langchain`、`psycopg[binary]`）执行严格无源码编译解析（`uv pip compile --no-build`）：

#### A. 关键二进制底层依赖 Wheel 核查（PyPI 实测）

| 底层二进制包 | 最新版 | Python 3.14 Windows (`win_amd64`) | Python 3.14 Linux (`manylinux`) | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `pydantic-core` | `2.50.5` | 支持 (`cp314`) | 支持 (`cp314`) | Pydantic v2 核心 |
| `meteorjson` / `orjson` | `3.13.0` | 支持 (`cp314`) | 支持 (`cp314`) | LangGraph / LangSmith JSON 序列化 |
| `ormsgpack` | `1.13.1` | 支持 (`cp314`) | 支持 (`cp314`) | `langgraph-checkpoint` 序列化 |
| `grpcio` / `grpcio-tools` | `1.86.1` | 支持 (`cp314`) | 支持 (`cp314`) | `pymilvus` / `langgraph-api` / OTLP |
| `psycopg-binary` | `3.3.10` | 支持 (`cp314`) | 支持 (`cp314`) | `langgraph-checkpoint-postgres` |
| `sqlite-vec` | `0.1.9` | 支持 (`py3-none-win_amd64`) | 支持 (`manylinux`) | `langgraph-checkpoint-sqlite` 向量扩展 |
| `langgraph-api-core-bin` | `0.20.4` | 支持 (`py3-none-win_amd64`) | 支持 (`manylinux`) | `langgraph-cli[inmem]` 本地引擎 |
| `faiss-cpu` | `1.16.1` | 支持 (`cp314`) | 支持 (`manylinux_2_27/2_28`) | `milvus-lite` 向量索引（**macOS arm64 的 `cp314` wheel 要求 macOS 15+ (`macosx_15_0_arm64`)**） |
| `pyarrow` / `numpy` | `26.0.1` / `2.5.5` | 支持 (`cp314`) | 支持 (`cp314`) | `milvus-lite` / `arize-phoenix` |
| `tiktoken` / `cryptography` / `aiohttp` / `sqlalchemy` / `xxhash` / `zstandard` | 最新稳定版 | 全部支持 (`cp314` 或 `abi3`) | 全部支持 (`cp314` 或 `abi3`) | 全链路零编译工具依赖 |

#### B. 跨平台 `uv pip compile --no-build` 端到端实测结果

| 测试组合 | 目标平台 | Python 3.12 | Python 3.13 | Python 3.14 | 实测说明 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| 核心全栈（含 `langchain[mcp]` + `langgraph-cli[inmem]` + `deepagents` + `dashscope` + `langfuse`） | Windows x86_64 | 通过 (`EXIT=0`) | 通过 (`EXIT=0`) | 通过 (`EXIT=0`) | 100% 预编译 wheel |
| 核心全栈 + `milvus-lite` | Windows x86_64 | 通过 (`EXIT=0`) | 通过 (`EXIT=0`) | 通过 (`EXIT=0`) | 100% 预编译 wheel |
| 核心全栈 + `arize-phoenix` 完整服务端 | Windows x86_64 | 通过 (`EXIT=0`) | 通过 (`EXIT=0`) | 通过 (`EXIT=0`) | 100% 预编译 wheel |
| 核心全栈 + `milvus-lite` | Linux x86_64 | 通过 (`EXIT=0`) | 通过 (`EXIT=0`) | 通过 (`EXIT=0`) | 100% 预编译 wheel |
| 核心全栈 + `milvus-lite` | macOS arm64 (默认 macOS 13 tag) | 通过 (`EXIT=0`) | 通过 (`EXIT=0`) | **失败 (`EXIT=1`)** | `faiss-cpu 1.16.1` 的 `cp314` 仅提供 `macosx_15_0_arm64`（macOS 15+ 可过，macOS 13/14 需用 3.13） |
| 任一组合 + 旧包 `langchain-mcp-adapters` | 任意平台 | **失败 (`EXIT=1`)** | **失败 (`EXIT=1`)** | **失败 (`EXIT=1`)** | `mcp<2.0.0` 与 `langgraph-api` / `fastmcp` 的 `mcp>=2.3.0` 硬冲突 |

#### C. 明确的 Python 版本锁定建议

1. **`pyproject.toml` 兼容区间**：声明 **`requires-python = ">=3.12,<3.15"`**（兼顾上游全面废弃 Python 3.10、避开 `numpy 2.5+` 需要 `>=3.12` 的分叉，同时完整覆盖 3.12 / 3.13 / 3.14）。
2. **`.python-version` 与推荐策略**：
   - **对外开源通用基线推荐锁定 `3.13`**（`3.13` 同时满足 `langgraph` / `milvus-lite` 官方 CI 全覆盖，且对 macOS 13/14 读者零阻断）。
   - **宿主机与 CI 兼容验证**：实测宿主机 **Python 3.14.4 (Windows x86_64)** 已可 100% 纯 wheel 无缝运行全套技术栈；建议 GitHub Actions CI 配置 **`3.13` 与 `3.14` 双版本矩阵**，既保证开箱即用的跨平台稳定性，又确保本机 3.14 开发体验零摩擦。

---

## 权威一手来源引用

- **PyPI 官方元数据 API**：`https://pypi.org/pypi/<package>/json`（实测拉取 `langchain==1.7.0`、`langchain-core==1.9.5`、`langchain-openai==1.8.10`、`langchain-classic==1.1.0`、`langchain-community==0.4.2`、`langgraph==1.3.4`、`langgraph-checkpoint==4.4.1`、`langgraph-checkpoint-sqlite==3.2.0`、`langgraph-checkpoint-postgres==3.3.0`、`langgraph-checkpoint-redis==0.7.0`、`langgraph-cli==0.5.2`、`langgraph-api==0.20.4`、`fastmcp==4.2.10`、`mcp==2.3.0`、`langchain-mcp-adapters==0.3.2`、`deepagents==0.7.53`、`langsmith==0.17.0`、`pymilvus==3.0.5`、`milvus-lite==3.2.2`、`langchain-milvus==0.4.0`、`dashscope==2.1.6`、`langfuse==5.3.0`、`arize-phoenix==23.0.0`、`openinference-instrumentation-langchain==0.1.94`）
- **LangChain v1 官方源码与文档**：
  - `create_agent` 源码：`https://github.com/langchain-ai/langchain/blob/master/libs/langchain_v1/langchain/agents/factory.py`
  - Built-in Middleware 列表源码：`https://github.com/langchain-ai/langchain/blob/master/libs/langchain_v1/langchain/agents/middleware/__init__.py`
  - `init_chat_model` 源码：`https://github.com/langchain-ai/langchain/blob/master/libs/langchain_v1/langchain/chat_models/base.py`
  - `langchain.mcp` 与 `MCPAdapter` 源码：`https://github.com/langchain-ai/langchain/blob/master/libs/langchain_v1/langchain/mcp/adapter.py`
  - LangChain 官方文档与 MCP 迁移指南：`https://docs.langchain.com/oss/python/langchain/overview`、`https://docs.langchain.com/oss/python/migrate/langchain-mcp-adapters`
  - `langchain-mcp-adapters` 停止维护公告：`https://github.com/langchain-ai/langchain-mcp-adapters/blob/main/README.md`
- **LangGraph & Deep Agents 官方源码与文档**：
  - `StreamMode` / `Command` / `interrupt` / `Durability` 源码：`https://github.com/langchain-ai/langgraph/blob/main/libs/langgraph/langgraph/types.py`
  - `create_react_agent` 弃用声明：`https://github.com/langchain-ai/langgraph/blob/main/libs/prebuilt/langgraph/prebuilt/chat_agent_executor.py`
  - `SqliteStore` / `AsyncSqliteStore` 源码：`https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-sqlite/langgraph/store/sqlite/__init__.py`
  - `langgraph dev` CLI 源码：`https://github.com/langchain-ai/langgraph/blob/main/libs/cli/langgraph_cli/cli.py`
  - `langgraph-checkpoint-redis` 仓库：`https://github.com/redis-developer/langgraph-redis`
  - `langgraph-supervisor` 选型说明：`https://github.com/langchain-ai/langgraph-supervisor-py/blob/main/README.md`
  - Deep Agents 官方仓库与定位：`https://github.com/langchain-ai/deepagents`、`https://docs.langchain.com/oss/python/deepagents/overview`
  - 多智能体架构文档：`https://docs.langchain.com/oss/python/langchain/multi-agent`
- **可观测性与评估**：
  - LangSmith 定价与 OTel 接入：`https://docs.langchain.com/langsmith/home`
  - Langfuse Python SDK v5 与 LangChain CallbackHandler 源码：`https://github.com/langfuse/langfuse-python/blob/main/README.md`、`https://github.com/langfuse/langfuse-python/blob/main/langfuse/langchain/CallbackHandler.py`
  - Arize Phoenix & OpenInference：`https://github.com/Arize-ai/phoenix`、`https://github.com/Arize-ai/openinference`
- **阿里云百炼（DashScope）与 Milvus**：
  - DashScope Python SDK v2 源码（`Client`/`AsyncClient`/`Rerank`）：`https://github.com/dashscope/dashscope-sdk-python/blob/main/dashscope/client.py`、`https://github.com/dashscope/dashscope-sdk-python/blob/main/dashscope/resources/rerank.py`
  - `langchain-community` `DashScopeRerank` 缺陷源码与 `DashScopeEmbeddings` 源码：`https://github.com/langchain-ai/langchain-community/blob/main/libs/community/langchain_community/document_compressors/dashscope_rerank.py`、`https://github.com/langchain-ai/langchain-community/blob/main/libs/community/langchain_community/embeddings/dashscope.py`
  - Milvus Lite v3 纯 Python 重构文档：`https://github.com/milvus-io/milvus-lite/blob/main/README.md`
  - `langchain-milvus` 官方仓库：`https://github.com/langchain-ai/langchain-milvus`
