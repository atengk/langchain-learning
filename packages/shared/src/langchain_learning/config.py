"""环境配置契约（Env Contract）与安全配置模型。

统一通过 pydantic-settings 解析 .env 配置，所有密钥与含凭据连接串强制声明为 SecretStr，
避免在异常堆栈、日志或终端实跑截图中意外暴露明文凭据。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DASHSCOPE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


# region settings-preview
class Settings(BaseSettings):
    """全仓统一只读配置模型（Env Contract）。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    # 1. 模型与推理配置
    dashscope_api_key: SecretStr | None = Field(default=None, alias="DASHSCOPE_API_KEY")
    llm_api_key: SecretStr | None = Field(default=None, alias="LLM_API_KEY")
    openai_api_key: SecretStr | None = Field(default=None, alias="OPENAI_API_KEY")
    llm_base_url: str = Field(default=DEFAULT_DASHSCOPE_BASE_URL, alias="LLM_BASE_URL")
    llm_fast_model: str = Field(default="qwen3.8-flash", alias="LLM_FAST_MODEL")
    llm_smart_model: str = Field(default="qwen4-max", alias="LLM_SMART_MODEL")
    llm_vendor_hint: Literal["auto", "dashscope", "openai_compat", "ollama"] = Field(
        default="auto",
        alias="LLM_VENDOR_HINT",
    )
    llm_timeout_seconds: float = Field(default=60.0, gt=0, alias="LLM_TIMEOUT_SECONDS")
    llm_max_retries: int = Field(default=2, ge=0, alias="LLM_MAX_RETRIES")

    # 2. 向量与重排配置
    embedding_model: str = Field(default="text-embedding-v4", alias="EMBEDDING_MODEL")
    embedding_dimensions: int = Field(default=1024, gt=0, alias="EMBEDDING_DIMENSIONS")
    embedding_chunk_size: int = Field(default=10, gt=0, alias="EMBEDDING_CHUNK_SIZE")
    embedding_base_url: str | None = Field(default=None, alias="EMBEDDING_BASE_URL")
    embedding_api_key: SecretStr | None = Field(default=None, alias="EMBEDDING_API_KEY")
    embedding_timeout_seconds: float = Field(default=30.0, gt=0, alias="EMBEDDING_TIMEOUT_SECONDS")
    rerank_provider: Literal["auto", "dashscope", "local"] = Field(
        default="auto",
        alias="RERANK_PROVIDER",
    )
    rerank_model: str = Field(default="gte-rerank-v2", alias="RERANK_MODEL")
    rerank_api_key: SecretStr | None = Field(default=None, alias="RERANK_API_KEY")
    rerank_timeout_seconds: float = Field(default=30.0, gt=0, alias="RERANK_TIMEOUT_SECONDS")

    # 3. 存储与中间件配置（留空自动回退本地零依赖后端）
    storage_backend_mode: Literal["auto", "local"] = Field(
        default="auto",
        alias="STORAGE_BACKEND_MODE",
    )
    storage_local_dir: Path = Field(default=Path(".local-data"), alias="STORAGE_LOCAL_DIR")
    postgres_uri: SecretStr | None = Field(default=None, alias="POSTGRES_URI")
    milvus_uri: str | None = Field(default=None, alias="MILVUS_URI")
    milvus_token: SecretStr | None = Field(default=None, alias="MILVUS_TOKEN")
    milvus_db_name: str = Field(default="default", alias="MILVUS_DB_NAME")
    milvus_collection_prefix: str = Field(default="lc_learn_", alias="MILVUS_COLLECTION_PREFIX")
    redis_url: SecretStr | None = Field(default=None, alias="REDIS_URL")
    redis_key_prefix: str = Field(default="lc_learn:", alias="REDIS_KEY_PREFIX")

    # 4. 可观测性配置（默认全关，避免静默外泄执行链路）
    langsmith_tracing: bool = Field(default=False, alias="LANGSMITH_TRACING")
    langsmith_api_key: SecretStr | None = Field(default=None, alias="LANGSMITH_API_KEY")
    langsmith_project: str = Field(default="langchain-learning", alias="LANGSMITH_PROJECT")
    phoenix_collector_endpoint: str | None = Field(
        default=None,
        alias="PHOENIX_COLLECTOR_ENDPOINT",
    )
    langfuse_base_url: str | None = Field(default=None, alias="LANGFUSE_BASE_URL")
    langfuse_public_key: SecretStr | None = Field(default=None, alias="LANGFUSE_PUBLIC_KEY")
    langfuse_secret_key: SecretStr | None = Field(default=None, alias="LANGFUSE_SECRET_KEY")

    # 5. 测试与安全脱敏配置
    live_test_enable_storage: bool = Field(default=False, alias="LIVE_TEST_ENABLE_STORAGE")
    redact_extra_secrets: SecretStr | None = Field(default=None, alias="REDACT_EXTRA_SECRETS")

    def resolve_llm_api_key(self) -> str | None:
        """按优先级解析对话模型鉴权密钥（LLM_API_KEY > DASHSCOPE_API_KEY > OPENAI_API_KEY）。"""
        for candidate in (self.llm_api_key, self.dashscope_api_key, self.openai_api_key):
            if candidate is not None:
                value = candidate.get_secret_value().strip()
                if value:
                    return value
        return None

    def resolve_vendor(self) -> Literal["dashscope", "openai_compat", "ollama"]:
        """推导当前对话端点厂商类型，用于隔离厂商专有扩展参数。"""
        if self.llm_vendor_hint != "auto":
            return self.llm_vendor_hint
        lower_url = self.llm_base_url.lower()
        if "dashscope" in lower_url:
            return "dashscope"
        if "11434" in lower_url or "ollama" in lower_url:
            return "ollama"
        return "openai_compat"

    def resolve_rerank_backend(self) -> Literal["dashscope", "local"]:
        """结合显式配置与密钥存在性推导重排后端。"""
        if self.rerank_provider == "local":
            return "local"
        has_key = any(
            secret is not None and bool(secret.get_secret_value().strip())
            for secret in (self.rerank_api_key, self.dashscope_api_key)
        )
        if self.rerank_provider == "dashscope":
            if not has_key:
                raise ValueError(
                    "已显式指定 RERANK_PROVIDER=dashscope，"
                    "但未配置 RERANK_API_KEY 或 DASHSCOPE_API_KEY。"
                )
            return "dashscope"
        return "dashscope" if has_key else "local"

    def collect_secret_values(self) -> list[str]:
        """收集当前配置中所有非空敏感值，供脱敏滤镜在日志与截图渲染前统一屏蔽。"""
        secrets: list[str] = []
        secret_fields = (
            self.dashscope_api_key,
            self.llm_api_key,
            self.openai_api_key,
            self.embedding_api_key,
            self.rerank_api_key,
            self.postgres_uri,
            self.milvus_token,
            self.redis_url,
            self.langsmith_api_key,
            self.langfuse_public_key,
            self.langfuse_secret_key,
        )
        for field in secret_fields:
            if field is not None:
                raw = field.get_secret_value().strip()
                if raw:
                    secrets.append(raw)
        if self.milvus_token is not None:
            raw_token = self.milvus_token.get_secret_value().strip()
            if ":" in raw_token:
                _, password_part = raw_token.split(":", 1)
                if password_part.strip():
                    secrets.append(password_part.strip())
        if self.redact_extra_secrets is not None:
            for item in self.redact_extra_secrets.get_secret_value().split(","):
                cleaned = item.strip()
                if cleaned:
                    secrets.append(cleaned)
        return secrets

    def has_phoenix_observability(self) -> bool:
        """判断是否已配置非空 Arize Phoenix OTLP 采集端点。"""
        return bool(self.phoenix_collector_endpoint and self.phoenix_collector_endpoint.strip())

    def has_langfuse_observability(self) -> bool:
        """判断是否已完整配置自托管 Langfuse 的地址与双密钥。"""
        return (
            bool(self.langfuse_base_url and self.langfuse_base_url.strip())
            and self.langfuse_public_key is not None
            and bool(self.langfuse_public_key.get_secret_value().strip())
            and self.langfuse_secret_key is not None
            and bool(self.langfuse_secret_key.get_secret_value().strip())
        )

    def safe_summary(self) -> dict[str, str]:
        """输出严格脱敏的环境诊断摘要，严禁包含任何明文凭据或私有主机地址。"""
        use_external = self.storage_backend_mode == "auto"
        has_postgres = self.postgres_uri is not None and bool(
            self.postgres_uri.get_secret_value().strip()
        )
        has_milvus = bool(self.milvus_uri and self.milvus_uri.strip())
        has_redis = self.redis_url is not None and bool(self.redis_url.get_secret_value().strip())
        return {
            "llm_vendor": self.resolve_vendor(),
            "llm_fast_model": self.llm_fast_model,
            "llm_smart_model": self.llm_smart_model,
            "llm_api_key": "configured" if self.resolve_llm_api_key() else "missing",
            "embedding_model": f"{self.embedding_model} ({self.embedding_dimensions}d)",
            "rerank_backend": (
                f"dashscope:{self.rerank_model}"
                if self.resolve_rerank_backend() == "dashscope"
                else "local-lexical-fallback"
            ),
            "checkpointer_store": (
                "external-postgres"
                if use_external and has_postgres
                else f"local-sqlite ({self.storage_local_dir.as_posix()})"
            ),
            "vector_store": (
                "external-milvus"
                if use_external and has_milvus
                else f"local-milvus-lite ({self.storage_local_dir.as_posix()})"
            ),
            "cache_backend": "external-redis" if use_external and has_redis else "local-memory",
            "langsmith_tracing": "enabled" if self.langsmith_tracing else "disabled",
            "phoenix_observability": (
                "configured" if self.has_phoenix_observability() else "disabled"
            ),
            "langfuse_observability": (
                "configured" if self.has_langfuse_observability() else "disabled"
            ),
        }


def get_settings() -> Settings:
    """每次调用构造全新的无状态配置快照，避免隐式全局可变状态。"""
    return Settings()


# endregion settings-preview
