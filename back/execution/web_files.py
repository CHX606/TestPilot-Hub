"""在网页上选文件上传。文件由平台现做，见 made_files.py。"""

from __future__ import annotations

from typing import Any

from playwright.sync_api import Page

from back.execution.made_files import make_file
from back.execution.probe import ProbeError


def upload(page: Page, loc: Any, files: list[dict[str, Any]]) -> None:
    """目标是文件输入框就直接放进去；是按钮就点它，在弹出的选择框里选。"""
    try:
        made = [make_file(f) for f in files]
    except ValueError as exc:
        raise ProbeError(str(exc)) from exc
    if loc.evaluate("e => e.tagName === 'INPUT' && e.type === 'file'"):
        loc.set_input_files(made)
        return
    with page.expect_file_chooser() as chooser:
        loc.click()
    chooser.value.set_files(made)
