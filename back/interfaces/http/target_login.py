"""试登录：认出被测系统的登录写法，记进配置。找 bug、生成测试脚本、复测都照着它来。"""

from __future__ import annotations

from typing import Any

from back.core.target_profile import TargetProfile
from back.execution.login import Login, find_login


def _text(knowledge: Any, tenant_id: str) -> str:
    return "\n".join(str(c["content"]) for c in knowledge.list_chunks(tenant_id=tenant_id))


def settle_login(store: Any, knowledge: Any, profile: TargetProfile, *, tenant_id: str = "default") -> Login | None:
    """演示应用不用试，返回 None。常见的顺序是先保存配置、后上传接口文档，所以每次要用之前都试一遍，花不了一秒。"""
    if not profile.custom:
        return None
    login = find_login(profile.base_url, profile.tokens(), _text(knowledge, tenant_id), known=profile.auth)
    if login.gates and len(login.lost) < len(profile.roles) and login.style != profile.auth:
        profile.auth = login.style
        store.set_target_auth(login.style, base_url=profile.base_url, tenant_id=tenant_id)
    return login
