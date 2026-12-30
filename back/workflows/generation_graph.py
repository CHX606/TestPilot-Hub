"""需求驱动测试套件生成工作流（Mode A — LangGraph StateGraph）。

核心链路：
1. retrieve_evidence：调用升级版研发知识检索服务（术语改写 + BM25/HNSW RRF + 章节去重 + ONNX CrossEncoder 精排）；
2. synthesize_suite：驱动大模型输出六维结构化测试用例（主链路、参数边界、并发锁竞争、水平/垂直越权 IDOR、重复提交幂等、脏数据回滚清理）、待确认假设清单及可执行 pytest / Playwright 脚本；
3. verify_grounding：强制执行 chunk_id 证据引用与 OpenAPI 端点对齐门禁，拦截幻觉接口与禁用 XPath；
4. smoke_and_persist：语法静态编译检查 + 可选靶机真实冒烟执行 + 写入 SQLite（默认进入 PENDING_REVIEW 待人工评审队列）。
"""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
from time import perf_counter
from typing import Any, TypedDict

from langchain_core.documents import Document
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from back.core.llm import (
    build_chat_model,
    extract_json_object,
    extract_usage_metrics,
    is_llm_configured,
)
from back.execution.regression_runner import DeterministicRegressionRunner
from back.infrastructure.persistence.hub_store import TestPilotStore
from back.infrastructure.search.opensearch import get_vector_store
from back.core.target_profile import TargetProfile, demo_profile, load_profile, roles_prompt
from back.knowledge.retrieval.grounding import validate_generation_grounding
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from back.workflows.script_quality import (
    audit_script,
    collect_test_functions,
    drop_unavailable_imports,
    failed_tests,
    function_source,
    merge_functions,
    remove_functions,
)
from back.workflows.team_tips import HINT, team_tips

XPATH_BAN_RE = re.compile(r"(?:xpath\s*=|locator\(\s*['\"]//|/html/body)", flags=re.IGNORECASE)

REQUIRED_DIMENSIONS = (
    "functional",
    "boundary",
    "concurrency",
    "idor_auth",
    "idempotency",
    "teardown",
)


class GenerationGraphState(TypedDict, total=False):
    tenant_id: str
    creator_id: str
    title: str
    requirement_input: str
    target_type: str  # "api" | "ui"
    role_required: str
    exclusive_env: bool
    visibility_tier: str
    target_version: str
    run_smoke_check: bool
    use_live_llm: bool

    retrieved_docs: list[Document]
    known_openapi_docs: list[Document]
    evidence_chunks: list[dict[str, Any]]
    raw_cases: list[dict[str, Any]]
    valid_cases: list[dict[str, Any]]
    quarantined_cases: list[dict[str, Any]]
    assumptions_and_questions: list[str]
    script_code: str
    grounding_passed: bool
    ungrounded_endpoints: list[str]
    smoke_passed: bool
    smoke_output: str
    tokens_used: int
    generation_ms: float
    saved_suite: dict[str, Any]


_API_FIXTURE_RULES = """硬性规则：
- 只能使用证据里真实存在的接口路径、方法、字段和状态码，不要编造接口。
- 证据写明了的规则必须写成强断言（状态码、错误码、关键字段）；只有证据确实没写清的细节才放进 `assumptions_and_questions`。
- 不允许用 pytest.skip / xfail 代替测试；不允许没有断言的测试函数（会被门禁直接删除）。
- 只用内置 fixture：
  - `tp_http`：已配置 base_url 的同步 httpx.Client（`tp_http.get/post/patch/put/delete("/api/v1/...", headers=..., json=..., params=...)`）
<<ROLES>>
  - `tp_run_prefix`：唯一前缀，新建数据的 title / sheet_name / run_tag / Idempotency-Key 都以 `f"{tp_run_prefix}_..."` 开头。
- 修改了全局状态（例如维护模式开关）的测试，必须在 finally 里恢复。
- 脚本要在 Windows 和 Linux 上都能跑：只用 pytest、httpx 和跨平台的标准库；不要用 fcntl、msvcrt、termios、resource、pwd、grp 等平台专用模块，也不要自己加文件锁（需要独占环境时平台会串行执行）。
- 在没有缺陷的健康系统上，所有测试都应通过。"""

# 生成拆成三步：列规则 → 覆盖评审 → 分批写代码（每批 ≤ BATCH_SIZE 条，首批之后并行）。
# 一次写完整套测试时，推理模型会先长时间“默想”不出字节，超过网关前 Cloudflare 的 100 秒就被断开（524）。
API_SYSTEM_PROMPT = """你是资深测试工程师。目标：让被测系统任何一条业务规则被改坏时，都至少有一个回归测试变红。
这一步只列规则清单，不写代码。

通读【检索证据块】（PRD、OpenAPI、历史缺陷），把与需求相关、可以验证的规则逐条列出来：
权限（谁能 / 谁不能，含不同角色、不同部门、资源所有者与非所有者）、状态流转（允许的和禁止的）、
输入校验（边界、非法值、安全过滤）、并发与幂等、数据保护（脱敏 / 不泄露）、删除与可见性等。
状态流转要单独过一遍：找出证据里每个有状态取值的字段（如 status），列出允许的流转，
再至少列一条“禁止的跳转”（跳过中间状态、从终态回退等）。
挑最重要、最容易出错的规则，最多 16 条；“禁止”类（越权、非法流转、不该放行的输入、不该泄露的数据）优先，允许和禁止要分别列（只测“允许”抓不到越权）。
输出要紧凑：title、expected_result 各不超过 30 个字，不要写长描述；assumptions_and_questions 最多 5 条。
每条 case 的 `evidence_chunk_ids` 至少引用 1 个证据里的真实 chunk_id；`test_function` 是之后要写的测试函数名。

输出单个 JSON 对象（不要多余解释）：
{
  "cases": [
    {
      "case_id": "TC-01",
      "dimension": "authorization",
      "title": "跨部门成员不能读取 team 文档",
      "endpoint": "GET /api/v1/documents/{doc_id}",
      "expected_result": "返回 403 DOC_FORBIDDEN_IDOR",
      "evidence_chunk_ids": ["prd-2.1"],
      "test_function": "test_tc_01_cross_department_cannot_read_team_doc"
    }
  ],
  "assumptions_and_questions": ["证据未写清、需要研发确认的问题"]
}
`dimension` 取值：functional / authorization / state_transition / validation / concurrency / idempotency / data_protection / visibility。"""


COVERAGE_PROMPT = """你是测试评审。下面是需求、证据和已经列出的规则清单。请找出证据里与需求相关、但清单还没覆盖的业务规则
（尤其是“禁止”类规则：越权、非法状态流转、不该被放行的输入、不该泄露的数据），最多补 8 条，字段同样要简短。
特别检查状态流转：证据里每个状态字段的每种禁止跳转（例如不经过中间状态直接到终态）是否都有用例，没有就补。已经覆盖的不要重复，没有遗漏就返回空数组。
case 结构与清单相同，case_id 接着现有编号往后排，test_function 不要和已有的重名。
输出单个 JSON 对象：{"cases": [ ... ]}"""


SCRIPT_PROMPT = """你是资深测试工程师。为【本批用例】里的每条 case 写一个独立的 pytest + httpx 测试函数，函数名必须等于 case 的 `test_function`。
一个函数只验证一条规则，自己准备数据，不依赖其他测试的执行顺序。

""" + _API_FIXTURE_RULES + """

如果给了【已有脚本】：直接复用其中的 import 和辅助函数，不要重新定义它们；需要新的辅助函数时起一个不重名的名字。

输出单个 JSON 对象（不要多余解释）：{"script_code": "pytest 代码：import、需要的辅助函数，以及本批每条 case 的 test_ 函数"}"""


_SCRIPT_PROMPT_TEMPLATE = SCRIPT_PROMPT


def script_prompt_for(profile: TargetProfile) -> str:
    return _SCRIPT_PROMPT_TEMPLATE.replace("<<ROLES>>", roles_prompt(profile))


SCRIPT_PROMPT = script_prompt_for(demo_profile())


UI_SYSTEM_PROMPT = """你是企业级 Web 无障碍自动化测试专家 Agent。请严格依据【检索证据块】生成六维结构化测试用例与基于 Playwright 同步 Fixture 的确定性 UI 回归脚本。

硬性规则：
1. 严禁使用任何 XPath（如 `xpath=`、`//div`、`/html/body`）或脆弱 CSS 层级选择器！必须 100% 使用 Playwright 无障碍语义定位器：`tp_page.get_by_role(...)` 与 `tp_page.get_by_label(...)`。
2. 每条测试用例的 `evidence_chunk_ids` 必须引用【检索证据块】中真实存在的 `chunk_id`。
3. 当前目标版本为 UI v1.0 标准基线（参见 prd-5.1）：
   - 访问入口：`tp_page.goto(f"{tp_base_url}/app?token={tp_tokens['primary']}")`
   - 打开新建面板按钮：`tp_page.get_by_role("button", name="新建团队文档").click()`
   - 标题输入框：`tp_page.get_by_label("文档标题").fill(f"{tp_run_prefix}_ui_doc")`
   - 可见性下拉框：`tp_page.get_by_label("文档可见性").select_option("team")`
   - 提交保存按钮：`tp_page.get_by_role("button", name="确认保存").click()`
   - 状态横幅断言：`from playwright.sync_api import expect` -> `expect(tp_page.get_by_role("status")).to_contain_text(f"{tp_run_prefix}_ui_doc")`
4. `script_code` 仅使用内置 conftest fixture：`tp_page`, `tp_base_url`, `tp_tokens`, `tp_run_prefix`。
5. `cases` 数组必须包含 6 条覆盖 `functional`, `boundary`, `concurrency`, `idor_auth`, `idempotency`, `teardown` 六个维度的用例。

请严格输出单个 JSON 对象：
{
  "cases": [
    {
      "case_id": "TC-UI-01",
      "dimension": "functional",
      "title": "...",
      "endpoint": "POST /api/v1/documents",
      "preconditions": "...",
      "steps": ["..."],
      "expected_result": "...",
      "evidence_chunk_ids": ["prd-5.1"]
    }
  ],
  "assumptions_and_questions": ["..."],
  "script_code": "from playwright.sync_api import expect\\n\\ndef test_workspace_ui_create_doc(tp_page, tp_base_url, tp_tokens, tp_run_prefix):\\n    ..."
}"""


def _format_evidence_block(docs: list[Document], max_chars: int = 1400) -> str:
    blocks: list[str] = []
    for idx, d in enumerate(docs, start=1):
        cid = d.metadata.get("chunk_id", f"chunk-{idx}")
        dtype = d.metadata.get("doc_type", "unknown")
        sec = d.metadata.get("section_title", "")
        blocks.append(
            f"--- 证据块 #{idx} | chunk_id={cid} | doc_type={dtype} | title={sec} ---\n{d.page_content[:max_chars]}"
        )
    return "\n\n".join(blocks)


# 模块级需求往往涉及十几条规则：证据太少（旧值 6 块 × 700 字）时模型根本看不到部分规则
API_EVIDENCE_TOP_K = 12
SMOKE_REPAIR_ROUNDS = 2
GENERATION_BATCH_SIZE = 4  # 网关会等整段写完才回传：每次调用的输出要小，控制在 100 秒内
# 一次写出整套测试比分诊慢得多：单独给生成调用更长的超时（不影响分诊等短调用）
GENERATION_TIMEOUT_S = float(os.getenv("MODEL_GENERATION_TIMEOUT_SECONDS", "240"))


def _offline_fallback_payload(
    *,
    target_type: str,
    retrieved_docs: list[Document],
    requirement_input: str,
) -> dict[str, Any]:
    """仅当显式指定 use_live_llm=False（离线纯单测场景）时使用的契约对齐生成模板。"""
    cids = [
        str(d.metadata.get("chunk_id"))
        for d in retrieved_docs
        if d.metadata.get("chunk_id")
    ]
    primary_cid = cids[0] if cids else "prd-1.1"
    secondary_cid = cids[1] if len(cids) > 1 else primary_cid

    if target_type == "ui":
        script = '''from playwright.sync_api import expect


def test_workspace_v1_create_document_ui(tp_page, tp_base_url, tp_tokens, tp_run_prefix):
    doc_title = f"{tp_run_prefix}_ui_collab_doc"
    tp_page.goto(f"{tp_base_url}/app?token={tp_tokens['primary']}")
    tp_page.get_by_role("button", name="新建团队文档").click()
    tp_page.get_by_label("文档标题").fill(doc_title)
    tp_page.get_by_label("文档可见性").select_option("team")
    tp_page.get_by_role("button", name="确认保存").click()
    expect(tp_page.get_by_role("status")).to_contain_text(doc_title)
    expect(tp_page.locator("#doc-list")).to_contain_text(doc_title)
'''
        endpoint_ref = "POST /api/v1/documents"
    else:
        script = '''def test_document_idor_and_sheet_import_contracts(tp_http, tp_tokens, tp_run_prefix):
    member_a_hdr = {"Authorization": f"Bearer {tp_tokens['member_a']}"}
    member_b_hdr = {"Authorization": f"Bearer {tp_tokens['member_b']}"}
    guest_hdr = {"Authorization": f"Bearer {tp_tokens['readonly_guest']}"}

    # 1. 水平与垂直越权防护（IDOR）：研发二部成员直接读取管理员机密文档必须拦截 403
    idor_resp = tp_http.get("/api/v1/documents/doc_seed_admin_secret", headers=member_b_hdr)
    assert idor_resp.status_code == 403, f"IDOR 越权漏洞：期望 403 实际返回 {idor_resp.status_code}"

    # 2. 只读访客写权限拦截
    guest_write = tp_http.post(
        "/api/v1/documents",
        headers=guest_hdr,
        json={"title": f"{tp_run_prefix}_guest", "content": "x", "visibility": "public", "run_tag": tp_run_prefix},
    )
    assert guest_write.status_code == 403

    # 3. 正常文档创建 + 乐观锁 CAS 并发冲突 409
    create_resp = tp_http.post(
        "/api/v1/documents",
        headers=member_a_hdr,
        json={"title": f"{tp_run_prefix}_spec", "content": "v1", "visibility": "confidential", "run_tag": tp_run_prefix},
    )
    assert create_resp.status_code == 201
    doc_id = create_resp.json()["doc_id"]

     cross_read = tp_http.get(f"/api/v1/documents/{doc_id}", headers=member_b_hdr)
    assert cross_read.status_code == 403

    ok_patch = tp_http.patch(
        f"/api/v1/documents/{doc_id}",
        headers=member_a_hdr,
        json={"content": "v2", "expected_version": 1},
    )
    assert ok_patch.status_code == 200
    stale_patch = tp_http.patch(
        f"/api/v1/documents/{doc_id}",
        headers=member_a_hdr,
        json={"content": "stale_overwrite", "expected_version": 1},
    )
    assert stale_patch.status_code == 409

    # 4. 共享表格导入幂等防重与负值边界 422（严禁 500 崩溃）
    idem_key = f"{tp_run_prefix}_idem_001"
    rows = [{"item_name": "云主机压测资源", "amount": 1280.5, "contact_phone": "13812345678"}]
    imp_1 = tp_http.post(
        "/api/v1/sheets/import",
        headers={**member_a_hdr, "Idempotency-Key": idem_key},
        json={"sheet_name": f"{tp_run_prefix}_sheet", "rows": rows, "run_tag": tp_run_prefix},
    )
    assert imp_1.status_code == 201
    imp_2 = tp_http.post(
        "/api/v1/sheets/import",
        headers={**member_a_hdr, "Idempotency-Key": idem_key},
        json={"sheet_name": f"{tp_run_prefix}_sheet", "rows": rows, "run_tag": tp_run_prefix},
    )
    assert imp_2.status_code in (200, 201)
    assert imp_2.json()["sheet_id"] == imp_1.json()["sheet_id"]
    assert imp_2.json()["idempotent_replayed"] is True

    neg_resp = tp_http.post(
        "/api/v1/sheets/import",
        headers={**member_a_hdr, "Idempotency-Key": f"{tp_run_prefix}_neg_002"},
        json={
            "sheet_name": f"{tp_run_prefix}_neg_sheet",
            "rows": [{"item_name": "异常负账单", "amount": -99.0}],
            "run_tag": tp_run_prefix,
        },
    )
    assert neg_resp.status_code == 422, f"负数边界未拦截：期望 422 实际返回 {neg_resp.status_code}"
'''
        # fix accidental leading space on cross_read
        script = script.replace("\n     cross_read =", "\n    cross_read =")
        endpoint_ref = "GET /api/v1/documents/{doc_id}"

    cases = [
        {
            "case_id": "TC-01",
            "dimension": "functional",
            "title": "主链路创建与可见性契约验证",
            "endpoint": "POST /api/v1/documents",
            "preconditions": "已租用合法写权限测试账号并分配 tp_run 前缀",
            "steps": ["提交合法标题与可见性参数创建资源", "校验返回状态码 201 与初始版本号 version=1"],
            "expected_result": "创建成功且归属部门与契约一致",
            "evidence_chunk_ids": [primary_cid],
        },
        {
            "case_id": "TC-02",
            "dimension": "boundary",
            "title": "负数金额与非法输入边界拦截",
            "endpoint": "POST /api/v1/sheets/import",
            "preconditions": "准备包含负数金额或超限行数的导入载荷",
            "steps": ["携带合法 Idempotency-Key 请求导入接口", "断言响应码为 422/413 而非 500"],
            "expected_result": "返回结构化错误码 INVALID_CSV_SCHEMA，不产生脏表",
            "evidence_chunk_ids": [secondary_cid],
        },
        {
            "case_id": "TC-03",
            "dimension": "concurrency",
            "title": "多人并发编辑乐观锁 expected_version 冲突保护",
            "endpoint": "PATCH /api/v1/documents/{doc_id}",
            "preconditions": "同一篇文档初始 version=1",
            "steps": ["先提交 expected_version=1 更新至 version=2", "再次携带旧 expected_version=1 提交修改"],
            "expected_result": "第二次提交返回 HTTP 409 VERSION_CONFLICT，不覆盖前序内容",
            "evidence_chunk_ids": [primary_cid],
        },
        {
            "case_id": "TC-04",
            "dimension": "idor_auth",
            "title": "跨部门成员越权读取 confidential 机密文档拦截",
            "endpoint": endpoint_ref,
            "preconditions": "存在管理员或异部门创建的 confidential 文档",
            "steps": ["使用 member_b 与 readonly_guest 令牌请求机密文档详情及写接口"],
            "expected_result": "服务端返回 HTTP 403 DOC_FORBIDDEN_IDOR / ROLE_READ_ONLY",
            "evidence_chunk_ids": [primary_cid],
        },
        {
            "case_id": "TC-05",
            "dimension": "idempotency",
            "title": "相同 Idempotency-Key 重复提交批量导入防重校验",
            "endpoint": "POST /api/v1/sheets/import",
            "preconditions": "分配 8~64 位唯一 Idempotency-Key",
            "steps": ["连续两次发送相同 Idempotency-Key 与相同 rows 载荷"],
            "expected_result": "第二次请求返回首次 sheet_id 且标记 idempotent_replayed=true",
            "evidence_chunk_ids": [secondary_cid],
        },
        {
            "case_id": "TC-06",
            "dimension": "teardown",
            "title": "任务级 tp_run 前缀数据自动回收零残留验证",
            "endpoint": "DELETE /api/v1/test-support/cleanup/{run_prefix}",
            "preconditions": "测试过程生成的全部资源携带 tp_run_<id> 前缀",
            "steps": ["执行器 finally 阶段触发前缀清理端点", "复查文档与表格列表"],
            "expected_result": "当前批次产生的测试文档、表格及幂等键全部清除，不影响其他并发用户",
            "evidence_chunk_ids": [primary_cid],
        },
    ]
    return {
        "cases": cases,
        "assumptions_and_questions": [
            f"针对需求「{requirement_input[:40]}」：若后续新增异步队列大文件拆分导入状态查询接口，需研发补充 OpenAPI 定义后再纳入回归断言。"
        ],
        "script_code": script,
    }


def _split_cases_by_tests(cases: list[dict[str, Any]], removed: set[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按 test_function 把用例分成保留 / 随测试函数一起移除两组（没写 test_function 的旧格式用例一律保留）。"""
    keep = [c for c in cases if c.get("test_function") not in removed]
    gone = [c for c in cases if c.get("test_function") in removed]
    return keep, gone


class TestGenerationWorkflow:
    """基于 LangGraph 的需求与变更驱动测试生成工作流。"""

    __test__ = False

    def __init__(
        self,
        *,
        knowledge_service: TestKnowledgeService,
        store: TestPilotStore,
        runner: DeterministicRegressionRunner | None = None,
    ) -> None:
        self.knowledge = knowledge_service
        self.store = store
        self.runner = runner
        self.graph = self._build_graph()

    def _build_graph(self):
        builder = StateGraph(GenerationGraphState)
        builder.add_node("retrieve_evidence", self._node_retrieve_evidence)
        builder.add_node("synthesize_suite", self._node_synthesize_suite)
        builder.add_node("verify_grounding", self._node_verify_grounding)
        builder.add_node("smoke_and_persist", self._node_smoke_and_persist)

        builder.add_edge(START, "retrieve_evidence")
        builder.add_edge("retrieve_evidence", "synthesize_suite")
        builder.add_edge("synthesize_suite", "verify_grounding")
        builder.add_edge("verify_grounding", "smoke_and_persist")
        builder.add_edge("smoke_and_persist", END)
        return builder.compile()

    def _load_known_openapi_docs(self, tenant_id: str) -> list[Document]:
        raw = get_vector_store(tenant_id).get(where={"doc_type": "openapi"})
        docs: list[Document] = []
        for content, meta in zip(raw.get("documents", []), raw.get("metadatas", [])):
            docs.append(Document(page_content=content, metadata=meta or {}))
        return docs

    def _node_retrieve_evidence(self, state: GenerationGraphState) -> dict[str, Any]:
        tenant_id = state.get("tenant_id") or "default"
        req_text = state["requirement_input"]
        if state.get("target_type") == "ui":
            req_text = f"{req_text} Web 协作工作台 /app 无障碍按钮定位器 文案规范"

        trace = self.knowledge.retrieve(
            req_text,
            tenant_id=tenant_id,
            top_k=6 if state.get("target_type") == "ui" else API_EVIDENCE_TOP_K,
            enable_rewrite=True,
            max_per_section=3,
            enable_rerank=True,
        )
        evidence_chunks = [
            {
                "chunk_id": d.metadata.get("chunk_id", ""),
                "doc_type": d.metadata.get("doc_type", ""),
                "section_title": d.metadata.get("section_title", ""),
                "rerank_score": d.metadata.get("rerank_score"),
                "rrf_score": d.metadata.get("rrf_score"),
                "snippet": d.page_content[:260],
            }
            for d in trace.documents
        ]
        known_openapi = self._load_known_openapi_docs(tenant_id)
        docs = list(trace.documents)
        if state.get("target_type") != "ui":
            # 接口契约本身很小：整份给模型，免得检索没召回某个接口时模型只能写“证据不足”
            seen = {d.metadata.get("chunk_id") for d in docs}
            docs += [d for d in known_openapi if d.metadata.get("chunk_id") not in seen]
        evidence_chunks += [
            {"chunk_id": d.metadata.get("chunk_id", ""), "doc_type": d.metadata.get("doc_type", ""),
             "section_title": d.metadata.get("section_title", ""), "rerank_score": None, "rrf_score": None,
             "snippet": d.page_content[:260]}
            for d in docs[len(trace.documents):]
        ]
        return {
            "retrieved_docs": docs,
            "known_openapi_docs": known_openapi,
            "evidence_chunks": evidence_chunks,
        }

    def _node_synthesize_suite(self, state: GenerationGraphState) -> dict[str, Any]:
        started = perf_counter()
        target_type = state.get("target_type") or "api"
        retrieved_docs = state.get("retrieved_docs") or []
        use_live = state.get("use_live_llm", True) and is_llm_configured()

        tokens_used = 0
        if use_live:
            llm = build_chat_model(task_id=f"gen-{target_type}", temperature=0.0, timeout=GENERATION_TIMEOUT_S, streaming=True)
            user_prompt = (
                f"【测试需求 / 变更说明】\n{state['requirement_input']}\n\n"
                f"【主测角色】{state.get('role_required', 'member_a')}\n\n"
                f"【可用测试角色】\n{roles_prompt(load_profile(self.store, state.get('tenant_id') or 'default'))}\n\n"
                f"【检索证据块（共 {len(retrieved_docs)} 条，请严格引用其 chunk_id）】\n"
                f"{_format_evidence_block(retrieved_docs)}"
            )
            if tips := team_tips(self.store, state.get("tenant_id") or "default"):
                user_prompt += f"\n\n【团队经验】{HINT}和这次需求有关的才用，不用引用。\n" + "\n".join(tips)
            if target_type == "ui":
                ai_msg = llm.invoke([SystemMessage(content=UI_SYSTEM_PROMPT), HumanMessage(content=user_prompt)])
                tokens_used += extract_usage_metrics(ai_msg).total_tokens
                parsed = extract_json_object(str(ai_msg.content))
            else:
                profile = load_profile(self.store, state.get("tenant_id") or "default")
                planner = build_chat_model(
                    task_id="gen-api-plan", temperature=0.0, timeout=GENERATION_TIMEOUT_S, streaming=True,
                    model=os.getenv("MODEL_PLANNING", "").strip() or None,
                )
                extra_tokens, parsed = self._synthesize_api_staged(
                    llm, user_prompt, script_prompt=script_prompt_for(profile), planner=planner
                )
                tokens_used += extra_tokens
        else:
            parsed = _offline_fallback_payload(
                target_type=target_type,
                retrieved_docs=retrieved_docs,
                requirement_input=state["requirement_input"],
            )

        elapsed_ms = round((perf_counter() - started) * 1000.0, 2)
        return {
            "raw_cases": list(parsed.get("cases") or []),
            "assumptions_and_questions": list(parsed.get("assumptions_and_questions") or []),
            "script_code": str(parsed.get("script_code") or "").strip(),
            "tokens_used": tokens_used,
            "generation_ms": elapsed_ms,
        }

    @staticmethod
    def _synthesize_api_staged(
        llm: Any, user_prompt: str, *, script_prompt: str | None = None, planner: Any = None
    ) -> tuple[int, dict[str, Any]]:
        """列规则 → 覆盖评审 → 分批写代码。每次调用的输出都有上限，不会因为“想太久”被网关断开；
        首批写出公共辅助函数，其余批次复用它们并行生成。"""

        def ask(system: str, human: str, model: Any = None) -> tuple[int, dict[str, Any]]:
            msg = (model or llm).invoke([SystemMessage(content=system), HumanMessage(content=human)])
            return extract_usage_metrics(msg).total_tokens, extract_json_object(str(msg.content))

        script_prompt = script_prompt or SCRIPT_PROMPT
        tokens, plan = ask(API_SYSTEM_PROMPT, user_prompt, planner)
        cases = [c for c in (plan.get("cases") or []) if isinstance(c, dict)]
        questions = list(plan.get("assumptions_and_questions") or [])
        listing = "\n".join(f"- {c.get('case_id')} {c.get('title')}（{c.get('endpoint')}）" for c in cases)
        try:
            t, extra = ask(COVERAGE_PROMPT, f"{user_prompt}\n\n【已列出的规则清单】\n{listing}", planner)
            tokens += t
            cases += [c for c in (extra.get("cases") or []) if isinstance(c, dict)]
        except Exception:  # 覆盖评审是锦上添花，失败不影响主流程
            pass

        # 函数名去重、补齐：后面按函数名把用例和测试对应起来
        used: set[str] = set()
        for i, c in enumerate(cases, start=1):
            name = re.sub(r"\W", "_", str(c.get("test_function") or "")).strip("_").lower()
            if not name.startswith("test_") or name in used:
                name = f"test_tc_{i:02d}_" + re.sub(r"\W", "_", str(c.get("case_id") or i)).lower()
            used.add(name)
            c["test_function"] = name

        def write(batch: list[dict[str, Any]], existing: str) -> tuple[int, str]:
            human = f"{user_prompt}\n\n【本批用例】\n{json.dumps(batch, ensure_ascii=False, indent=1)}"
            if existing:
                human += f"\n\n【已有脚本】\n```python\n{existing}\n```"
            try:
                t, out = ask(script_prompt, human)
                code = str(out.get("script_code") or "").strip()
                ast.parse(code)
                return t, code
            except Exception:
                return 0, ""

        batches = [cases[i:i + GENERATION_BATCH_SIZE] for i in range(0, len(cases), GENERATION_BATCH_SIZE)]
        script = ""
        if batches:
            t, script = write(batches[0], "")
            tokens += t
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda b: write(b, script), batches[1:]))
            for t, code in results:
                tokens += t
                if not code:
                    continue
                try:
                    script = merge_functions(script, code, keep_existing_helpers=True)[0] if script else code
                except SyntaxError:
                    continue

        written = set(collect_test_functions(script)) if script else set()
        for c in cases:
            if c["test_function"] not in written:
                questions.append(f"[{c.get('case_id')}] {c.get('title')}：没有生成出可用的测试代码，请人工补充。")
        cases = [c for c in cases if c["test_function"] in written]
        return tokens, {"cases": cases, "assumptions_and_questions": questions, "script_code": script}

    def _node_verify_grounding(self, state: GenerationGraphState) -> dict[str, Any]:
        retrieved_docs = state.get("retrieved_docs") or []
        known_openapi = state.get("known_openapi_docs") or []
        script_code = state.get("script_code") or ""
        target_type = state.get("target_type") or "api"

        def _audit(code: str):  # noqa: ANN202
            return validate_generation_grounding(
                test_cases=state.get("raw_cases") or [],
                script_code=code,
                retrieved_docs=retrieved_docs,
                known_openapi_docs=known_openapi,
                existing_questions=state.get("assumptions_and_questions") or [],
            )

        audit = _audit(script_code)
        isolated_for_endpoint: set[str] = set()
        if audit.ungrounded_endpoints:
            # 只拿掉调用了契约外接口的那几个测试，其余照常冒烟；以前一个可疑调用就让整个套件跳过冒烟
            try:
                fns = collect_test_functions(script_code)
                src = {n: function_source(script_code, {n}) for n in fns}
                for ep in audit.ungrounded_endpoints:
                    path = ep.split(" ", 1)[-1]  # 用完整的调用路径匹配，只取前缀会把同一资源下的所有测试都牵连进来
                    isolated_for_endpoint |= {n for n, code in src.items() if path and path in code}
                if isolated_for_endpoint and isolated_for_endpoint != set(fns):
                    candidate = remove_functions(script_code, isolated_for_endpoint)
                    re_audit = _audit(candidate)
                    if not re_audit.ungrounded_endpoints:
                        script_code, audit = candidate, re_audit
                    else:
                        isolated_for_endpoint = set()
                else:
                    isolated_for_endpoint = set()
            except SyntaxError:
                isolated_for_endpoint = set()
        questions = list(audit.assumptions_and_questions)
        for name in sorted(isolated_for_endpoint):
            questions.append(f"[契约门禁] {name} 调用了契约里没有的接口，已移出套件，请核对接口契约。")

        if target_type == "ui" and XPATH_BAN_RE.search(script_code):
            questions.append("[UI 定位器门禁] 检测到禁用 XPath 定位器，已拦截要求改用 get_by_role / get_by_label。")
            grounding_ok = False
        else:
            grounding_ok = audit.passed

        valid_cases, dropped_for_endpoint = _split_cases_by_tests(list(audit.valid_cases), isolated_for_endpoint)
        quarantined = list(audit.quarantined_cases) + [
            {**c, "quarantine_reason": "UNGROUNDED_ENDPOINT_IN_TEST"} for c in dropped_for_endpoint]
        try:
            ast.parse(script_code)
        except SyntaxError as exc:
            questions.append(f"[Python 语法门禁] 生成脚本存在语法错误：{exc.msg} (line {exc.lineno})")
            grounding_ok = False
        else:
            # 空壳门禁：只有跳过、或者一个断言都没有的测试函数测不出任何问题，直接删掉，不能算“通过”
            quality = audit_script(script_code)
            if quality.empty_tests:
                script_code = remove_functions(script_code, set(quality.empty_tests))
                for name, why in quality.empty_tests.items():
                    questions.append(f"[空壳门禁] {name}：{why}，已移出套件。")
                valid_cases, dropped = _split_cases_by_tests(valid_cases, set(quality.empty_tests))
                quarantined += [{**c, "quarantine_reason": "EMPTY_TEST"} for c in dropped]
            if not collect_test_functions(script_code):
                questions.append("[空壳门禁] 套件里没有任何真正执行检查的测试，不能入库使用。")
                grounding_ok = False

        return {
            "script_code": script_code,
            "valid_cases": valid_cases,
            "quarantined_cases": quarantined,
            "assumptions_and_questions": questions,
            "grounding_passed": grounding_ok,
            "ungrounded_endpoints": audit.ungrounded_endpoints,
        }

    async def _smoke(self, script_code: str, state: GenerationGraphState, holder: str) -> dict[str, Any]:
        assert self.runner is not None
        return await self.runner.execute_script_raw(
            script_code=script_code,
            role_required=state.get("role_required") or "member_a",
            exclusive_env=bool(state.get("exclusive_env", False)),
            holder_id=holder,
            tenant_id=state.get("tenant_id") or "default",
        )

    def _repair_failing_tests(
        self, script_code: str, smoke_output: str, exec_res: dict[str, Any], state: GenerationGraphState
    ) -> tuple[int, str | None, dict[str, str]]:
        """失败的测试先判断是谁的问题：测试写错了就修，系统违反了文档就原样留着、当 bug 报出来。

        以前默认被测系统没有毛病，失败的一律去改测试，等于把抓到的 bug 改没了。
        只交失败的函数；收集阶段就出错（看不出哪个函数）时才交整份脚本。返回 (用量, 修好的脚本, {测试名: 为什么是系统的 bug})。"""
        failing = set(failed_tests(smoke_output)) & set(collect_test_functions(script_code))
        target = function_source(script_code, failing) if failing else script_code
        scope = "这些测试函数" if failing else "这份脚本"
        prompt = (
            f"下面{scope}在被测系统上运行失败。被测系统不一定是对的，先对照报错、HTTP 报文和证据，逐个判断是谁的问题：\n"
            "- 系统的实际行为违反了证据里写明的规则，而测试的请求和期望都符合证据 → 这是系统的 bug。不要改这个测试，把它列进 system_bugs，rule 原样抄证据里被违反的那句话。\n"
            "- 请求参数、数据准备、期望写错了，或者对规则理解错了 → 按证据修正测试。不要为了让测试通过去迁就系统的错误行为，不要删掉规则本身的核心断言，也不要改成 skip。\n"
            "脚本要在 Windows 和 Linux 上都能跑：不要用 fcntl、msvcrt 等平台专用模块，也不要自己加文件锁。"
            "输出 JSON `{\"system_bugs\": [{\"test\": \"测试函数名\", \"rule\": \"证据原文\", \"reason\": \"系统实际怎样、应该怎样，一句话\"}], "
            "\"script_code\": \"需要修正的同名函数（以及它们需要的 import / 辅助函数）；都是系统的 bug 就留空\"}`。\n\n"
            f"【需要修正的代码】\n```python\n{target}\n```\n\n"
            f"【完整脚本（供参考辅助函数）】\n```python\n{script_code}\n```\n\n"
            f"【Pytest 输出】\n{smoke_output[-3000:]}\n\n"
            f"【HTTP 报文快照】\n{json.dumps(exec_res.get('http_snapshots', [])[-8:], ensure_ascii=False)[:4000]}\n\n"
            f"【检索证据块】\n{_format_evidence_block(state.get('retrieved_docs') or [])}"
        )
        llm = build_chat_model(task_id="gen-smoke-repair", temperature=0.0, timeout=GENERATION_TIMEOUT_S, streaming=True)
        msg = llm.invoke([HumanMessage(content=prompt)])
        tokens = extract_usage_metrics(msg).total_tokens
        bugs: dict[str, str] = {}
        try:
            out = extract_json_object(str(msg.content))
            evidence = "".join(re.sub(r"\s", "", d.page_content) for d in state.get("retrieved_docs") or [])
            for b in out.get("system_bugs") or []:
                rule = str(b.get("rule") or "").strip()
                # 说系统有 bug 必须抄得出证据原文，凭感觉的不算
                if b.get("test") in failing and len(rule) >= 6 and re.sub(r"\s", "", rule)[:40] in evidence:
                    bugs[str(b["test"])] = f"{b.get('reason') or ''}（依据：{rule[:120]}）"
            fixed = str(out.get("script_code") or "").strip()
            if not fixed:
                return tokens, None, bugs
            if bugs:  # 判成系统 bug 的测试保持原样，不接受模型顺手改掉
                fixed = remove_functions(fixed, set(bugs))
            if failing:
                candidate = merge_functions(script_code, fixed)[0]
            else:
                # 整份重写时，模型可能只回了片段（比如只有辅助函数）：少了任何一个原有测试就不收，宁可保留原稿
                candidate = fixed
                if not set(collect_test_functions(script_code)) <= set(collect_test_functions(candidate)):
                    candidate = merge_functions(script_code, fixed)[0]
            # 合并会保留原稿的 import；运行环境里没有的模块（如 Windows 上的 fcntl）在这里去掉，否则永远修不好
            candidate = drop_unavailable_imports(candidate)[0]
            ast.parse(candidate)
            if not collect_test_functions(candidate):
                return tokens, None, bugs
        except Exception:
            return tokens, None, bugs
        re_audit = validate_generation_grounding(
            test_cases=state.get("valid_cases") or [],
            script_code=candidate,
            retrieved_docs=state.get("retrieved_docs") or [],
            known_openapi_docs=state.get("known_openapi_docs") or [],
        )
        if re_audit.ungrounded_endpoints or (state.get("target_type") == "ui" and XPATH_BAN_RE.search(candidate)):
            return tokens, None, bugs
        quality = audit_script(candidate)
        if quality.empty_tests:  # 修成了空壳（比如改成 skip）就不要
            candidate = remove_functions(candidate, set(quality.empty_tests))
        return tokens, candidate, bugs

    async def _node_smoke_and_persist(self, state: GenerationGraphState) -> dict[str, Any]:
        script_code = state.get("script_code") or ""
        smoke_passed = False
        smoke_output = "未启用靶机在线冒烟或执行器未挂载"
        extra_tokens = 0
        extra_ms = 0.0

        # 先做 Python AST 语法校验
        syntax_ok = True
        dropped_modules: list[str] = []
        try:
            ast.parse(script_code)
            # 运行环境里没有的模块（如 Windows 上的 fcntl）会让整份脚本收集失败；先去掉，用到它的测试再单独修
            script_code, dropped_modules = drop_unavailable_imports(script_code)
        except SyntaxError as exc:
            syntax_ok = False
            smoke_output = f"SyntaxError: {exc}"

        questions = list(state.get("assumptions_and_questions") or [])
        if dropped_modules:
            questions.append(f"[运行环境] 脚本导入了运行环境里没有的模块 {', '.join(dropped_modules)}，已去掉；用到它的测试会单独修复或隔离。")
        valid_cases = list(state.get("valid_cases") or [])
        quarantined = list(state.get("quarantined_cases") or [])
        if (
            state.get("run_smoke_check", True)
            and self.runner is not None
            and syntax_ok
            and not state.get("ungrounded_endpoints")
            and collect_test_functions(script_code)
        ):
            live_fix = bool(state.get("use_live_llm", True) and is_llm_configured())
            system_bugs: dict[str, str] = {}
            exec_res = await self._smoke(script_code, state, "gen-smoke")
            smoke_output = (exec_res["stdout"] + "\n" + exec_res["stderr"]).strip()
            fix_start = perf_counter()
            # 健康系统上失败的测试逐个修：只把失败的函数和报错给模型，改完按函数名替换，最多两轮
            for _ in range(SMOKE_REPAIR_ROUNDS if live_fix else 0):
                # 已经判定是系统 bug 的不用再修；只剩它们在红就可以停了
                if exec_res["passed"] or not (set(failed_tests(smoke_output)) - set(system_bugs)) and failed_tests(smoke_output):
                    break
                tokens, candidate, bugs = self._repair_failing_tests(script_code, smoke_output, exec_res, state)
                extra_tokens += tokens
                system_bugs.update(bugs)
                if candidate is None:
                    break
                script_code = candidate
                exec_res = await self._smoke(script_code, state, "gen-smoke-retry")
                smoke_output = (exec_res["stdout"] + "\n" + exec_res["stderr"]).strip()
            if live_fix:
                extra_ms = round((perf_counter() - fix_start) * 1000.0, 2)

            # 修不好的测试单独隔离：在健康系统上就红的测试留在套件里，只会在回归时制造误报、遮住其他检查
            still_failing = set(failed_tests(smoke_output)) & set(collect_test_functions(script_code))
            if not exec_res["passed"] and still_failing and still_failing != set(collect_test_functions(script_code)):
                script_code = remove_functions(script_code, still_failing)
                titles = {c.get("test_function"): c.get("title") for c in valid_cases}
                for name in sorted(still_failing):
                    if name in system_bugs:
                        questions.insert(0, f"[发现 bug] {titles.get(name) or name}：{system_bugs[name]}")
                    else:
                        questions.append(f"[试跑没过] {titles.get(name) or name}：在被测系统上失败，没能判断是测试写错还是系统的问题，已移出套件，请人工看一下。")
                valid_cases, dropped = _split_cases_by_tests(valid_cases, still_failing)
                quarantined += [{**c, "quarantine_reason": "SYSTEM_BUG" if c.get("test_function") in system_bugs else "FAILS_ON_TARGET"} for c in dropped]
                exec_res = await self._smoke(script_code, state, "gen-smoke-final")
                smoke_output = (exec_res["stdout"] + "\n" + exec_res["stderr"]).strip()
            smoke_passed = bool(exec_res["passed"])
        elif syntax_ok and not state.get("ungrounded_endpoints") and collect_test_functions(script_code):
            smoke_passed = True
            smoke_output = "AST 静态编译与契约 Grounding 门禁通过"

        total_tokens = int(state.get("tokens_used") or 0) + extra_tokens
        total_gen_ms = round(float(state.get("generation_ms") or 0.0) + extra_ms, 2)

        saved = self.store.create_suite(
            {
                "tenant_id": state.get("tenant_id") or "default",
                "creator_id": state.get("creator_id") or "qa_alice",
                "title": state["title"],
                "requirement_input": state["requirement_input"],
                "target_type": state.get("target_type") or "api",
                "role_required": state.get("role_required") or "member_a",
                "exclusive_env": bool(state.get("exclusive_env", False)),
                "visibility_tier": state.get("visibility_tier") or "pending_review",
                "target_version": state.get("target_version") or "v1.0",
                "cases": valid_cases,
                "assumptions_and_questions": questions,
                "evidence_chunks": state.get("evidence_chunks") or [],
                "script_code": script_code,
                "smoke_passed": smoke_passed,
                "smoke_output": smoke_output,
                "tokens_used": total_tokens,
                "generation_ms": total_gen_ms,
            }
        )
        return {
            "script_code": script_code,
            "valid_cases": valid_cases,
            "quarantined_cases": quarantined,
            "assumptions_and_questions": questions,
            "smoke_passed": smoke_passed,
            "smoke_output": smoke_output,
            "tokens_used": total_tokens,
            "generation_ms": total_gen_ms,
            "saved_suite": saved,
        }

    async def generate(
        self,
        *,
        title: str,
        requirement_input: str,
        target_type: str = "api",
        role_required: str = "member_a",
        exclusive_env: bool = False,
        visibility_tier: str = "pending_review",
        target_version: str = "v1.0",
        tenant_id: str = "default",
        creator_id: str = "qa_alice",
        run_smoke_check: bool = True,
        use_live_llm: bool = True,
    ) -> dict[str, Any]:
        profile = load_profile(self.store, tenant_id)
        if role_required not in profile.role_keys:
            role_required = profile.primary_role
        final_state = await self.graph.ainvoke(
            {
                "tenant_id": tenant_id,
                "creator_id": creator_id,
                "title": title,
                "requirement_input": requirement_input,
                "target_type": target_type,
                "role_required": role_required,
                "exclusive_env": exclusive_env,
                "visibility_tier": visibility_tier,
                "target_version": target_version,
                "run_smoke_check": run_smoke_check,
                "use_live_llm": use_live_llm,
            }
        )
        return {
            "suite": final_state["saved_suite"],
            "valid_cases_count": len(final_state.get("valid_cases") or []),
            "quarantined_cases": final_state.get("quarantined_cases") or [],
            "ungrounded_endpoints": final_state.get("ungrounded_endpoints") or [],
            "grounding_passed": final_state.get("grounding_passed", False),
            "smoke_passed": final_state.get("smoke_passed", False),
            "tokens_used": final_state.get("tokens_used", 0),
            "generation_ms": final_state.get("generation_ms", 0.0),
        }
