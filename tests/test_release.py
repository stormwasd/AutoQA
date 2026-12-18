import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from autoqa import planner, runners
from autoqa.api import app
from autoqa.auth import password_hash
from autoqa.db import Base, Job, User, engine, transaction
from autoqa.jobs import execute
from autoqa.schemas import Case, PlanDraft, ReleaseInput
from autoqa.settings import settings

SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Approvals", "version": "1"},
    "paths": {
        "/status": {
            "get": {
                "responses": {
                    "200": {
                        "description": "OK",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["status"],
                                    "properties": {"status": {"type": "string"}},
                                }
                            }
                        },
                    }
                }
            }
        }
    },
}


class Sample(BaseHTTPRequestHandler):
    state = "returned"

    def do_GET(self):
        if self.path == "/status":
            body = json.dumps({"status": self.state}).encode()
            mime = "application/json"
        else:
            body = b"<html><h1>Approvals</h1></html>"
            mime = "text/html"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def target():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Sample)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    target = (
        settings()
        .targets["local"]
        .model_copy(update={"base_url": f"http://127.0.0.1:{server.server_port}"})
    )
    previous = settings().targets["local"]
    settings().targets["local"] = target
    try:
        yield target
    finally:
        settings().targets["local"] = previous
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def client():
    Base.metadata.create_all(engine)
    username = uuid4().hex
    with transaction() as db:
        db.add(User(username=username, password_hash=password_hash("local-test-account")))
    client = TestClient(app)
    assert client.post(
        "/api/login", json={"username": username, "password": "local-test-account"}
    ).is_success
    return client


def make_release(client, version):
    attachment = client.post(
        "/api/uploads/openapi", files={"file": ("api.json", json.dumps(SPEC), "application/json")}
    )
    assert attachment.is_success, attachment.text
    return client.post(
        "/api/releases",
        json={
            "title": "报销审批",
            "version": version,
            "target": "local",
            "changes": "审批退回后重新提交",
            "openapi_artifact_id": attachment.json()["id"],
        },
    ).json()["id"]


def api_case():
    return {
        "id": "approval-state",
        "kind": "api",
        "title": "状态已更新",
        "priority": "high",
        "source": "审批规则",
        "expected": "审批通过",
        "requests": [
            {
                "path": "/status",
                "validate_contract": True,
                "checks": [{"pointer": "/status", "equals": "approved"}],
            }
        ],
    }


def job_id(run_id, case_id):
    from sqlalchemy import select

    with transaction() as db:
        return db.scalar(select(Job.id).where(Job.run_id == run_id, Job.case_id == case_id))


def test_release_review_failure_retest_and_deduplication(client, target, monkeypatch):
    monkeypatch.setattr("autoqa.jobs.inline", None)
    Sample.state = "returned"
    start = make_release(client, "1.0")
    fixed = make_release(client, "1.1")
    base = f"/api/releases/{start}"
    response = client.post(base + "/plans", json={"cases": [api_case()]})
    assert response.is_success, response.text
    body = {"plan_id": response.json()["id"]}
    headers = {"Idempotency-Key": uuid4().hex}
    assert client.post(base + "/runs", json=body, headers=headers).status_code == 409
    assert client.post(base + "/approve", json=body).is_success
    first = client.post(base + "/runs", json=body, headers=headers)
    assert first.is_success, first.text
    run_id = first.json()["id"]
    assert client.post(base + "/runs", json=body, headers=headers).json()["id"] == run_id
    execute(job_id(run_id, "approval-state"))
    report = client.get(f"/api/runs/{run_id}").json()
    result = report["cases"][0]["job"]["result"]
    assert result["outcome"] == "failed"
    assert (
        client.get("/api/artifacts/" + result["artifacts"]["requests.json"]).json()[0]["contract"]
        == "passed"
    )
    assert client.post("/api/defects", json={"run_id": run_id, "case_id": "approval-state"}).is_success
    Sample.state = "approved"
    next_run = client.post(
        f"/api/runs/{run_id}/retest",
        json={"release_id": fixed, "case_id": "approval-state"},
        headers={
            "Idempotency-Key": uuid4().hex,
        },
    )
    assert next_run.is_success, next_run.text
    next_id = next_run.json()["id"]
    execute(job_id(next_id, "approval-state"))
    assert client.get(f"/api/runs/{next_id}").json()["counts"] == {"passed": 1}
    assert next_run.json()["retry_of"] == run_id


def test_plan_uses_change_context_and_validates_model_response(target, monkeypatch):
    cfg = settings()
    monkeypatch.setattr(cfg, "model_base_url", "https://model.example/v1")
    monkeypatch.setattr(cfg, "model_name", "test")
    seen = []

    def model(request):
        payload = json.loads(request.content)
        context = json.loads(payload["messages"][1]["content"])
        seen.append(context)
        case = {
            "id": "check",
            "title": context["changes"],
            "kind": "manual",
            "source": "需求",
            "expected": "需确认",
            "pending_reason": "缺少验收条件",
        }
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps({"cases": [case]})}}]}
        )

    original = httpx.Client
    monkeypatch.setattr(
        planner.httpx, "Client", lambda **_: original(transport=httpx.MockTransport(model))
    )
    plans = [
        planner.generate(
            ReleaseInput(title="审批", version="1", target="local", changes=change),
            target,
            SPEC,
        )
        for change in ("审批退回规则", "列表布局")
    ]
    assert plans[0].cases[0].title != plans[1].cases[0].title
    assert seen[0]["api_operations"] == [{"path": "/status", "method": "GET", "summary": ""}]
    with pytest.raises(ValueError, match="依赖"):
        PlanDraft.model_validate({"cases": [{**api_case(), "depends_on": ["missing"]}]})


@pytest.mark.skipif(os.environ.get("AUTOQA_TEST_BROWSER") != "1", reason="需要已安装的 Chromium")
def test_browser_and_visual_evidence(target):
    case = Case(
        id="home",
        title="主页",
        kind="web",
        source="冒烟用例",
        expected="主页标题可见",
        steps=[
            {"action": "goto", "path": "/"},
            {"action": "text", "locator": "h1", "value": "Approvals"},
        ],
    )
    run = runners.browser_test(case, target, None, None)
    assert run.result.outcome == "passed"
    assert "trace.zip" in run.files
    png = io.BytesIO()
    Image.new("RGB", (1280, 720), "#ffffff").save(png, "PNG")
    from autoqa.schemas import Reference

    reference = Reference(name="主页", path="/", state="空白", artifact_id="a" * 32)
    run = runners.browser_test(case, target, reference, png.getvalue())
    assert run.result.outcome == "pending"
    assert run.result.metrics["different_pixel_percent"] > 0
    assert "diff.png" in run.files


def test_locust_metrics(target):
    case = Case(
        id="load",
        title="状态吞吐",
        kind="load",
        source="性能目标",
        expected="故障率为零",
        load={"path": "/status", "users": 1, "seconds": 5, "p95_ms": 2000, "error_rate_percent": 0},
    )
    result = runners.performance_test(case, target).result
    assert result.outcome == "passed", result
    assert result.metrics["requests"] > 0
