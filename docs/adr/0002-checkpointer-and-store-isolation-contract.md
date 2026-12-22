# 0002：检查点与长期记忆双模存储工厂隔离及异步契约

status: accepted

在 [ADR-0001](./0001-model-storage-factory-and-fallback-contract.md) 确立**存储工厂（Storage Factory）**上下文管理与 Fail-Fast 契约的基础上，我们在 `packages/shared` 中基于 `langgraph-checkpoint-sqlite`（含 `SqliteSaver` / `AsyncSqliteSaver` 与内置 `sqlite-vec` 的 `SqliteStore` / `AsyncSqliteStore`）和 `langgraph-checkpoint-postgres`（含 `PostgresSaver` / `AsyncPostgresSaver` 与 `pgvector` 支持的 `PostgresStore` / `AsyncPostgresStore`，配 `psycopg[binary]`）落地**检查点（Checkpointer）**与**长期记忆存储（Memory Store）**成对工厂（`open_checkpointer` / `open_async_checkpointer`、`open_store` / `open_async_store`）。我们决定：本地 SQLite 拆分独立数据库文件并开启 WAL，外部 PostgreSQL 维持单一 `POSTGRES_URI` 并以逻辑前缀隔离，Windows 异步 PostgreSQL 检测到 `ProactorEventLoop` 时显式 Fail-Fast 报错而不静默篡改全局事件循环策略。

## Considered Options

- **本地 SQLite 双库拆分 + WAL vs 单文件共享**：`SqliteSaver` 与 `SqliteStore` 各自持有独立连接，且上游默认不开启 WAL 模式；若 Lab 07 或 `OpsPilot` 同一张图同时读写检查点与长期记忆并共用单文件，并发写入易触发 `database is locked`。改为默认拆分 `.local-data/checkpoints.sqlite` 与 `.local-data/store.sqlite`（支持参数覆盖路径以隔离单测），并对非 `:memory:` 连接统一执行 `PRAGMA journal_mode=WAL` 与 `PRAGMA busy_timeout=5000`。
- **外部 PostgreSQL 逻辑前缀隔离 vs 新增 `POSTGRES_SCHEMA` 环境变量**：上游 `PostgresSaver` / `PostgresStore` 迁移脚本直接在当前会话 `search_path` 建表，跨 Schema 动态迁移易带来权限与 `pgvector` 扩展可见性隐患，且会扩张 `.env.example` 契约面。改为保持单一 `POSTGRES_URI` 不变，默认通过 `thread_id` 前缀与 `Memory Store` 命名空间前缀隔离各实验单元（高级用户仍可在连接串中自行附带 `options=-csearch_path=...`）。
- **Windows 异步 PostgreSQL 事件循环守卫 vs 静默切换全局策略**：`psycopg` 异步连接不支持 Windows 默认的 `ProactorEventLoop`。排除在库函数内部静默调用 `asyncio.set_event_loop_policy(...)` 影响宿主进程其他异步组件的做法，改为在 `open_async_checkpointer` / `open_async_store` 命中外部 `POSTGRES_URI` 且处于 `ProactorEventLoop` 时，立即抛出经 `redact_text` 脱敏且附 `SelectorEventLoop` 修复指引的 `StorageConnectionError`。
- **Store 向量索引显式注入 vs 默认隐式绑定嵌入模型**：避免纯 KV 场景或离线无密钥环境下构造 `open_store` 时意外触发远端 Embedding API。改为默认 `index=None`（零额外开销），由调用方按需传入 `embeddings`（实网传 `get_embeddings()`，离线单测传 `DeterministicEmbeddings`）自动装配 `sqlite-vec` / `pgvector` 索引。

## Consequences

- `langgraph-checkpoint-sqlite>=3.2.0`、`langgraph-checkpoint-postgres>=3.3.0` 与 `psycopg[binary]>=3.2.0` 作为 `packages/shared` 直接依赖，供第 2 篇、第 4 篇（HITL）与第 6 篇（`OpsPilot`）统一复用。
- 所有外部 PostgreSQL 连接、鉴权或 `pgvector` 扩展初始化异常必须经 `redact_text` 脱敏后包装为 `StorageConnectionError` 抛出，严禁泄露连接串密码或非回环主机。
- 面向外部 PostgreSQL 的 `@pytest.mark.live` 集成测试必须同时检查 `LIVE_TEST_ENABLE_STORAGE=true` 与 `POSTGRES_URI` 非空，默认安全跳过。
