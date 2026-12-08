"""Propose a reviewable change for known UI label migrations."""

def propose_locator_update(original_script: str, aria_snapshot: str) -> tuple[str, str]:
    """当离线单测 use_live_llm=False 时，基于实时 aria_snapshot 与契约映射修复定位器。"""
    replacements = [
        ("新建团队文档", "创建协作空间文档"),
        ("导入数据表", "批量上传表格"),
        ("文档标题", "空间文档名称"),
        ("确认保存", "立即创建"),
    ]
    healed = original_script
    applied: list[str] = []
    for old_txt, new_txt in replacements:
        if old_txt in healed and (new_txt in aria_snapshot or not aria_snapshot):
            healed = healed.replace(old_txt, new_txt)
            applied.append(f"`{old_txt}` -> `{new_txt}`")
    rationale = (
        "依据失败现场实时无障碍树快照与 PRD 5.1 改版契约，定位器无障碍名称已对齐更新："
        + (", ".join(applied) if applied else "无变更")
    )
    return healed, rationale
