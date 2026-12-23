# 教程编写与实验单元规范（Authoring Playbook）

新建或修改实验单元（Lab 01–16）、综合实战（Capstone `OpsPilot`）、`docs/guide/` 教程正文或 `docs/reference/` 工程手册时查阅本文件。

## 1. 信息架构与侧边栏契约

- **顶栏分域与独立精简侧栏（URL 零变更）**：全部课程正文保留在 `docs/guide/` 既有路径下（保持 `/guide/...` URL 零破坏），通过 `docs/.vitepress/config.ts` 与 `buildScopedSectionSidebars` 将顶栏拆为 6 个一键直达域——`起步`（`getting-started.md`，设置 `sidebar: false` 全宽展示）、`核心基础`（`01-foundations` + `02-langgraph`）、`检索与协作`（`03-rag-and-mcp` + `04-multi-agent`）、`生产部署`（`05-production`）、`综合实战`（`06-capstone`）与 `工程参考`（`docs/reference/`）。跨分域边界页由 `config.ts` 中 `transformPageData` 统一补齐 `prev` / `next` 链接，保持全课程无缝连贯顺读。
- **Frontmatter、`sidebarTitle` 与 `index.md`**：每篇文档显式声明数值 `order`（行内注释将被剥离）；长标题页面必须同时声明精炼单行 `sidebarTitle`（供侧边栏单行展示，缺省回退 `title`），正文 H1 与 `title` 保持完整准确；子目录 `index.md` 自动绑定为分组自身 `link` 且跳过重复子节点。保留分组可见时勿在子目录 `index.md` 中设置 `hidden: true`（设置 `hidden: true` 会隐藏整组目录）。
- **单一信源引用（SSOT）**：所有教程核心代码通过 VitePress 切片语法直接引用经测试通过的真实源码，禁止粘贴手写副本：
  ```markdown
  <<< @/../labs/lab-01-structured-agent/src/lab_01_structured_agent/agent.py#build-agent{1-3 python}[agent.py]
  ```
  - Python 源码使用 `# region <name>` 与 `# endregion <name>` 划定切片（严禁写成 `# #region`）。
  - 语法中 `{1,5-8}` 仅做行高亮，不做行号截断；局部代码抽取一律依赖 `# region`。

## 2. 单章 6 段式结构与篇幅红线

单章**纯理论阐述严格 ≤ 25%**（优先用 1 张架构图与要点对比表替代长段文字），**实践与实证 ≥ 75%**，固定遵循 6 段式结构：

1. **业务场景与交付目标**：直指真实生产痛点、本 Lab 交付成果、前置依赖与一键运行命令。
2. **核心架构图与机制精讲**：结合 Mermaid / draw.io 架构图与精炼对照表讲透机制。
3. **单一信源分步实现**：用 `<<< @/../labs/...#<region>` 拆解核心实现，并解释关键工程权衡。
4. **真实运行与双模视觉实证**：经 `<VpImage>` 展示自动采集的双模终端/页面/Trace 截图并逐段剖析输出。
5. **离线回归测试与生产避坑**：说明离线测试替身验证思路与高频生产陷阱（幂等、并发、超时、上下文膨胀等）。
6. **动手挑战任务**：给出 2–3 道无剧透渐进式扩展题及验证提示。

## 3. 实验单元目录骨架与命名契约

每个 Lab 均作为根 `uv` workspace 的独立成员，采用独立真实工程微场景，零跨章业务上下文耦合：

```text
labs/lab-XX-<slug>/
├── pyproject.toml           # uv 包名 lab-XX-<slug>，依赖 langchain-learning
├── src/lab_XX_<slug>/       # 业务源码（标注 # region <name>）
├── tests/                   # 默认离线确定性单测 + @pytest.mark.live 真网冒烟
└── capture.py               # 供视觉资产流水线一键采集双模实跑截图的入口
```

- **对应文档路径**：`docs/guide/<篇目录>/<Lab号>-<slug>.md`（每篇目录配 `index.md` 概览）。
- **提交 Scope**：统一写作 `lab-XX`（如 `feat(lab-01): ...`），匹配 `.githooks/commit-msg` 约束。

## 4. 三档特性取舍边界

- **必学主线**：LangChain 1.7 `create_agent` + 内置/自定义 Middleware、LangGraph `StateGraph` + Checkpointer/Store + `interrupt`/`Command` + 多模式流式、内置 `langchain[mcp]`、Milvus 混合检索 + 百炼精排、Subagents/Handoffs/`Send`/Subgraphs 多智能体、Deep Agents (`create_deep_agent`)、Arize Phoenix + Langfuse v5 + OTel 零付费可观测性与 Eval。
- **紧凑融合 / 可选延伸**：Functional API（`@entrypoint`/`@task`）融合进 Lab 06 对比；LCEL（`|`）仅在 Lab 01 简述轻量原语定位；LangSmith 免费层与云端 Studio 在 Lab 14 / Lab 16 作可选延伸。
- **剔除主线**：`AgentExecutor`、`LLMChain`、`ConversationBufferMemory`、`langgraph.prebuilt.create_react_agent`、`langchain-mcp-adapters`、`langgraph-supervisor` 仅允许出现在 `docs/reference/` 迁移避坑速查表中。

## 5. 16 个实验单元蓝图速查

| 篇章目录 | Lab 目录与包名 | 核心技术栈 | 真实微场景 | 必出视觉资产 |
| :--- | :--- | :--- | :--- | :--- |
| `01-foundations` | `lab-01-structured-agent` | 模型工厂（`fast`/`smart`+`thinking`）、强契约 `@tool`、`create_agent`、`response_format`、LCEL 定位 | 工单智能分诊与状态查询 | draw.io 架构 + Mermaid 时序 + 2 组 CLI 双模图 |
| `01-foundations` | `lab-02-middleware-guardrails` | 内置 Middleware（重试/降级/熔断/PII/摘要/工具结果裁剪）+ 自定义装饰器 Middleware | 金融/客服敏感工单审计与容错 | Mermaid 洋葱管道 + CLI 双模图 |
| `01-foundations` | `lab-03-dynamic-tools-routing` | `ToolSearchMiddleware`、`ModelRouterMiddleware`、`@dynamic_prompt` 权限隔离 | 百工具 Ops 平台按角色暴露工具 | Mermaid 路由图 + CLI 双模图 |
| `02-langgraph` | `lab-04-stategraph-routing` | `StateGraph`、Reducer、条件边、`Command(goto, update)` 与循环熔断 | 自动化 PR 变更审查与分级修复 | Mermaid 状态机 + CLI 双模图 |
| `02-langgraph` | `lab-05-streaming-events` | `messages`/`updates`/`tools`/`custom`（`get_stream_writer`）多模式流式 | 实时进度日志排障终端 | Mermaid 流通道 + CLI 双模图 |
| `02-langgraph` | `lab-06-checkpoints-time-travel` | `SqliteSaver`↔`PostgresSaver`、`Durability`、时间旅行分支重放 + Functional API 对比 | 长耗时数据巡检故障回溯 | draw.io 时间线 + CLI 双模图 |
| `02-langgraph` | `lab-07-long-term-memory` | `SqliteStore`(`sqlite-vec`)↔`PostgresStore`(`pgvector`)、命名空间语义回忆 | 记忆规范与偏好的研发助理 | Mermaid 双层记忆 + CLI 双模图 |
| `03-rag-and-mcp` | `lab-08-hybrid-rag-rerank` | 文档元数据切分、Milvus Lite↔Standalone 混合检索、`text-embedding-v4` + `gte-rerank-v2` | 多版本 API 与架构规范问答 | draw.io 混合检索重排 + CLI 双模图 |
| `03-rag-and-mcp` | `lab-09-agentic-rag` | 查询改写、相关性评分、二次检索/拒答熔断与溯源引用 | 零幻觉合规与故障手册问答 | Mermaid 自反思循环 + CLI 双模图 |
| `03-rag-and-mcp` | `lab-10-mcp-integration` | FastMCP 自建 `stdio`（`Path` 传参）与 `Streamable HTTP` Server + `langchain[mcp]` `MCPAdapter` | 统一桥接只读库与工单服务 | draw.io MCP 双传输 + CLI 双模图 |
| `04-multi-agent` | `lab-11-human-in-the-loop` | `interrupt(response_schema)` + `Command(resume)`、`HumanInTheLoopMiddleware` 与幂等拆分 | 生产变更与高危操作审批修正 | Mermaid 中断恢复时序 + CLI 双模图 |
| `04-multi-agent` | `lab-12-multi-agent-patterns` | Subagents-as-Tools、Handoffs、Router + `Send` 并行聚合、Subgraphs 状态隔离 | 多专家并行技术方案评审 | draw.io 四大拓扑 + CLI 双模图 |
| `04-multi-agent` | `lab-13-deep-agents` | `create_deep_agent` 规划清单、子代理、文件系统、大输出落盘与 Skills（集成子图） | 多文件需求分析与设计文档生成 | draw.io 分层架构 + CLI 双模图 |
| `05-production` | `lab-14-observability-tracing` | Arize Phoenix + OpenInference、Langfuse v5 断点 Trace 串联、OTel 内存断言 | 多步工具与审批慢节点诊断 | Mermaid 采集链路 + Phoenix 双模截图 |
| `05-production` | `lab-15-agent-evaluation` | 工具轨迹断言、终态校验、LLM-as-a-Judge 与模型/Prompt A/B 数据集回归 | `qwen4-max`↔`qwen3.8-flash` 质量基准 | Mermaid 四维评测 + CLI 报表双模图 |
| `05-production` | `lab-16-serving-and-resilience` | `langgraph.json` + `langgraph dev`、FastAPI SSE 网关、Redis 8 缓存限流与安全加固 | 高并发流式 Agent 微服务 API | draw.io 服务化架构 + OpenAPI/CLI 双模图 |

## 6. 综合实战 `OpsPilot`（`capstone/`）蓝图速查

- **业务定位**：企业级研发故障应急与变更审批多智能体平台，100% 仓库自包含（`capstone/data/knowledge/` 6–8 篇仿真架构/Runbook/Postmortem 文档 + 本地自建双传输 FastMCP，零第三方收费 SaaS 依赖）。
- **核心拓扑**：5 节点主图（`triage_supervisor` [`fast`] → `Send` 并行两路隔离专家子图 → `remediation_planner` [`smart`] → `approval_gate` [`interrupt`/`Command` 三态审批，`replan_count <= 2` 熔断] → `change_executor` [独立幂等执行] → `postmortem_writer` [复盘沉淀并回写长期记忆 Store]）。
  - 子图 A：`telemetry_investigator`（调 `telemetry-mcp` Streamable HTTP：指标/错误日志/近期发布）。
  - 子图 B：`runbook_researcher`（Milvus 混合检索 + 百炼精排 + 相关性校验）。
  - 变更执行经 `changeops-mcp`（本地 `stdio` 安全 `Path(...)` 传参 + 临时 SQLite 幂等键与健康状态翻转）。
- **交付入口与文档拆分**：Rich 流式 CLI + FastAPI SSE 极简内嵌单页 Web 控制台 + `langgraph dev`；文档位于 `docs/guide/06-capstone/`，拆分为 `01-architecture-and-domain.md`、`02-multi-agent-rag-mcp.md`、`03-hitl-streaming-serving.md`、`04-observability-eval-delivery.md`。
