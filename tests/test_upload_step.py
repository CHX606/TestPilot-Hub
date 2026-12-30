"""接口测试里的上传：文件由平台现做，按表单发；后台处理的等它做完，再接着测。"""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
import json
import re
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
import pytest

from back.execution import probe
from back.execution.made_files import make_file
from back.execution.probe import ProbeError, Prober, replay, sent
from back.workflows.api_spec import compact_spec
from back.workflows.bug_hunt import BugHunter
from tests.test_bug_hunt import DONE, Fake
from tests.test_probe import _serve

archive = FastAPI()
TOKENS = {"alice": "a", "bob": "b"}
docs: dict[str, dict[str, Any]] = {}
asked: dict[str, int] = {}


@archive.post("/docs")
async def add(document: Annotated[UploadFile, File()], authorization: Annotated[str, Header()], title: Annotated[str, Form()] = "",
              tags: Annotated[list[int] | None, Form()] = None, extra: Annotated[str, Form()] = "{}") -> str:
    body = await document.read()
    key = hashlib.sha256(body).hexdigest()
    if key in docs:
        raise HTTPException(409, "传过一样的文件了")
    docs[key] = {"id": key, "owner": authorization[-1], "name": document.filename, "type": document.content_type, "size": len(body), "title": title, "tags": tags, "extra": json.loads(extra)}
    return key


@archive.get("/tasks/{key}")
def task(key: str) -> dict[str, Any]:
    asked[key] = asked.get(key, 0) + 1
    return {"status": "done", "doc": key} if asked[key] > 1 else {"status": "pending"}


@archive.get("/docs/{key}")
def read(key: str) -> dict[str, Any]:  # 故意留的 bug：不看是谁的
    return docs[key]


@archive.get("/locked")
def locked() -> None:
    raise HTTPException(403, "不给看")


@pytest.fixture(scope="module")
def base() -> Iterator[str]:
    with _serve(archive) as url:
        yield url


UPLOAD = {"id": "up", "as": "alice", "method": "POST", "path": "/docs", "headers": {"content-type": "multipart/form-data"}, "save": {"task": "$"},
          "files": [{"field": "document", "name": "合同.pdf"}], "json": {"title": "三月", "tags": [1, 2], "extra": {"a": True}, "none": None}}
WAIT = {"id": "wait", "as": "alice", "method": "GET", "path": "/tasks/{{task}}", "until": {"path": "$.status", "op": "eq", "value": "done"}, "save": {"doc": "$.doc"}}
PEEK = {"id": "peek", "as": "bob", "method": "GET", "path": "/docs/{{doc}}"}
HIDDEN = {"step": "peek", "path": "status", "op": "in", "value": [403, 404]}


def test_upload_goes_out_as_a_form_and_waits_for_the_background_job(base: str) -> None:
    p = Prober(base, TOKENS)
    up = p.run(UPLOAD)
    assert up["status"] == 200, up["text"]
    assert p.run(WAIT)["json"]["status"] == "done"
    got = p.run(PEEK)["json"]
    assert (got["name"], got["type"], got["title"], got["tags"], got["extra"]) == ("合同.pdf", "application/pdf", "三月", [1, 2], {"a": True})
    assert up["request"]["files"] == UPLOAD["files"] and "合同.pdf" in sent(up["request"])
    assert p.run({**UPLOAD, "id": "again"})["status"] == 409  # 同一次运行里同名的内容一样，才测得了“重复上传”


def test_every_replay_uploads_new_content(base: str) -> None:
    """系统会拒绝重复文件：重放时内容要跟着换，不然第二遍必定失败。"""
    for _ in range(2):
        got = replay(base, TOKENS, [UPLOAD, WAIT, PEEK], [HIDDEN])
        assert not got["error"] and [t["status"] for t in got["trace"]] == [200, 200, 200] and got["failed"]


def test_waiting_gives_up_and_says_so(base: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probe, "MAX_WAIT", 0)
    p = Prober(base, TOKENS)
    p.run(UPLOAD)
    assert p.run({**WAIT, "until": {"path": "$.status", "op": "eq", "value": "没有这个状态"}})["late"]
    monkeypatch.setattr(probe, "MAX_WAIT", 60)
    assert p.run({**PEEK, "path": "/locked", "until": WAIT["until"]})["status"] == 403  # 没权限的再等也不会变，马上停
    for bad in ({**UPLOAD, "until": WAIT["until"]}, {**WAIT, "until": "done"}, {**UPLOAD, "files": [{"name": "a.txt"}]}, {**UPLOAD, "json": [1]}, {**UPLOAD, "files": [{"field": "document", "name": "a.pdf", "text": "中文"}]}):
        with pytest.raises(ProbeError):
            p.run(bad)


@pytest.mark.parametrize("kb", [None, 1, 40])
def test_pdf_is_well_formed_at_any_size(kb: int | None) -> None:
    data = make_file({"name": "a.pdf", "text": "total (1) \\ 2", **({} if kb is None else {"kb": kb})})["buffer"]
    assert kb is None or len(data) == kb * 1024
    at = int(re.search(rb"startxref\n(\d+)", data)[1])
    assert data[at:].startswith(b"xref") and rb"(total \(1\) \\ 2)" in data
    for n, offset in enumerate(re.findall(rb"(\d{10}) 00000 n", data), 1):
        assert data[int(offset):].startswith(b"%d 0 obj" % n)


def test_text_files_carry_the_words_and_the_exact_size() -> None:
    assert make_file({"name": "a.txt", "text": "发票"})["buffer"].decode() == "发票\n"
    big = make_file({"name": "a.txt", "text": "invoice", "kb": 3})["buffer"]
    assert len(big) == 3072 and big.startswith(b"invoice\n")
    png = make_file({"name": "a.png", "kb": 5})["buffer"]
    assert len(png) == 5120 and png.endswith(b"IEND\xaeB`\x82")  # 后面多出东西，有的系统会当成坏图
    assert make_file({"name": "a.png"}, "tp1")["buffer"] != make_file({"name": "a.png"}, "tp2")["buffer"]


def test_hunt_finds_a_bug_that_needs_an_upload(base: str) -> None:
    bug = {"title": "别人的文档也能看", "rule": "只有所有者能看文档。", "severity": "critical", "steps": [UPLOAD, WAIT, PEEK], "checks": [HIDDEN]}
    fake = Fake({"hunt-access": [{"plan": [], "steps": [UPLOAD, WAIT, PEEK], "bugs": [bug]}, DONE], "hunt-judge": [{"verdicts": [{"id": "B1", "verdict": "bug"}]}]})
    spec = compact_spec(archive.openapi())
    assert "POST /docs — Add（要上传文件，文件字段：document）" in spec
    out = BugHunter(base_url=base, roles=[("alice", "", "a"), ("bob", "", "b")], docs="只有所有者能看文档。", spec=spec, ask=fake).run()
    assert [b["title"] for b in out["bugs"]] == ["别人的文档也能看"]
    assert "合同.pdf" in next(t for k, t in fake.seen if k == "hunt-judge")


def test_old_and_optional_file_fields_are_recognised() -> None:
    old = {"swagger": "2.0", "paths": {"/a": {"post": {"parameters": [{"name": "pic", "in": "formData", "type": "file"}]}}}}
    many = {"anyOf": [{"type": "array", "items": {"type": "string", "contentMediaType": "application/octet-stream"}}, {"type": "null"}]}
    new = {"openapi": "3.1.0", "paths": {"/a": {"post": {"requestBody": {"content": {"multipart/form-data": {"schema": {"properties": {"pics": many, "note": {"type": "string"}}}}}}}}}}
    assert "文件字段：pic）" in compact_spec(old) and "文件字段：pics）" in compact_spec(new)
