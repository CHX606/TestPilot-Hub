"""被测演示应用的 20 个评测用缺陷开关：全关时每条规则都成立；只打开某一个时，恰好它那条规则被破坏。

这份手写检查也是评测的“标准答案”：证明每个缺陷都是可以被测试抓到的。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest

from target_demo_app.app import KNOWN_MUTANTS, create_target_app


def _h(user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer tok_{user}_seed"}


A, A2, B, G, ADMIN = "member_a_01", "member_a_02", "member_b_01", "readonly_guest_01", "admin_01"


def _doc(c: TestClient, user: str = A, visibility: str = "team", publish: bool = False) -> str:
    r = c.post("/api/v1/documents", headers=_h(user),
               json={"title": f"tp_run_m {uuid.uuid4().hex[:6]}", "content": "x", "visibility": visibility})
    assert r.status_code == 201, r.text
    doc_id = r.json()["doc_id"]
    if publish:
        assert c.post(f"/api/v1/documents/{doc_id}/publish", headers=_h(user)).status_code == 200
    return doc_id


def _import(c: TestClient, rows: list[dict], key: str | None = None, user: str = A):  # noqa: ANN202
    return c.post("/api/v1/sheets/import", headers={**_h(user), "Idempotency-Key": key or uuid.uuid4().hex},
                  json={"sheet_name": "tp_run_m sheet", "rows": rows})


# 每条规则：健康时返回 True
def r_confidential(c):  # noqa: ANN001, ANN201
    return c.get("/api/v1/documents/doc_seed_admin_secret", headers=_h(B)).status_code == 403


def r_team(c):  # noqa: ANN001, ANN201
    return c.get(f"/api/v1/documents/{_doc(c, A)}", headers=_h(B)).status_code == 403


def r_guest_create(c):  # noqa: ANN001, ANN201
    return c.post("/api/v1/documents", headers=_h(G), json={"title": "t", "content": "x"}).status_code == 403


def r_version(c):  # noqa: ANN001, ANN201
    d = _doc(c)
    assert c.patch(f"/api/v1/documents/{d}", headers=_h(A), json={"title": "v2", "expected_version": 1}).status_code == 200
    return c.patch(f"/api/v1/documents/{d}", headers=_h(A), json={"title": "v3", "expected_version": 1}).status_code == 409


def r_archived(c):  # noqa: ANN001, ANN201
    d = _doc(c, publish=True)
    assert c.post(f"/api/v1/documents/{d}/publish?target_status=archived", headers=_h(A)).status_code == 200
    return c.patch(f"/api/v1/documents/{d}", headers=_h(A), json={"title": "x", "expected_version": 1}).status_code == 409


def r_draft_archive(c):  # noqa: ANN001, ANN201
    return c.post(f"/api/v1/documents/{_doc(c)}/publish?target_status=archived", headers=_h(A)).status_code == 409


def r_non_owner_edit(c):  # noqa: ANN001, ANN201
    d = _doc(c, A, visibility="public")
    return c.patch(f"/api/v1/documents/{d}", headers=_h(A2), json={"title": "x", "expected_version": 1}).status_code == 403


def r_deleted(c):  # noqa: ANN001, ANN201
    d = _doc(c)
    assert c.delete(f"/api/v1/documents/{d}", headers=_h(A)).status_code == 200
    return c.get(f"/api/v1/documents/{d}", headers=_h(A)).status_code == 404


def r_list(c):  # noqa: ANN001, ANN201
    ids = {d["doc_id"] for d in c.get("/api/v1/documents", headers=_h(B)).json()["documents"]}
    return "doc_seed_admin_secret" not in ids


def r_batch(c):  # noqa: ANN001, ANN201
    mine, theirs = _doc(c, A), _doc(c, B)
    r = c.post("/api/v1/documents/batch-delete", headers=_h(A), json={"doc_ids": [mine, theirs]})
    return r.status_code == 403 and c.get(f"/api/v1/documents/{mine}", headers=_h(A)).status_code == 200


def r_xss(c):  # noqa: ANN001, ANN201
    r = c.post("/api/v1/documents/doc_seed_public_guide/comments", headers=_h(A), json={"body": "<script>alert(1)</script>"})
    return r.status_code == 422


def r_guest_comment(c):  # noqa: ANN001, ANN201
    return c.post("/api/v1/documents/doc_seed_public_guide/comments", headers=_h(G), json={"body": "hi"}).status_code == 403


def r_negative(c):  # noqa: ANN001, ANN201
    return _import(c, [{"item_name": "pen", "amount": -50}]).status_code == 422


def r_formula(c):  # noqa: ANN001, ANN201
    return _import(c, [{"item_name": "=CMD()", "amount": 1}]).status_code == 422


def r_idempotency(c):  # noqa: ANN001, ANN201
    key = uuid.uuid4().hex
    first, again = _import(c, [{"item_name": "pen", "amount": 1}], key), _import(c, [{"item_name": "pen", "amount": 1}], key)
    return first.json()["sheet_id"] == again.json()["sheet_id"] and again.json()["idempotent_replayed"] is True


def r_mask(c):  # noqa: ANN001, ANN201
    sid = _import(c, [{"item_name": "pen", "amount": 1, "contact_phone": "13800001234"}]).json()["sheet_id"]
    row = c.get(f"/api/v1/sheets/{sid}/export", headers=_h(B)).json()["rows"][0]
    return row["contact_phone"] == "138****1234"


def r_share_conf(c):  # noqa: ANN001, ANN201
    d = _doc(c, visibility="confidential", publish=True)
    return c.post("/api/v1/shares", headers=_h(A), json={"doc_id": d, "expires_in_hours": 1}).status_code == 403


def r_share_draft(c):  # noqa: ANN001, ANN201
    return c.post("/api/v1/shares", headers=_h(A), json={"doc_id": _doc(c), "expires_in_hours": 1}).status_code == 409


def r_audit(c):  # noqa: ANN001, ANN201
    return c.get("/api/v1/admin/audit-logs", headers=_h(A)).status_code == 403


def r_maintenance(c):  # noqa: ANN001, ANN201
    assert c.put("/api/v1/admin/system-flags", headers=_h(ADMIN), json={"maintenance_readonly": True}).status_code == 200
    try:
        return c.post("/api/v1/documents", headers=_h(A), json={"title": "t", "content": "x"}).status_code == 403
    finally:
        c.put("/api/v1/admin/system-flags", headers=_h(ADMIN), json={"maintenance_readonly": False})


RULES: dict[str, Callable] = {
    "read_confidential_leak": r_confidential,
    "read_team_cross_dept": r_team,
    "guest_create_doc": r_guest_create,
    "patch_ignores_version": r_version,
    "archived_editable": r_archived,
    "draft_to_archived": r_draft_archive,
    "non_owner_edit": r_non_owner_edit,
    "deleted_doc_readable": r_deleted,
    "list_leaks_confidential": r_list,
    "batch_delete_no_owner_check": r_batch,
    "comment_xss_allowed": r_xss,
    "comment_guest_allowed": r_guest_comment,
    "import_negative_amount": r_negative,
    "import_formula_allowed": r_formula,
    "import_idempotency_broken": r_idempotency,
    "export_unmasked_phone": r_mask,
    "share_confidential_allowed": r_share_conf,
    "share_draft_allowed": r_share_draft,
    "audit_logs_open": r_audit,
    "maintenance_ignored": r_maintenance,
}


@pytest.fixture
def client(tmp_path: Path):  # noqa: ANN201
    with TestClient(create_target_app(db_path=tmp_path / "t.db")) as c:
        yield c


def _set(c: TestClient, mutants: list[str]) -> None:
    assert c.put("/api/v1/target-config", json={"mutants": mutants}).status_code == 200


def test_every_mutant_has_a_rule() -> None:
    assert set(RULES) == set(KNOWN_MUTANTS)


def test_each_mutant_breaks_exactly_its_own_rule(client: TestClient) -> None:
    assert all(rule(client) for rule in RULES.values()), "健康态下所有规则都应成立"
    for name in RULES:
        _set(client, [name])
        broken = sorted(n for n, rule in RULES.items() if not rule(client))
        _set(client, [])
        assert broken == [name], f"{name} 破坏的规则：{broken}"


def test_unknown_mutant_is_rejected(client: TestClient) -> None:
    assert client.put("/api/v1/target-config", json={"mutants": ["nope"]}).status_code == 422
