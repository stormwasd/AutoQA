import re
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def relative_path(value: str) -> str:
    parts = urlsplit(value)
    if (
        not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or parts.scheme
        or parts.netloc
        or parts.fragment
        or any(ord(char) <= 32 for char in value)
    ):
        raise ValueError("请输入站点内的相对路径，例如 /orders")
    return value


Path = Annotated[str, Field(max_length=2000), AfterValidator(relative_path)]
ShortText = Annotated[str, Field(min_length=1, max_length=300)]
CaseKey = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,49}$")]
SecretName = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]
Mode = Literal["smoke", "functional", "regression"]


class Credentials(StrictModel):
    username: Annotated[str, Field(min_length=1, max_length=80)]
    password: Annotated[str, Field(min_length=1, max_length=1024)]


class Reference(StrictModel):
    name: ShortText
    path: Path
    state: ShortText
    width: int = Field(default=1280, ge=320, le=2400)
    height: int = Field(default=720, ge=240, le=1800)
    artifact_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ReleaseInput(StrictModel):
    title: ShortText
    version: ShortText
    target: ShortText
    changes: str = Field(min_length=1, max_length=20000)
    acceptance: str = Field(default="", max_length=20000)
    references: list[Reference] = Field(default_factory=list, max_length=20)
    openapi_artifact_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    existing_cases: str = Field(default="", max_length=20000)


class WebStep(StrictModel):
    action: Literal["goto", "click", "fill", "visible", "text", "url"]
    path: Path | None = None
    locator: str | None = Field(default=None, max_length=350)
    value: str | None = Field(default=None, max_length=2000)
    secret: SecretName | None = None

    @model_validator(mode="after")
    def required_arguments(self) -> Self:
        if self.action in {"goto", "url"} and not self.path:
            raise ValueError("需要 path")
        if self.action in {"click", "fill", "visible", "text"} and not self.locator:
            raise ValueError("需要 locator")
        if self.action == "fill" and (self.value is None) == (self.secret is None):
            raise ValueError("fill 需要 value 或 secret")
        if self.action == "text" and not self.value:
            raise ValueError("text 需要断言文本")
        if self.action != "fill" and self.secret:
            raise ValueError("仅 fill 可用 secret")
        return self


class JsonAssertion(StrictModel):
    pointer: str = Field(max_length=500)
    equals: JsonValue

    @model_validator(mode="after")
    def validate_pointer(self) -> Self:
        if (self.pointer and not self.pointer.startswith("/")) or re.search(r"~(?![01])", self.pointer):
            raise ValueError("请输入 JSON Pointer，例如 /data/status")
        return self


class RequestSpec(StrictModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path: Path
    body: JsonValue = None
    bearer_secret: SecretName | None = None
    expected_status: int = Field(default=200, ge=100, le=599)
    checks: list[JsonAssertion] = Field(default_factory=list, max_length=15)
    validate_contract: bool = False


class LoadSpec(StrictModel):
    path: Path
    bearer_secret: SecretName | None = None
    users: int = Field(ge=1, le=25)
    seconds: int = Field(ge=5, le=120)
    expected_status: int = Field(default=200, ge=100, le=599)
    p95_ms: float | None = Field(default=None, gt=0)
    error_rate_percent: float | None = Field(default=None, ge=0, le=100)


class Case(StrictModel):
    id: CaseKey
    title: ShortText
    kind: Literal["web", "visual", "api", "load", "manual"]
    mode: Mode = "functional"
    priority: Literal["high", "normal"] = "normal"
    source: ShortText
    expected: ShortText
    prerequisites: str = Field(default="", max_length=2000)
    depends_on: list[CaseKey] = Field(default_factory=list, max_length=10)
    pending_reason: str = Field(default="", max_length=2000)
    steps: list[WebStep] = Field(default_factory=list, max_length=25)
    requests: list[RequestSpec] = Field(default_factory=list, max_length=12)
    reference: ShortText | None = None
    load: LoadSpec | None = None

    @model_validator(mode="after")
    def executable_case(self) -> Self:
        if self.pending_reason:
            return self
        if self.kind == "web" and not any(
            step.action in {"visible", "text", "url"} for step in self.steps
        ):
            raise ValueError("Web 用例需要至少一条断言")
        if self.kind == "visual" and not self.reference:
            raise ValueError("视觉比对需要关联原型")
        if self.kind == "api" and not self.requests:
            raise ValueError("API 用例需要至少一个请求")
        if self.kind == "load" and not self.load:
            raise ValueError("性能用例需要负载参数")
        return self


class PlanDraft(StrictModel):
    summary: str = Field(default="", max_length=5000)
    coverage_gaps: list[ShortText] = Field(default_factory=list, max_length=30)
    cases: list[Case] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def validate_dependency_order(self) -> Self:
        seen = set()
        stage = 0
        for case in self.cases:
            if case.id in seen or not set(case.depends_on) <= seen:
                raise ValueError("用例 ID 必须唯一，依赖关系必须引用排列在前的用例")
            current = {"smoke": 0, "functional": 1, "regression": 2}[case.mode]
            if current < stage:
                raise ValueError("请按冒烟、功能验收、回归排序")
            stage = current
            seen.add(case.id)
        return self


class Review(StrictModel):
    plan_id: str


class RunRequest(StrictModel):
    plan_id: str
    case_ids: list[CaseKey] = Field(default_factory=list, max_length=40)
    retry_of: str | None = None


class Verdict(StrictModel):
    outcome: Literal["passed", "failed"]
    note: ShortText


class RetestInput(StrictModel):
    release_id: str
    case_id: CaseKey


class DefectInput(StrictModel):
    run_id: str
    case_id: CaseKey
    note: str = Field(default="", max_length=5000)


class JobResult(StrictModel):
    outcome: Literal["passed", "failed", "blocked", "not_run", "pending"]
    detail: str
    expected: str = ""
    actual: str = ""
    artifacts: dict[str, str] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
