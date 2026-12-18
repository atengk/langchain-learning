# 0001：模型工厂、存储工厂与环境变量回退契约

status: accepted

本仓库面向有工程基础的开发者提供零付费门槛的 LangChain 大家族实战教程，且全仓代码、自动化测试与实跑截图均由 AI Agent 协作交付。我们决定在公共包 `packages/shared`（导入名 `langchain_learning`）中统一提供无状态函数式**模型工厂（Model Factory）**与上下文管理式**存储工厂（Storage Factory）**，默认开箱对接阿里云百炼并通过中立环境变量兼容任意 OpenAI 兼容端点；对外部中间件严格实行“环境变量留空回退本地零依赖后端、显式配置但不可达则 Fail-Fast”的契约；自动化回归测试采用确定性**离线测试替身（Offline Test Double）**加显式 `@pytest.mark.live` 集成测试的分层策略，并配套五层凭据脱敏防线。

## Considered Options

- **百炼重排与对话/向量集成**：排除已停更的 `langchain-dashscope` 与存在硬编码覆写 `model` 缺陷（会静默吞掉 `gte-rerank-v2`）的 `langchain-community` `DashScopeRerank`。对话与向量统一走 `langchain-openai`（对向量固定默认 `check_embedding_ctx_length=False` 与 `chunk_size=10`，对百炼按 `LLM_VENDOR_HINT` 按需透传 `enable_thinking`），重排基于新版 `dashscope 2.1.6`（`Client`/`AsyncClient`）自封装轻量 `BaseDocumentCompressor`，缺密钥且处于 `auto` 模式时自动回退至零依赖本地词法重排器。
- **外部中间件不可达处理**：排除“连不上远端中间件就静默降级回本地 SQLite/Milvus Lite”的宽容回退方案，因为这会在验证生产后端时制造极具迷惑性的假绿灯。改为留空自动回退本地、已填 URI 连接失败立即 Fail-Fast，同时提供 `STORAGE_BACKEND_MODE=local` 方便在不修改 `.env` 的前提下临时强制纯本地运行。
- **离线测试隔离方式**：排除 HTTP Cassette 录制回放（VCR），因其在大模型 SDK 演进时维护成本高且易将敏感 Header/URI 意外写入仓库。改为原生 `GenericFakeChatModel` / `LLMToolEmulator` 与确定性伪向量/词法重排实现 100% 离线 CI 回归，真实模型与远端存储统一通过 `@pytest.mark.live` 按需验证。

## Consequences

- 所有实验单元（Lab）与综合实战（Capstone）严禁直接硬编码厂商 SDK 或连接串，必须经由 `langchain_learning` 的工厂入口获取模型与存储资源，且必须以 `with` / `async with` 闭环释放连接。
- 共享外部中间件（PostgreSQL / Milvus / Redis）统一使用环境配置契约中的命名空间或前缀隔离，所有代码与测试严禁调用 `FLUSHALL`、`FLUSHDB`、`CONFIG` 或无条件清库操作。
- 视觉资产流水线与日志层必须复用公共包内的敏感信息脱敏过滤器，在终端输出渲染成图前屏蔽当前 `.env` 中的敏感值、常见密钥模式与主机地址。
