"""被测系统配置：地址、测试角色和各自的登录令牌、可选的数据清理接口。

以前这些全写死成内置演示应用（固定的 4 个角色、演示账号池、演示专用的清理接口），
TestPilot 只能测它自带的演示应用。现在由测试负责人在页面上配置；没配置时仍然是演示环境，
演示、评测和老数据不受影响。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import os
import re
from typing import Any

from back.core.paths import PROJECT_ROOT
from back.execution.code_tree import CodeError, CodeTree
from back.execution.login import BEARER, Login, header_of, split
from back.execution.web_window import WebTarget

ROLE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

DEMO_CLEANUP_PATH = "/api/v1/test-support/cleanup/{prefix}"


@dataclass
class TargetRole:
    role: str
    description: str
    token: str = ""  # 自定义系统：这个角色的登录令牌，不带前缀
    username: str = ""  # 登录网页用的账号和密码，只有测网页才需要
    password: str = ""


@dataclass
class TargetProfile:
    base_url: str
    roles: list[TargetRole] = field(default_factory=list)
    # 清理本次运行造的数据：{prefix} 会换成本次运行的前缀，DELETE 请求；留空就不清理
    cleanup_path: str = ""
    # 网页地址（可选）：填了才能测网页。没有登录页、靠网址带令牌进入的，在地址里写 {token}
    web_url: str = ""
    # 代码目录（可选）：填了才能看代码找疑点、定位 bug 在哪一行。只读
    code_dir: str = ""
    # 登录用的请求头怎么写，如 Authorization: Token {token}。平台自己认，用户也可以填整行；空的表示还没认出来
    auth: str = ""
    # 给人看的名字；没填就显示地址
    name: str = ""
    # True 表示用户自己配置的系统；False 表示内置演示应用（用演示账号池借号）
    custom: bool = False

    @property
    def label(self) -> str:
        return self.name or (re.sub(r"^https?://", "", self.base_url) if self.custom else "内置演示应用")

    @property
    def role_keys(self) -> list[str]:
        return [r.role for r in self.roles]

    @property
    def primary_role(self) -> str:
        return self.roles[0].role if self.roles else "member_a"

    def tokens(self) -> dict[str, str]:
        return {r.role: r.token for r in self.roles}

    def web_target(self, tokens: dict[str, str], login: Login | None = None) -> WebTarget | None:
        """测网页用的配置；没填网页地址，或没有一个角色能登录时返回 None。"""
        if not self.web_url:
            return None
        target = WebTarget(self.web_url, self.base_url, tokens, {r.role: (r.username, r.password) for r in self.roles if r.username},
                           login or Login(self.base_url, self.auth or BEARER))
        return target if target.roles() else None

    def take_styles(self, known: str) -> None:
        """用户可能填了整行请求头：拆成写法和令牌。没写的沿用 known。"""
        written = []
        for r in self.roles:
            style, r.token = split(r.token)
            written += [style] if style else []
        if len(set(written)) > 1:
            raise ValueError(f"几个角色的登录写法不一样（{'、'.join(dict.fromkeys(w.replace('{token}', '…') for w in written))}），请统一")
        self.auth = written[0] if written else known

    def public(self) -> dict[str, Any]:
        """给页面看的样子：令牌和密码只说有没有填，不回传原文。"""
        return {
            "name": self.name,
            "base_url": self.base_url,
            "cleanup_path": self.cleanup_path,
            "custom": self.custom,
            "web_url": self.web_url,
            "code_dir": self.code_dir,
            "roles": [{"role": r.role, "description": r.description, "has_token": bool(r.token), "username": r.username, "has_password": bool(r.password)}
                      for r in self.roles],
        }

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "roles": [asdict(r) for r in self.roles]}


def demo_profile() -> TargetProfile:
    return TargetProfile(
        base_url=(os.getenv("TARGET_APP_URL") or "http://127.0.0.1:18100").rstrip("/"),
        roles=[
            TargetRole("member_a", "普通成员，属于 A 部门（主测角色）"),
            TargetRole("member_b", "普通成员，属于 B 部门（和 member_a 不同部门）"),
            TargetRole("admin", "管理员"),
            TargetRole("readonly_guest", "只读访客"),
        ],
        cleanup_path=DEMO_CLEANUP_PATH,
        web_url=(os.getenv("TARGET_APP_URL") or "http://127.0.0.1:18100").rstrip("/") + "/app?token={token}",
        code_dir=str(PROJECT_ROOT / "target_demo_app"),
        custom=False,
    )


def profile_from_json(data: dict[str, Any] | None) -> TargetProfile:
    if not data:
        return demo_profile()
    return TargetProfile(
        base_url=str(data.get("base_url") or "").rstrip("/"),
        roles=[TargetRole(*(str(r.get(k) or "") for k in ("role", "description", "token", "username", "password"))) for r in data.get("roles") or []],
        cleanup_path=str(data.get("cleanup_path") or ""),
        web_url=str(data.get("web_url") or ""),
        code_dir=str(data.get("code_dir") or ""),
        auth=str(data.get("auth") or ""),
        name=str(data.get("name") or ""),
        custom=bool(data.get("custom", True)),
    )


def validate_profile(p: TargetProfile) -> None:
    if not re.match(r"^https?://[^\s/]+", p.base_url):
        raise ValueError("被测系统地址要以 http:// 或 https:// 开头")
    if p.web_url and not re.match(r"^https?://[^\s/]+", p.web_url):
        raise ValueError("网页地址要以 http:// 或 https:// 开头")
    if p.code_dir and not CodeTree(p.code_dir).files:
        raise CodeError("这个目录里没有找到业务代码，看看是不是指错了")
    if not p.roles:
        raise ValueError("至少配置一个测试角色")
    if len(p.roles) > 12:
        raise ValueError("测试角色最多 12 个")
    seen: set[str] = set()
    for r in p.roles:
        if not ROLE_KEY_RE.match(r.role):
            raise ValueError(f"角色名“{r.role}”只能用小写字母、数字和下划线，并以字母开头")
        if r.role == "primary":
            raise ValueError("角色名不能叫 primary（这个名字留给主测角色）")
        if r.role in seen:
            raise ValueError(f"角色名“{r.role}”重复了")
        seen.add(r.role)
        if not r.description.strip():
            raise ValueError(f"请说明角色“{r.role}”是什么人、能做什么，生成测试要靠这句话")
        if bool(r.username) != bool(r.password):
            raise ValueError(f"角色“{r.role}”的网页账号和密码要一起填")
    if p.cleanup_path and "{prefix}" not in p.cleanup_path:
        raise ValueError("清理接口里要带 {prefix}，运行时会换成本次运行的数据前缀")


def load_profile(store: Any, tenant_id: str = "default") -> TargetProfile:
    """读一个系统的配置（tenant_id 是系统编号）；没配置（或存储不支持）时是内置演示应用。"""
    getter = getattr(store, "get_target_profile_json", None)
    return profile_from_json(getter(tenant_id) if getter else None)


def roles_prompt(p: TargetProfile) -> str:
    """生成测试时告诉模型有哪些角色、怎么拿令牌。"""
    keys = ", ".join(f'"{k}"' for k in ["primary", *p.role_keys])
    lines = "\n".join(f"    - `{r.role}`：{r.description}" for r in p.roles)
    sample = p.roles[min(1, len(p.roles) - 1)].role
    name, value = header_of(f"{{tp_tokens['{sample}']}}", p.auth or BEARER)
    return (
        f"  - `tp_tokens`：dict，键 {keys}，用法 `{{\"{name}\": f\"{value}\"}}`。"
        f"`primary` 等于主测角色 `{p.primary_role}`。\n{lines}"
    )
