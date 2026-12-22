"""公共底座包环境配置契约与脱敏滤镜离线单元测试。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import pytest

from langchain_learning.config import Settings
from langchain_learning.redaction import REDACTED_SECRET, SecretRedactor, redact_text

_SENSITIVE_ENV_VARS = (
    "DASHSCOPE_API_KEY",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "LLM_BASE_URL",
    "LLM_FAST_MODEL",
    "LLM_SMART_MODEL",
    "LLM_VENDOR_HINT",
    "EMBEDDING_MODEL",
    "EMBEDDING_BASE_URL",
    "EMBEDDING_API_KEY",
    "RERANK_PROVIDER",
    "RERANK_MODEL",
    "RERANK_API_KEY",
    "STORAGE_BACKEND_MODE",
    "POSTGRES_URI",
    "MILVUS_URI",
    "MILVUS_TOKEN",
    "REDIS_URL",
    "LANGSMITH_TRACING",
    "LANGSMITH_API_KEY",
    "PHOENIX_COLLECTOR_ENDPOINT",
    "LANGFUSE_BASE_URL",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "REDACT_EXTRA_SECRETS",
)


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离宿主机环境变量，确保离线单测在任何机器与 CI 中结果 100% 确定一致。"""
    for key in _SENSITIVE_ENV_VARS:
        monkeypatch.delenv(key, raising=False)


def test_default_settings_use_local_zero_barrier_fallbacks() -> None:
    """验证未配置外部中间件与密钥时默认回退本地零依赖方案。"""
    settings = Settings(_env_file=None)
    summary = settings.safe_summary()

    assert settings.resolve_vendor() == "dashscope"
    assert settings.resolve_rerank_backend() == "local"
    assert summary["llm_api_key"] == "missing"
    assert summary["checkpointer_store"].startswith("local-sqlite")
    assert summary["vector_store"].startswith("local-milvus-lite")
    assert summary["cache_backend"] == "local-memory"
    assert summary["langsmith_tracing"] == "disabled"
    assert summary["phoenix_observability"] == "disabled"
    assert summary["langfuse_observability"] == "disabled"


def test_safe_summary_reports_redacted_observability_status_only() -> None:
    """验证 lc-doctor 观测状态位仅输出 configured/disabled，绝不泄露端点或密钥明文。"""
    configured = Settings(
        _env_file=None,
        PHOENIX_COLLECTOR_ENDPOINT="http://203.0.113.15:6006/v1/traces",
        LANGFUSE_BASE_URL="http://203.0.113.15:3000",
        LANGFUSE_PUBLIC_KEY="mock-lf-pub-key-1234",
        LANGFUSE_SECRET_KEY="mock-lf-sec-key-5678",
    )
    summary = configured.safe_summary()
    assert summary["phoenix_observability"] == "configured"
    assert summary["langfuse_observability"] == "configured"
    joined = " ".join(summary.values())
    assert "203.0.113.15" not in joined
    assert "mock-lf-pub-key-1234" not in joined
    assert "mock-lf-sec-key-5678" not in joined

    # 仅填写部分 Langfuse 参数或空白字符串时，状态位必须保持 disabled
    partial = Settings(
        _env_file=None,
        PHOENIX_COLLECTOR_ENDPOINT="   ",
        LANGFUSE_BASE_URL="http://127.0.0.1:3000",
        LANGFUSE_PUBLIC_KEY="   ",
        REDIS_URL="   ",
        POSTGRES_URI="",
    )
    partial_summary = partial.safe_summary()
    assert partial_summary["phoenix_observability"] == "disabled"
    assert partial_summary["langfuse_observability"] == "disabled"
    assert partial_summary["cache_backend"] == "local-memory"
    assert partial_summary["checkpointer_store"].startswith("local-sqlite")


def test_dashscope_key_enables_llm_and_rerank() -> None:
    """验证仅填写 DASHSCOPE_API_KEY 即可同时激活对话与重排后端。"""
    settings = Settings(_env_file=None, DASHSCOPE_API_KEY="mock-dashscope-token")

    assert settings.resolve_llm_api_key() == "mock-dashscope-token"
    assert settings.resolve_rerank_backend() == "dashscope"


def test_explicit_dashscope_rerank_without_key_fails_fast() -> None:
    """验证显式指定 dashscope 重排但缺失密钥时遵循 Fail-Fast。"""
    settings = Settings(_env_file=None, RERANK_PROVIDER="dashscope")

    with pytest.raises(ValueError, match="RERANK_PROVIDER=dashscope"):
        settings.resolve_rerank_backend()


def test_local_storage_mode_overrides_external_uris() -> None:
    """验证 STORAGE_BACKEND_MODE=local 时忽略外部中间件地址强制本地运行。"""
    settings = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="local",
        POSTGRES_URI="postgresql://user:mock-pass@10.0.0.12:5432/demo",
        MILVUS_URI="http://10.0.0.12:19530",
        REDIS_URL="redis://:mock-pass@10.0.0.12:6379/0",
    )
    summary = settings.safe_summary()

    assert summary["checkpointer_store"].startswith("local-sqlite")
    assert summary["vector_store"].startswith("local-milvus-lite")
    assert summary["cache_backend"] == "local-memory"


def test_redactor_masks_secrets_uris_keys_and_non_loopback_ips() -> None:
    """验证脱敏滤镜屏蔽明文密钥、带认证连接串与外部 IP，同时保留回环地址。"""
    settings = Settings(
        _env_file=None,
        DASHSCOPE_API_KEY="mock-secret-value-9999",
        REDACT_EXTRA_SECRETS="corp-internal-host.example,custom-token-abcd",
    )
    fake_openai_key = "sk-" + "mock" * 5
    raw = (
        "key=mock-secret-value-9999 "
        "pg=postgresql://admin:pass123@203.0.113.8:5432/app "
        f"openai={fake_openai_key} "
        "local=http://127.0.0.1:2024 "
        "remote=203.0.113.9 "
        "host=corp-internal-host.example"
    )
    cleaned = redact_text(raw, settings=settings)

    assert "mock-secret-value-9999" not in cleaned
    assert "pass123" not in cleaned
    assert fake_openai_key not in cleaned
    assert "203.0.113.8" not in cleaned
    assert "203.0.113.9" not in cleaned
    assert "corp-internal-host.example" not in cleaned
    assert "127.0.0.1:2024" in cleaned
    assert REDACTED_SECRET in cleaned


def test_redactor_handles_empty_text() -> None:
    """验证空字符串输入不会抛出异常。"""
    assert SecretRedactor().redact("") == ""
