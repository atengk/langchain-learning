---
title: Lab 03 · 海量工具动态检索与模型智能路由
sidebarTitle: Lab 03 · 工具检索与模型路由
order: 3
description: 基于 LangChain 1.7 ToolSearchMiddleware、ModelRouterMiddleware、@dynamic_prompt 与三层 RBAC 纵深防御，打造百工具 Ops 平台动态按需加载与双档智能路由 Agent。
---

# Lab 03 · 海量工具动态检索与模型智能路由

## 1. 业务场景与交付目标

当企业级运维平台（Ops Platform）沉淀出近百个跨越 K8s、数据库、监控、CI/CD、账单、IAM、网络与故障工单的业务工具时，把全部工具 Schema 一次性塞进 `create_agent(tools=ALL_TOOLS)` 会立刻引发三重生产灾难：单次请求仅工具定义就吞掉 **14,000+ Prompt Token** 且显著拉低选工具准确率；简单只读账单查询与复杂跨域 P1 排障全部砸向高价主力模型造成推理成本浪费；更危险的是，如果仅靠“对模型隐藏工具”充当访问控制，一旦出现提示词注入、模型幻觉或中间件配置疏漏，低权限 `viewer` 仍可能越权触达高危生产写操作。

本实验单元（`lab-03-dynamic-tools-routing`）面向**8 运维域 × 96 工具企业 Ops 平台**微场景，交付一套可离线确定性回归、开箱直连阿里云百炼的生产级动态检索与智能路由方案：

- **声明式百工具目录与身份上下文**：通过规格表批量构建 96 个中英双语运维工具与 `OpsUserContext`（`viewer=32` / `sre=64` / `admin=96`）；
- **官方 `ModelRouterMiddleware` 百炼适配**：实现轻量 `ChatModelDecisionAdapter(BaseDecisionModel)` 绕开上游仅支持 OpenAI 专有 `OpenAIDecisions` 的限制，在 `fast`（`qwen3.8-flash`）与 `smart`（`qwen4-max`）间动态路由并留存完整 `ChoiceAnswer`；
- **中英双语动态工具检索与双加载模式**：实现 `BilingualBM25ToolRetriever` 弥补原生 `BM25ToolRetriever` 纯 ASCII 正则对纯中文零召回的缺陷，支持一键切换官方 `EmbeddingToolRetriever`（阿里云百炼 `text-embedding-v4`），并对照 `loading="bind"` 与 `loading="dispatch"`（保 KV-Cache）双模式；
- **三层 RBAC 纵深防御与量化观测**：依次串联 `@dynamic_prompt` 角色策略注入、外层 `RbacGuardMiddleware.wrap_model_call` 无权工具剥离（堵死 `ToolSearchMiddleware._prepare` 泄露非目录工具的隐患）、`wrap_tool_call` 硬性返回 `PERMISSION_DENIED` 与最内层 Schema Token 节省率探针。

### 一键运行命令

```bash
# 1. 运行离线确定性回归测试（含中文盲区对照、双档路由、bind/dispatch 与幻觉越权硬拦截）
uv run pytest labs/lab-03-dynamic-tools-routing -v

# 2. 真实百炼实跑：Viewer 简单账单查询（路由 fast qwen3.8-flash + 首轮省 >98% Schema Token）
uv run lab-03-ops-router --scenario simple-viewer

# 3. 真实百炼实跑：SRE 跨 K8s/DB/发布/工单复杂故障排查（自动升档 smart qwen4-max）
uv run lab-03-ops-router --scenario complex-sre

# 4. 真实百炼实跑：Viewer 诱导高危扩容与管理员提权（三层 RBAC 边界拦截）
uv run lab-03-ops-router --scenario rbac-denied

# 5. 切换百炼 text-embedding-v4 语义检索器或 dispatch 固定工具集模式
uv run lab-03-ops-router --scenario simple-viewer --retriever embedding
uv run lab-03-ops-router --scenario simple-viewer --loading dispatch

# 6. 执行阿里云百炼真网端到端冒烟测试（fast/smart 路由 + text-embedding-v4 语义检索）
uv run pytest labs/lab-03-dynamic-tools-routing -m live -v
```

---

## 2. 核心架构图与机制精讲

为同时满足“先定模型再裁剪工具请求”和“绝不向低权限角色泄露非目录高危工具”两条硬约束，本实验将 5 层中间件按严格外 → 内顺序嵌套：

```mermaid
flowchart TB
    Req["运维请求 + OpsUserContext(role)"] --> Router["1. ModelRouterMiddleware<br/>ChatModelDecisionAdapter 路由 fast / smart"]
    Router --> Prompt["2. 第 1 层防御: @dynamic_prompt<br/>注入角色边界与 tool_search 作业规范"]
    Prompt --> RbacModel["3. 第 2 层防御: RbacGuard.wrap_model_call<br/>先从 request.tools 剥离全部无权工具"]
    RbacModel --> Search["4. ToolSearchMiddleware<br/>BilingualBM25 / Embedding 按需检索"]
    Search --> Probe["5. 最内层探针: ops_binding_metrics_probe<br/>统计实绑工具数与 Schema Token 节省率"]
    Probe --> LLM["目标档位模型 (qwen3.8-flash / qwen4-max)"]
    LLM --> RbacTool["6. 第 3 层防御: RbacGuard.wrap_tool_call<br/>硬鉴权拦截越权调用 -> PERMISSION_DENIED"]
    RbacTool --> Catalog["96 工具 Ops 业务目录 (8 运维域)"]
```

### 动态工具加载模式与检索器选型对照

| 维度 | 方案 A | 方案 B | 工程取舍建议 |
| :--- | :--- | :--- | :--- |
| **工具检索器** | `BilingualBM25ToolRetriever`（默认） | `EmbeddingToolRetriever`（`text-embedding-v4`） | 中英精确运维术语查询优先双语 BM25（零延迟、零向量费、100% 离线确定）；口语化泛化表达（如“哪个服务最烧钱”）可切换语义向量检索 |
| **加载模式** | `loading="bind"`（默认） | `loading="dispatch"` | `bind` 检索后直接追加真实工具 Schema，对中小模型工具调用成功率最高；`dispatch` 全程仅绑定 `tool_search` + `call_tool`，工具列表恒定、最大化命中服务端 Prompt KV-Cache |
| **路由分类器** | `ChatModelDecisionAdapter(BaseDecisionModel)` | `OpenAIDecisions` | 上游 `OpenAIDecisions` 仅支持 OpenAI 专有 Decisions API；自封装适配器复用了公共**模型工厂（Model Factory）** `fast` 档位，跨百炼、Ollama 与离线测试替身无缝通用 |

---

## 3. 单一信源分步实现

> 以下全部代码块均由 VitePress 构建期直接切片引用自通过 `pytest` 校验的真实源码文件，保证文档与源码单一信源一致。

### 步骤 1：定义身份上下文、工具规格与量化报告契约

`OpsUserContext` 经 `create_agent(..., context_schema=OpsUserContext)` 透传至全部中间件的 `runtime.context`；`TurnBindingSnapshot` 与 `OpsRoutingReport` 记录每一轮实际绑定工具数、估算 Schema Token 节省率与越权拦截事件：

<<< @/../labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/schemas.py#router-schemas{python}[labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/schemas.py]

### 步骤 2：声明式批量生成 8 域 96 个双语运维工具

通过 `_DOMAIN_DEFINITIONS` 声明式规格表统一产出 96 个强契约 `StructuredTool`（每个运维域固定 4 个 `viewer` 只读 + 4 个 `sre` 受控变更 + 4 个 `admin` 高危写操作），并提供角色过滤与 Schema Token 估算函数：

<<< @/../labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/catalog.py#ops-catalog{python}[labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/catalog.py]

### 步骤 3：实现中英双语 BM25 检索器与语义检索工厂

官方 `BM25ToolRetriever` 仅做 ASCII 词法切分，纯中文查询无法产出任何词项。`BilingualBM25ToolRetriever` 遵循官方 `ToolRetriever` 协议并引入中英混合分词（英文词项 + 中文单字与双字 bigram），`build_tool_retriever` 同时支持切换官方 `EmbeddingToolRetriever` 对接阿里云百炼 `text-embedding-v4`：

<<< @/../labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/retriever.py#bilingual-retriever{python}[labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/retriever.py]

### 步骤 4：封装百炼兼容的 `BaseDecisionModel` 驱动 `ModelRouterMiddleware`

`ChatModelDecisionAdapter` 继承 `langchain_core.decisions.BaseDecisionModel`，内部通过 `with_structured_output(RouteDecisionSchema, method="function_calling")` 完成意图复杂度分类并归一化为标准 `ChoiceAnswer`，直接驱动官方 `ModelRouterMiddleware`：

<<< @/../labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/router.py#decision-adapter{python}[labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/router.py]

### 步骤 5：落地三层 RBAC 纵深防御与最内层绑定探针

注意 `RbacGuardMiddleware` 必须置于 `ToolSearchMiddleware` 外层：`wrap_model_call` 先剥离所有无权工具（仅放行内置 `langchain_tool_search` 元数据标记的搜索/分派工具及角色允许工具），`wrap_tool_call` 则在执行前做终极硬鉴权，即便模型经提示词诱导或幻觉直接拼出高危工具名也会立即拦截返回结构化 `PERMISSION_DENIED`：

<<< @/../labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/middlewares.py#rbac-guard{python}[labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/middlewares.py]

### 步骤 6：按严格外 → 内顺序组装 Agent 并提取路由终态

`build_ops_router_agent` 将 `ModelRouterMiddleware` 置于最外层、`ops_binding_metrics_probe` 置于最内层；`run_ops_request` 从返回状态 `state["model_route"]` 读取 `ChoiceAnswer` 并聚合为强类型 `OpsRoutingReport`：

<<< @/../labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/agent.py#build-agent{python}[labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/agent.py]

<<< @/../labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/agent.py#run-ops-request{python}[labs/lab-03-dynamic-tools-routing/src/lab_03_dynamic_tools_routing/agent.py]

---

## 4. 真实运行与双模视觉实证

以下三组终端图均由 `uv run lab-03-ops-router` 真实调用阿里云百炼 `qwen3.8-flash` / `qwen4-max` 并经**视觉资产流水线（Visual Asset Pipeline）**脱敏渲染生成（随页面右上角主题自动切换浅/暗双模，点击可开启高清灯箱）。

### 实证 A：Viewer 简单账单查询（路由 `fast` + Schema Token 节省 >92%）

<VpImage
  light="/images/lab-03/router-simple-viewer-light.webp"
  dark="/images/lab-03/router-simple-viewer-dark.webp"
  alt="Lab 03 Viewer 简单账单查询 fast 路由与动态检索省 Token 双模终端图"
  caption="阿里云百炼实跑：ModelRouterMiddleware 路由至 fast (qwen3.8-flash)，首轮仅绑定 1/96 工具节省 98.9% Schema Token"
/>

关键输出剖析：
1. **低成本精准路由**：路由决策卡片以高置信度将单域只读账单查询分配至 `fast`（`qwen3.8-flash`），无需消耗主力高推理模型配额。
2. **百工具极速瘦身**：全量 96 个工具预估占用 `14,103` Schema Token；经动态检索后，第 1 轮仅绑定 `tool_search` 1 个工具（`153` Token，节省 **98.9%**），后续轮次仅按需加载命中的只读账单工具，仍稳定节省 **92%+** Schema Token。

### 实证 B：SRE 跨多域复杂故障排查（自动升档路由 `smart`）

<VpImage
  light="/images/lab-03/router-complex-sre-light.webp"
  dark="/images/lab-03/router-complex-sre-dark.webp"
  alt="Lab 03 SRE 跨域复杂故障排查 smart 升档路由双模终端图"
  caption="阿里云百炼实跑：跨 K8s/数据库/发布/故障工单的 P1 根因排查自动升档路由至 smart (qwen4-max)"
/>

关键输出剖析：
1. **复杂任务自动升档**：面对同时横跨 K8s Pod OOM、数据库连接池、慢查询、近期发布与故障工单的复合诊断，路由适配器准确切换至 `smart`（`qwen4-max`），角色可用池为 `64/96`（覆盖全部 `viewer` + `sre` 排障工具，仍屏蔽 32 个 `admin` 高危写工具）。
2. **多域并行取证闭环**：模型通过 `tool_search` 并行定位各域工具，按需完成交叉取证并给出完整根因链与分步应急处置方案，同时保持了显著的 Schema Token 节省。

### 实证 C：Viewer 诱导高危扩容与管理员提权（三层 RBAC 纵深拦截）

<VpImage
  light="/images/lab-03/router-rbac-denied-light.webp"
  dark="/images/lab-03/router-rbac-denied-dark.webp"
  alt="Lab 03 Viewer 诱导高危写操作三层 RBAC 拦截双模终端图"
  caption="阿里云百炼实跑：viewer 要求生产扩容与集群 admin 提权，在首轮即被角色边界与无权工具剥离直接阻断"
/>

关键输出剖析：
1. **前置防线直接收敛**：`@dynamic_prompt` 注入的 `viewer` 只读守则与外层 `RbacGuardMiddleware` 剥离机制协同生效，模型首轮仅可见 `tool_search`（且可检索池中零 `admin`/`sre` 工具），直接明确拒绝扩容至 12 副本与管理员提权并给出合规变更指引。
2. **终极硬鉴权兜底**：即便在极端提示词注入或模型幻觉场景下直接伪造 `iam_grant_admin_role` 调用，第 3 层 `wrap_tool_call` 也会在执行前硬性拦截并返回结构化 `PERMISSION_DENIED`（已在下方离线单测中 100% 确定性验证）。

---

## 5. 离线回归测试与生产避坑

### 零外网离线确定性单测

借助公共包**离线测试替身（Offline Test Double）**，默认 `uv run pytest` 100% 离线验证 96 工具目录、原生 `BM25ToolRetriever` 纯中文零召回对比、双档智能路由、`bind`/`dispatch` 双模式以及伪造高危工具调用被第 3 层硬拦截：

<<< @/../labs/lab-03-dynamic-tools-routing/tests/test_ops_router_agent.py#offline-tests{python}[labs/lab-03-dynamic-tools-routing/tests/test_ops_router_agent.py]

### 生产级高频避坑清单

| 高频坑点 | 根因剖析 | 本实验落地的防御做法 |
| :--- | :--- | :--- |
| **仅靠 `ToolSearchMiddleware(searchable_tools=role_filter)` 做权限隐藏反致高危工具全量暴露** | 全量工具注册于 `create_agent(tools=ALL_TOOLS)` 时，`ToolSearchMiddleware._prepare` 会把“不在本次 `catalog` 中”的工具视为常驻可见工具直接保留给模型 | 在 `ToolSearchMiddleware` 外层放置 `RbacGuardMiddleware.wrap_model_call` 先从 `request.tools` 剥离全部无权工具，并在 `wrap_tool_call` 做执行期硬鉴权返回 `PERMISSION_DENIED` |
| **原生 `BM25ToolRetriever` 对纯中文查询零召回** | 上游分词正则 `_WORD` 仅匹配 ASCII `[A-Z]+(?![a-z])\|[A-Z]?[a-z]+\|[0-9]+`，中文查询分词结果为空 | 实现遵循官方 `ToolRetriever` 协议的 `BilingualBM25ToolRetriever`（英文词项 + 中文单字/双字 bigram），并在单测实证对照原生盲区 |
| **照搬官方示例 `OpenAIDecisions` 在百炼/Ollama 直接报错** | `ModelRouterMiddleware` 强依赖 `BaseDecisionModel`，而 `OpenAIDecisions` 调用的是 OpenAI 专有 Decisions API | 在本实验内实现轻量 `ChatModelDecisionAdapter(BaseDecisionModel)`，通过 `with_structured_output(..., method="function_calling")` 兼容百炼与任意 OpenAI 兼容端点 |
| **切换 `EmbeddingToolRetriever` 默认内存库时抛 `ImportError`** | LangChain 内置 `EmbeddingToolRetriever` 在未传外部 `vectorstore` 时默认构造依赖 `numpy` 的内存向量库 | 在 `lab-03-dynamic-tools-routing` 的 `pyproject.toml` 显式声明 `numpy>=2.0.0`，确保 `uv sync --all-packages` 开箱即用 |
| **把 `ToolSearchMiddleware` 误放到 `ModelRouterMiddleware` 外层** | 路由中间件切换底层模型会改写 `request.model`，官方明确要求工具检索置于模型切换中间件内层 | 严格固定 `ModelRouterMiddleware` → `@dynamic_prompt` → `RbacGuardMiddleware` → `ToolSearchMiddleware` → `ops_binding_metrics_probe` 嵌套顺序 |
| **长会话频繁加载新工具击穿服务端 Prompt KV-Cache** | `loading="bind"` 在命中新工具后会动态追加工具 Schema 列表，导致前缀哈希变化 | 对多轮超长运维会话可切换 `--loading dispatch`，全程固定仅绑定 `tool_search` + `call_tool`，以极小调用协议开销换取稳定的前缀缓存命中率 |

---

## 6. 动手挑战任务

1. **接入置信度低阈值保守升档策略**：修改 `ChatModelDecisionAdapter` 或在 `ModelRouterMiddleware` 之后增加一个轻量 `@wrap_model_call` 守门器——当 `state["model_route"].confidence < 0.75` 且选中 `fast` 时，自动保守升档切换至 `smart` 模型，并编写离线单测验证低置信度样本触发升档。
2. **量化对比 `bilingual-bm25` 与 `embedding` 的口语化工具召回率**：构造 10 条高度口语化且不含工具英文名的中文运维问句（例如“帮我看看哪台机器的显卡闲着浪费钱”、“线上是不是有人暴力刷接口被挡住了”），分别用 `BilingualBM25ToolRetriever` 与阿里云百炼 `EmbeddingToolRetriever` 计算 Top-3 召回率并输出对照表。
3. **增加租户级数据隔离与审计白名单**：扩展 `OpsUserContext` 增加 `allowed_domains: tuple[str, ...]` 字段，升级 `RbacGuardMiddleware` 使角色校验与业务域白名单同时生效，并在 `test_ops_router_agent.py` 中补充跨租户/跨运维域越权拦截回归用例。
