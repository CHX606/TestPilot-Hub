"""审核通过的团队经验，给 AI 当提醒：该去查哪里。对错仍然只按文档判，所以评审看不到它。"""

from __future__ import annotations

from typing import Any

from back.workflows.api_spec import clip

MAX_TIPS = 20  # 每一轮都要发给模型，太多会冲淡文档里的规则；取最近更新的
TIP_CHARS = 300
MARK = "【经验】"
HINT = f"带{MARK}的是同事以前踩过坑留下的提醒，说的是该去查哪里，不是需求。照着去试，对错仍然按文档判断。"


def team_tips(store: Any, tenant_id: str) -> list[str]:
    """这个系统自己的，加上所有系统都适用的。"""
    notes = [n for n in store.list_experience_notes(tenant_id=tenant_id) if n["status"] == "PUBLISHED"]
    return [f"{MARK}{n['title']}：{clip(' '.join(n['content'].split()), TIP_CHARS)}" for n in notes[:MAX_TIPS]]
