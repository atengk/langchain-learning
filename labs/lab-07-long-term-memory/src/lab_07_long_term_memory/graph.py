"""Lab 07 双层存储协同状态机与跨线程语义回忆/隔离实证入口。

单张 `StateGraph` 同时编译挂载公共 `open_checkpointer`（短期线程）与启用语义检索的
`open_store`（跨线程长期记忆存储），通过 `Runtime[AssistantContext]` 实现前置自动语义回忆，
配合 `ToolRuntime.store` 驱动幂等 Upsert 与遗忘闭环。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.runtime import Runtime
from langgraph.store.base import BaseStore

from lab_07_long_term_memory.schemas import (
    MEMORY_SCOPE_LABELS,
    AssistantContext,
    CrossThreadDemoReport,
    IsolationDemoReport,
    MemoryAssistantState,
    MemoryScope,
    MemoryTurnReport,
    ModelTier,
    RecalledMemoryItem,
    resolve_scope_namespace,
    team_standards_ns,
    user_episodes_ns,
    user_preferences_ns,
)
from lab_07_long_term_memory.tools import MEMORY_TOOLS
from langchain_learning import (
    Settings,
    get_chat_model,
    get_embeddings,
    get_settings,
    open_checkpointer,
    open_store,
    resolve_storage_backend,
)

DEFAULT_TEAM_ID = "platform-core"

_ASSISTANT_SYSTEM_BASE = (
    "你是具备跨线程长期记忆能力的资深研发工程助理。\n"
    "工作准则：\n"
    "1. 始终优先遵守【团队共享规范】并贴合当前用户的【个人偏好】与【历史决策片段】；\n"
    "2. 当用户明确要求记住或修改规范/偏好时，必须调用 remember_preference，并使用稳定清晰的"
    "英文 snake_case key（例如 python_toolchain、code_style）；\n"
    "3. 当用户明确要求删除过时记忆时，调用 forget_memory；\n"
    "4. 若自动语义回忆已给出相关信息，直接据此作答，无需重复调用 list_memories；\n"
    "5. 最终回答严格限制为 1–2 句纯文本中文（不超过 75 字），"
    "严禁输出代码块或 Markdown 符号（如 **、```、#）。"
)


def _format_recalled_context(recalled: list[dict[str, Any]]) -> str:
    """将前置语义回忆命中的三层命名空间条目整理为系统提示上下文块。"""
    if not recalled:
        return "（当前长期记忆存储中暂无相关历史条目）"
    lines: list[str] = []
    for item in recalled:
        label = MEMORY_SCOPE_LABELS.get(item["scope"], item["scope"])
        score = item.get("score")
        score_str = f", score={score:.3f}" if isinstance(score, (int, float)) else ""
        lines.append(f"- [{label} | key={item['key']}{score_str}] {item['text']}")
    return "\n".join(lines)


def _list_scope_items(
    store: BaseStore,
    ctx: AssistantContext,
    scope: MemoryScope,
) -> list[RecalledMemoryItem]:
    """按命名空间读取当前持久化的全部记忆条目，供终态审计与 CLI 展示。"""
    ns = resolve_scope_namespace(ctx, scope)
    rows = store.search(ns, limit=20)
    return [
        RecalledMemoryItem(
            scope=scope,
            namespace="/".join(ns),
            key=row.key,
            text=str(row.value.get("text", "")),
            score=None,
        )
        for row in sorted(rows, key=lambda r: r.key)
    ]


# region build-graph
def build_memory_assistant_graph(
    *,
    checkpointer: BaseCheckpointSaver[Any],
    store: BaseStore,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> Any:
    """编译同时挂载 Checkpointer 与 Memory Store 的研发记忆助理状态机。

    Args:
        checkpointer: 由公共 `open_checkpointer` 提供的短期线程检查点。
        store: 由公共 `open_store(..., embeddings=...)` 提供的跨线程长期记忆存储。
        model: 可选外部模型或离线测试替身。
        tier: 未注入 `model` 时从模型工厂获取的档位，默认 `fast`。
        settings: 可选环境配置快照。

    Returns:
        已绑定 `context_schema=AssistantContext`、`checkpointer` 与 `store` 的编译图。
    """
    resolved_model = model or get_chat_model(tier=tier, settings=settings)
    bound_model = resolved_model.bind_tools(MEMORY_TOOLS)

    def recall_memory(
        state: MemoryAssistantState,
        runtime: Runtime[AssistantContext],
    ) -> dict[str, Any]:
        """节点 1：基于 Runtime[AssistantContext] 自动对三层命名空间执行跨线程语义回忆。"""
        if runtime.store is None:
            return {"recalled_memories": []}

        # 提取当前最新用户问题作为向量语义查询
        latest_query = ""
        for msg in reversed(state["messages"]):
            if isinstance(msg, HumanMessage) and isinstance(msg.content, str):
                latest_query = msg.content
                break

        recalled: list[dict[str, Any]] = []
        scope_limits: tuple[tuple[MemoryScope, int], ...] = (
            ("team_standards", 3),
            ("user_preferences", 3),
            ("user_episodes", 2),
        )
        for scope, limit in scope_limits:
            ns = resolve_scope_namespace(runtime.context, scope)
            hits = runtime.store.search(ns, query=latest_query or None, limit=limit)
            for hit in hits:
                recalled.append(
                    {
                        "scope": scope,
                        "namespace": "/".join(ns),
                        "key": hit.key,
                        "text": str(hit.value.get("text", "")),
                        "score": round(float(hit.score), 4) if hit.score is not None else None,
                    }
                )

        recalled.sort(
            key=lambda item: (
                item["score"] is not None,
                item["score"] if item["score"] is not None else float("-inf"),
            ),
            reverse=True,
        )
        return {"recalled_memories": recalled}

    def assistant_agent(
        state: MemoryAssistantState,
        runtime: Runtime[AssistantContext],
    ) -> dict[str, Any]:
        """节点 2：将自动语义回忆注入系统上下文，调用绑定记忆工具的模型推理。"""
        memory_block = _format_recalled_context(state.get("recalled_memories", []))
        system_prompt = (
            f"{_ASSISTANT_SYSTEM_BASE}\n\n"
            f"当前身份：team={runtime.context.team_id}, user={runtime.context.user_id}\n"
            f"自动语义回忆结果：\n{memory_block}"
        )
        reply = bound_model.invoke([SystemMessage(content=system_prompt), *state["messages"]])
        return {"messages": [reply]}

    builder = StateGraph(MemoryAssistantState, context_schema=AssistantContext)
    builder.add_node("recall_memory", recall_memory)
    builder.add_node("assistant_agent", assistant_agent)
    builder.add_node("tools", ToolNode(MEMORY_TOOLS))

    builder.add_edge(START, "recall_memory")
    builder.add_edge("recall_memory", "assistant_agent")
    builder.add_conditional_edges("assistant_agent", tools_condition)
    builder.add_edge("tools", "assistant_agent")

    return builder.compile(checkpointer=checkpointer, store=store)


# endregion build-graph


# region run-demos
def run_memory_turn(
    graph: Any,
    *,
    thread_id: str,
    team_id: str,
    user_id: str,
    user_message: str,
) -> MemoryTurnReport:
    """在指定 `thread_id` 与 `(team_id, user_id)` 身份上下文下执行单轮记忆对话。"""
    cfg = {"configurable": {"thread_id": thread_id}}
    prev_snapshot = graph.get_state(cfg)
    prev_msg_count = len(prev_snapshot.values.get("messages", [])) if prev_snapshot.values else 0

    final_state: MemoryAssistantState = graph.invoke(
        {"messages": [HumanMessage(content=user_message)], "recalled_memories": []},
        config=cfg,
        context=AssistantContext(team_id=team_id, user_id=user_id),
    )
    all_messages = final_state["messages"]
    new_messages = all_messages[prev_msg_count:]

    tool_actions: list[str] = []
    for msg in new_messages:
        if isinstance(msg, ToolMessage):
            raw = str(msg.content)
            try:
                parsed = json.loads(raw)
                action = parsed.get("action")
                if action:
                    tool_actions.append(
                        f"{msg.name}:{action}({parsed.get('scope')}/{parsed.get('key')})"
                    )
                else:
                    tool_actions.append(f"{msg.name}:count={parsed.get('count', 0)}")
            except json.JSONDecodeError:
                tool_actions.append(f"{msg.name}:{raw[:60]}")

    recalled_items = [
        RecalledMemoryItem(**item) for item in final_state.get("recalled_memories", [])
    ]
    reply_text = str(all_messages[-1].content).strip()

    return MemoryTurnReport(
        thread_id=thread_id,
        team_id=team_id,
        user_id=user_id,
        user_query=user_message,
        thread_message_count=len(all_messages),
        recalled_memories=recalled_items,
        tool_actions=tool_actions,
        reply=reply_text,
    )


def run_cross_thread_demo(
    *,
    team_id: str = DEFAULT_TEAM_ID,
    user_id: str = "alice",
    tier: ModelTier = "fast",
    model: BaseChatModel | None = None,
    embeddings: Embeddings | None = None,
    settings: Settings | None = None,
    checkpoints_db_path: str | Path | None = None,
    store_db_path: str | Path | None = None,
) -> CrossThreadDemoReport:
    """运行场景 1：thread-A 学习 -> thread-B 跨线程回忆并同 Key 覆写 -> thread-C 复验。"""
    cfg = settings or get_settings()
    resolved_embeddings = embeddings or get_embeddings(settings=cfg)
    run_id = uuid.uuid4().hex[:6]
    ctx = AssistantContext(team_id=team_id, user_id=user_id)

    with (
        open_checkpointer(settings=cfg, db_path=checkpoints_db_path) as cp,
        open_store(
            settings=cfg,
            db_path=store_db_path,
            embeddings=resolved_embeddings,
            index_fields=["text"],
        ) as store,
    ):
        # 仅按确定性 key 清理演示样例条目，保证交替运行 cross-thread / isolation 均干净可复现
        for ns, key in (
            (team_standards_ns(team_id), "python_toolchain"),
            (team_standards_ns(team_id), "sql_safety"),
            (user_preferences_ns(user_id), "code_style"),
            (user_preferences_ns(user_id), "review_style"),
            (user_episodes_ns(user_id), "pool_incident"),
        ):
            store.delete(ns, key)

        graph = build_memory_assistant_graph(
            checkpointer=cp,
            store=store,
            model=model,
            tier=tier,
            settings=cfg,
        )

        turn_a = run_memory_turn(
            graph,
            thread_id=f"lc-learn-lab07-threadA-{run_id}",
            team_id=team_id,
            user_id=user_id,
            user_message=(
                "请记住两条规则：1）团队规范（key=python_toolchain, scope=team_standards）："
                "所有 Python 服务统一使用 uv 管理依赖并用 ruff 做静态检查；"
                "2）我的个人偏好（key=code_style, scope=user_preferences）："
                "代码模型示例默认使用标准 dataclass 保持零第三方依赖。"
            ),
        )

        thread_b_id = f"lc-learn-lab07-threadB-{run_id}"
        turn_b_recall = run_memory_turn(
            graph,
            thread_id=thread_b_id,
            team_id=team_id,
            user_id=user_id,
            user_message=(
                "我要新建一个 Python 订单服务并写数据模型示例，应该遵守哪些工具链和代码风格？"
            ),
        )

        turn_b_update = run_memory_turn(
            graph,
            thread_id=thread_b_id,
            team_id=team_id,
            user_id=user_id,
            user_message=(
                "更新我的个人偏好（请务必使用原 key=code_style, scope=user_preferences 覆盖更新）："
                "数据模型示例统一改用 Pydantic v2 BaseModel 强化字段校验。"
            ),
        )

        turn_c_verify = run_memory_turn(
            graph,
            thread_id=f"lc-learn-lab07-threadC-{run_id}",
            team_id=team_id,
            user_id=user_id,
            user_message="请按我最新的代码风格偏好和团队工具链规范，简述数据模型该怎么定义？",
        )

        final_standards = _list_scope_items(store, ctx, "team_standards")
        final_prefs = _list_scope_items(store, ctx, "user_preferences")

    return CrossThreadDemoReport(
        team_id=team_id,
        user_id=user_id,
        storage_backend=resolve_storage_backend(cfg),
        thread_a_learn=turn_a,
        thread_b_recall=turn_b_recall,
        thread_b_update=turn_b_update,
        thread_c_verify=turn_c_verify,
        final_team_standards=final_standards,
        final_user_preferences=final_prefs,
    )


def run_isolation_demo(
    *,
    team_id: str = DEFAULT_TEAM_ID,
    tier: ModelTier = "fast",
    model: BaseChatModel | None = None,
    embeddings: Embeddings | None = None,
    settings: Settings | None = None,
    checkpoints_db_path: str | Path | None = None,
    store_db_path: str | Path | None = None,
) -> IsolationDemoReport:
    """运行场景 2：验证同团队多用户间团队规范共享，但个人偏好与历史片段严格隔离不串台。"""
    cfg = settings or get_settings()
    resolved_embeddings = embeddings or get_embeddings(settings=cfg)
    run_id = uuid.uuid4().hex[:6]
    alice_ctx = AssistantContext(team_id=team_id, user_id="alice")

    with (
        open_checkpointer(settings=cfg, db_path=checkpoints_db_path) as cp,
        open_store(
            settings=cfg,
            db_path=store_db_path,
            embeddings=resolved_embeddings,
            index_fields=["text"],
        ) as store,
    ):
        # 预置清晰的团队规范 + Alice 私有偏好/历史复盘（先清理上轮演示残留，确保演示基线干净）
        std_ns = team_standards_ns(team_id)
        alice_pref_ns = user_preferences_ns("alice")
        alice_ep_ns = user_episodes_ns("alice")
        store.delete(alice_pref_ns, "code_style")

        store.put(
            std_ns,
            "sql_safety",
            {
                "text": "团队规范：所有 SQL 必须参数化且禁止 SELECT *，上线前须提供执行计划。",
                "scope": "team_standards",
                "key": "sql_safety",
            },
        )
        store.put(
            std_ns,
            "python_toolchain",
            {
                "text": "团队规范：所有 Python 服务统一使用 uv 管理依赖与 ruff 静态检查。",
                "scope": "team_standards",
                "key": "python_toolchain",
            },
        )
        store.put(
            alice_pref_ns,
            "review_style",
            {
                "text": "Alice 个人偏好：代码评审先给结论再给 Pydantic v2 类型安全示例。",
                "scope": "user_preferences",
                "key": "review_style",
            },
        )
        store.put(
            alice_ep_ns,
            "pool_incident",
            {
                "text": (
                    "Alice 历史排障片段：上周 checkout-api 因 orders 缺联合索引导致连接池耗尽。"
                ),
                "scope": "user_episodes",
                "key": "pool_incident",
            },
        )
        for stale in store.search(user_preferences_ns("bob"), limit=20):
            store.delete(user_preferences_ns("bob"), stale.key)
        for stale in store.search(user_episodes_ns("bob"), limit=20):
            store.delete(user_episodes_ns("bob"), stale.key)

        graph = build_memory_assistant_graph(
            checkpointer=cp,
            store=store,
            model=model,
            tier=tier,
            settings=cfg,
        )

        shared_query = "我准备给订单查询接口写 SQL 并做一次代码评审，需要注意哪些规范与个人偏好？"
        alice_turn = run_memory_turn(
            graph,
            thread_id=f"lc-learn-lab07-iso-alice-{run_id}",
            team_id=team_id,
            user_id="alice",
            user_message=shared_query,
        )
        bob_turn = run_memory_turn(
            graph,
            thread_id=f"lc-learn-lab07-iso-bob-{run_id}",
            team_id=team_id,
            user_id="bob",
            user_message=shared_query,
        )

        seeded_standards = _list_scope_items(store, alice_ctx, "team_standards")
        seeded_alice_private = [
            *_list_scope_items(store, alice_ctx, "user_preferences"),
            *_list_scope_items(store, alice_ctx, "user_episodes"),
        ]
        bob_private_leaks = [
            item
            for item in bob_turn.recalled_memories
            if item.scope != "team_standards"
            or "/user/" in item.namespace
            or f"/user/{alice_ctx.user_id}/" in item.namespace
        ]
        alice_cross_user_leaks = [
            item
            for item in alice_turn.recalled_memories
            if "/user/" in item.namespace and f"/user/{alice_ctx.user_id}/" not in item.namespace
        ]
        bob_has_team = any(item.scope == "team_standards" for item in bob_turn.recalled_memories)
        alice_has_private = any(
            item.scope in ("user_preferences", "user_episodes")
            for item in alice_turn.recalled_memories
        )

    return IsolationDemoReport(
        team_id=team_id,
        storage_backend=resolve_storage_backend(cfg),
        seeded_team_standards=seeded_standards,
        seeded_alice_private=seeded_alice_private,
        alice_turn=alice_turn,
        bob_turn=bob_turn,
        isolation_verified=(
            bob_has_team
            and alice_has_private
            and len(bob_private_leaks) == 0
            and len(alice_cross_user_leaks) == 0
        ),
    )


# endregion run-demos
