"""Lab 07 跨线程长期记忆 Store、幂等偏好更新与多用户命名空间隔离的离线/真网测试。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from lab_07_long_term_memory import (
    build_memory_assistant_graph,
    run_cross_thread_demo,
    run_isolation_demo,
    run_memory_turn,
    team_standards_ns,
    user_episodes_ns,
    user_preferences_ns,
)
from langchain_learning import (
    DeterministicEmbeddings,
    Settings,
    open_checkpointer,
    open_store,
)
from langchain_learning.testing import ScriptedToolChatModel

_REPO_ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"

_ISOLATED_ENV_VARS = (
    "DASHSCOPE_API_KEY",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "EMBEDDING_API_KEY",
    "STORAGE_BACKEND_MODE",
    "STORAGE_LOCAL_DIR",
    "POSTGRES_URI",
    "LIVE_TEST_ENABLE_STORAGE",
)


@pytest.fixture(autouse=True)
def isolated_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """隔离宿主机模型与存储环境变量（对 @pytest.mark.live 用例自动豁免）。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _ISOLATED_ENV_VARS:
        monkeypatch.delenv(key, raising=False)


def test_cross_thread_semantic_recall_and_idempotent_upsert(tmp_path: Path) -> None:
    """验证 thread-A 写入 -> thread-B 跨线程回忆 -> 同 key 覆写更新不堆积重复条目。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    embeddings = DeterministicEmbeddings(dimensions=16)
    model = ScriptedToolChatModel.from_messages(
        [
            # Turn 1 (thread-A): 写入团队规范 + alice 个人偏好（稳定 key=code_style）
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "remember_preference",
                        "args": {
                            "key": "python_toolchain",
                            "text": (
                                "团队规范：所有 Python 服务统一使用 uv 管理依赖，"
                                "并用 ruff 做静态检查。"
                            ),
                            "scope": "team_standards",
                        },
                        "id": "call_1",
                        "type": "tool_call",
                    },
                    {
                        "name": "remember_preference",
                        "args": {
                            "key": "code_style",
                            "text": "个人偏好：示例默认使用标准 dataclass 保持零第三方依赖。",
                            "scope": "user_preferences",
                        },
                        "id": "call_2",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(content="已将团队工具链规范与您的代码风格偏好写入长期记忆。"),
            # Turn 2 (thread-B 新线程): 跨线程自动语义回忆
            AIMessage(content="跨线程回忆：团队统一使用 uv+ruff，您偏好 dataclass 风格示例。"),
            # Turn 3 (thread-B): 同一逻辑 key=code_style 幂等覆写更新
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "remember_preference",
                        "args": {
                            "key": "code_style",
                            "text": "个人偏好：示例统一改用 Pydantic v2 BaseModel 强化字段校验。",
                            "scope": "user_preferences",
                        },
                        "id": "call_3",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="已按原 key 覆盖更新您的代码风格偏好为 Pydantic v2 BaseModel。"),
            # Turn 4 (thread-C 新线程): 验证更新后生效且无旧偏好冲突副本
            AIMessage(content="已按最新偏好使用 Pydantic v2 BaseModel 与 uv+ruff 规范给出示例。"),
        ]
    )

    report = run_cross_thread_demo(
        model=model,
        embeddings=embeddings,
        settings=settings,
        checkpoints_db_path=tmp_path / "cp.sqlite",
        store_db_path=tmp_path / "store.sqlite",
    )

    # 双库独立落盘
    assert (tmp_path / "cp.sqlite").exists()
    assert (tmp_path / "store.sqlite").exists()

    # Thread-B 新会话短期消息仅含本轮，但长期记忆已跨线程自动回忆
    assert report.thread_b_recall.thread_id != report.thread_a_learn.thread_id
    recalled_b_keys = {item.key for item in report.thread_b_recall.recalled_memories}
    assert "python_toolchain" in recalled_b_keys
    assert "code_style" in recalled_b_keys

    # Thread-B 覆盖更新走 updated 分支，且 user_preferences 命名空间严格只有 1 条 code_style
    assert any("updated" in act for act in report.thread_b_update.tool_actions)
    pref_items = [
        item for item in report.final_user_preferences if item.scope == "user_preferences"
    ]
    assert len(pref_items) == 1
    assert pref_items[0].key == "code_style"
    assert "Pydantic v2" in pref_items[0].text

    # Thread-C 召回的是更新后的新偏好而非旧偏好
    recalled_c_style = [
        item for item in report.thread_c_verify.recalled_memories if item.key == "code_style"
    ]
    assert len(recalled_c_style) == 1
    assert "Pydantic v2" in recalled_c_style[0].text


def test_forget_memory_removes_entry_from_subsequent_recall(tmp_path: Path) -> None:
    """验证 forget_memory 与 list_memories 基于 ToolRuntime.store 生效且删除后不再被召回。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    embeddings = DeterministicEmbeddings(dimensions=16)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "remember_preference",
                        "args": {
                            "key": "temp_flag",
                            "text": "临时偏好：本周调试日志开启 DEBUG 详细输出。",
                            "scope": "user_preferences",
                        },
                        "id": "call_save",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="已记录临时调试日志偏好。"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "forget_memory",
                        "args": {"key": "temp_flag", "scope": "user_preferences"},
                        "id": "call_del",
                        "type": "tool_call",
                    },
                    {
                        "name": "list_memories",
                        "args": {"scope": "user_preferences"},
                        "id": "call_list",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(content="已遗忘该临时调试日志偏好。"),
            AIMessage(content="当前未查到临时调试日志偏好。"),
        ]
    )

    with (
        open_checkpointer(settings=settings, db_path=tmp_path / "f_cp.sqlite") as cp,
        open_store(
            settings=settings,
            db_path=tmp_path / "f_store.sqlite",
            embeddings=embeddings,
            index_fields=["text"],
        ) as store,
    ):
        graph = build_memory_assistant_graph(checkpointer=cp, store=store, model=model)
        run_memory_turn(
            graph,
            thread_id="t-forget-1",
            team_id="platform-core",
            user_id="alice",
            user_message="记住本周调试日志开启 DEBUG",
        )
        del_turn = run_memory_turn(
            graph,
            thread_id="t-forget-2",
            team_id="platform-core",
            user_id="alice",
            user_message="请遗忘 temp_flag 临时偏好并列出当前个人偏好",
        )
        assert any("deleted" in act for act in del_turn.tool_actions)

        after_turn = run_memory_turn(
            graph,
            thread_id="t-forget-3",
            team_id="platform-core",
            user_id="alice",
            user_message="我的调试日志偏好是什么？",
        )
        assert all(item.key != "temp_flag" for item in after_turn.recalled_memories)


def test_multi_user_namespace_isolation_shares_team_standards_only(tmp_path: Path) -> None:
    """验证同团队多用户间团队规范共享，但 alice 个人偏好与排障片段对 bob 严格不可见。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    embeddings = DeterministicEmbeddings(dimensions=16)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="Alice 视图：结合团队 SQL 规范、您的 Pydantic 偏好及历史连接池复盘建议。"
            ),
            AIMessage(content="Bob 视图：仅按团队 SQL 规范与 uv 工具链规范给出标准建议。"),
        ]
    )

    report = run_isolation_demo(
        model=model,
        embeddings=embeddings,
        settings=settings,
        checkpoints_db_path=tmp_path / "iso_cp.sqlite",
        store_db_path=tmp_path / "iso_store.sqlite",
    )

    # 校验规范三层命名空间格式
    assert team_standards_ns("platform-core") == (
        "lc_learn",
        "lab07",
        "team",
        "platform-core",
        "standards",
    )
    assert user_preferences_ns("alice") == (
        "lc_learn",
        "lab07",
        "user",
        "alice",
        "preferences",
    )
    assert user_episodes_ns("alice") == (
        "lc_learn",
        "lab07",
        "user",
        "alice",
        "episodes",
    )

    # Alice 可同时召回团队规范 + 个人偏好 + 历史片段
    alice_scopes = {item.scope for item in report.alice_turn.recalled_memories}
    assert "team_standards" in alice_scopes
    assert "user_preferences" in alice_scopes
    assert "user_episodes" in alice_scopes

    # Bob 仅能召回团队规范，绝对看不到 Alice 的任何个人偏好或历史片段
    bob_scopes = {item.scope for item in report.bob_turn.recalled_memories}
    assert "team_standards" in bob_scopes
    assert "user_preferences" not in bob_scopes
    assert "user_episodes" not in bob_scopes
    assert report.isolation_verified is True


def test_bidirectional_multi_user_isolation_blocks_cross_user_private_recall(
    tmp_path: Path,
) -> None:
    """验证双方均持有私有偏好时，Alice 与 Bob 共享团队规范但互不可见彼此私有记忆。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    embeddings = DeterministicEmbeddings(dimensions=16)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(content="Alice 仅看到团队规范与自身偏好。"),
            AIMessage(content="Bob 仅看到团队规范与自身偏好。"),
        ]
    )

    with (
        open_checkpointer(settings=settings, db_path=tmp_path / "bi_cp.sqlite") as cp,
        open_store(
            settings=settings,
            db_path=tmp_path / "bi_store.sqlite",
            embeddings=embeddings,
            index_fields=["text"],
        ) as store,
    ):
        store.put(
            team_standards_ns("platform-core"),
            "shared_sql",
            {"text": "团队规范：订单查询禁止 SELECT *，必须走参数化 SQL。"},
        )
        store.put(
            user_preferences_ns("alice"),
            "alice_only_pref",
            {"text": "Alice 私有偏好：优先使用 Pydantic v2 BaseModel。"},
        )
        store.put(
            user_preferences_ns("bob"),
            "bob_only_pref",
            {"text": "Bob 私有偏好：优先使用 attrs 不可变模型并输出基准耗时。"},
        )

        graph = build_memory_assistant_graph(checkpointer=cp, store=store, model=model)
        alice_turn = run_memory_turn(
            graph,
            thread_id="bi-alice-1",
            team_id="platform-core",
            user_id="alice",
            user_message="给我订单查询 SQL 与数据模型偏好建议",
        )
        bob_turn = run_memory_turn(
            graph,
            thread_id="bi-bob-1",
            team_id="platform-core",
            user_id="bob",
            user_message="给我订单查询 SQL 与数据模型偏好建议",
        )

    alice_keys = {item.key for item in alice_turn.recalled_memories}
    bob_keys = {item.key for item in bob_turn.recalled_memories}

    assert {"shared_sql", "alice_only_pref"} <= alice_keys
    assert "bob_only_pref" not in alice_keys
    assert all("/user/bob/" not in item.namespace for item in alice_turn.recalled_memories)

    assert {"shared_sql", "bob_only_pref"} <= bob_keys
    assert "alice_only_pref" not in bob_keys
    assert all("/user/alice/" not in item.namespace for item in bob_turn.recalled_memories)


@pytest.mark.live
def test_live_dashscope_cross_thread_semantic_memory_smoke(tmp_path: Path) -> None:
    """阿里云百炼 qwen3.8-flash + text-embedding-v4 真实跨线程语义回忆冒烟测试。"""
    env_file = _REPO_ROOT_ENV if _REPO_ROOT_ENV.exists() else None
    base_settings = Settings(_env_file=env_file)
    if not base_settings.resolve_llm_api_key():
        pytest.skip("未配置 DASHSCOPE_API_KEY / LLM_API_KEY，跳过真网冒烟。")

    live_settings = base_settings.model_copy(
        update={
            "storage_backend_mode": "local",
            "storage_local_dir": tmp_path,
        }
    )
    cross_report = run_cross_thread_demo(
        tier="fast",
        settings=live_settings,
        checkpoints_db_path=tmp_path / "live_cp.sqlite",
        store_db_path=tmp_path / "live_store.sqlite",
    )
    assert len(cross_report.thread_b_recall.recalled_memories) >= 1
    assert len(cross_report.thread_c_verify.reply.strip()) >= 10
    assert len(cross_report.final_user_preferences) >= 1

    iso_report = run_isolation_demo(
        tier="fast",
        settings=live_settings,
        checkpoints_db_path=tmp_path / "live_iso_cp.sqlite",
        store_db_path=tmp_path / "live_iso_store.sqlite",
    )
    assert iso_report.isolation_verified is True
