"""Exercise the release workflow with a recorded model response and real SQLite."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from langchain_core.messages import AIMessage

from back.api import create_app
from back.workflows import generation_graph as generation
from back.workflows.locator_healing import propose_locator_update


@pytest.fixture
def review_client(tmp_path, monkeypatch):
    monkeypatch.setenv("TESTPILOT_DB_PATH", str(tmp_path / "review.db"))
    doc = Document(page_content="List documents", metadata={
        "chunk_id": "docs:list", "http_method": "GET", "endpoint_path": "/api/v1/documents",
    })
    monkeypatch.setattr(generation.TestKnowledgeService, "retrieve",
                        lambda *args, **kwargs: SimpleNamespace(documents=[doc]))
    monkeypatch.setattr(generation.TestGenerationWorkflow, "_load_known_openapi_docs",
                        lambda self, tenant_id: [doc])
    model = Mock()
    monkeypatch.setattr(generation, "build_chat_model", lambda **_: model)
    with TestClient(create_app()) as client:
        yield client, model


def reply(model, citation):
    import json
    model.invoke.return_value = AIMessage(content=json.dumps({
        "cases": [{"case_id": "list", "title": "List documents", "endpoint": "GET /api/v1/documents",
                   "evidence_chunk_ids": [citation]}],
        "script_code": "def test_list(tp_http):\n    assert tp_http.get('/api/v1/documents').status_code == 200",
        "assumptions_and_questions": [],
    }))


def test_create_review_and_conflict(review_client):
    client, model = review_client
    reply(model, "docs:list")
    body = {"title": "List", "requirement_input": "Show documents"}
    response = client.post("/api/suites/generate", json=body)
    response.raise_for_status()
    suite = response.json()["saved_suite"]
    assert suite["status"] == "PENDING_REVIEW"
    path = "/api/suites/" + suite["suite_id"]
    assert client.get(path).status_code == 200
    review = {"reviewer_id": "reviewer", "expected_version": suite["version"]}
    assert client.post(path + "/approve", json=review).json()["status"] == "APPROVED"
    assert client.post(path + "/approve", json=review).status_code == 409


def test_missing_evidence_is_quarantined(review_client):
    client, model = review_client
    reply(model, "unrelated:chunk")
    data = client.post("/api/suites/generate", json={
        "title": "List", "requirement_input": "Show documents",
    }).json()
    assert not data["grounding_passed"]
    assert data["quarantined_cases"]
    assert data["saved_suite"] is None


def test_locator_update_preserves_assertion():
    script = 'page.get_by_role("button", name="确认保存").click()\nassert saved'
    healed, _ = propose_locator_update(script, 'button "立即创建"')
    assert 'name="立即创建"' in healed
    assert 'assert saved' in healed
