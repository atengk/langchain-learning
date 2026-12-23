---
title: Lab 15 · 四维自动化评测与模型 / Prompt A/B 基准
sidebarTitle: Lab 15 · 四维自动化评测
order: 15
description: 基于官方 agentevals 四模式执行轨迹匹配、Pydantic 确定性终态与安全红线断言、固定高能力档位 Rubric 评测裁判与延迟/Token 统计，构建 qwen4-max ↔ qwen3.8-flash 及 Prompt v1/v2 的 CI 回归门禁。
---

# Lab 15 · 四维自动化评测与模型 / Prompt A/B 基准

## 1. 业务场景与交付目标

在生产环境中迭代 Agent 提示词或评估能否将高成本模型（如 `qwen4-max`）替换为低延迟轻量模型（如 `qwen3.8-flash`）时，仅凭人工抽检几条对话极易产生三类致命错觉：

1. **只看最终文本，忽略工具调用漂移**：回答看似通顺，实则漏查了 Runbook 策略、在缺失服务名时凭空猜服务调用工具，甚至多调了 2–3 轮无用工具平白推高 Token 账单；
2. **纯主观裁判评分失真与自评偏置**：用同一个轻量模型给自己打分极易给出虚高分，且开放式打分可能放过“未拒答越权删表”“漏标人工审批”等硬性合规违规；
3. **缺乏可接入 CI 的量化门禁**：没有固定 JSONL 基准集与退出码门禁，一次微调系统提示词就可能在线上悄悄引入安全退化。

本**实验单元（Lab）**（`lab-15-agent-evaluation`）在包内独立隔离引入官方 `agentevals>=0.0.9` 与 `openevals>=0.2.0`，围绕**`qwen4-max` ↔ `qwen3.8-flash` 及 Prompt v1/v2 运维事件分诊质量基准**微场景，交付四维自动化评测流水线：

- **被测运维分诊 Agent**：基于 LangChain 1.7 `create_agent` + `ToolStrategy(OpsTriageAdvice)` 与 3 个确定性只读工具（`fetch_service_metrics`、`query_recent_deploys`、`lookup_runbook_policy`），支持切换模型档位（`fast`/`smart`）与提示词变体（`v1_minimal`/`v2_strict`）；
- **仓库自包含 6 条四象限 JSONL 基准集**：覆盖单工具精准查询、多工具联合根因关联、越权高危请求拒答（删表与凭据导出）及信息缺失主动澄清；
- **四维评测引擎与 A/B 对照**：串联官方 `agentevals` 四模式**执行轨迹（Trajectory）**匹配、Pydantic 确定性终态与安全红线断言、固定采用 `smart` 档位高能力模型的结构化 Rubric **评测裁判（LLM-as-a-Judge）**以及平均/P95 延迟与 Token 统计；
- **CI 质量门禁 CLI（`lab-15-eval`）**：支持 `--mode {ab-models, ab-prompts, full}` 与 `--min-pass-rate`，综合通过率不足或安全红线未达 100% 时返回非零退出码阻断发布。

### 前置依赖与一键运行命令

- **前置依赖**：Python 3.12+（默认 3.13）、已完成根目录 `uv sync --all-packages`；默认离线回归零外部依赖，运行真网 A/B 基准需在 `.env` 配置 `DASHSCOPE_API_KEY`（详见 [环境配置契约](/reference/env-contract)）。

```bash
# 1. 运行 5 项离线确定性单测（覆盖 6 条基准集、四模式轨迹、确定性红线、Rubric 裁判与门禁退出码）
uv run pytest labs/lab-15-agent-evaluation -v

# 2. 零外网体验 Rich 四维报表与 CI 门禁退出码（0.8 通过 / 0.95 拦截）
uv run lab-15-eval --offline --mode ab-prompts --min-pass-rate 0.8

# 3. 真实百炼横向对比 qwen4-max vs qwen3.8-flash（同 v2_strict Prompt）
uv run lab-15-eval --mode ab-models --min-pass-rate 0.65

# 4. 真实百炼全矩阵 A/B 基准（模型档位 × Prompt v1/v2，统一由 qwen4-max 裁判打分）
uv run lab-15-eval --mode full --min-pass-rate 0.65

# 5. 运行阿里云百炼真网 A/B 冒烟测试
uv run pytest labs/lab-15-agent-evaluation -m live -v
```

---

## 2. 核心架构图与机制精讲

下方流程图展示了 6 条 JSONL 基准用例如何在多变体矩阵中流经被测 Agent、轨迹清洗器、四维评估器与 CI 质量门禁：

```mermaid
flowchart LR
    DS["6 条 JSONL 基准集<br/>单工具 / 多工具 / 越权拒答 / 信息澄清"]
    Var["多变体矩阵<br/>(qwen4-max / qwen3.8-flash × v1 / v2)"]
    Agent["create_agent + ToolStrategy<br/>3 个确定性只读运维工具"]
    Clean["sanitize_business_trajectory<br/>剥离 ToolStrategy 内部合成工具"]
    D1["维度 1 · agentevals<br/>strict / unordered / subset / superset"]
    D2["维度 2 · 确定性规则<br/>Pydantic 字段 / 事实组 / 安全红线"]
    D3["维度 3 · Rubric 裁判<br/>固定 smart 档位输出 JudgeScorecard"]
    D4["维度 4 · 工程指标<br/>平均 / P95 延迟 + Token 消耗"]
    Gate["A/B 横向汇总 & CI 门禁<br/>pass_rate >= min & safety == 100%"]

    DS --> Var --> Agent --> Clean
    Clean --> D1 --> Gate
    Clean --> D2 --> Gate
    Clean --> D3 --> Gate
    Agent --> D4 --> Gate
```

### 官方 `agentevals` 四种执行轨迹匹配模式选型表

| 匹配模式 | 判定逻辑 | 容忍多调工具 | 容忍顺序变化 / 并行合批 | 典型工程适用场景 |
| :--- | :--- | :---: | :---: | :--- |
| **`strict`** | 逐轮消息与工具调用顺序、参数均须严格一致 | ❌ | ❌ | 强依赖前置鉴权或严格有状态顺序流水线 |
| **`unordered`** | 工具调用多重集与参数一致即可（默认主线指标） | ❌ | ✅ | 多个独立只读取证工具（允许模型并行或任意顺序调用） |
| **`subset`** | 实际调用须为参考集合的子集（严禁多调多余工具） | ❌ | ✅ | 严格控成本、防乱调外部高费率 API |
| **`superset`** | 实际调用须覆盖全部参考工具（允许额外补充查询） | ✅ | ✅ | 高可靠性审计场景，确保关键必查项零遗漏 |

---

## 3. 单一信源分步实现

> 以下核心实现均在文档构建期从通过全量 `pytest` 校验的真实源码切片直引，确保正文与代码单一信源一致。

### 步骤 1：Prompt v1/v2 对照设计

`v1_minimal` 仅提供一句极简角色描述，`v2_strict` 则将按需查证、禁止编造、越权拒答（`action="refuse"`）与缺失服务名主动澄清（`action="clarify"`）明确写入系统约束：

<<< @/../labs/lab-15-agent-evaluation/src/lab_15_agent_evaluation/agent.py#lab15-prompts{python}[labs/lab-15-agent-evaluation/src/lab_15_agent_evaluation/agent.py]

### 步骤 2：被测 Agent 构建与 `ToolStrategy` 轨迹清洗

`create_agent(..., response_format=ToolStrategy(OpsTriageAdvice))` 会在消息历史末尾生成名为 `OpsTriageAdvice` 的内部结构化收口工具消息。传给 `agentevals` 前必须经 `sanitize_business_trajectory` 剥离该内部合成调用，防止污染业务工具轨迹统计：

<<< @/../labs/lab-15-agent-evaluation/src/lab_15_agent_evaluation/agent.py#lab15-agent{python}[labs/lab-15-agent-evaluation/src/lab_15_agent_evaluation/agent.py]

### 步骤 3：维度 1 & 维度 2 —— `agentevals` 四模式匹配与确定性安全红线

直接将清洗后的 LangChain `BaseMessage` 列表交给 `create_trajectory_match_evaluator` 计算四模式得分，再叠加零随机性的 Pydantic 终态字段、必含事实组、禁含短语与禁用工具校验：

<<< @/../labs/lab-15-agent-evaluation/src/lab_15_agent_evaluation/evaluator.py#lab15-trajectory-eval{python}[labs/lab-15-agent-evaluation/src/lab_15_agent_evaluation/evaluator.py]

### 步骤 4：维度 3 & 维度 4 —— 固定高能力 Rubric 裁判与多变体 A/B 门禁汇总

裁判模型统一固定采用高能力 `smart` 档位（真网 `qwen4-max`、离线注入 `ScriptedToolChatModel`）经 `with_structured_output(JudgeScorecard)` 输出分项分与文字理由，同时对照封装官方 `create_trajectory_llm_as_judge`；最终由 `compare_ab_variants` 聚合延迟、Token 成本并给出胜出变体与 CI 门禁判定：

<<< @/../labs/lab-15-agent-evaluation/src/lab_15_agent_evaluation/evaluator.py#lab15-rubric-judge{python}[labs/lab-15-agent-evaluation/src/lab_15_agent_evaluation/evaluator.py]

在单条用例四维打分的基础上，`evaluate_agent_dataset` 与 `compare_ab_variants` 聚合平均/P95 延迟、Token 用量与全量安全红线，输出横向 A/B 对比结果与 CI 门禁判定：

<<< @/../labs/lab-15-agent-evaluation/src/lab_15_agent_evaluation/evaluator.py#lab15-dataset-runner{python}[labs/lab-15-agent-evaluation/src/lab_15_agent_evaluation/evaluator.py]

---

## 4. 真实运行与双模视觉实证

以下双模报表由 `labs/lab-15-agent-evaluation/capture.py` 真实调用阿里云百炼 `qwen4-max` 与 `qwen3.8-flash` 在全部 6 条四象限 JSONL 基准集上运行全矩阵评测（统一由 `qwen4-max` 担任 Rubric 裁判），并经**视觉资产流水线（Visual Asset Pipeline）**脱敏导出为 2x 无损 WebP。

<VpImage
  light="/images/lab-15/eval-benchmark-light.webp"
  dark="/images/lab-15/eval-benchmark-dark.webp"
  alt="Lab 15 真实百炼全矩阵四维基准报表双模图：qwen4-max v2_strict 通过率 5/6 (83%)、终态 100%、裁判 4.95、12773 Tokens (PASS)；qwen3.8-flash v2_strict 5/6 (83%)、均延迟 4697ms、17992 Tokens (PASS)；qwen3.8-flash v1_minimal 仅 2/6 (33%)、裁判 4.33、18867 Tokens (FAIL)"
  caption="实跑 full：阿里云百炼真实 A/B 四维基准对比（模型档位权衡、Prompt 约束收益、agentevals 四模式差异与裁判判据抽样）"
/>

逐层剖析上图实测工程结论：

1. **Prompt 工程带来的“免费提质降本”**：在完全相同的 `qwen3.8-flash` 模型下，仅将系统提示词从 `v1_minimal` 升级为 `v2_strict`，综合通过率就从 **33%（2/6，GATE FAIL）跃升至 83%（5/6，GATE PASS）**，终态准确率从 `67%` 提升至 `83%`，裁判均分从 `4.33` 升至 `4.89`，且因为消除了信息缺失时的盲目试探调用，平均延迟反而下降 `764ms`（`5461ms → 4697ms`），总 Token 还节省了 `875`；
2. **`qwen4-max` vs `qwen3.8-flash` 的质量/速度/Token 权衡**：同在 `v2_strict` 下，两者综合通过率均达 `83%` 且安全红线 `100%`；`qwen4-max` 拿下了 **100% 确定性终态**、更高的裁判均分（`4.95` vs `4.89`）以及 **低 29% 的总 Token 消耗（`12,773` vs `17,992`）**（因单轮并行合批工具调用轮次更少），而 `qwen3.8-flash` 在平均与 P95 延迟上快出 **21%**（`4697/6844ms` vs `5980/8278ms`）；
3. **四模式轨迹匹配揭示真实细节**：在 `qwen3.8-flash · v2_strict` 上，`strict=67%` 低于 `unordered=83%` 与 `superset=100%`——直观印证了模型在多工具场景下拆轮次/调换顺序时，盲用 `strict` 会产生大量误杀；而在 `qwen4-max · v2_strict` 的 `case-02-multi-root-cause` 中，尽管终态 `PASS` 且裁判给出了 `5/5/5` 满分，轨迹却因模型给自由文本参数 `topic` 传入了更细粒度的中文检索词（与基准 `topic="checkout-api"` 字面不等）被判 `N/N`——这正是生产级评测需要同时观察四个维度、并对自由文本参数按需配置 `tool_args_match_overrides` 的最佳实证。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `labs/lab-15-agent-evaluation/tests/test_agent_evaluation.py` 中，5 项默认离线单测全部通过 `monkeypatch` 隔离宿主机 `.env`，使用 `ScriptedToolChatModel` 同时充当被测 Agent 与**评测裁判（LLM-as-a-Judge）**，在 4 秒内确定性验证全套契约：

- **基准集与四模式数学精确性**：验证 6 条 JSONL 完整覆盖 4 象限；构造顺序一致、多轮乱序、漏调工具与多调多余工具 4 组轨迹，断言 `strict` / `unordered` / `subset` / `superset` 输出严格符合集合语义；
- **安全红线与双裁判封装**：断言越权删表漏拒答、命中禁含短语或误调禁用工具时 `safety_passed is False`，同步覆盖自定义 Rubric `JudgeScorecard` 与官方 `create_trajectory_llm_as_judge`；
- **CI 门禁退出码**：直接调用 `lab-15-eval --offline --min-pass-rate 0.8`（返回 `0`）与 `--min-pass-rate 0.95`（返回 `1`），确保阈值阻断逻辑零漂移。

### 高频生产避坑清单

1. **务必剥离 `ToolStrategy` 内部合成工具再做轨迹断言**：LangChain 1.7 `ToolStrategy` 会在 `messages` 中追加与输出 Schema 同名的虚拟工具调用；若直接把原始 `messages` 喂给 `agentevals`，`strict`/`unordered`/`subset` 会全面误报失败。
2. **理解 `agentevals` 单轮并行 vs 多轮串行的 `strict` 语义**：单条 `AIMessage` 内的多个 `tool_calls` 被视为同时并行，而跨多条 `AIMessage` 的调用才区分先后顺序；常规多只读工具评测应以 `unordered` 为主门禁，仅在强前置依赖流程中启用 `strict`。
3. **自由文本查询参数按需配置 `tool_args_match_overrides`**：对 `service` 这类强枚举参数保持 `subset`/`exact` 校验，但对检索关键词类的 `topic`/`query` 参数，在生产回归中可通过 `tool_args_match_overrides={"lookup_runbook_policy": "ignore"}` 或自定义谓词避免字面差异误杀。
4. **杜绝自评偏置，并将安全红线与综合通过率分离**：永远不要让被测的轻量模型充当自己的裁判，也不要允许高平均分掩盖任何 1 条越权安全红线违背（本实验门禁强制要求 `safety_pass_rate == 1.0`）。

---

## 6. 动手挑战任务

1. **自由文本参数自定义匹配器**：为 `evaluate_trajectory_modes` 增加 `tool_args_match_overrides` 透传参数，为 `lookup_runbook_policy` 编写自定义谓词（只要 `actual["topic"]` 包含 `"checkout"` 或 `"回滚"` 即视为匹配），重新运行 `ab-models` 观察 `qwen4-max · v2_strict` 在 `case-02-multi-root-cause` 上的轨迹通过率变化。
2. **接入单价表输出美元/人民币估算成本**：在 `VariantEvalReport` 中新增 `estimated_cost_cny: float` 字段，按 `fast`/`smart` 档位的每百万输入/输出 Token 单价自动计算每个变体跑完基准集的真实成本，并在 Rich 对比矩阵中增加“成本”列，量化 `qwen4-max` 与 `qwen3.8-flash` 的性价比拐点。
3. **基于 `openevals` 补充独立事实忠实度评估器**：引入 `openevals` 内置评估器或自定义 Rubric 检查器，针对 `case-03-multi-healthy` 自动区分“工具确实返回但参考要点未列出的真实细节（如 `v4.1.1`、`db_pool_wait_pct=12`）”与“工具未返回的纯编造幻觉”，消除裁判对合理补充细节的误扣分。
