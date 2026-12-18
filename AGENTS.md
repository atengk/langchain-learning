# LangChain Learning Agent 协作契约

本仓库是面向工程开发者的 **LangChain 大家族生产级 AI Agent 渐进式实战教程单仓**（VitePress Zenith `docs/` + Python `uv` workspace `packages/`、`labs/`、`capstone/`），全程由 AI Agent 零人工干预完成编码、校验、自动化出图与撰文。

## 1. 按需查阅指针（先按任务分支加载）

仅在命中对应分支时读取目标文档，避免无谓消耗上下文：

- **命名、术语或新增架构决策** → 读 [`CONTEXT.md`](./CONTEXT.md)（严格使用规范术语，规避 `_Avoid_` 同义词）与 [`docs/agents/domain.md`](./docs/agents/domain.md)。
- **按块规划与推进剩余 Lab 02–16 / Capstone（`/grill-with-docs → /to-spec → /to-tickets → /implement`）** → 读 [`docs/agents/roadmap.md`](./docs/agents/roadmap.md)（6 块切分、前置底座依赖、垂直切片口径与测试接缝）。
- **编写或修改 Lab / Capstone 源码、目录或教程正文** → 读 [`docs/agents/authoring-playbook.md`](./docs/agents/authoring-playbook.md)（6 段式模板、16 个 Lab 与 `OpsPilot` 蓝图、侧边栏规则）。
- **绘制 Mermaid / Markmap / draw.io 图表或采集 CLI / Web / Trace 双模截图** → 读 [`docs/agents/visual-pipeline.md`](./docs/agents/visual-pipeline.md)（实测字体对齐、`draw.io.exe` 串行导出参数与 `<VpImage>` 规范）。
- **扩展模型工厂、存储工厂、Env Contract 或离线测试替身** → 读 [`docs/adr/0001-model-storage-factory-and-fallback-contract.md`](./docs/adr/0001-model-storage-factory-and-fallback-contract.md) 与 [`docs/reference/env-contract.md`](./docs/reference/env-contract.md)。
- **操作 GitHub Issues、PR、分诊标签或 Wayfinder 地图** → 读 [`docs/agents/issue-tracker.md`](./docs/agents/issue-tracker.md) 与 [`docs/agents/triage-labels.md`](./docs/agents/triage-labels.md)。

## 2. 技术栈基线与高危避坑（跨分支常驻不变量）

- **唯一语言与运行时**：全仓实战代码仅用 Python（`requires-python = ">=3.12,<3.15"`，默认锁 `3.13`，CI 覆盖 `3.13`/`3.14`）并由根 `uv` workspace 统一管理。
- **官方三层栈**：基于 **LangGraph 1.3 (`StateGraph` / Functional API) → LangChain 1.7 (`create_agent` + `langchain.agents.middleware` + 内置 `langchain[mcp]`) → Deep Agents 0.7 (`create_deep_agent`)** 编写全部新代码；统一以 `create_agent` 替代已弃用的 `AgentExecutor` / `create_react_agent`，以原生工具委派/`Command` Handoffs 替代 `langgraph-supervisor`，LCEL (`|`) 仅作轻量原语。
- **MCP 依赖冲突红线**：统一使用主包内置 `langchain[mcp]`（`from langchain.mcp import MCPAdapter`），严禁引入已停更且与 `langgraph-cli[inmem]` 存在 `mcp` 版本冲突的 `langchain-mcp-adapters`。本地 `stdio` 服务端必须传入 `Path(...)` 或 `MCPConfig`（裸字符串会被安全校验拒绝），产出的工具为纯异步须用 `ainvoke`/`astream`。
- **模型与重排工厂契约**：所有 Lab 与 Capstone 通过 `packages/shared`（导入名 `langchain_learning`）的无状态工厂获取模型与存储，不直接硬编码厂商客户端：
  - 百炼对话与向量走 `langchain-openai`；仅当端点识别为 `dashscope` 时注入 `extra_body={"enable_thinking": ...}`；`OpenAIEmbeddings` 必设 `check_embedding_ctx_length=False` 与 `chunk_size=10`；
  - 重排模型（`gte-rerank-v2`）基于 `dashscope 2.1.6`（`Client`/`AsyncClient`）自封装 `BaseDocumentCompressor`（规避 `langchain-community` `DashScopeRerank` 硬编码覆写 `model` 缺陷），`RERANK_PROVIDER=auto` 且缺密钥时降级为零依赖本地词法重排；
  - 使用本地向量检索时须在 `pyproject.toml` 显式声明 `milvus-lite>=3.2.0`（绕过上游包残留的 Windows 排除标记）。
- **存储双模与 Fail-Fast 契约**：所有存储客户端以成对同步/异步上下文管理器（`with`/`async with`）闭环释放并幂等 `.setup()`；环境变量留空自动回退本地零依赖（`SqliteSaver`/`SqliteStore`、`Milvus Lite`、内存缓存），显式配置外部 URI 但不可达时**立即 Fail-Fast**，临时纯本地运行通过 `STORAGE_BACKEND_MODE=local` 切换；外部中间件严格按前缀/命名空间隔离，Redis 严禁调用 `FLUSHALL`/`FLUSHDB`/`CONFIG`。
- **语言与单一信源（SSOT）**：所有正文、注释与卡片用清晰地道中文，保留代码标识符、命令与机读元数据键名英文；教程核心代码一律用 VitePress `<<< @/../labs/...#<region>`（或 `capstone/...`）引用经测试通过的真实源码，源码切片严格写 `# region <name>` / `# endregion <name>`（切勿写 `# #region`）。

## 3. 安全脱敏与测试隔离红线

- **零明文凭据**：真实密钥与私有中间件地址仅存本地 `.env`；仓库源码、文档、`.drawio` 属性与截图仅使用语义占位符，`.env.example` 默认 `LANGSMITH_TRACING=false`。
- **渲染前强制脱敏**：任何终端输出渲染为图片前，必须经 `langchain_learning.redaction.redact_text` 屏蔽敏感值、认证 URI 与非回环 IP。
- **离线确定性单测**：默认测试套件通过离线测试替身 100% 离线运行；单测须用 `monkeypatch` 隔离宿主机环境变量（防止本机已有 `DASHSCOPE_API_KEY` 干扰断言），且测试桩勿直接硬编码长 `sk-...` 字面量以防触发 CI `gitleaks` 误报；真实模型/外部存储验证标 `@pytest.mark.live` 按需显式执行。

## 4. 交付完成判据（按变更面全部通过方可交付）

- **改动 Python 代码或依赖时，以下全部命令退出码为 0**：
  ```bash
  uv sync --all-packages
  uv run ruff check .
  uv run ruff format --check .
  uv run pytest
  ```
- **改动文档、`docs/.vitepress/` 或被 `<<<` 引用的源码时，以下全部命令退出码为 0**：
  ```bash
  pnpm run typecheck
  BASE_PATH=/langchain-learning/ pnpm run build
  ```
- **提交信息规范**：遵循 `.githooks/commit-msg` 校验的 Conventional Commits（Scope 仅允许 `[a-zA-Z0-9._-]+`，不含 `/`）。

## Agent skills

### Issue tracker

本仓库使用 GitHub Issues（`atengk/langchain-learning`，通过 `gh` CLI 操作）作为问题追踪器；在 Windows PowerShell 中为 `--add-assignee` 传入 `@me` 时须加双引号 `"@me"`。详见 [`docs/agents/issue-tracker.md`](./docs/agents/issue-tracker.md)。

### Triage labels

采用 5 个标准分诊标签（`needs-triage`、`needs-info`、`ready-for-agent`、`ready-for-human`、`wontfix`）。详见 [`docs/agents/triage-labels.md`](./docs/agents/triage-labels.md)。

### Domain docs

采用 single-context 布局（根目录 `CONTEXT.md` + `docs/adr/`）。详见 [`docs/agents/domain.md`](./docs/agents/domain.md)。
