"""单仓环境配置脱敏自检命令行入口（lc-doctor）。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import json

from langchain_learning.config import get_settings


def main() -> None:
    """打印当前环境配置契约的脱敏诊断摘要。"""
    settings = get_settings()
    summary = settings.safe_summary()
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
