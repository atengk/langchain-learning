# 0003：Milvus 双模混合检索存储工厂与跨版本兼容契约

status: accepted

在 [ADR-0001](./0001-model-storage-factory-and-fallback-contract.md) 与 [ADR-0002](./0002-checkpointer-and-store-isolation-contract.md) 确立**存储工厂（Storage Factory）**上下文管理、脱敏 Fail-Fast 与前缀隔离契约的基础上，我们在 `packages/shared` 中直接基于 `pymilvus>=3.0.0`（`MilvusClient` / `AsyncMilvusClient`）与显式声明的 `milvus-lite>=3.2.0` 落地 Milvus 双模向量存储工厂（`open_milvus_client` / `open_async_milvus_client`）及可复用的**向量知识库（Vector Knowledge Base）**混合检索原语（`BilingualSparseEncoder` + `MilvusVectorKnowledgeBase`）。我们决定：采用“稠密 `FLOAT_VECTOR (COSINE)` + 客户端零依赖双语稀疏词法向量 `SPARSE_FLOAT_VECTOR (SPARSE_INVERTED_INDEX, IP)` + Milvus 原生 `hybrid_search(RRFRanker)`”的统一混合检索方案，并通过标准 LangChain `BaseRetriever` / `Document` 适配器向上衔接**模型工厂（Model Factory）**的精排器；本地 `milvus-lite` 上下文退出时显式调用 `release_server(...)` 释放 Windows 文件锁。

## Considered Options

- **原生 `pymilvus` 客户端双语稀疏向量 vs 服务端 `FunctionType.BM25` + `milvus-lite[chinese]`（`jieba`）**：Milvus 服务端原生 `FunctionType.BM25` 需 `v2.5.0+` 集群，无法兼容仍广泛部署的 `v2.4.x` Standalone 实例；同时 `milvus-lite 3.2.x` 与 Milvus Standalone 在中文分词配置上存在参数差异（本地仅认 `{"tokenizer": "jieba"}` 而拒绝 `{"type": "chinese"}`），且 `jieba` 在 Python 3.13/3.14 下需源码编译并持续产出 `SyntaxWarning`。改用零依赖客户端双语词法稀疏编码器（覆盖中英双语词项、中文双字 bigram 与错误码/配置键等精确标识符）写入 `SPARSE_FLOAT_VECTOR (IP)`，可在 `milvus-lite 3.2+`、Milvus `v2.4.x` 与 `v2.5+/2.6+` 上获得完全一致的 Schema 与 `hybrid_search(RRFRanker)` 行为（教程正文仍补充对比 Milvus `v2.5+` 服务端 `FunctionType.BM25` 演进路线）。
- **直接封装 `pymilvus` vs 依赖 `langchain-milvus` 高层包装**：Windows 实测 `langchain-milvus 0.4.0` 在 `milvus-lite 3.2.2` 下执行混合检索时会默认下发非零 `drop_ratio_build` 触发服务端报错，且其高层封装隐藏了纯稠密、纯稀疏与 RRF 混合分数对照细节，也不支持本地 Windows 文件句柄的上下文级闭环释放。改为参照 [ADR-0001](./0001-model-storage-factory-and-fallback-contract.md) 自封装 `DashScopeV2Reranker` 的做法，直接封装 `pymilvus` 并提供轻量 `BaseRetriever` 适配，兼顾教学透明度与跨平台稳定性。
- **上下文退出显式调用 `release_server` vs 仅调 `client.close()`**：Windows 环境下 `MilvusClient.close()` 仅关闭客户端连接而不会卸载 `milvus-lite` 进程内服务单例，导致本地 `.db` 目录内的 `.arrow` WAL 与 `LOCK` 文件持续被占用（触发 `WinError 32` 并破坏 `pytest` 临时目录清理）。改为在 `open_milvus_client` / `open_async_milvus_client` 退出本地模式上下文时先 `close()` 再对目标路径执行 `server_manager_instance.release_server(...)`。

## Consequences

- `pymilvus>=3.0.0` 与显式绕过上游 Windows 排除标记的 `milvus-lite>=3.2.0` 作为 `packages/shared` 直接依赖（不引入 `langchain-milvus` 与 `jieba`），供第 3 篇（Lab 08、Lab 09）及第 6 篇（`OpsPilot` **综合实战（Capstone）**）统一复用。
- 所有**向量知识库（Vector Knowledge Base）**集合名必须经 `resolve_milvus_collection_name` 强制拼接 `MILVUS_COLLECTION_PREFIX`（默认 `lc_learn_`）并校验命名合法性；外部连接、鉴权或探活异常必须经 `redact_text` 脱敏后包装为 `StorageConnectionError` 立即 Fail-Fast，严禁静默回退至本地 `milvus-lite`。
- 离线回归测试在 `tmp_path` 下实跑真实本地 `milvus-lite` 并注入**离线测试替身（Offline Test Double）**（`DeterministicEmbeddings`、`LocalLexicalReranker`、`ScriptedToolChatModel`）；面向外部 Milvus 实例的 `@pytest.mark.live` 测试必须同时检查 `LIVE_TEST_ENABLE_STORAGE=true` 与 `MILVUS_URI` 非空，并在 `finally` 中仅清理自身带前缀的临时测试集合。
