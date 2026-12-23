---
title: Lab 08 · Milvus 混合检索与百炼二阶段精排
sidebarTitle: Lab 08 · Milvus 混合精排
order: 8
description: 复用公共双模 Milvus 存储工厂与模型工厂，围绕多版本 API 与架构规范问答微场景，实证两段式 Markdown 切分、标量版本过滤、稠密+稀疏原生 RRF 混合召回与阿里云百炼 gte-rerank-v2 二阶段精排。
---

# Lab 08 · Milvus 混合检索与百炼二阶段精排

## 1. 业务场景与交付目标

在多版本并存的微服务研发团队中，直接把工程规范灌进纯稠密向量检索往往会遭遇两大顽疾：**版本张冠李戴**（查询现行 `v2` 限流策略时，语义高度相似的已废弃 `v1` 固定窗口重试条款排到第 1 位并误导研发）与**专有标识符漏召回**（排查 `ERR_IDEMPOTENCY_4092`、`X-Idempotency-Key` 或 `rate_limit.burst_window_ms` 时，纯语义向量易被“并发锁 `ERR_IDEMPOTENCY_4091`”等语义近邻片段抢占前排）。

本**实验单元（Lab）**（`lab-08-hybrid-rag-rerank`）围绕**多版本 API 与架构规范问答**微场景，复用公共底座包 `langchain_learning` 的双模 Milvus **存储工厂（Storage Factory）**与**模型工厂（Model Factory）**，端到端落地单程高精度检索管线：

- **多版本自包含语料与两段式切分**：内置 7 篇含 `v1` 废弃与 `v2` 现行冲突条款的中文 Markdown 规范文档，经 `MarkdownHeaderTextSplitter` + `RecursiveCharacterTextSplitter` 保留章节边界并注入 `chunk_id`、`doc_id`、`api_version`、`category`、`section`、`source` 元数据，幂等写入共享 `MilvusVectorKnowledgeBase`；
- **前置标量过滤零污染（`version-filter`）**：通过安全构造的 Milvus 标量表达式 `api_version == "v2"` 在检索前置阶段直接隔离 `v1` 历史废弃分块；
- **纯稠密 vs 原生 RRF 混合对照（`compare`）**：在同一查询与版本约束下对比纯稠密（`COSINE`）与稠密 + 客户端双语稀疏（`IP`）原生 `hybrid_search(RRFRanker)` 召回位次差异；
- **二阶段百炼精排与溯源合成**：经 `get_reranker(top_n=3)`（实网走阿里云百炼 `gte-rerank-v2`，离线自动降级零依赖本地词法重排）对混合粗排 Top-8 执行交叉精排，量化位次跃迁并由 `qwen3.8-flash` 合成带 `[doc_id#section]` 溯源引用的强类型 `HybridRAGAnswer`。

### 前置依赖与一键运行命令

- **前置依赖**：Python 3.12+（默认 3.13）、已完成根目录 `uv sync --all-packages`；默认使用本地零依赖 `milvus-lite` 无需 Docker，运行真网实证仅需在 `.env` 配置 `DASHSCOPE_API_KEY`（详见 [环境配置契约](/reference/env-contract)）。

```bash
# 1. 运行离线确定性单测（使用本地 milvus-lite 临时库 + 离线测试替身，零密钥通过）
uv run pytest labs/lab-08-hybrid-rag-rerank -v

# 2. 真实百炼实跑：纯稠密 vs 混合 RRF 粗排对照 + gte-rerank-v2 二阶段精排跃迁
uv run lab-08-hybrid-rag --scenario compare --api-version v2 --tier fast

# 3. 真实百炼实跑：无过滤 v1 污染 vs api_version == "v2" 标量过滤防污染对照
uv run lab-08-hybrid-rag --scenario version-filter --api-version v2 --tier fast

# 4. 执行阿里云百炼（text-embedding-v4 + gte-rerank-v2 + qwen3.8-flash）真网冒烟测试
uv run pytest labs/lab-08-hybrid-rag-rerank -m live -v
```

---

## 2. 核心架构图与机制精讲

下图展示了从多版本 Markdown 切分入库、Milvus 标量过滤与双路混合粗排、百炼二阶段精排溯源合成到共享双模底座的四层协作架构（可切换右上角深浅主题对比查看）：

<VpImage
  light="/images/lab-08/hybrid-rag-rerank-arch-light.webp"
  dark="/images/lab-08/hybrid-rag-rerank-arch-dark.webp"
  alt="Lab 08 Milvus 混合检索与百炼二阶段精排四层架构图"
  caption="多版本 API 规范切分入库、Milvus 双路混合粗排（RRF）、百炼二阶段精排与共享双模底座全景"
/>

### 检索各阶段职责与客户端稀疏 vs 服务端 BM25 权衡

| 阶段 | 底层机制 | 优势与解决痛点 | 局限性 |
| :--- | :--- | :--- | :--- |
| **标量过滤** | `expr='api_version == "v2"'` | 检索前硬排除 `v1` 废弃条款，杜绝跨版本幻觉 | 依赖入库期准确的结构化元数据标注 |
| **稠密召回** | `text-embedding-v4` + `COSINE` | 捕捉同义表达与语义关联（如“重试”↔“指数退避”） | 对精确错误码、配置键区分度不足 |
| **双语稀疏召回** | `BilingualSparseEncoder` + `IP` | 高权重精确锁定 `ERR_*`、Header 与中文双字术语 | 无法理解无词面重合的语义改写 |
| **RRF 混合融合** | `hybrid_search(RRFRanker(k=60))` | 免手工调权重即可同时收敛语义与词法命中至 Top-K | 仅基于名次融合，未做 Query-Doc 深层交叉交互 |
| **二阶段精排** | `gte-rerank-v2`（离线降级词法重排） | Cross-Encoder 逐对深度打分，将粗排靠后强相关块拉至 Top-3 | 计算开销高于粗排，仅用于 Top-K（如 8 条）精选 |

遵循 ADR-0003 与 [环境配置契约](/reference/env-contract) 确立的跨版本兼容契约，公共底座包选用**客户端零依赖双语稀疏编码 + `SPARSE_FLOAT_VECTOR(IP)`** 而非强绑定 Milvus `v2.5+` 服务端原生 `FunctionType.BM25`：

| 对比维度 | 本仓方案：客户端双语稀疏 + `SPARSE_FLOAT_VECTOR(IP)` | 演进替代：Milvus `v2.5+` 服务端 `FunctionType.BM25` |
| :--- | :--- | :--- |
| **集群版本兼容** | 通吃 `milvus-lite 3.2+`、现役 `v2.4.x` 与 `v2.5+/2.6+` | 强依赖 Milvus `v2.5.0+`，不兼容 `v2.4.x` 存量集群 |
| **中文分词与跨平台** | 纯 Python 零编译依赖，连续中文片段 bigram + 技术标识符加权 | `milvus-lite` 需 `jieba` 源码构建且参数名与 Standalone 存在差异 |
| **语料级统计能力** | 偏重单文档子线性 TF 与标识符先验加权 | 服务端自动维护全局 IDF 与文档长度归一化（超大规模语料更优） |
| **生产演进建议** | 多版本混合环境、跨平台本地开发与精确代码/错误码检索首选 | 全量升级至 Milvus `v2.5+` 独立集群且文档规模达百万级以上时可平滑切换 |

---

## 3. 单一信源分步实现

> 以下核心实现均由 VitePress 构建期从通过 `pytest` 校验的真实 Python 源码切片直引，保证教程与代码零漂移。

### 步骤 1：定义对照报告、精排跃迁与结构化溯源契约

通过 `ModeComparisonReport` 记录三模式粗排明细，`RerankShiftRecord` 量化粗排到精排的名次跃迁（`rank_delta = coarse_rank - rerank_rank`），`HybridRAGAnswer` 约束模型输出附带 `[doc_id#section]` 证据标记的结构化结论：

<<< @/../labs/lab-08-hybrid-rag-rerank/src/lab_08_hybrid_rag_rerank/schemas.py#rag-schemas{python}[labs/lab-08-hybrid-rag-rerank/src/lab_08_hybrid_rag_rerank/schemas.py]

### 步骤 2：两段式 Markdown 结构化切分与 Milvus 幂等入库

`load_and_split_api_docs` 解析每篇文档顶部 YAML Frontmatter 后，先用 `MarkdownHeaderTextSplitter` 保留章节语义边界，再用 `RecursiveCharacterTextSplitter` 控制块长，生成确定性 `chunk_id`（`<doc_id>::c01`）交由 `MilvusVectorKnowledgeBase.upsert_documents` 幂等覆盖写入：

<<< @/../labs/lab-08-hybrid-rag-rerank/src/lab_08_hybrid_rag_rerank/ingestion.py#split-and-index{python}[labs/lab-08-hybrid-rag-rerank/src/lab_08_hybrid_rag_rerank/ingestion.py]

### 步骤 3：安全标量版本过滤与三模式同题对照

`build_version_filter_expr` 先以白名单正则拦截非法字符再拼装 `api_version == "<version>"` 标量表达式，`compare_retrieval_modes` 在同一过滤条件下执行 `dense`、`sparse` 与 `hybrid`（RRF `k=60`）三路检索供对照分析：

<<< @/../labs/lab-08-hybrid-rag-rerank/src/lab_08_hybrid_rag_rerank/pipeline.py#compare-modes{python}[labs/lab-08-hybrid-rag-rerank/src/lab_08_hybrid_rag_rerank/pipeline.py]

### 步骤 4：串联双模存储、二阶段百炼精排与结构化溯源合成

`run_hybrid_rag` 通过 `with open_milvus_client(...) as client:` 自动闭环释放连接与本地 Windows 文件锁，将混合粗排 Top-8 经 `get_reranker(top_n=3)` 精排后喂给 `model.with_structured_output(HybridRAGAnswer)` 输出最终回答：

<<< @/../labs/lab-08-hybrid-rag-rerank/src/lab_08_hybrid_rag_rerank/pipeline.py#hybrid-rag-pipeline{python}[labs/lab-08-hybrid-rag-rerank/src/lab_08_hybrid_rag_rerank/pipeline.py]

---

## 4. 真实运行与双模视觉实证

以下两组双模终端截图均由 `capture.py` 真实调用阿里云百炼 `text-embedding-v4` + `gte-rerank-v2` + `qwen3.8-flash`（配本地 `milvus-lite`）实跑产出，并经**视觉资产流水线（Visual Asset Pipeline）**脱敏渲染为 2x 无损 WebP。

### 实证 1：纯稠密 vs 混合 RRF 粗排与 `gte-rerank-v2` 二阶段精排跃迁（`compare`）

<VpImage
  light="/images/lab-08/hybrid-compare-light.webp"
  dark="/images/lab-08/hybrid-compare-dark.webp"
  alt="Lab 08 compare 场景终端图：展示纯稠密 vs 混合 RRF Top-5 位次翻转以及 gte-rerank-v2 二阶段精排将 ERR_IDEMPOTENCY_4092 拉升至第 1 位"
  caption="实跑 compare：混合 RRF 将目标错误码 ERR_IDEMPOTENCY_4092 由纯稠密 #3 拉升至 #2，二阶段百炼精排进一步以 0.7186 分跃升至 #1（+1 ↑）"
/>

重点剖析上图两层递进增益：

- **混合 RRF 纠偏纯稠密近邻误排**：纯稠密检索将仅讨论 `ERR_IDEMPOTENCY_4091` 的 `idempotency-spec-v2#进行中并发锁返回码` 排在 **#2（`0.7882`）**，压过了真正解答 `ERR_IDEMPOTENCY_4092` 的条款（**#3，`0.7848`**）；开启双语稀疏 + RRF 混合融合后，`ERR_IDEMPOTENCY_4092` 与 `X-Idempotency-Key 请求头契约` 立即分别上升至 **#2（`0.0323`）** 与 **#3（`0.0315`）**，干扰项被压回 **#5（`0.0306`）**。
- **二阶段 Cross-Encoder 精排精准定序**：`dashscope:gte-rerank-v2` 结合完整问题语义重打分，把核心故障排查条款 `ERR_IDEMPOTENCY_4092 冲突错误码与排查` 以 **`0.7186`** 高分从粗排 #2 跃升至 **#1（`+1 ↑`）**，`X-Idempotency-Key 请求头契约` 跃升至 **#2（`+1 ↑`，`0.3952`）**，并保留 `v2 指数退避与写接口联动保护`（**#3，`0.3442`**）覆盖 `rate_limit.burst_window_ms` 联动部分，最终合成全面且无幻觉的 `[doc_id#section]` 溯源回答。

### 实证 2：无过滤 `v1` 污染 vs `api_version == "v2"` 标量过滤防污染（`version-filter`）

<VpImage
  light="/images/lab-08/version-filter-light.webp"
  dark="/images/lab-08/version-filter-dark.webp"
  alt="Lab 08 version-filter 场景终端图：展示无过滤时 v1 废弃条款占据第 1 与第 3 位，开启 api_version == v2 标量过滤后 v1 污染归零"
  caption="实跑 version-filter：无标量过滤时 Top-5 混入 2 条 v1 废弃条款（甚至占据 #1），开启 api_version == 'v2' 后 v1 污染降为 0 条"
/>

重点剖析标量过滤价值：

- **为什么不能仅靠提示词让模型“自己忽略 v1”**：无标量过滤时，`gateway-rate-limit-v1#v1 客户端重试策略（已下线）` 凭借字面高度重合直接占据 **#1**，`v1` 固定窗口条款占据 **#3**，一旦挤占 Top-3 上下文窗口，下游模型就会输出已废弃的“固定 5 秒重试 5 次”；
- **Milvus 前置标量过滤一步根治**：施加 `api_version == "v2"` 后，粗排与精排全部候选均为现行 `v2` 文档（`v1` 污染 **2 条 → 0 条**），模型严格输出“优先 `Retry-After`、缺省带抖动指数退避 200ms/2x/最多 3 次、写接口必带 `X-Idempotency-Key`”并附完整引用。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `tests/test_hybrid_rag.py` 中，3 项默认离线单测经 `monkeypatch` 隔离宿主机环境并在 `tmp_path` 下实跑真实 `milvus-lite`，搭配**离线测试替身（Offline Test Double）**确定性验证三条关键契约：

- **切分元数据与幂等入库**：验证 7 篇语料两段式切分覆盖 `v1`/`v2` 且每块完整携带 6 项元数据，连续两次 `index_api_knowledge_base` 返回完全一致的 `chunk_id` 列表且库内无重复堆积；
- **标量过滤零污染**：验证 `api_version=None` 时 `v1` 废弃条款确实进入结果集，而 `api_version="v2"` 在 `dense` / `sparse` / `hybrid` 三模式下均实现 **0 条 `v1` 泄漏**；
- **混合 RRF 抢救 + 二阶段精排跃迁**：注入刻意对专有错误码不敏感的伪稠密向量，确定性断言纯稠密漏检的 `ERR_IDEMPOTENCY_4092` 经混合 RRF 拉回候选集（`hybrid_rank < dense_rank`），随后被离线降级 `LocalLexicalReranker` 跃升至首位（`rank_delta > 0`），并经 `ScriptedToolChatModel` 验证强类型 `[doc_id#section]` 引用输出。

### 生产高频避坑清单

1. **Windows 上 `milvus-lite` 未显式释放服务句柄引发 `WinError 32`**：仅调用 `MilvusClient.close()` 不会释放进程内 `milvus-lite` 对 `.arrow` WAL 与 `LOCK` 文件的占用，导致临时目录清理或重启失败；必须始终经公共 `with open_milvus_client(...)` 获取客户端，由退出块自动执行 `release_server(...)`。
2. **百炼 `OpenAIEmbeddings` 缺少安全参数触发 HTTP 400**：直接构造裸 `OpenAIEmbeddings` 默认启用 tiktoken 预编码且批大小超过百炼 `text-embedding-v4` 上限（10 条）；务必通过**模型工厂（Model Factory）** `get_embeddings()` 自动固定 `check_embedding_ctx_length=False` 与 `chunk_size=10`。
3. **标量过滤表达式直接拼接用户输入导致表达式注入**：永远不要把外部请求参数直接插值进 `f'api_version == "{user_input}"'`，必须先经白名单字符集校验（见 `build_version_filter_expr`）再交由 Milvus 执行。
4. **切分块粒度失衡稀释稀疏词法权重**：单个分块过长（如 >1500 字）会导致核心错误码在归一化后权重被稀释且挤占精排上下文窗口；推荐先按 Markdown 标题保持语义自洽，再以 300–500 字递归细分并保留 10% 左右重叠。

---

## 6. 动手挑战任务

1. **叠加多维度复合标量过滤**：扩展 `build_version_filter_expr` 与 CLI 支持可选 `--category`（如 `rate-limit`、`idempotency`），构造 `api_version == "v2" and category == "idempotency"` 复合过滤表达式，并新增 1 条离线单测验证跨类别片段被精准排除。
2. **接入 `WeightedRanker` 对照 RRF**：查阅 `pymilvus.WeightedRanker`，为检索对照新增“加权融合（如稠密 0.6 + 稀疏 0.4）”分支，在 `compare` 场景下对比 `RRFRanker(k=60)` 与 `WeightedRanker(0.6, 0.4)` 对专有错误码和纯自然语言问句的排名敏感度。
3. **外部 Milvus 独立集群一键切换演练**：使用 `docker compose -f deploy/docker-compose.yml --profile milvus up -d` 拉起本地 Milvus Standalone（或在 `.env` 填入自有 Milvus 地址），不改一行 Lab 08 业务代码直接重跑 `uv run lab-08-hybrid-rag --scenario compare`，观察集合如何自动按 `MILVUS_COLLECTION_PREFIX` 隔离创建。
