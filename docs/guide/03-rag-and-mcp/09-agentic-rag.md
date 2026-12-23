---
title: Lab 09 · 自反思 Agentic RAG 状态机与零幻觉拒答
sidebarTitle: Lab 09 · 自反思 Agentic RAG
order: 9
description: 基于独立企业数据合规与生产故障处置手册语料与公共 Milvus 混合检索底座，用 LangGraph 6 节点 StateGraph 实现相关性评分过滤、有界查询改写、纯确定性引用核验与越界提问诚实拒答熔断。
---

# Lab 09 · 自反思 Agentic RAG 状态机与零幻觉拒答

## 1. 业务场景与交付目标

Lab 08 解决了单程混合召回与二阶段精排精度问题，但在高合规、高风险的**企业数据合规与生产故障应急**场景下，单程直出型 RAG 依然存在三类致命线上隐患：

1. **噪声证据污染上下文**：即使排在前 3 的候选片段中仍有 1–2 条仅表面词面相似的无关条款（如询问“大促冻结期紧急回滚授权”却混入“冻结时间窗定义”或“生产数据导出审批”），若不加甄别直接送入生成模型，极易拼凑出张冠李戴的错误操作指引；
2. **首轮口语化提问召回偏题**：一线值班工程师常以口语或简写提问，单次检索未命中有效条款时，缺乏“诊断缺口 → 改写专业检索词 → 二次召回”的自反思纠偏闭环；
3. **模型编造引用与越界硬答**：当用户提出手册未收录的越界问题（如向故障应急助手询问差旅酒店报销上限），或生成阶段凭记忆编造 `[C99]` 伪造编号、漏标出处时，缺少硬核验与熔断机制会导致严重合规事故。

本**实验单元（Lab）**（`lab-09-agentic-rag`）围绕**零幻觉合规与故障手册问答**微场景，在完全独立于 Lab 08 的内置语料上构建 **6 节点 LangGraph `StateGraph` 自反思 Agentic RAG 状态机**：

- **独立合规与故障处置语料**：内置 6 篇覆盖 PII 脱敏红线、数据跨境传输、大促变更冻结、支付 P0 超时 SLA、消息队列死信积压与主备切换的中文 Markdown 手册，经两段式切分写入共享 `MilvusVectorKnowledgeBase`；
- **相关性评分与有界自反思改写**：`grade_documents` 逐条审查候选片段是否直接支撑**原始问题**，通过 `Command[Literal[...]]` 动态路由至溯源生成、专业术语查询改写（`rewrite_query`，受 `max_rewrites=2` 硬上限保护）或安全熔断；
- **零模型调用的确定性引用核验**：`verify_citations` 用纯规则校验声明引用非空、正文 `[Cx]` 标注真实存在于通过评分的 `graded_docs` 且与 `cited_ids` 集合完全一致；拦截伪造或漏标后支持带错因纠偏重生成（上限 1 次），仍失败则降级拒答；
- **越界提问结构化诚实拒答**：`refuse_with_gap` 汇总全部已尝试检索词序列、缺失条款线索与人工升级路径（DPO / 值班指挥官），确保 0 幻觉输出。

### 前置依赖与一键运行命令

- **前置依赖**：Python 3.12+（默认 3.13）、已完成根目录 `uv sync --all-packages`；默认使用本地零依赖 `milvus-lite` 无需 Docker，运行真网实证需在 `.env` 配置 `DASHSCOPE_API_KEY`（详见 [环境配置契约](/reference/env-contract)）。

```bash
# 1. 运行离线确定性单测（覆盖改写命中、伪造引用拦截重试、连续伪造降级与上限熔断拒答）
uv run pytest labs/lab-09-agentic-rag -v

# 2. 真实百炼实跑：相关性评分过滤 + 确定性引用核验溯源命中
uv run lab-09-agentic-rag --scenario rewrite-hit --tier fast

# 3. 真实百炼实跑：越界提问触发 2 轮查询改写并触达 max_rewrites=2 熔断诚实拒答
uv run lab-09-agentic-rag --scenario out-of-scope --tier fast

# 4. 执行阿里云百炼真网双场景冒烟测试
uv run pytest labs/lab-09-agentic-rag -m live -v
```

---

## 2. 核心架构图与机制精讲

下图展示了 6 节点自反思 Agentic RAG 状态机的双闭环流转（外环为“检索 → 评分 → 有界改写”检索纠偏环，内环为“溯源生成 → 确定性引用核验 → 错因重生成”零幻觉守门环）：

```mermaid
flowchart TD
    S(["START"]) --> R["retrieve: Milvus 混合检索 + 百炼精排 + 分配 C1..Cn"]
    R --> G["grade_documents: 对照原始问题逐条相关性评分"]
    G -->|"存在有效证据 (graded_docs 非空)"| GEN["generate_grounded: 仅凭有效证据生成带 [Cx] 草稿"]
    G -->|"有效证据为空 且 rewrite_count < max_rewrites"| RW["rewrite_query: 结合缺失线索改写专业检索词"]
    RW -->|"rewrite_count + 1 回环重检"| R
    G -->|"有效证据为空 且 达到 max_rewrites 上限"| REF["refuse_with_gap: 输出检索历史、缺口与升级指引"]
    GEN --> VC["verify_citations: 纯确定性 4 条引用硬核验"]
    VC -->|"核验通过 (0 伪造, 0 空引用)"| E1(["END: status=grounded"])
    VC -->|"核验失败 且 citation_retry_count < 1"| GEN
    VC -->|"核验连续失败达上限"| REF
    REF --> E2(["END: status=refused"])
```

### 6 节点职责与零幻觉防线对照表

| 节点 | 实现方式 | 核心输入 / 输出 | 防御的生产失效模式 |
| :--- | :--- | :--- | :--- |
| **`retrieve`** | 公共 `MilvusVectorKnowledgeBase` 混合召回 + `get_reranker()` 精排 | `current_query` → 带 `C1..Cn` 与真实 `chunk_id` 的 `retrieved_docs` | 粗排漏召回与无编号上下文导致后续无法追溯来源 |
| **`grade_documents`** | 结构化输出 `RelevanceGradeBatch` + `Command` 动态路由 | `original_query` + 候选证据 → `graded_docs` / `gap_note` | 表面词面相似的噪声片段污染生成上下文 |
| **`rewrite_query`** | 结构化输出 `QueryRewriteOutput` | `original_query` + `query_history` + `gap_note` → 新 `current_query` | 首轮口语化、非标术语导致的语义与词法双漏检 |
| **`generate_grounded`** | 结构化输出 `GroundedDraftOutput` | `graded_docs` + 可选 `citation_errors` 纠偏提示 → `draft_answer` + `cited_ids` | 模型自由发挥补充手册未收录的臆断规定 |
| **`verify_citations`** | **纯 Python 确定性规则**（零 LLM 调用）+ `Command` 动态路由 | `draft_answer`、`cited_ids`、`graded_docs` → 通过 / 重生成 / 降级拒答 | 模型伪造 `[C99]`、漏标内联引用或声称与正文不一致 |
| **`refuse_with_gap`** | 确定性结构化组装 | `query_history`、`gap_note`、`citation_errors` → `AgenticRAGReport(status="refused")` | 越界提问强行编造制度条款引发合规与生产事故 |

---

## 3. 单一信源分步实现

> 以下核心源码均由 VitePress 构建期从通过 `pytest` 校验的真实 Python 文件切片直引，确保文档与代码 100% 同源。

### 步骤 1：定义强类型状态与全链路结构化输出契约

`AgenticRAGState` 采用 `Annotated[list[str], operator.add]` 追加维护 `query_history` 与 `audit_trace`，确保每轮改写与节点决策完整留痕；评分、改写与溯源草稿均以 Pydantic 模型锁定结构化字段：

<<< @/../labs/lab-09-agentic-rag/src/lab_09_agentic_rag/schemas.py#agentic-rag-schemas{python}[labs/lab-09-agentic-rag/src/lab_09_agentic_rag/schemas.py]

### 步骤 2：独立合规与故障手册切分与 Milvus 幂等入库

与 Lab 08 保持零业务代码与零语料耦合，仅复用公共 `MilvusVectorKnowledgeBase`。每篇手册按标题与递归两段式切分并写入 `doc_id`、`domain`（`compliance` / `incident`）、`severity`、`section` 等元数据：

<<< @/../labs/lab-09-agentic-rag/src/lab_09_agentic_rag/ingestion.py#compliance-ingestion{python}[labs/lab-09-agentic-rag/src/lab_09_agentic_rag/ingestion.py]

### 步骤 3：零模型调用的确定性引用核验规则

为什么不交给另一个 LLM Judge 去“看一眼引用对不对”？因为引用编号归属与集合一致性属于**可 100% 形式化判定的确定性约束**——正则抽取正文 `[Cx]` 并与 `cited_ids` 及通过评分的 `graded_docs` 编号集合交叉比对，零延迟、零 Token 成本、零误放行：

<<< @/../labs/lab-09-agentic-rag/src/lab_09_agentic_rag/graph.py#verify-citations-node{python}[labs/lab-09-agentic-rag/src/lab_09_agentic_rag/graph.py]

### 步骤 4：编排 6 节点 `StateGraph` 与 `Command` 动态路由

`grade_documents` 与 `verify_citations` 直接返回带精确 `Literal[...]` 目标标注的 `Command(goto=..., update=...)`，把条件判断与状态更新收束在同一节点内；`run_agentic_rag` 通过 `with open_milvus_client(...)` 闭环管理**存储工厂（Storage Factory）**资源生命周期：

<<< @/../labs/lab-09-agentic-rag/src/lab_09_agentic_rag/graph.py#build-agentic-graph{python}[labs/lab-09-agentic-rag/src/lab_09_agentic_rag/graph.py]

---

## 4. 真实运行与双模视觉实证

以下两组双模终端图均由 `capture.py` 真实调用阿里云百炼 `text-embedding-v4` + `gte-rerank-v2` + `qwen3.8-flash`（搭配本地 `milvus-lite`）实跑生成，并经**视觉资产流水线（Visual Asset Pipeline）**脱敏导出为 2x 无损 WebP。

### 实证 1：相关性评分精准去噪与确定性引用核验（`rewrite-hit`）

<VpImage
  light="/images/lab-09/agentic-rewrite-hit-light.webp"
  dark="/images/lab-09/agentic-rewrite-hit-dark.webp"
  alt="Lab 09 rewrite-hit 场景终端图：展示 grade_documents 从 3 条候选中精准放行 C1、过滤 2 条背景与无关片段，并经 verify_citations 确定性核验输出带 [C1] 溯源结论"
  caption="实跑 rewrite-hit：grade_documents 精准过滤 2/3 噪声候选（仅保留 C1），verify_citations 确定性核验 PASSED（0 伪造引用，0 空引用）"
/>

重点剖析上图执行轨迹与治理价值：

- **混合检索 + 精排首轮召回后，`grade_documents` 依然扮演关键去噪闸门**：面对口语化复合提问“大促晚上九点突发线上故障，能不能直接跳过例会紧急回退镜像？如果要改数据库或上热修呢？”，`retrieve` 返回 3 条候选，其中 `C2`（`comp-change-freeze#变更冻结期禁令`，精排分 `0.1819`）与“大促”“晚上九点”高度相关，但仅定义冻结窗口时间而不含应急授权规则；`C3`（`comp-pii-masking#生产数据导出审批流程`，`0.1440`）完全属于另一主题。`grade_documents` 对照原始问题果断将 `C2` 与 `C3` 标记为**过滤**，仅放行直接解答两项核心子问的 `C1`（`0.2777`），避免背景条款干扰下游生成。
- **确定性核验零重试收口**：`generate_grounded` 仅基于 `C1` 给出精准结论并在两处关键断句后标注 `[C1]`，`verify_citations` 校验声明引用 `['C1']`、正文内联标注与有效证据集完全一致，以 `status=grounded`（0 伪造、0 空引用）收口并附完整 `comp-change-freeze#P0/P1 故障紧急回滚授权` 出处清单。

### 实证 2：越界提问触发 2 轮查询改写与上限熔断诚实拒答（`out-of-scope`）

<VpImage
  light="/images/lab-09/agentic-out-of-scope-light.webp"
  dark="/images/lab-09/agentic-out-of-scope-dark.webp"
  alt="Lab 09 out-of-scope 场景终端图：展示越界差旅报销提问连续触发 2 轮 rewrite_query 改写后有效证据仍为 0/3，触达 max_rewrites=2 上限熔断进入 refuse_with_gap 输出结构化诚实拒答单"
  caption="实跑 out-of-scope：9 步审计轨迹完整记录 2 轮真实查询改写与 3 轮 0/3 候选驳回，达 max_rewrites=2 熔断输出结构化诚实拒答单"
/>

重点剖析上图自反思循环与安全熔断机制：

- **两轮真实专业化改写均被严格把关**：面对手册完全未收录的“员工出差一线城市酒店每晚报销上限与机票舱位审批标准”，状态机并非草率拒答，而是先后执行 2 轮 `rewrite_query`（`#3` 改写为 `差旅费用管理办法 一线城市住宿限额 机票舱位审批权限`，`#6` 进一步改写为 `差旅费报销标准 一线城市住宿限额 职级对应机票舱位审批权限`）尝试跨术语召回。
- **低分噪声 100% 拦下 + 有界熔断不死循环**：第 3 轮召回的 3 条候选精排分极低（`0.0398` / `0.0059` / `0.0059`），`grade_documents` 给出清晰驳回理由并检测到 `rewrite_count == max_rewrites (2)`，立即经 `Command(goto="refuse_with_gap")` 熔断退出循环；终态输出包含完整已尝试检索序列、缺失制度缺口说明与人工升级建议的**结构化诚实拒答单**，彻底杜绝模型凭预训练常识编造报销金额。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `tests/test_agentic_rag.py` 中，6 项默认离线单测经 `monkeypatch` 彻底隔离宿主机环境变量，并在 `tmp_path` 下实跑真实 `milvus-lite` 搭配**离线测试替身（Offline Test Double）**（`DeterministicEmbeddings` + `LocalLexicalReranker` + 共享游标 `ScriptedToolChatModel`），100% 确定性覆盖全部 6 个节点、四条确定性引用规则与 4 条核心分支：

- **独立切分与幂等入库**：校验 6 篇手册完整覆盖 `compliance` 与 `incident` 双域及 6 项元数据，重复调用 `index_compliance_knowledge_base` 返回完全一致的 `chunk_id` 集合；
- **初检驳回 → 改写命中（`rewrite_count == 1`）**：编排首轮 `RelevanceGradeBatch` 全拒、触发 `rewrite_query` 改写后次轮放行 `C1` 并通过 `verify_citations` 产出 `grounded` 报告；
- **伪造引用确定性拦截与纠偏自愈（`citation_retry_count == 1`）**：编排首次输出伪造 `[C99]` 被 `verify_citations` 精准拦下并注入纠偏反馈，二次生成 `[C1]` 恢复通过；
- **连续空/伪造引用降级安全拒答**：编排连续两轮输出空 `cited_ids` 与伪造 `[C88]`，验证超限后自动降级至 `refuse_with_gap` 且 `cited_evidence == []`；
- **越界提问上限熔断**：直接调用公开接缝 `build_agentic_rag_graph` 断言连续 3 轮无相关证据后在 `rewrite_count == 2`（`len(query_history) == 3`）精准熔断。

### 生产高频避坑清单

1. **评分节点必须始终对照 `original_query` 而非仅对照 `current_query`**：如果 `grade_documents` 只检查片段与改写后查询的匹配度，连续改写极易发生**查询漂移（Query Drift）**——检索词越改越偏离用户本意却“自我说服”判为相关；因此必须把 `original_query` 锁定为不可变锚点传入评分与生成节点。
2. **绝不用单个弱提示词替代确定性引用校验**：提示词里写“严禁编造引用编号”在长上下文或多文档冲突下仍会出现漏标或串号；把编号归属校验下沉为纯代码硬断言，才能守住“0 伪造引用、0 空引用”的工程底线。
3. **缺少循环熔断计数器导致 Token 雪崩与死循环**：任何带自反思回边（`rewrite_query -> retrieve`、`verify_citations -> generate_grounded`）的状态机都必须在 State 中显式携带 `max_rewrites` 与 `max_citation_retries` 双上限，并保证所有失败分支汇聚到可审计的 `refuse_with_gap` 终态。
4. **`Command` 返回值必须声明精确 `Literal[...]` 目标集合**：在 LangGraph 中，不标注 `Command[Literal["generate_grounded", "rewrite_query", "refuse_with_gap"]]` 会导致静态图导出与可视化工具无法识别潜在出边，且容易隐藏拼写错误的节点名。

---

## 6. 动手挑战任务

1. **引入精排分值前置快筛门槛（Cost-Aware Pre-Filter）**：在 `retrieve` 与 `grade_documents` 之间增加可配置参数 `min_rerank_score`（如对 `dashscope:` 精排启用阈值，对本地词法重排保持兼容），当全部候选精排分显著低于门槛时跳过一次评分 LLM 调用直接进入 `rewrite_query` 或熔断，并用离线单测验证状态机行为等价且减少模型调用次数。
2. **落地领域路由前置标量过滤**：为 `AgenticRAGState` 增加可选 `domain_filter: Literal["compliance", "incident"] | None`，允许调用方或轻量前置路由器按问题类型注入 `domain == "compliance"` 标量过滤表达式至 `kb.search(..., expr=...)`，测试跨域干扰片段（如问回滚授权时召回脱敏导出规范）是否彻底从候选集中消失。
3. **实现证据级语义忠实度二次抽检（Groundedness Judge）**：在 `verify_citations` 确定性编号核验通过之后，新增可选扩展开关验证回答中每一个数值阈值（如“5 分钟”“15 分钟”“2 小时”“TLS 1.3”）是否全部原样出现在对应 `[Cx]` 证据原文中，防止“引用编号真实存在但把 15 分钟写错成 30 分钟”的数值篡改型幻觉。
