"""可重放探测：占位符、取值、检查、重放。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
import socket
import threading
import time
from typing import Any

import httpx
import pytest
import uvicorn

from back.execution.probe import ProbeError, Prober, compare, dig, fill, needed_steps, replay
from benchmarks.hunt_eval.booking_app import ROLES, app

TOKENS = {k: t for k, (_, t) in ROLES.items()}


@contextmanager
def _serve(served: Any) -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(served, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        try:
            httpx.get(f"http://127.0.0.1:{port}/openapi.json")
            break
        except httpx.HTTPError:
            time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(5)


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with _serve(app) as base:
        yield base


def test_placeholders() -> None:
    names = {"before": 5000, "room": "rm_1"}
    assert fill("{{before - 1200*2}}", names) == 2600  # 整个就是占位符：保留数字
    assert fill("/api/rooms/{{room}}/x", names) == "/api/rooms/rm_1/x"
    t = datetime.fromisoformat(fill("{{t:+5d@10:00@+08:00}}", names))
    assert (t.hour, t.utcoffset().total_seconds()) == (10, 8 * 3600)
    assert fill("{{t:+1d@02:00@Z}}", names).endswith("Z") and len(fill("{{date:+1d}}", names)) == 10
    for bad in ("{{nope}}", "{{__import__('os')}}", "{{t:tomorrow}}", "{{before.real}}"):
        with pytest.raises(ProbeError):
            fill(bad, names)


def test_dig_and_compare() -> None:
    data = {"items": [{"id": 1, "tags": ["a"]}, {"id": 2, "tags": ["b", "c"]}], "total": 2}
    assert dig(data, "$.items[*].id") == [1, 2] and dig(data, "$.items[1].id") == 2 and dig(data, "$.items[-1].tags[0]") == "b"
    assert dig(data, "sum($.items[*].id)") == 3 and dig(data, "len($.items)") == 2 and dig(data, "$.items[*].tags[*]") == ["a", "b", "c"]
    missing = dig(data, "$.nope.x")
    assert compare(missing, "absent", None) and not compare(missing, "eq", 1) and compare(missing, "not_contains", "x")
    assert compare([201, 409, 409], "count_eq", 1, 201) and compare([3, 2], "sorted", "desc") and not compare([1, 1], "unique", None)
    assert compare(100, "eq", 100.0) and not compare("x", "gt", 1)


BOOK = [
    {"id": "room", "as": "admin", "method": "POST", "path": "/api/rooms", "json": {"name": "{{run}}", "capacity": 4, "price_per_hour": 10000}, "save": {"room": "$.room_id"}},
    {"id": "b", "as": "staff_rd", "method": "POST", "path": "/api/bookings",
     "json": {"room_id": "{{room}}", "title": "{{run}}", "start": "{{t:+5d@10:00@+08:00}}", "end": "{{t:+5d@11:00@+08:00}}", "attendees": 5}},
]


def test_replay_finds_the_bug_and_goes_green_when_fixed(url: str) -> None:
    checks = [{"step": "b", "path": "status", "op": "eq", "value": 422}]
    httpx.put(f"{url}/__bugs", json=["capacity_plus_one"])
    got = replay(url, TOKENS, BOOK, checks)
    assert got["error"] == "" and got["failed"][0]["actual"] == "201" and got["trace"][1]["as"] == "staff_rd"
    assert "tok_" not in str(got)  # 记录里不能带令牌
    httpx.put(f"{url}/__bugs", json=[])
    assert replay(url, TOKENS, BOOK, checks)["failed"] == []


def test_parallel_and_bad_steps(url: str) -> None:
    httpx.put(f"{url}/__bugs", json=[])
    steps = [BOOK[0], {**BOOK[1], "json": {**BOOK[1]["json"], "attendees": 2}, "parallel": 6}]
    assert replay(url, TOKENS, steps, [{"step": "b", "path": "statuses", "op": "count_eq", "of": 201, "value": 1}])["failed"] == []
    assert "path" in replay(url, TOKENS, [{"path": "http://evil.test/"}], [])["error"]
    assert "角色" in replay(url, TOKENS, [{"as": "root", "path": "/api/me"}], [])["error"]
    with pytest.raises(ProbeError):
        Prober(url, TOKENS).check({"step": "nope"})


def test_only_the_steps_that_matter_are_kept() -> None:
    history = [{"id": "a", "path": "/a", "save": {"x": "$.id"}}, {"id": "n", "path": "/noise"}, {"id": "b", "path": "/b/{{x}}", "save": {"y": "$.id"}}, {"id": "c", "path": "/c/{{y}}"}]
    assert [s["id"] for s in needed_steps(history, 3)] == ["a", "b", "c"]
