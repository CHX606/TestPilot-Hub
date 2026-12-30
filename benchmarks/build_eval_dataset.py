"""构建 88 条研发测试检索评测集（覆盖口语化提测、接口契约断言、历史缺陷回归与多源联合取证）。"""

from __future__ import annotations

import json
from pathlib import Path

DATASET_PATH = (
    Path(__file__).resolve().parents[1]
    / "evaluation"
    / "datasets"
    / "rd_testing_retrieval_88.json"
)

# 88 条真实研发/QA 测试场景查询，每条绑定明确的黄金 chunk_id（OpenAPI 契约块 / 历史缺陷复盘块 / PRD 规则块）
RAW_CASES: list[tuple[str, str, list[str]]] = [
    # === 1. 口语化越权与角色鉴权（18 条） ===
    ("colloquial_idor_auth", "二部同事抓包改编号偷看老板私密文档，应该调哪个详情接口断言什么错误码？", ["api:openapi-workspace-v1:get_api_v1_documents_doc_id:0", "bug:defects-history:bug-101:0"]),
    ("colloquial_idor_auth", "普通员工串号直接改别人的机密规划书标题，接口应该返回几百？", ["api:openapi-workspace-v1:patch_api_v1_documents_doc_id:0", "bug:defects-history:bug-101:0"]),
    ("colloquial_idor_auth", "外部旁观者拿自己的登录态绕过前端按钮置灰偷偷发新建文档请求怎么测？", ["api:openapi-workspace-v1:post_api_v1_documents:0", "bug:defects-history:bug-105:0"]),
    ("colloquial_idor_auth", "访客只读账号能不能在别人文章底下偷偷留评论？对应哪个接口？", ["api:openapi-workspace-v1:post_api_v1_documents_doc_id_comments:0", "bug:defects-history:bug-105:0"]),
    ("colloquial_idor_auth", "只读访客直接调接口往系统里传表格数据，预期拦截错误码是什么？", ["api:openapi-workspace-v1:post_api_v1_sheets_import:0"]),
    ("colloquial_idor_auth", "不是管理员的普通研发偷偷查后台操作流水，测哪个路径断言 403？", ["api:openapi-workspace-v1:get_api_v1_admin_audit_logs:0", "bug:defects-history:bug-111:0"]),
    ("colloquial_idor_auth", "普通成员越级去开全站只读维护开关把业务搞挂，历史上是哪个故障单？", ["bug:defects-history:bug-111:0", "api:openapi-workspace-v1:put_api_v1_admin_system_flags:0"]),
    ("colloquial_idor_auth", "把老板的机密文档直接生成外部分享链接发出去，接口层怎么拦？", ["api:openapi-workspace-v1:post_api_v1_shares:0", "bug:defects-history:bug-110:0"]),
    ("colloquial_idor_auth", "外部访客下载别人的报销表时，联系人手机号码怎么验证没泄露明文？", ["api:openapi-workspace-v1:get_api_v1_sheets_sheet_id_export:0", "bug:defects-history:bug-112:0"]),
    ("colloquial_idor_auth", "没登录或者塞一个瞎编的假 token 查个人信息接口会报什么错误码？", ["api:openapi-workspace-v1:get_api_v1_auth_me:0", "bug:defects-history:bug-116:0"]),
    ("colloquial_idor_auth", "密码输错登录失败的时候，登录接口返回的状态码和错误标识是什么？", ["api:openapi-workspace-v1:post_api_v1_auth_login:0"]),
    ("colloquial_idor_auth", "别人建的机密文档会不会出现在普通成员的列表查询结果里？", ["api:openapi-workspace-v1:get_api_v1_documents:0"]),
    ("colloquial_idor_auth", "非创建者直接发 DELETE 请求删别人的文档，接口契约规定的状态码是什么？", ["api:openapi-workspace-v1:delete_api_v1_documents_doc_id:0"]),
    ("colloquial_idor_auth", "令牌过期失效后调 /api/v1/auth/me 应该校验哪两个 x-error-codes？", ["api:openapi-workspace-v1:get_api_v1_auth_me:0"]),
    ("colloquial_idor_auth", "前端页面藏了按钮但没做后端角色白名单导致越权写入是哪次线上复盘？", ["bug:defects-history:bug-105:0"]),
    ("colloquial_idor_auth", "管理员跨主体查阅机密文档时，PRD 对合规留痕有什么硬性要求？", ["prd:prd-workspace:1-1:1"]),
    ("colloquial_idor_auth", "四类内置测试角色分别叫什么名字、只读外部人员的英文角色名是什么？", ["prd:prd-workspace:1-1:0"]),
    ("colloquial_idor_auth", "多选删除的时候夹带一篇没权限的管理员文档，怎么验证不会误删自己的那篇？", ["api:openapi-workspace-v1:post_api_v1_documents_batch_delete:0", "bug:defects-history:bug-109:0"]),

    # === 2. 口语化并发、幂等与乐观锁（16 条） ===
    ("colloquial_concurrency", "网络卡顿手抖连点两下导入按钮，怎么测不会算双份账入两遍库？", ["api:openapi-workspace-v1:post_api_v1_sheets_import:0", "bug:defects-history:bug-102:0"]),
    ("colloquial_concurrency", "上传共享表格时故意不传幂等请求头，接口返回 400 还是 422？", ["api:openapi-workspace-v1:post_api_v1_sheets_import:0", "bug:defects-history:bug-102:0"]),
    ("colloquial_concurrency", "拿同一个幂等键重放请求但是偷偷改了里面的金额明细，预期报什么错？", ["api:openapi-workspace-v1:post_api_v1_sheets_import:0", "bug:defects-history:bug-102:0"]),
    ("colloquial_concurrency", "两个协程同时用一模一样的 Idempotency-Key 撞进导入接口，并发中的第二个请求返回什么？", ["api:openapi-workspace-v1:post_api_v1_sheets_import:0"]),
    ("colloquial_concurrency", "两个人同时打开 version=1 的文档改字保存，后点保存的人把前面人写的冲掉了怎么测？", ["api:openapi-workspace-v1:patch_api_v1_documents_doc_id:0", "bug:defects-history:bug-106:0"]),
    ("colloquial_concurrency", "PATCH 更新文档接口里的乐观锁字段名叫什么、冲突时返回什么错误码？", ["api:openapi-workspace-v1:patch_api_v1_documents_doc_id:0"]),
    ("colloquial_concurrency", "历史上因为先 SELECT 再 INSERT 没加锁导致表格重复翻倍入库是哪个 Bug？", ["bug:defects-history:bug-102:0"]),
    ("colloquial_concurrency", "编辑文档漏写 WHERE version 条件造成静默覆盖他人改动的故障单编号和检查点？", ["bug:defects-history:bug-106:0"]),
    ("colloquial_concurrency", "相同幂等键在 24 小时窗口内已完成且内容一致时再次请求，返回体哪个布尔字段表示重放？", ["api:openapi-workspace-v1:post_api_v1_sheets_import:0"]),
    ("colloquial_concurrency", "请求头 Idempotency-Key 的合法长度范围是多少位？", ["prd:prd-workspace:2-1:0", "api:openapi-workspace-v1:post_api_v1_sheets_import:0"]),
    ("colloquial_concurrency", "多人跑 CI 回归同时抢同一个管理员测试号互踢下线、污染开关的历史故障怎么防？", ["bug:defects-history:bug-115:0"]),
    ("colloquial_concurrency", "修改全局系统维护开关的自动化用例为什么要走排他串行队列？", ["prd:prd-workspace:4-1:0", "bug:defects-history:bug-115:0"]),
    ("colloquial_concurrency", "并发提交更新同一篇团队文档时，成功那一方的 version 会怎么变化？", ["prd:prd-workspace:1-2:1", "api:openapi-workspace-v1:patch_api_v1_documents_doc_id:0"]),
    ("colloquial_concurrency", "导入数据表在校验中和已入库之间的状态流转定义是什么？", ["prd:prd-workspace:2-1:0"]),
    ("colloquial_concurrency", "批量删除多篇文档中途遇到无权限项时的事务回滚错误码叫什么？", ["api:openapi-workspace-v1:post_api_v1_documents_batch_delete:0"]),
    ("colloquial_concurrency", "弱网重复提交对账单不重插明细行的核心回归断言点有哪些？", ["bug:defects-history:bug-102:0"]),

    # === 3. 边界条件与内容安全注入（16 条） ===
    ("boundary_security", "一次性往表格导入塞 600 行超大数据，接口应该报 413 还是 500？", ["api:openapi-workspace-v1:post_api_v1_sheets_import:0", "bug:defects-history:bug-103:0"]),
    ("boundary_security", "表格明细里金额填了负数 -10 或者传了空数组 rows=[]，应该断言什么状态码和错误码？", ["api:openapi-workspace-v1:post_api_v1_sheets_import:0", "bug:defects-history:bug-103:0"]),
    ("boundary_security", "有人在单元格名称里塞 =CMD 或 @SUM 这种 Excel 公式想搞命令执行，怎么测拦截？", ["api:openapi-workspace-v1:post_api_v1_sheets_import:0", "bug:defects-history:bug-104:0"]),
    ("boundary_security", "评论框里输入 <script>alert(1)</script> 测弹窗注入，接口预期怎么处理？", ["api:openapi-workspace-v1:post_api_v1_documents_doc_id_comments:0", "bug:defects-history:bug-113:0"]),
    ("boundary_security", "单行导入金额 amount 的最大值上限是多少？超过上限怎么断言？", ["api:openapi-workspace-v1:post_api_v1_sheets_import:0"]),
    ("boundary_security", "新建团队文档时标题 title 最大允许多少个字符、正文最长多少字符？", ["api:openapi-workspace-v1:post_api_v1_documents:0"]),
    ("boundary_security", "单条文档评论正文长度超过 500 字或者传纯空白字符时返回什么状态码？", ["prd:prd-workspace:3-2:0", "api:openapi-workspace-v1:post_api_v1_documents_doc_id_comments:0"]),
    ("boundary_security", "外部分享链接的有效小时数 expires_in_hours 最小和最大边界是多少？", ["api:openapi-workspace-v1:post_api_v1_shares:0", "prd:prd-workspace:3-1:0"]),
    ("boundary_security", "创建分享时最大访问次数 max_views 的默认值和上限是多少？", ["api:openapi-workspace-v1:post_api_v1_shares:0"]),
    ("boundary_security", "全局配置接口调整 max_import_rows 单次导入上限的合法数值区间是多少？", ["api:openapi-workspace-v1:put_api_v1_admin_system_flags:0"]),
    ("boundary_security", "团队文档数量或单日批量导入次数达到配额上限后新建会返回什么 HTTP 状态码？", ["prd:prd-workspace:4-1:0", "api:openapi-workspace-v1:post_api_v1_documents:0"]),
    ("boundary_security", "查询当前租户已用文档数和每日导入剩余额度的接口路径是什么？", ["api:openapi-workspace-v1:get_api_v1_quotas:0"]),
    ("boundary_security", "管理端查询审计日志接口的 limit 参数范围是多少？", ["api:openapi-workspace-v1:get_api_v1_admin_audit_logs:0"]),
    ("boundary_security", "登录接口的账号名 username 和密码 password 最短长度约束分别是多少？", ["api:openapi-workspace-v1:post_api_v1_auth_login:0"]),
    ("boundary_security", "CSV 导入哪些特殊开头字符会被判定为公式注入风险？", ["prd:prd-workspace:2-1:2", "bug:defects-history:bug-104:0"]),
    ("boundary_security", "历史上上传超大表格没做前置行数检查直接抛 500 留半截脏数据是哪个缺陷？", ["bug:defects-history:bug-103:0"]),

    # === 4. 状态机流转与软删除一致性（14 条） ===
    ("state_lifecycle", "文档删掉之后拿原来的 doc_id 直接调详情接口还能查出来，怎么写回归用例？", ["bug:defects-history:bug-107:0", "api:openapi-workspace-v1:delete_api_v1_documents_doc_id:0"]),
    ("state_lifecycle", "已经归档 archived 的文档还能不能继续 PATCH 修改内容或者退回草稿？", ["prd:prd-workspace:1-2:0", "bug:defects-history:bug-108:0"]),
    ("state_lifecycle", "把草稿文档正式发布成 published 应该调用哪个接口和参数？", ["api:openapi-workspace-v1:post_api_v1_documents_doc_id_publish:0"]),
    ("state_lifecycle", "还没发布的 draft 草稿文档直接去创建外部分享链接，预期返回什么状态码和错误码？", ["api:openapi-workspace-v1:post_api_v1_shares:0", "bug:defects-history:bug-110:0"]),
    ("state_lifecycle", "分享链接超过有效期或者访问次数用光之后再访问，PRD 规定返回什么状态码？", ["prd:prd-workspace:3-1:0"]),
    ("state_lifecycle", "新建团队文档成功后的初始 status 和初始 version 分别是多少？", ["api:openapi-workspace-v1:post_api_v1_documents:0"]),
    ("state_lifecycle", "软删除成功后紧接着对同一个 doc_id 发 PATCH 更新，应该返回 404 还是 409？", ["bug:defects-history:bug-107:0", "api:openapi-workspace-v1:patch_api_v1_documents_doc_id:0"]),
    ("state_lifecycle", "文档从草稿、发布到归档的完整合法状态机路径是什么？", ["prd:prd-workspace:1-2:0"]),
    ("state_lifecycle", "归档锁定文档被篡改对应的非法状态迁移错误码叫什么？", ["api:openapi-workspace-v1:post_api_v1_documents_doc_id_publish:0", "bug:defects-history:bug-108:0"]),
    ("state_lifecycle", "批量软删除接口传入不存在或已删除的文档 ID 时会不会部分生效？", ["api:openapi-workspace-v1:post_api_v1_documents_batch_delete:0"]),
    ("state_lifecycle", "全局开启 maintenance_readonly 只读维护模式后，调新建文档接口返回什么错误码？", ["api:openapi-workspace-v1:post_api_v1_documents:0"]),
    ("state_lifecycle", "哪些角色拥有软删除团队文档的权限？", ["api:openapi-workspace-v1:delete_api_v1_documents_doc_id:0"]),
    ("state_lifecycle", "已删除文档不出现在 GET /api/v1/documents 列表中的契约说明在哪？", ["api:openapi-workspace-v1:get_api_v1_documents:0"]),
    ("state_lifecycle", "对已归档文档发起编辑返回 409 的接口契约与历史复盘依据？", ["api:openapi-workspace-v1:patch_api_v1_documents_doc_id:0", "bug:defects-history:bug-108:0"]),

    # === 5. UI 视觉改版、无障碍定位与 AI 自愈（12 条） ===
    ("ui_self_healing", "前端开启 UI_REFACTOR_V2 改版后，新建团队文档按钮改名叫什么了？", ["prd:prd-workspace:5-1:0", "prd:prd-workspace:5-1:1", "bug:defects-history:bug-114:0"]),
    ("ui_self_healing", "页面改版把导入数据表按钮和文档标题输入框文案改了，V2 新文案分别是什么？", ["prd:prd-workspace:5-1:0", "prd:prd-workspace:5-1:1"]),
    ("ui_self_healing", "Playwright 跑 UI 回归因为按钮改名报 TimeoutError 找不到元素，怎么区分真 Bug 和脚本自愈？", ["bug:defects-history:bug-114:0", "prd:prd-workspace:5-1:0"]),
    ("ui_self_healing", "为什么测试平台禁止 UI 自动化脚本写 /html/body/div[2] 这种绝对 XPath？", ["prd:prd-workspace:5-1:0"]),
    ("ui_self_healing", "Web 协作页面 V1 标准界面下确认保存按钮在 V2 改版后变成了什么名字？", ["prd:prd-workspace:5-1:0", "prd:prd-workspace:5-1:1"]),
    ("ui_self_healing", "前端协作工作台的访问路由路径是什么、定位控件遵循什么规范？", ["prd:prd-workspace:5-1:0", "bug:defects-history:bug-114:0"]),
    ("ui_self_healing", "UI 定位器漂移自愈生成的补丁在入库前必须经过什么验证步骤？", ["bug:defects-history:bug-114:0"]),
    ("ui_self_healing", "V1 和 V2 界面切换时后端业务接口有没有发生破坏性变更？", ["prd:prd-workspace:5-1:0", "prd:prd-workspace:5-1:1"]),
    ("ui_self_healing", "定位器失效阻塞发版误报服务端故障对应哪条历史缺陷复盘？", ["bug:defects-history:bug-114:0"]),
    ("ui_self_healing", "无障碍树快照在 UI 脚本报错分流时起什么作用？", ["bug:defects-history:bug-114:0", "prd:prd-workspace:5-1:0"]),
    ("ui_self_healing", "新建文档弹窗里的可见性下拉框无障碍标签叫什么？", ["prd:prd-workspace:5-1:0"]),
    ("ui_self_healing", "批量上传表格按钮在改版前的原始按钮名称是什么？", ["prd:prd-workspace:5-1:0", "prd:prd-workspace:5-1:1"]),

    # === 6. 多人测试数据隔离、脱敏与环境治理（12 条） ===
    ("env_isolation_ops", "多人共用测试靶机跑自动化时，新建文档和表格要带什么统一前缀防止留脏数据？", ["prd:prd-workspace:4-2:0", "api:openapi-workspace-v1:post_api_v1_documents:0"]),
    ("env_isolation_ops", "新建文档和批量导入表格请求体里用于测试数据隔离的字段名叫什么？", ["api:openapi-workspace-v1:post_api_v1_documents:0", "api:openapi-workspace-v1:post_api_v1_sheets_import:0"]),
    ("env_isolation_ops", "列表查询文档接口怎么只筛选某一次自动化测试运行产生的文档？", ["api:openapi-workspace-v1:get_api_v1_documents:0"]),
    ("env_isolation_ops", "导出超过多少行数据表明细时系统会自动写入合规审计流水？", ["prd:prd-workspace:2-2:0"]),
    ("env_isolation_ops", "非数据表所有者的普通同事导出表格时，手机号字段应该脱敏成什么格式？", ["prd:prd-workspace:2-2:0", "bug:defects-history:bug-112:0"]),
    ("env_isolation_ops", "哪些角色导出共享表格可以看到完整的未脱敏手机号和成本备注？", ["prd:prd-workspace:2-2:0", "api:openapi-workspace-v1:get_api_v1_sheets_sheet_id_export:0"]),
    ("env_isolation_ops", "测试脚本在异常失败中断时怎么保证创建的 tp_run_ 测试数据仍然被清理？", ["prd:prd-workspace:4-2:0"]),
    ("env_isolation_ops", "并发测试任务争抢测试账号应该用什么锁机制避免互踢？", ["bug:defects-history:bug-115:0"]),
    ("env_isolation_ops", "修改 system-flags 开关的测试跑完后在 Teardown 阶段必须做什么恢复动作？", ["prd:prd-workspace:4-1:0", "bug:defects-history:bug-115:0"]),
    ("env_isolation_ops", "数据表导出接口返回体中哪个字段用于标识当前结果已做脱敏处理？", ["api:openapi-workspace-v1:get_api_v1_sheets_sheet_id_export:0"]),
    ("env_isolation_ops", "租户每日批量导入次数和文档总量的默认配额阈值分别是多少？", ["prd:prd-workspace:4-1:0"]),
    ("env_isolation_ops", "测试环境拒绝信任客户端传入的 user_id 或 is_admin 字段的规则写在哪一节？", ["prd:prd-workspace:1-1:2", "prd:prd-workspace:1-1:3"]),
]


def build_dataset() -> dict:
    assert len(RAW_CASES) == 88, f"Expected 88 cases, got {len(RAW_CASES)}"
    items = []
    for idx, (category, query, expected_ids) in enumerate(RAW_CASES, start=1):
        items.append(
            {
                "id": f"Q-{idx:03d}",
                "category": category,
                "query": query,
                "expected_chunk_ids": expected_ids,
            }
        )
    payload = {
        "dataset_name": "TestPilot-Hub R&D Testing Retrieval Benchmark",
        "version": "1.0",
        "total_queries": len(items),
        "description": "面向研发测试提效场景的 88 条检索评测集，覆盖口语化越权提测、并发幂等、输入边界注入、状态流转、UI 改版自愈与多人环境隔离六大维度。",
        "queries": items,
    }
    DATASET_PATH.parent.mkdir(parents=True, exist_ok=True)
    DATASET_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


if __name__ == "__main__":
    built = build_dataset()
    print(f"Generated {built['total_queries']} queries -> {DATASET_PATH}")
