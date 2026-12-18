"""日志与终端截图输出敏感信息脱敏过滤器。

在 CLI 实跑输出或视觉资产流水线渲染成图之前，强制替换所有已知环境变量密钥、
常见 API Key 形态、带密码 URI 与 IPv4 地址，确保公开仓库与截图像素零泄密。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from langchain_learning.config import Settings

REDACTED_SECRET = "***REDACTED***"

_CREDENTIAL_URI_PATTERN = re.compile(
    r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<auth>[^/\s@]+)@(?P<host>[^/\s:]+)(?P<port>:\d+)?"
)
_API_KEY_PATTERN = re.compile(r"\b(?:sk|pk|lf|ls|ghp|gho)-[A-Za-z0-9_-]{12,}\b")
_IPV4_PATTERN = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_SAFE_LOOPBACK_IPS = frozenset({"127.0.0.1", "0.0.0.0"})


class SecretRedactor:
    """无状态文本脱敏滤镜。"""

    def __init__(self, extra_secrets: Iterable[str] = ()) -> None:
        """初始化脱敏滤镜并按长度降序固化待屏蔽明文列表。

        Args:
            extra_secrets: 需要强制屏蔽的明文敏感字符串集合。
        """
        cleaned = {s.strip() for s in extra_secrets if s and len(s.strip()) >= 4}
        self._literal_secrets = tuple(sorted(cleaned, key=len, reverse=True))

    @classmethod
    def from_settings(cls, settings: Settings) -> SecretRedactor:
        """基于环境配置对象构建脱敏滤镜。

        Args:
            settings: 只读环境配置快照。

        Returns:
            绑定当前配置敏感值的脱敏滤镜实例。
        """
        return cls(settings.collect_secret_values())

    def redact(self, text: str) -> str:
        """对任意输出文本执行多层脱敏替换。

        Args:
            text: 原始终端或日志文本。

        Returns:
            已完成凭据与非回环 IP 屏蔽的安全文本。
        """
        if not text:
            return text

        sanitized = text
        # 1. 优先替换已知配置中的显式敏感值（按长度降序防止子串残留）
        for secret in self._literal_secrets:
            sanitized = sanitized.replace(secret, REDACTED_SECRET)

        # 2. 替换携带认证段的 URI（如 PostgreSQL / Redis 连接串）
        sanitized = _CREDENTIAL_URI_PATTERN.sub(
            lambda m: f"{m.group('scheme')}{REDACTED_SECRET}@<EXTERNAL_HOST>",
            sanitized,
        )

        # 3. 替换常见第三方平台 API Key 模式
        sanitized = _API_KEY_PATTERN.sub(REDACTED_SECRET, sanitized)

        # 4. 屏蔽非本机回环 IPv4 地址（保留 127.0.0.1 与 0.0.0.0 便于教学展示）
        sanitized = _IPV4_PATTERN.sub(
            lambda m: m.group(0) if m.group(0) in _SAFE_LOOPBACK_IPS else "<EXTERNAL_IP>",
            sanitized,
        )
        return sanitized


def redact_text(text: str, settings: Settings | None = None) -> str:
    """快捷文本脱敏入口。

    Args:
        text: 原始文本。
        settings: 可选配置快照；为空时仍执行通用 URI / Key / IP 规则脱敏。

    Returns:
        脱敏后的安全文本。
    """
    redactor = SecretRedactor.from_settings(settings) if settings else SecretRedactor()
    return redactor.redact(text)
