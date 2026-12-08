"""领域术语归一化与轻量多路查询改写器。

解决原 RAG 基线第一阶段粗召回漏检痛点：
测试/产品同学常使用口语描述（如“串号偷看老板私有文档”“手抖连点两次导入重复入库”“只读访客改表”），
与 OpenAPI 契约 / 历史缺陷单中的正式工程术语（IDOR、Idempotency-Key、403、readonly_guest）不一致。
"""

from __future__ import annotations

from dataclasses import dataclass
import re

DEFAULT_TERM_GLOSSARY: list[tuple[tuple[str, ...], str]] = [
    (
        ("串号", "偷看", "越权", "别人文档", "他人文档", "管理员文档", "老板文档", "改参数看别人"),
        "IDOR 水平越权 垂直越权 Confidential 权限校验 403 Forbidden GET PATCH /api/v1/documents/{doc_id}",
    ),
    (
        ("连点", "重复点击", "重放", "双花", "重复导入", "两次提交", "并发导入", "重入"),
        "并发幂等 Idempotency-Key 重复提交 409 Conflict POST /api/v1/sheets/import",
    ),
    (
        ("乱码", "超大文件", "行数超限", "公式注入", "畸形表格", "空表", "超长表", "负数金额"),
        "CSV 边界溢出 畸形输入 公式注入 413 Payload Too Large 422 Unprocessable POST /api/v1/sheets/import",
    ),
    (
        ("访客", "外部人员", "旁观者", "只读账号", "无权限修改", "越级操作"),
        "readonly_guest 只读角色 403 Forbidden 角色RBAC鉴权",
    ),
    (
        ("登录失效", "过期令牌", "假token", "未登录", "踢下线", "篡改签名"),
        "Bearer Token 401 Unauthorized 令牌过期 POST /api/v1/auth/login GET /api/v1/auth/me",
    ),
    (
        ("删掉还能查", "软删除泄漏", "回收站越权", "删库残留", "脏数据清理", "测试残留"),
        "DELETE /api/v1/documents/{doc_id} 软删除 404 Not Found tp_run_ 前缀清理 teardown",
    ),
    (
        ("改全局开关", "系统配置", "管理员设置", "特性开关", "后台审计", "操作流水"),
        "admin 专属 PUT /api/v1/admin/system-flags GET /api/v1/admin/audit-logs 403 排他队列",
    ),
    (
        ("分享链接", "外链过期", "协作邀请", "共享权限", "跨部门分享"),
        "POST /api/v1/shares 分享有效期 权限降级 外部共享校验",
    ),
    (
        ("导出表格", "下载报表", "脱敏导出", "大表导出"),
        "GET /api/v1/sheets/{sheet_id}/export CSV导出 敏感字段脱敏",
    ),
    (
        ("配额", "容量超限", "空间满了", "额度限制", "限流", "请求太快"),
        "GET /api/v1/quotas 429 Too Many Requests 存储配额 行数配额上限",
    ),
    (
        ("按钮改名", "页面改版", "找不到按钮", "选择器报错", "控件定位失败"),
        "UI_REFACTOR_V2 无障碍树 getByRole Playwright 选择器漂移 AI自愈",
    ),
    (
        ("归档", "锁定文档", "发布流转", "草稿转正式", "状态机"),
        "状态流转 draft published archived POST /api/v1/documents/{doc_id}/publish 409 非法状态迁移",
    ),
    (
        ("批量删除", "多选删除", "部分无权限删除"),
        "POST /api/v1/documents/batch-delete 原子性 部分越权回滚",
    ),
    (
        ("评论", "批注", "@提及", "XSS弹窗", "脚本注入"),
        "POST /api/v1/documents/{doc_id}/comments XSS HTML转义 长度边界",
    ),
    (
        ("版本回退", "历史版本", "并发编辑覆盖", "乐观锁冲突", "别人刚改过"),
        "If-Match version 乐观锁 CAS 409 Conflict PATCH /api/v1/documents/{doc_id} 版本冲突",
    ),
]


@dataclass(frozen=True)
class RewriteResult:
    original_query: str
    queries: list[str]
    matched_terms: list[str]


class DomainTermRewriter:
    """无模型零延迟的领域术语归一化与多路查询扩展器。"""

    def __init__(
        self,
        custom_glossary: list[tuple[tuple[str, ...], str]] | None = None,
    ) -> None:
        self.glossary = list(custom_glossary or DEFAULT_TERM_GLOSSARY)

    def rewrite(self, query: str, *, max_queries: int = 3) -> RewriteResult:
        cleaned = re.sub(r"\s+", " ", (query or "").strip())
        if not cleaned:
            return RewriteResult(original_query="", queries=[], matched_terms=[])

        lowered = cleaned.lower()
        expansions: list[str] = []
        matched_triggers: list[str] = []

        for triggers, canonical_expansion in self.glossary:
            hit = [t for t in triggers if t.lower() in lowered]
            if hit:
                matched_triggers.extend(hit)
                expansions.append(canonical_expansion)

        queries: list[str] = [cleaned]
        if expansions:
            # 第二路：融合匹配到的标准接口路径、状态码与缺陷分类术语
            merged_canonical = " ".join(dict.fromkeys(" ".join(expansions).split()))
            q2 = f"{cleaned} {merged_canonical}".strip()
            if q2 not in queries:
                queries.append(q2)

            # 第三路：纯技术契约与回归检查点锚点查询，专门拉高 OpenAPI 与历史故障块召回
            q3 = f"OpenAPI 接口契约 历史故障复盘 {merged_canonical}".strip()
            if len(queries) < max_queries and q3 not in queries:
                queries.append(q3)
        else:
            # 即使未命中特定俚语，若询问测试点/接口，也补充契约与状态码检索维度
            if any(k in lowered for k in ("测试", "用例", "校验", "报错", "异常", "边界", "权限")):
                q2 = f"{cleaned} OpenAPI 接口契约 请求体字段约束 响应状态码 必测回归检查点"
                queries.append(q2)

        return RewriteResult(
            original_query=cleaned,
            queries=queries[:max_queries],
            matched_terms=sorted(set(matched_triggers)),
        )
