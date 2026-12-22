"""Lab 07 基于 LangGraph 1.3 ToolRuntime.store 的零闭包长期记忆管理工具集。

严禁通过闭包硬绑外部 Store 实例；全部工具在执行期直接读取 `runtime.store` 与
`runtime.context`，天然遵循多租户命名空间边界与幂等 Upsert 防记忆腐化规范。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from langchain_core.tools import tool
from langgraph.prebuilt import ToolRuntime
from langgraph.store.base import BaseStore

from lab_07_long_term_memory.schemas import (
    ALL_MEMORY_SCOPES,
    AssistantContext,
    MemoryScope,
    resolve_scope_namespace,
)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9_]+")


def _normalize_memory_key(raw_key: str) -> str:
    """将逻辑记忆键规整为小写下划线标识，防止同一概念因大小写/空格差异产生重复副本。"""
    normalized = _SLUG_CLEAN_RE.sub("_", raw_key.strip().lower()).strip("_")
    if not normalized:
        raise ValueError("记忆 key 不能为空或全为非法符号。")
    return normalized


def _require_store(
    runtime: ToolRuntime[AssistantContext, Any] | None,
    operation: str,
) -> tuple[BaseStore, AssistantContext]:
    """校验图运行时已挂载 Memory Store 并返回强类型 `(store, context)`。"""
    if runtime is None or runtime.store is None:
        raise RuntimeError(f"当前图未挂载长期记忆存储（Memory Store），无法{operation}长期记忆。")
    return runtime.store, runtime.context


# region memory-tools
@tool
def remember_preference(
    key: str,
    text: str,
    scope: MemoryScope = "user_preferences",
    runtime: ToolRuntime[AssistantContext, Any] = None,  # type: ignore[assignment]
) -> str:
    """按稳定逻辑 key 幂等写入或覆盖更新一条长期记忆（团队规范 / 个人偏好 / 历史片段）。

    Args:
        key: 稳定逻辑键名（如 `python_toolchain`、`code_style`、`sql_safety`），
            对同一 key 再次写入会直接覆盖更新旧条目而非堆积自相矛盾的重复记录。
        text: 需要持久沉淀并参与语义检索的完整中文说明。
        scope: 目标命名空间作用域，可选 `team_standards`、`user_preferences`、`user_episodes`。
    """
    store, ctx = _require_store(runtime, "写入")
    norm_key = _normalize_memory_key(key)
    namespace = resolve_scope_namespace(ctx, scope)
    existing = store.get(namespace, norm_key)
    action = "updated" if existing is not None else "created"

    store.put(
        namespace,
        norm_key,
        {
            "text": text.strip(),
            "scope": scope,
            "key": norm_key,
            "updated_by": ctx.user_id,
        },
    )
    return json.dumps(
        {
            "action": action,
            "scope": scope,
            "namespace": "/".join(namespace),
            "key": norm_key,
            "text": text.strip(),
        },
        ensure_ascii=False,
    )


@tool
def forget_memory(
    key: str,
    scope: MemoryScope = "user_preferences",
    runtime: ToolRuntime[AssistantContext, Any] = None,  # type: ignore[assignment]
) -> str:
    """按稳定逻辑 key 从指定命名空间删除一条过时长期记忆。

    Args:
        key: 待删除条目的稳定逻辑键名。
        scope: 所属命名空间作用域，默认 `user_preferences`。
    """
    store, ctx = _require_store(runtime, "删除")
    norm_key = _normalize_memory_key(key)
    namespace = resolve_scope_namespace(ctx, scope)
    existing = store.get(namespace, norm_key)
    if existing is None:
        return json.dumps(
            {
                "action": "not_found",
                "scope": scope,
                "key": norm_key,
            },
            ensure_ascii=False,
        )

    store.delete(namespace, norm_key)
    return json.dumps(
        {
            "action": "deleted",
            "scope": scope,
            "namespace": "/".join(namespace),
            "key": norm_key,
        },
        ensure_ascii=False,
    )


@tool
def list_memories(
    scope: Literal["all", "team_standards", "user_preferences", "user_episodes"] = "all",
    runtime: ToolRuntime[AssistantContext, Any] = None,  # type: ignore[assignment]
) -> str:
    """列举当前身份上下文可见命名空间下的长期记忆条目（自动隔离其他用户的私有记忆）。"""
    store, ctx = _require_store(runtime, "列举")
    target_scopes: tuple[MemoryScope, ...] = ALL_MEMORY_SCOPES if scope == "all" else (scope,)
    items: list[dict[str, str]] = []
    for target_scope in target_scopes:
        ns = resolve_scope_namespace(ctx, target_scope)
        for found in store.search(ns, limit=20):
            items.append(
                {
                    "scope": target_scope,
                    "namespace": "/".join(ns),
                    "key": found.key,
                    "text": str(found.value.get("text", "")),
                }
            )
    return json.dumps({"count": len(items), "items": items}, ensure_ascii=False)


MEMORY_TOOLS = [remember_preference, forget_memory, list_memories]


# endregion memory-tools
