"""TestPilot Hub 统一项目根路径锚定与环境变量加载工具。

确保从任意外部工作目录执行 pytest、评测脚本或启动服务时，均能准确加载项目 `.env` 并解析模型、数据库与知识库目录。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]
ENV_FILE: Path = PROJECT_ROOT / ".env"


def load_project_env() -> Path:
    """幂等加载项目根目录下的 `.env`（不覆盖外部显式注入的环境变量）。"""
    if ENV_FILE.exists():
        load_dotenv(dotenv_path=ENV_FILE, override=False)
    else:
        load_dotenv(override=False)
    return PROJECT_ROOT


def resolve_project_path(raw_path: str | Path) -> Path:
    """将相对路径锚定到 PROJECT_ROOT（保留目录联接路径而不越界解析），绝对路径原样归一化。"""
    p = Path(raw_path)
    if p.is_absolute():
        return Path(os.path.abspath(p))
    return Path(os.path.abspath(PROJECT_ROOT / p))
