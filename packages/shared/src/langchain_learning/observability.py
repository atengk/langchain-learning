"""双隔离观测上下文（Observability Context）：Arize Phoenix（OpenInference）与 Langfuse v5。

遵循 ADR-0001 与 ADR-0004 契约：
- 全空环境变量默认保持零外发静默状态，绝不向任何云平台静默上报执行链路；
- Phoenix 采集统一采用轻量 OTLP HTTP/Protobuf（`/v1/traces`），自动补齐基础地址后缀并明确拒绝
  `:4317` gRPC 端口；
- 为 OpenInference 与 Langfuse v5 分别维护彼此独立的 `TracerProvider`，杜绝跨后端重复上报与
  全局测试污染；双后端分别挂载基于 `redact_text` 的属性与事件脱敏，并支持局域网代理绕过；
- 退出上下文时按序执行 `force_flush()`、`shutdown()`、卸载 `LangChainInstrumentor` 并清理
  `LangfuseResourceManager` 实例缓存，确保同进程多次启停零丢 Span。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import base64
import ipaddress
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, suppress
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import langfuse
import requests
from langfuse import Langfuse
from langfuse._client.resource_manager import LangfuseResourceManager
from langfuse.langchain import CallbackHandler as LangfuseCallbackHandler
from langfuse.types import MaskOtelSpansParams, MaskOtelSpansResult, OtelSpanPatch
from openinference.instrumentation.langchain import LangChainInstrumentor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, ConfigDict, SecretStr

from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import SecretRedactor, redact_text

OTLP_HTTP_TRACES_PATH = "/v1/traces"
DEFAULT_OBSERVABILITY_TIMEOUT_SECONDS = 10.0


# region observability-config
class ObservabilityConfig(BaseModel):
    """脱敏规范化后的观测后端配置快照。"""

    model_config = ConfigDict(frozen=True)

    phoenix_enabled: bool = False
    phoenix_endpoint: str | None = None
    phoenix_bypass_proxy: bool = False
    langfuse_enabled: bool = False
    langfuse_base_url: str | None = None
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_bypass_proxy: bool = False


def _is_local_or_private_host(url: str) -> bool:
    """判断 URL 主机是否属于本机回环、局域网私网或 `.local` 内网地址。"""
    hostname = (urlsplit(url).hostname or "").strip().lower()
    if not hostname:
        return False
    if hostname in {"localhost", "host.docker.internal"} or hostname.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def _normalize_phoenix_endpoint(raw_endpoint: str, *, settings: Settings) -> str:
    """规范化 Phoenix OTLP HTTP 采集端点并拒绝 `:4317` gRPC 误配置。"""
    cleaned = raw_endpoint.strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        safe_raw = redact_text(cleaned, settings=settings)
        raise ValueError(
            f"PHOENIX_COLLECTOR_ENDPOINT 配置非法：{safe_raw!r}，"
            "必须为包含主机名的 http:// 或 https:// OTLP HTTP 地址"
            "（例如 http://127.0.0.1:6006/v1/traces）。"
        )
    if parsed.port == 4317:
        raise ValueError(
            "PHOENIX_COLLECTOR_ENDPOINT 不支持 gRPC 端口 :4317，"
            "请改用 OTLP HTTP 端点（例如 http://127.0.0.1:6006/v1/traces，"
            "或仅填基础地址 http://127.0.0.1:6006 由框架自动补齐 /v1/traces）。"
        )

    path = parsed.path.rstrip("/")
    if not path:
        normalized_path = OTLP_HTTP_TRACES_PATH
    elif path.endswith(OTLP_HTTP_TRACES_PATH):
        normalized_path = path
    else:
        normalized_path = f"{path}{OTLP_HTTP_TRACES_PATH}"

    return urlunsplit((parsed.scheme, parsed.netloc, normalized_path, parsed.query, ""))


def _normalize_langfuse_base_url(raw_url: str, *, settings: Settings) -> str:
    """校验并规范化自托管 Langfuse HTTP 基础地址。"""
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        safe_raw = redact_text(cleaned, settings=settings)
        raise ValueError(
            f"LANGFUSE_BASE_URL 配置非法：{safe_raw!r}，必须为 http:// 或 https:// 地址。"
        )
    return cleaned


def resolve_observability_config(
    settings: Settings | None = None,
    *,
    bypass_proxy: bool | None = None,
) -> ObservabilityConfig:
    """按环境配置契约解析并规范化 Phoenix 与 Langfuse 观测配置。

    Args:
        settings: 可选只读环境配置快照；缺省时读取当前环境配置。
        bypass_proxy: 可选强制覆盖是否绕过系统代理；缺省时自动对本机回环与局域网私网地址启用绕过。

    Returns:
        规范化后的 `ObservabilityConfig`（密钥字段保持 `SecretStr` 脱敏）。
    """
    cfg = settings or get_settings()

    phoenix_endpoint: str | None = None
    phoenix_enabled = False
    phoenix_bypass = False
    if cfg.has_phoenix_observability():
        assert cfg.phoenix_collector_endpoint is not None
        phoenix_endpoint = _normalize_phoenix_endpoint(
            cfg.phoenix_collector_endpoint,
            settings=cfg,
        )
        phoenix_enabled = True
        phoenix_bypass = (
            _is_local_or_private_host(phoenix_endpoint)
            if bypass_proxy is None
            else bool(bypass_proxy)
        )

    langfuse_base_url: str | None = None
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_enabled = False
    langfuse_bypass = False
    if cfg.has_langfuse_observability():
        assert cfg.langfuse_base_url is not None
        assert cfg.langfuse_public_key is not None
        assert cfg.langfuse_secret_key is not None
        langfuse_base_url = _normalize_langfuse_base_url(cfg.langfuse_base_url, settings=cfg)
        langfuse_public_key = SecretStr(cfg.langfuse_public_key.get_secret_value().strip())
        langfuse_secret_key = SecretStr(cfg.langfuse_secret_key.get_secret_value().strip())
        langfuse_enabled = True
        langfuse_bypass = (
            _is_local_or_private_host(langfuse_base_url)
            if bypass_proxy is None
            else bool(bypass_proxy)
        )

    return ObservabilityConfig(
        phoenix_enabled=phoenix_enabled,
        phoenix_endpoint=phoenix_endpoint,
        phoenix_bypass_proxy=phoenix_bypass,
        langfuse_enabled=langfuse_enabled,
        langfuse_base_url=langfuse_base_url,
        langfuse_public_key=langfuse_public_key,
        langfuse_secret_key=langfuse_secret_key,
        langfuse_bypass_proxy=langfuse_bypass,
    )


# endregion observability-config


def _redact_attribute_value(value: Any, redactor: SecretRedactor) -> Any:
    """对 OTel Span 字符串或字符串序列属性执行脱敏替换。"""
    if isinstance(value, str):
        return redactor.redact(value)
    if isinstance(value, (tuple, list)):
        return tuple(redactor.redact(item) if isinstance(item, str) else item for item in value)
    return value


def _redact_nested_payload(data: Any, redactor: SecretRedactor) -> Any:
    """对 Langfuse SDK 传入的嵌套输入/输出载荷执行递归脱敏。"""
    if isinstance(data, str):
        return redactor.redact(data)
    if isinstance(data, dict):
        return {k: _redact_nested_payload(v, redactor) for k, v in data.items()}
    if isinstance(data, list):
        return [_redact_nested_payload(item, redactor) for item in data]
    if isinstance(data, tuple):
        return tuple(_redact_nested_payload(item, redactor) for item in data)
    return data


def _clone_redacted_span(span: ReadableSpan, redactor: SecretRedactor) -> ReadableSpan:
    """浅克隆 OTel `ReadableSpan` 并对其属性及事件属性完成脱敏清洗。"""
    raw_attrs = span.attributes or {}
    clean_attrs = {k: _redact_attribute_value(v, redactor) for k, v in raw_attrs.items()}
    clean_events = tuple(
        Event(
            name=evt.name,
            attributes={
                ek: _redact_attribute_value(ev, redactor)
                for ek, ev in (evt.attributes or {}).items()
            },
            timestamp=evt.timestamp,
        )
        for evt in span.events
    )
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=clean_attrs,
        events=clean_events,
        links=span.links,
        kind=span.kind,
        instrumentation_info=getattr(span, "_instrumentation_info", None),
        status=span.status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class _RedactingSpanExporter(SpanExporter):
    """在导出前对 Span 属性与事件（含异常消息）执行强制脱敏的包装导出器。"""

    def __init__(self, inner: SpanExporter, redactor: SecretRedactor) -> None:
        self._inner = inner
        self._redactor = redactor

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        redacted = [_clone_redacted_span(span, self._redactor) for span in spans]
        return self._inner.export(redacted)

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


class _TeeSpanExporter(SpanExporter):
    """将同一批次 Span 同时分派至多个底层导出器（例如内存断言 + 远端 OTLP）。"""

    def __init__(self, exporters: Sequence[SpanExporter]) -> None:
        self._exporters = tuple(exporters)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        overall = SpanExportResult.SUCCESS
        for exporter in self._exporters:
            result = exporter.export(spans)
            if result != SpanExportResult.SUCCESS:
                overall = result
        return overall

    def shutdown(self) -> None:
        for exporter in self._exporters:
            with suppress(Exception):
                exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        ok = True
        for exporter in self._exporters:
            if not exporter.force_flush(timeout_millis):
                ok = False
        return ok


def _build_langfuse_otel_masker(redactor: SecretRedactor):
    """构造供 Langfuse v5 `mask_otel_spans` 使用的全属性脱敏钩子。"""

    def _mask_otel_spans(*, params: MaskOtelSpansParams) -> MaskOtelSpansResult:
        patches: dict[Any, OtelSpanPatch] = {}
        for identifier, span in params.spans.items():
            updates: dict[str, Any] = {}
            for key, value in span.attributes.items():
                cleaned = _redact_attribute_value(value, redactor)
                if cleaned != value:
                    updates[key] = cleaned
            if updates:
                patches[identifier] = OtelSpanPatch(set_attributes=updates)
        return MaskOtelSpansResult(span_patches=patches)

    return _mask_otel_spans


def _build_langfuse_otlp_exporter(
    *,
    base_url: str,
    public_key: str,
    secret_key: str,
    timeout_seconds: float,
    session: requests.Session,
) -> OTLPSpanExporter:
    """构造带自定义 requests.Session（可绕过代理）的 Langfuse OTLP HTTP 导出器。"""
    basic_auth = "Basic " + base64.b64encode(f"{public_key}:{secret_key}".encode()).decode("ascii")
    headers = {
        "Authorization": basic_auth,
        "x-langfuse-sdk-name": "python",
        "x-langfuse-sdk-version": getattr(langfuse, "__version__", "5.0.0"),
        "x-langfuse-public-key": public_key,
        "x-langfuse-ingestion-version": "4",
    }
    endpoint = f"{base_url.rstrip('/')}/api/public/otel/v1/traces"
    return OTLPSpanExporter(
        endpoint=endpoint,
        headers=headers,
        timeout=timeout_seconds,
        session=session,
    )


def _safe_call(fn: Any, *args: Any, **kwargs: Any) -> None:
    with suppress(Exception):
        fn(*args, **kwargs)


def _setup_openinference_backend(
    stack: ExitStack,
    *,
    obs_cfg: ObservabilityConfig,
    redactor: SecretRedactor,
    service_name: str,
    capture_in_memory: bool,
    use_phoenix_remote: bool,
    timeout_seconds: float,
) -> tuple[TracerProvider, InMemorySpanExporter | None]:
    """初始化独立 OpenInference `TracerProvider` 并向 `ExitStack` 注册冲刷与卸载清理。"""
    oi_provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    oi_memory_exporter: InMemorySpanExporter | None = None

    if capture_in_memory:
        oi_memory_exporter = InMemorySpanExporter()
        oi_provider.add_span_processor(
            SimpleSpanProcessor(_RedactingSpanExporter(oi_memory_exporter, redactor))
        )

    if use_phoenix_remote and obs_cfg.phoenix_endpoint is not None:
        phoenix_session = requests.Session()
        phoenix_session.trust_env = not obs_cfg.phoenix_bypass_proxy
        stack.callback(_safe_call, phoenix_session.close)
        phoenix_exporter = OTLPSpanExporter(
            endpoint=obs_cfg.phoenix_endpoint,
            timeout=timeout_seconds,
            session=phoenix_session,
        )
        oi_provider.add_span_processor(
            BatchSpanProcessor(_RedactingSpanExporter(phoenix_exporter, redactor))
        )

    # 先注册 provider 冲刷与关闭，再注册 uninstrument，确保退出按 LIFO 先卸载再冲刷关闭
    stack.callback(_safe_call, oi_provider.shutdown)
    stack.callback(_safe_call, oi_provider.force_flush)

    instrumentor = LangChainInstrumentor()
    if instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.uninstrument()
    instrumentor.instrument(tracer_provider=oi_provider)
    stack.callback(_safe_call, instrumentor.uninstrument)

    return oi_provider, oi_memory_exporter


def _evict_langfuse_resource_cache(public_key: str, resource_manager: Any) -> None:
    """清理 `LangfuseResourceManager` 实例缓存，防止同进程二次上下文复用已关闭实例丢 Span。"""
    with LangfuseResourceManager._lock:
        cached = LangfuseResourceManager._instances.get(public_key)
        if cached is not None and (resource_manager is None or cached is resource_manager):
            LangfuseResourceManager._instances.pop(public_key, None)


def _setup_langfuse_backend(
    stack: ExitStack,
    *,
    obs_cfg: ObservabilityConfig,
    redactor: SecretRedactor,
    service_name: str,
    capture_in_memory: bool,
    use_langfuse_remote: bool,
    timeout_seconds: float,
) -> tuple[TracerProvider, Langfuse, str, InMemorySpanExporter | None]:
    """初始化独立 Langfuse v5 `TracerProvider` 与客户端，并向 `ExitStack` 注册完整清理。"""
    lf_provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    lf_public_key = (
        obs_cfg.langfuse_public_key.get_secret_value()
        if obs_cfg.langfuse_public_key is not None
        else f"offline-lf-pk-{uuid.uuid4().hex[:12]}"
    )
    lf_secret_key = (
        obs_cfg.langfuse_secret_key.get_secret_value()
        if obs_cfg.langfuse_secret_key is not None
        else f"offline-lf-sk-{uuid.uuid4().hex[:12]}"
    )
    lf_base_url = obs_cfg.langfuse_base_url or "http://127.0.0.1:3000"
    lf_bypass = obs_cfg.langfuse_bypass_proxy if use_langfuse_remote else True

    lf_memory_exporter: InMemorySpanExporter | None = None
    lf_exporters: list[SpanExporter] = []
    if capture_in_memory:
        lf_memory_exporter = InMemorySpanExporter()
        lf_exporters.append(lf_memory_exporter)
    if use_langfuse_remote:
        lf_otlp_session = requests.Session()
        lf_otlp_session.trust_env = not lf_bypass
        stack.callback(_safe_call, lf_otlp_session.close)
        lf_exporters.append(
            _build_langfuse_otlp_exporter(
                base_url=lf_base_url,
                public_key=lf_public_key,
                secret_key=lf_secret_key,
                timeout_seconds=timeout_seconds,
                session=lf_otlp_session,
            )
        )

    raw_exporter: SpanExporter = (
        lf_exporters[0] if len(lf_exporters) == 1 else _TeeSpanExporter(lf_exporters)
    )
    # 叠加 _RedactingSpanExporter 确保 span.events（如异常栈）同样受脱敏保护
    lf_span_exporter = _RedactingSpanExporter(raw_exporter, redactor)

    lf_httpx_client = httpx.Client(trust_env=not lf_bypass, timeout=timeout_seconds)
    stack.callback(_safe_call, lf_httpx_client.close)

    lf_client = Langfuse(
        public_key=lf_public_key,
        secret_key=lf_secret_key,
        base_url=lf_base_url,
        timeout=max(1, int(timeout_seconds)),
        httpx_client=lf_httpx_client,
        tracer_provider=lf_provider,
        span_exporter=lf_span_exporter,
        mask=lambda *, data: _redact_nested_payload(data, redactor),
        mask_otel_spans=_build_langfuse_otel_masker(redactor),
        flush_at=1 if capture_in_memory else None,
    )
    lf_resource_manager = getattr(lf_client, "_resources", None)

    # 退出按 LIFO 顺序清理：
    # 先 client.flush/shutdown -> provider 冲刷关闭 -> 清理实例缓存 -> 关闭 HTTP 客户端
    stack.callback(_evict_langfuse_resource_cache, lf_public_key, lf_resource_manager)
    stack.callback(_safe_call, lf_provider.shutdown)
    stack.callback(_safe_call, lf_provider.force_flush)
    stack.callback(_safe_call, lf_client.shutdown)
    stack.callback(_safe_call, lf_client.flush)

    return lf_provider, lf_client, lf_public_key, lf_memory_exporter


# region observability-context
class ObservabilitySession:
    """当前上下文激活的双隔离观测会话句柄。"""

    def __init__(
        self,
        *,
        config: ObservabilityConfig,
        capture_in_memory: bool,
        openinference_provider: TracerProvider | None = None,
        langfuse_provider: TracerProvider | None = None,
        langfuse_client: Langfuse | None = None,
        langfuse_public_key: str | None = None,
        openinference_memory_exporter: InMemorySpanExporter | None = None,
        langfuse_memory_exporter: InMemorySpanExporter | None = None,
    ) -> None:
        self.config = config
        self.capture_in_memory = capture_in_memory
        self.openinference_provider = openinference_provider
        self.langfuse_provider = langfuse_provider
        self.langfuse_client = langfuse_client
        self._langfuse_public_key = langfuse_public_key
        self._oi_memory_exporter = openinference_memory_exporter
        self._lf_memory_exporter = langfuse_memory_exporter

    @property
    def openinference_enabled(self) -> bool:
        """当前会话是否激活了 OpenInference（Phoenix / 内存）追踪器。"""
        return self.openinference_provider is not None

    @property
    def langfuse_enabled(self) -> bool:
        """当前会话是否激活了 Langfuse v5 追踪器。"""
        return self.langfuse_client is not None and self._langfuse_public_key is not None

    @staticmethod
    def create_trace_id(thread_id: str) -> str:
        """按 `thread_id` 生成跨中断确定性 32 位十六进制 Langfuse `trace_id`。"""
        cleaned = thread_id.strip()
        if not cleaned:
            raise ValueError("thread_id 不能为空，无法生成确定性 trace_id。")
        return Langfuse.create_trace_id(seed=cleaned)

    def build_langchain_config(
        self,
        *,
        thread_id: str | None = None,
        run_name: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        tags: Sequence[str] | None = None,
        callbacks: Sequence[Any] | None = None,
        configurable: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """构建可直接传给 LangChain / LangGraph 的 `RunnableConfig`。

        当 Langfuse 启用且传入 `thread_id`（或 `configurable["thread_id"]`）时，自动按
        `Langfuse.create_trace_id(seed=thread_id)` 注入携带 `trace_context={"trace_id": ...}`
        的 `CallbackHandler`，将人工介入中断前后多轮分离执行归并为单条完整 Trace。
        """
        run_config: dict[str, Any] = {}

        merged_configurable = dict(configurable) if configurable is not None else {}
        cfg_tid_raw = merged_configurable.get("thread_id")
        cfg_tid = str(cfg_tid_raw).strip() if cfg_tid_raw is not None else None

        effective_tid: str | None = None
        if thread_id is not None:
            cleaned_tid = thread_id.strip()
            if not cleaned_tid:
                raise ValueError("thread_id 不能为空字符串。")
            if cfg_tid is not None and cfg_tid != cleaned_tid:
                raise ValueError(
                    "参数 thread_id 与 configurable['thread_id'] 不一致，"
                    "请保持一致以避免检查点线程与 Langfuse trace_id 失配。"
                )
            effective_tid = cleaned_tid
            merged_configurable["thread_id"] = cleaned_tid
        elif cfg_tid is not None:
            if not cfg_tid:
                raise ValueError("configurable['thread_id'] 不能为空字符串。")
            effective_tid = cfg_tid
            merged_configurable["thread_id"] = cfg_tid

        if merged_configurable:
            run_config["configurable"] = merged_configurable

        merged_metadata = dict(metadata) if metadata is not None else {}
        if run_name is not None:
            run_config["run_name"] = run_name
        if tags is not None:
            run_config["tags"] = list(tags)

        merged_callbacks = list(callbacks) if callbacks is not None else []
        if self.langfuse_enabled and self._langfuse_public_key is not None:
            if effective_tid is not None:
                trace_id = self.create_trace_id(effective_tid)
                merged_callbacks.append(
                    LangfuseCallbackHandler(
                        public_key=self._langfuse_public_key,
                        trace_context={"trace_id": trace_id},
                    )
                )
                merged_metadata.setdefault("langfuse_session_id", effective_tid)
            else:
                merged_callbacks.append(
                    LangfuseCallbackHandler(public_key=self._langfuse_public_key)
                )

        if merged_metadata:
            run_config["metadata"] = merged_metadata
        if merged_callbacks:
            run_config["callbacks"] = merged_callbacks

        return run_config

    def flush(self) -> None:
        """主动冲刷 OpenInference 与 Langfuse 双侧缓冲 Span。"""
        if self.openinference_provider is not None:
            self.openinference_provider.force_flush()
        if self.langfuse_client is not None:
            self.langfuse_client.flush()
        if self.langfuse_provider is not None:
            self.langfuse_provider.force_flush()

    def get_openinference_spans(self) -> tuple[ReadableSpan, ...]:
        """冲刷并返回内存捕获的 OpenInference Span 列表（未启用内存捕获时为空元组）。"""
        if self._oi_memory_exporter is None:
            return ()
        if self.openinference_provider is not None:
            self.openinference_provider.force_flush()
        return tuple(self._oi_memory_exporter.get_finished_spans())

    def get_langfuse_spans(self) -> tuple[ReadableSpan, ...]:
        """冲刷并返回内存捕获的 Langfuse Span 列表（未启用内存捕获时为空元组）。"""
        if self._lf_memory_exporter is None:
            return ()
        if self.langfuse_client is not None:
            self.langfuse_client.flush()
        if self.langfuse_provider is not None:
            self.langfuse_provider.force_flush()
        return tuple(self._lf_memory_exporter.get_finished_spans())

    def clear_memory_spans(self) -> None:
        """清空双侧内存 Span 缓冲（便于多轮中断/恢复分别断言）。"""
        if self._oi_memory_exporter is not None:
            self._oi_memory_exporter.clear()
        if self._lf_memory_exporter is not None:
            self._lf_memory_exporter.clear()

    def auth_check(self) -> bool:
        """校验远端 Langfuse 服务鉴权连通性（未启用远端 Langfuse 时返回 False）。"""
        if self.langfuse_client is None or not self.config.langfuse_enabled:
            return False
        return bool(self.langfuse_client.auth_check())


@contextmanager
def open_observability(
    *,
    settings: Settings | None = None,
    service_name: str = "langchain-learning",
    capture_in_memory: bool = False,
    export_remote: bool = True,
    bypass_proxy: bool | None = None,
    timeout_seconds: float = DEFAULT_OBSERVABILITY_TIMEOUT_SECONDS,
) -> Iterator[ObservabilitySession]:
    """上下文管理式双隔离观测上下文（Observability Context）。

    Args:
        settings: 可选只读环境配置快照；缺省时读取当前环境配置。
        service_name: 上报到 OTel `service.name` 的服务标识。
        capture_in_memory: 是否在双后端同时挂载 `InMemorySpanExporter` 供离线零外网断言。
        export_remote: 当环境变量配置了 Phoenix / Langfuse 时是否导出到远端（离线测试可设 False）。
        bypass_proxy: 可选强制覆盖系统代理绕过行为；缺省自动对本机/局域网私网端点绕过系统代理。
        timeout_seconds: 远端 OTLP 与 Langfuse HTTP 客户端超时秒数。

    Yields:
        统一管理双隔离 `TracerProvider` 与回调构造的 `ObservabilitySession`。
    """
    cfg = settings or get_settings()
    obs_cfg = resolve_observability_config(cfg, bypass_proxy=bypass_proxy)
    redactor = SecretRedactor.from_settings(cfg)

    use_phoenix_remote = export_remote and obs_cfg.phoenix_enabled
    use_langfuse_remote = export_remote and obs_cfg.langfuse_enabled
    enable_oi = capture_in_memory or use_phoenix_remote
    enable_lf = capture_in_memory or use_langfuse_remote

    if not enable_oi and not enable_lf:
        yield ObservabilitySession(config=obs_cfg, capture_in_memory=False)
        return

    with ExitStack() as stack:
        oi_provider: TracerProvider | None = None
        oi_memory_exporter: InMemorySpanExporter | None = None
        if enable_oi:
            oi_provider, oi_memory_exporter = _setup_openinference_backend(
                stack,
                obs_cfg=obs_cfg,
                redactor=redactor,
                service_name=service_name,
                capture_in_memory=capture_in_memory,
                use_phoenix_remote=use_phoenix_remote,
                timeout_seconds=timeout_seconds,
            )

        lf_provider: TracerProvider | None = None
        lf_client: Langfuse | None = None
        lf_public_key: str | None = None
        lf_memory_exporter: InMemorySpanExporter | None = None
        if enable_lf:
            lf_provider, lf_client, lf_public_key, lf_memory_exporter = _setup_langfuse_backend(
                stack,
                obs_cfg=obs_cfg,
                redactor=redactor,
                service_name=service_name,
                capture_in_memory=capture_in_memory,
                use_langfuse_remote=use_langfuse_remote,
                timeout_seconds=timeout_seconds,
            )

        yield ObservabilitySession(
            config=obs_cfg,
            capture_in_memory=capture_in_memory,
            openinference_provider=oi_provider,
            langfuse_provider=lf_provider,
            langfuse_client=lf_client,
            langfuse_public_key=lf_public_key,
            openinference_memory_exporter=oi_memory_exporter,
            langfuse_memory_exporter=lf_memory_exporter,
        )


# endregion observability-context
