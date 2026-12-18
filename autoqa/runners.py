import io
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx
from openapi_core import OpenAPI
from openapi_core.contrib.requests import RequestsOpenAPIRequest, RequestsOpenAPIResponse
from openapi_core.exceptions import OpenAPIError
from PIL import Image, ImageChops, ImageOps
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright
from requests import Request
from requests import Response as RequestsResponse

from .schemas import Case, JobResult, Reference, RequestSpec
from .settings import Target, origin


@dataclass
class Execution:
    result: JobResult
    files: dict[str, tuple[bytes, str]] = field(default_factory=dict)


def target_url(target: Target, path: str) -> str:
    return origin(target.base_url) + path


def secret_value(secrets: dict[str, str], name: str) -> str:
    if name not in secrets:
        raise ValueError("此测试环境缺少用例所需的凭据")
    return secrets[name]


def headers(secrets, secret):
    return {"Authorization": "Bearer " + secret_value(secrets, secret)} if secret else {}


def routed_url(url: str, allowed: set[str]) -> bool:
    try:
        return origin(url) in allowed
    except ValueError:
        return False


def browser_test(
    case: Case,
    target: Target,
    reference: Reference | None,
    baseline: bytes | None,
    secrets: dict[str, str] | None = None,
):
    files = {}
    uses_secret = any(step.secret for step in case.steps)
    with TemporaryDirectory() as temp, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        options = {}
        if reference:
            options["viewport"] = {"width": reference.width, "height": reference.height}
        context = browser.new_context(service_workers="block", accept_downloads=False, **options)
        allowed = {origin(url) for url in [target.base_url, *target.extra_browser_origins]}
        context.route_web_socket("**/*", lambda socket: socket.close())
        context.route(
            "**/*",
            lambda route: route.continue_() if routed_url(route.request.url, allowed) else route.abort(),
        )
        page = context.new_page()
        page.set_default_timeout(3000)
        page.set_default_navigation_timeout(6000)
        if not uses_secret:
            context.tracing.start(screenshots=True, snapshots=True, sources=False)
        result = JobResult(
            outcome="passed", detail="浏览器断言全部通过", expected=case.expected, actual="断言通过"
        )
        step_number = 0
        try:
            for step_number, step in enumerate(case.steps, 1):
                if step.action == "goto":
                    response = page.goto(target_url(target, step.path), wait_until="domcontentloaded")
                    if response and response.status >= 500:
                        raise ValueError("页面服务返回 5xx")
                elif step.action == "url":
                    expect(page).to_have_url(target_url(target, step.path), timeout=3000)
                else:
                    locator = page.locator(step.locator)
                    if step.action == "click":
                        locator.click()
                    elif step.action == "fill":
                        locator.fill(
                            secret_value(secrets or {}, step.secret) if step.secret else step.value
                        )
                    elif step.action == "visible":
                        expect(locator).to_be_visible(timeout=3000)
                    else:
                        expect(locator).to_contain_text(step.value, timeout=3000)
            if reference:
                if not case.steps:
                    response = page.goto(
                        target_url(target, reference.path), wait_until="domcontentloaded"
                    )
                    if response and response.status >= 500:
                        raise ValueError("页面服务返回 5xx")
                actual = page.screenshot(animations="disabled", timeout=5000)
                result, files = visual_result(case, actual, baseline)
        except AssertionError as exc:
            evidence = "页面断言未满足" if uses_secret else str(exc)[:900]
            result = JobResult(
                outcome="failed",
                detail=f"第 {step_number} 步断言失败",
                expected=case.expected,
                actual=evidence,
            )
        except (PlaywrightError, ValueError) as exc:
            evidence = "浏览器步骤受阻" if uses_secret else str(exc)[:900]
            result = JobResult(
                outcome="blocked",
                detail=f"浏览器执行中断（第 {step_number} 步）",
                expected=case.expected,
                actual=evidence,
            )
        finally:
            if not uses_secret:
                if "actual.png" not in files:
                    try:
                        files["actual.png"] = (page.screenshot(timeout=3000), "image/png")
                    except PlaywrightError:
                        pass
                trace = Path(temp) / "trace.zip"
                context.tracing.stop(path=trace)
                files["trace.zip"] = (trace.read_bytes(), "application/zip")
            browser.close()
    return Execution(result, files)


def visual_result(case: Case, actual: bytes, baseline: bytes):
    files = {"actual.png": (actual, "image/png")}
    with Image.open(io.BytesIO(baseline)) as source, Image.open(io.BytesIO(actual)) as captured:
        before = ImageOps.exif_transpose(source).convert("RGB")
        after = captured.convert("RGB")
        if before.size != after.size:
            return JobResult(
                outcome="pending",
                detail="视口尺寸与原型不同，请人工对照",
                expected=str(before.size),
                actual=str(after.size),
            ), files
        distance = ImageChops.difference(before, after)
        mask = ImageChops.lighter(ImageChops.lighter(*distance.split()[:2]), distance.split()[2])
        changed = sum(mask.histogram()[25:])
        ratio = round(changed * 100 / (after.width * after.height), 2)
        overlay = Image.blend(after, Image.new("RGB", after.size, "#ff4269"), 0.65)
        diff = Image.composite(overlay, after, mask.point(lambda value: 255 if value >= 25 else 0))
        stream = io.BytesIO()
        diff.save(stream, format="PNG")
        files["diff.png"] = (stream.getvalue(), "image/png")
    return JobResult(
        outcome="pending",
        detail="截图已对照，请确认原型差异",
        expected=case.expected,
        actual=f"差异像素占比 {ratio}%",
        metrics={"different_pixel_percent": ratio},
    ), files


def json_pointer(data, pointer):
    for component in pointer.split("/")[1:]:
        key = component.replace("~1", "/").replace("~0", "~")
        if isinstance(data, list):
            if not key.isascii() or not key.isdecimal() or (key.startswith("0") and key != "0"):
                raise KeyError(key)
            data = data[int(key)]
        else:
            data = data[key]
    return data


def validate_contract(spec: OpenAPI, request: RequestSpec, response: httpx.Response):
    actual_request = Request(
        request.method,
        str(response.request.url),
        headers=dict(response.request.headers),
        data=response.request.content,
    ).prepare()
    actual_response = RequestsResponse()
    actual_response.status_code = response.status_code
    actual_response.headers.update(response.headers)
    actual_response._content = response.content
    spec.validate_response(
        RequestsOpenAPIRequest(actual_request), RequestsOpenAPIResponse(actual_response)
    )


def api_test(case: Case, target: Target, document: dict | None, secrets: dict[str, str] | None = None):
    spec = OpenAPI.from_dict(document) if document else None
    observations = []
    result = JobResult(
        outcome="passed", detail="API 断言全部通过", expected=case.expected, actual="断言通过"
    )
    with httpx.Client(timeout=6, follow_redirects=False, trust_env=False) as client:
        for request in case.requests:
            try:
                response = client.request(
                    request.method,
                    target_url(target, request.path),
                    headers=headers(secrets or {}, request.bearer_secret),
                    json=request.body,
                )
            except (httpx.HTTPError, ValueError):
                result = JobResult(outcome="blocked", detail="接口无法调用", expected=case.expected)
                break
            row = {
                "method": request.method,
                "path": urlsplit(request.path).path,
                "expected_status": request.expected_status,
                "status": response.status_code,
                "assertions": [],
                "contract": None,
            }
            observations.append(row)
            problems = []
            if request.expected_status != response.status_code:
                problems.append(f"预期 HTTP {request.expected_status}，实际 HTTP {response.status_code}")
            for assertion in request.checks:
                try:
                    value = json_pointer(response.json(), assertion.pointer)
                    passed = json.dumps(value, sort_keys=True) == json.dumps(
                        assertion.equals, sort_keys=True
                    )
                except (ValueError, KeyError, IndexError, TypeError):
                    passed = False
                row["assertions"].append({"pointer": assertion.pointer, "matched": passed})
                if not passed:
                    problems.append(f"字段 {assertion.pointer or '/'} 对比未通过")
            if request.validate_contract:
                try:
                    validate_contract(spec, request, response)
                    row["contract"] = "passed"
                except OpenAPIError as exc:
                    row["contract"] = type(exc).__name__
                    problems.append(f"响应契约校验未通过（{row['contract']}）")
            if problems:
                result = JobResult(
                    outcome="failed",
                    detail="API 检查未通过",
                    expected=case.expected,
                    actual="；".join(problems),
                )
                break
    files = {
        "requests.json": (
            json.dumps(observations, ensure_ascii=False, indent=2).encode(),
            "application/json",
        )
    }
    return Execution(result, files)


def performance_test(case: Case, target: Target, secrets: dict[str, str] | None = None):
    spec = case.load
    cfg = {
        "base_url": origin(target.base_url),
        "path": spec.path,
        "users": spec.users,
        "seconds": spec.seconds,
        "expected_status": spec.expected_status,
        "headers": headers(secrets or {}, spec.bearer_secret),
    }
    with TemporaryDirectory() as directory:
        target_file = Path(directory) / "result.json"
        env = {
            name: os.environ[name]
            for name in ("PATH", "SystemRoot", "TEMP", "TMP")
            if name in os.environ
        }
        process = subprocess.run(
            [sys.executable, "-m", "autoqa.load_runner", str(target_file)],
            input=json.dumps(cfg),
            text=True,
            capture_output=True,
            check=False,
            timeout=spec.seconds + 20,
            env=env,
        )
        if process.returncode or not target_file.exists():
            return Execution(
                JobResult(outcome="blocked", detail="Locust 执行中断", expected=case.expected)
            )
        metrics = json.loads(target_file.read_bytes())
    if not metrics["requests"]:
        return Execution(JobResult(outcome="blocked", detail="压测没有产生请求", metrics=metrics))
    exceeded = (spec.p95_ms is not None and metrics["p95_ms"] > spec.p95_ms) or (
        spec.error_rate_percent is not None and metrics["error_rate_percent"] > spec.error_rate_percent
    )
    outcome = (
        "failed"
        if exceeded
        else ("pending" if spec.p95_ms is None or spec.error_rate_percent is None else "passed")
    )
    detail = {
        "failed": "性能指标超过阈值",
        "pending": "已采集指标，需补齐性能阈值",
        "passed": "性能指标符合阈值",
    }[outcome]
    return Execution(JobResult(outcome=outcome, detail=detail, expected=case.expected, metrics=metrics))
