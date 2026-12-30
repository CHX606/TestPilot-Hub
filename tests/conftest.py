"""测试不受本机 .env 里公司统一登录配置的影响。"""

from __future__ import annotations

import os

import pytest

# 测试会往搜索服务里写资料：用单独的库，不能混进平时用的那一份
os.environ["OPENSEARCH_INDEX_ALIAS"] = "testpilot-pytest-knowledge"


@pytest.fixture(autouse=True)
def _no_env_sso(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("TESTPILOT_SSO_") or name in {"TESTPILOT_PASSWORD_LOGIN", "TESTPILOT_WEB_BASE_URL"}:
            monkeypatch.delenv(name, raising=False)
