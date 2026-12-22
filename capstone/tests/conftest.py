"""OpsPilot 测试共享夹具：隔离宿主机环境变量与敏感配置。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from pathlib import Path

import pytest

from langchain_learning import Settings

_ISOLATED_ENV_KEYS: tuple[str, ...] = (
    "DASHSCOPE_API_KEY",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "EMBEDDING_API_KEY",
    "RERANK_API_KEY",
    "POSTGRES_URI",
    "MILVUS_URI",
    "MILVUS_TOKEN",
    "REDIS_URL",
    "PHOENIX_COLLECTOR_ENDPOINT",
    "LANGFUSE_BASE_URL",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
)


@pytest.fixture
def isolated_local_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    """隔离宿主机真实环境变量并构造指向 tmp_path 的纯本地 Settings。"""
    for env_key in _ISOLATED_ENV_KEYS:
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setenv("STORAGE_BACKEND_MODE", "local")
    monkeypatch.setenv("STORAGE_LOCAL_DIR", str(tmp_path / "local-data"))
    monkeypatch.setenv("MILVUS_COLLECTION_PREFIX", "lc_test_")
    monkeypatch.setenv("REDIS_KEY_PREFIX", "lc_test:")
    return Settings(_env_file=None)
