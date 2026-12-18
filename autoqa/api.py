import hashlib
import json
import re
import threading
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC
from urllib.parse import quote

from fastapi import Cookie, Depends, FastAPI, File, Header, HTTPException, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import evidence
from .auth import COOKIE, authenticated, current_user, sign_in, token_hash
from .db import Artifact, Defect, Job, LoginSession, Plan, Release, Run, User, now, transaction, uid
from .jobs import TERMINAL, dispatch, finish
from .runtime_config import model_for, state, targets_for
from .runtime_config import router as settings_router
from .schemas import (
    Case,
    Credentials,
    DefectInput,
    JobResult,
    PlanDraft,
    ReleaseInput,
    RetestInput,
    Review,
    RunRequest,
    Verdict,
)
from .settings import settings


@asynccontextmanager
async def lifespan(app):
    if not settings().dev_inline:
        yield
        return
    stop = threading.Event()

    def poll():
        while not stop.wait(1):
            dispatch()

    thread = threading.Thread(target=poll, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


app = FastAPI(title="AutoQA", lifespan=lifespan)
app.include_router(settings_router)


def require(db, model, key, lock=False):
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise HTTPException(404, "记录不存在")
    row = db.get(model, key, with_for_update=True if lock else None)
    if row is None:
        raise HTTPException(404, "记录不存在")
    return row


def as_release(row):
    return {
        **row.data,
        "id": row.id,
        "created_at": row.created_at.replace(tzinfo=UTC),
        "creator_id": row.creator_id,
    }


def as_plan(row):
    return {
        "id": row.id,
        "reviewed": row.reviewed_at is not None,
        "reviewer": row.reviewer,
        "created_at": row.created_at.replace(tzinfo=UTC),
        **row.draft,
    }


def as_job(row):
    return {
        "id": row.id,
        "case_id": row.case_id,
        "state": row.state,
        "wait_reason": row.wait_reason,
        "result": row.result,
        "created_at": row.created_at.replace(tzinfo=UTC),
        "started_at": row.started_at.replace(tzinfo=UTC) if row.started_at else None,
        "finished_at": row.finished_at.replace(tzinfo=UTC) if row.finished_at else None,
    }


def as_run(db, run, expanded=False):
    jobs = list(db.scalars(select(Job).where(Job.run_id == run.id).order_by(Job.created_at, Job.id)))
    statuses = {job.state for job in jobs}
    state = (
        "cancelling"
        if run.cancel_requested and statuses - TERMINAL
        else "cancelled"
        if run.cancel_requested
        else "running"
        if "running" in statuses or (statuses & TERMINAL and "queued" in statuses)
        else "queued"
        if "queued" in statuses
        else "error"
        if "error" in statuses
        else "completed"
    )
    counts = Counter((job.result or {}).get("outcome", "not_run") for job in jobs)
    answer = {
        "id": run.id,
        "release_id": run.release_id,
        "plan_id": run.plan_id,
        "retry_of": run.retry_of,
        "state": state,
        "counts": counts,
        "created_at": run.created_at.replace(tzinfo=UTC),
    }
    if expanded:
        plan = db.get(Plan, run.plan_id)
        by_case = {job.case_id: job for job in jobs}
        release = db.get(Release, run.release_id)
        answer.update(
            release=as_release(release),
            coverage_gaps=plan.draft["coverage_gaps"],
            cases=[
                {**case, "job": as_job(by_case[case["id"]]) if case["id"] in by_case else None}
                for case in plan.draft["cases"]
            ],
        )
        answer["defects"] = [
            {"id": defect.id, "case_id": defect.case_id, **defect.draft}
            for defect in db.scalars(select(Defect).where(Defect.run_id == run.id))
        ]
    return answer


@app.get("/api/health")
def health():
    return {"ok": True}


@app.post("/api/login")
def login(data: Credentials, response: Response):
    with transaction() as db:
        user = sign_in(data, response, db)
        return authenticated(user)


@app.post("/api/logout", status_code=204)
def logout(response: Response, autoqa_session: str | None = Cookie(default=None)):
    if autoqa_session and len(autoqa_session) <= 128:
        with transaction() as db:
            session = db.get(LoginSession, token_hash(autoqa_session))
            if session:
                db.delete(session)
    response.delete_cookie(COOKIE)


@app.get("/api/me")
def me(info: dict = Depends(authenticated)):
    return info


@app.get("/api/targets")
def targets(_: User = Depends(current_user)):
    with transaction() as db:
        configured = targets_for(state(db))
    return [
        {
            "id": key,
            "label": target.label,
            "url": target.base_url,
            "performance_enabled": target.performance_enabled,
        }
        for key, target in configured.items()
    ]


@app.post("/api/uploads/{kind}", status_code=201)
def upload(kind: str, file: UploadFile = File(...), user: User = Depends(current_user)):
    if kind not in {"prototype", "openapi"}:
        raise HTTPException(404, "不支持该文件类型")
    blob = file.file.read(evidence.LIMIT + 1)
    try:
        media_type = evidence.validate_upload(kind, blob)
    except Exception as exc:
        raise HTTPException(
            422, "原型需为 PNG/JPEG，接口文档需为有效的 OpenAPI JSON，文件最多 8 MiB"
        ) from exc
    with transaction() as db:
        artifact = evidence.add(
            db, data=blob, kind=kind, name=file.filename or kind, media_type=media_type, owner=user.id
        )
        return {"id": artifact.id, "name": artifact.name}


@app.get("/api/artifacts/{key}")
def get_artifact(key: str, user: User = Depends(current_user)):
    with transaction() as db:
        blob = require(db, Artifact, key)
        if not blob.release_id and blob.owner != user.id:
            raise HTTPException(404, "附件不存在")
        name = quote(blob.name, safe="")
        disposition = "inline" if blob.media_type in {"image/png", "image/jpeg"} else "attachment"
        return Response(
            evidence.read(blob.key),
            media_type=blob.media_type,
            headers={
                "Content-Disposition": f"{disposition}; filename*=UTF-8''{name}",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )


@app.get("/api/releases")
def releases(_: User = Depends(current_user)):
    with transaction() as db:
        return [
            as_release(row) for row in db.scalars(select(Release).order_by(Release.created_at.desc()))
        ]


@app.post("/api/releases", status_code=201)
def create_release(data: ReleaseInput, user: User = Depends(current_user)):
    if len({ref.name for ref in data.references}) != len(data.references):
        raise HTTPException(422, "原型名称须唯一")
    with transaction() as db:
        if data.target not in targets_for(state(db)):
            raise HTTPException(422, "请选择已配置的测试环境")
        release = Release(
            id=uid(),
            title=data.title,
            version=data.version,
            target=data.target,
            creator_id=user.id,
            data=data.model_dump(mode="json"),
        )
        db.add(release)
        db.flush()
        attachments = [(ref.artifact_id, "prototype") for ref in data.references]
        if data.openapi_artifact_id:
            attachments.append((data.openapi_artifact_id, "openapi"))
        for attachment, kind in attachments:
            blob = require(db, Artifact, attachment, lock=True)
            if blob.owner != user.id or blob.release_id not in {None, release.id} or blob.kind != kind:
                raise HTTPException(422, "请选择本人上传且尚未使用的附件")
            blob.release_id = release.id
        return as_release(release)


@app.get("/api/releases/{release_id}")
def get_release(release_id: str, _: User = Depends(current_user)):
    with transaction() as db:
        release = require(db, Release, release_id)
        plans = db.scalars(
            select(Plan).where(Plan.release_id == release_id).order_by(Plan.created_at.desc())
        )
        runs = db.scalars(
            select(Run).where(Run.release_id == release_id).order_by(Run.created_at.desc())
        )
        jobs = db.scalars(
            select(Job)
            .where(Job.release_id == release_id, Job.run_id.is_(None))
            .order_by(Job.created_at.desc())
            .limit(10)
        )
        return {
            "release": as_release(release),
            "plans": [as_plan(plan) for plan in plans],
            "runs": [as_run(db, run) for run in runs],
            "planning": [as_job(job) for job in jobs],
        }


def ensure_plan(db, data, release):
    target = targets_for(state(db)).get(release.target)
    if not target:
        raise HTTPException(422, "测试环境已停用")
    references = {ref["name"] for ref in release.data["references"]}
    for case in data.cases:
        if case.pending_reason:
            continue
        if case.kind == "visual" and case.reference not in references:
            raise HTTPException(422, f"{case.id} 引用的原型不存在")
        if case.kind == "load" and not target.performance_enabled:
            raise HTTPException(422, f"{case.id} 的测试环境未开启性能测试")
        if (
            any(req.validate_contract for req in case.requests)
            and not release.data["openapi_artifact_id"]
        ):
            raise HTTPException(422, f"{case.id} 缺少 OpenAPI 文档")
        names = {x.secret for x in case.steps} | {x.bearer_secret for x in case.requests}
        if case.load:
            names.add(case.load.bearer_secret)
        if (names - {None}) - target.secret_names:
            raise HTTPException(422, f"{case.id} 引用了未授权的测试凭据")


@app.post("/api/releases/{release_id}/plans", status_code=201)
def save_plan(release_id: str, data: PlanDraft, user: User = Depends(current_user)):
    with transaction() as db:
        release = require(db, Release, release_id)
        ensure_plan(db, data, release)
        plan = Plan(release_id=release_id, author=user.id, draft=data.model_dump(mode="json"))
        db.add(plan)
        db.flush()
        return as_plan(plan)


def idempotency(key):
    if not key or not re.fullmatch(r"[A-Za-z0-9_-]{8,60}", key):
        raise HTTPException(422, "需要有效的 Idempotency-Key 请求头")
    return key


def fingerprint(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def duplicate(db, user, key, signature):
    existing = db.scalar(select(Job).where(Job.requested_by == user.id, Job.idempotency_key == key))
    if existing and existing.request_hash != signature:
        raise HTTPException(409, "该请求编号已用于其他操作")
    return existing


@app.post("/api/releases/{release_id}/generate", status_code=202)
def generate_plan(
    release_id: str, idempotency_key: str | None = Header(None), user: User = Depends(current_user)
):
    key = idempotency(idempotency_key)
    signature = fingerprint([release_id, "generate"])
    try:
        with transaction() as db:
            require(db, Release, release_id)
            existing = duplicate(db, user, key, signature)
            if existing:
                return as_job(existing)
            model = model_for(state(db))
            if not model["base_url"] or not model["name"]:
                raise HTTPException(503, "请在系统设置配置模型，或先手动保存测试计划")
            job = Job(
                release_id=release_id,
                requested_by=user.id,
                idempotency_key=key,
                request_hash=signature,
                queue="planner",
                payload={},
            )
            db.add(job)
            db.flush()
            return as_job(job)
    except IntegrityError:
        with transaction() as db:
            return as_job(duplicate(db, user, key, signature))


@app.post("/api/releases/{release_id}/approve")
def approve(release_id: str, data: Review, user: User = Depends(current_user)):
    with transaction() as db:
        plan = require(db, Plan, data.plan_id, lock=True)
        if plan.release_id != release_id:
            raise HTTPException(404, "计划不存在")
        draft = PlanDraft.model_validate(plan.draft)
        if not draft.cases:
            raise HTTPException(422, "计划至少需要一个测试用例")
        ensure_plan(db, draft, require(db, Release, release_id))
        if not plan.reviewed_at:
            plan.reviewed_at = now()
            plan.reviewer = user.id
        return as_plan(plan)


def selected_ids(cases, requested):
    by_id = {case.id: case for case in cases}
    wanted = set(requested or by_id)
    if not wanted <= by_id.keys():
        raise HTTPException(422, "所选用例不在该计划中")

    def include(case_id):
        for dependency in by_id[case_id].depends_on:
            if dependency not in wanted:
                wanted.add(dependency)
                include(dependency)

    for case_id in list(wanted):
        include(case_id)
    return wanted


def enqueue_run(db, release, plan, cases, wanted, user, key, signature, retry_of=None):
    run = Run(id=uid(), release_id=release.id, plan_id=plan.id, requested_by=user.id, retry_of=retry_of)
    db.add(run)
    db.flush()
    queues = {"web": "browser", "visual": "browser", "api": "api", "load": "load"}
    target = targets_for(state(db)).get(release.target)
    if not target:
        raise HTTPException(422, "测试环境已停用")
    for index, case in enumerate(case for case in cases if case.id in wanted):
        job = Job(
            release_id=release.id,
            run_id=run.id,
            requested_by=user.id,
            idempotency_key=key if index == 0 else uid(),
            request_hash=signature,
            case_id=case.id,
            resource_group=target.resource_group,
            queue=queues.get(case.kind, "manual"),
            payload={
                "case": case.model_dump(mode="json"),
                "needs": case.depends_on,
                "target": target.model_dump(mode="json"),
            },
        )
        db.add(job)
        if case.pending_reason or case.kind == "manual":
            finish(
                job,
                "completed",
                JobResult(
                    outcome="pending",
                    detail=case.pending_reason or "请录入人工测试结果",
                    expected=case.expected,
                ),
            )
    db.flush()
    return as_run(db, run)


@app.post("/api/releases/{release_id}/runs", status_code=202)
def create_run(
    release_id: str,
    request: RunRequest,
    idempotency_key: str | None = Header(None),
    user: User = Depends(current_user),
):
    key = idempotency(idempotency_key)
    signature = fingerprint([release_id, request.model_dump()])
    try:
        with transaction() as db:
            release = require(db, Release, release_id)
            existing = duplicate(db, user, key, signature)
            if existing:
                return as_run(db, db.get(Run, existing.run_id))
            plan = require(db, Plan, request.plan_id)
            if plan.release_id != release_id or not plan.reviewed_at:
                raise HTTPException(409, "请先确认本版本的测试计划")
            draft = PlanDraft.model_validate(plan.draft)
            ensure_plan(db, draft, release)
            if request.retry_of:
                original = require(db, Run, request.retry_of)
                original_release = db.get(Release, original.release_id)
                original_plan = db.get(Plan, original.plan_id)
                original_cases = {case["id"]: case for case in original_plan.draft["cases"]}
                new_cases = {case.id: case.model_dump(mode="json") for case in draft.cases}
                if (
                    original_release.target != release.target
                    or not request.case_ids
                    or any(
                        case not in original_cases or original_cases[case] != new_cases.get(case)
                        for case in request.case_ids
                    )
                ):
                    raise HTTPException(422, "复测需要同一环境和同一份待复测用例")
            wanted = selected_ids(draft.cases, request.case_ids)
            return enqueue_run(
                db, release, plan, draft.cases, wanted, user, key, signature, request.retry_of
            )
    except IntegrityError:
        with transaction() as db:
            return as_run(db, db.get(Run, duplicate(db, user, key, signature).run_id))


@app.get("/api/runs/{run_id}")
def run_status(run_id: str, _: User = Depends(current_user)):
    with transaction() as db:
        return as_run(db, require(db, Run, run_id), expanded=True)


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str, _: User = Depends(current_user)):
    with transaction() as db:
        run = require(db, Run, run_id, lock=True)
        active_jobs = list(
            db.scalars(
                select(Job)
                .where(Job.run_id == run_id, Job.state.in_(["queued", "running"]))
                .with_for_update()
            )
        )
        if active_jobs:
            run.cancel_requested = True
        for job in active_jobs:
            if job.state == "queued":
                finish(job, "cancelled", JobResult(outcome="not_run", detail="排队任务已取消"))
        return as_run(db, run)


def run_case(db, run_id, case_id):
    require(db, Run, run_id)
    job = db.scalar(select(Job).where(Job.run_id == run_id, Job.case_id == case_id).with_for_update())
    if not job:
        raise HTTPException(404, "用例未执行")
    return job


@app.post("/api/runs/{run_id}/retest", status_code=202)
def retest(
    run_id: str,
    data: RetestInput,
    idempotency_key: str | None = Header(None),
    user: User = Depends(current_user),
):
    key = idempotency(idempotency_key)
    signature = fingerprint([run_id, "retest", data.model_dump()])
    try:
        with transaction() as db:
            existing = duplicate(db, user, key, signature)
            if existing:
                return as_run(db, db.get(Run, existing.run_id))
            original = require(db, Run, run_id)
            original_release = db.get(Release, original.release_id)
            release = require(db, Release, data.release_id)
            if release.id == original.release_id or release.target != original_release.target:
                raise HTTPException(422, "请选择同一环境的另一待测版本")
            job = run_case(db, run_id, data.case_id)
            if not job.result or job.result["outcome"] != "failed":
                raise HTTPException(409, "请选择有失败结果的用例")
            original_plan = db.get(Plan, original.plan_id)
            cases = PlanDraft.model_validate(original_plan.draft).cases
            wanted = selected_ids(cases, [data.case_id])
            draft = PlanDraft(
                summary=f"复测 {original_release.version} 的失败用例",
                cases=[case for case in cases if case.id in wanted],
            )
            ensure_plan(db, draft, release)
            plan = Plan(
                release_id=release.id,
                author=user.id,
                reviewer=user.id,
                reviewed_at=now(),
                draft=draft.model_dump(mode="json"),
            )
            db.add(plan)
            db.flush()
            return enqueue_run(db, release, plan, draft.cases, wanted, user, key, signature, run_id)
    except IntegrityError:
        with transaction() as db:
            prior = duplicate(db, user, key, signature)
            if not prior:
                raise
            return as_run(db, db.get(Run, prior.run_id))


@app.post("/api/runs/{run_id}/cases/{case_id}/verdict")
def verdict(run_id: str, case_id: str, data: Verdict, user: User = Depends(current_user)):
    with transaction() as db:
        job = run_case(db, run_id, case_id)
        case = Case.model_validate(job.payload["case"])
        result = JobResult.model_validate(job.result) if job.result else None
        if (
            job.state != "completed"
            or not result
            or result.outcome != "pending"
            or case.pending_reason
            or case.kind not in {"manual", "visual"}
        ):
            raise HTTPException(409, "此用例不接受人工判定")
        result.outcome = data.outcome
        result.actual = data.note
        result.detail = f"{user.username} 已确认"
        job.result = result.model_dump(mode="json")
        return as_job(job)


@app.post("/api/defects", status_code=201)
def create_defect(data: DefectInput, user: User = Depends(current_user)):
    with transaction() as db:
        job = run_case(db, data.run_id, data.case_id)
        if not job.result or job.result["outcome"] != "failed":
            raise HTTPException(409, "仅失败的用例可以生成缺陷草稿")
        existing = db.scalar(
            select(Defect).where(Defect.run_id == data.run_id, Defect.case_id == data.case_id)
        )
        if existing:
            return {"id": existing.id, **existing.draft}
        case = Case.model_validate(job.payload["case"])
        release = db.get(Release, job.release_id)
        draft = {
            "title": case.title,
            "version": release.version,
            "target": release.target,
            "source": case.source,
            "prerequisites": case.prerequisites,
            "expected": case.expected,
            "actual": job.result["actual"] or job.result["detail"],
            "artifacts": job.result["artifacts"],
            "steps": [
                {"action": step.action, "path": step.path, "locator": step.locator}
                for step in case.steps
            ]
            or [{"method": req.method, "path": req.path} for req in case.requests],
            "note": data.note,
        }
        defect = Defect(run_id=data.run_id, case_id=data.case_id, created_by=user.id, draft=draft)
        db.add(defect)
        db.flush()
        return {"id": defect.id, **draft}
