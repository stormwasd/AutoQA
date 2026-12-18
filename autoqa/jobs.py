import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from celery import Celery
from sqlalchemy import func, select

from . import evidence, planner, runners
from .db import Artifact, Job, Plan, Release, Run, engine, now, transaction
from .runtime_config import model_for, model_key_for, secret_values, state, targets_for
from .schemas import Case, JobResult, ReleaseInput
from .settings import Target, settings

log = logging.getLogger(__name__)
celery = Celery("autoqa", broker=settings().broker_url)
celery.conf.update(
    task_ignore_result=True,
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_time_limit=240,
    beat_schedule={
        "dispatch-queued": {"task": "autoqa.dispatch", "schedule": 2, "options": {"queue": "dispatch"}}
    },
)
inline = ThreadPoolExecutor(max_workers=1) if settings().dev_inline else None
TERMINAL = {"completed", "error", "cancelled"}


def finish(job, state, result=None):
    job.state = state
    job.result = result.model_dump(mode="json") if result else None
    job.wait_reason = ""
    job.finished_at = now()


def dependency(job, db):
    if not job.run_id:
        return False, None
    run = db.get(Run, job.run_id)
    if run.cancel_requested:
        return False, "cancelled"
    needs = job.payload["needs"]
    if not needs:
        return False, None
    parents = list(db.scalars(select(Job).where(Job.run_id == run.id, Job.case_id.in_(needs))))
    if any(parent.state not in TERMINAL for parent in parents):
        return True, None
    if any(
        parent.state != "completed" or (parent.result or {}).get("outcome") != "passed"
        for parent in parents
    ):
        return False, "dependency"
    return False, None


def send(job_id, queue):
    if inline:
        inline.submit(execute, job_id)
    else:
        execute.apply_async(args=[job_id], queue=queue)


@celery.task(name="autoqa.dispatch")
def dispatch():
    ready = []
    with transaction() as db:
        stuck = db.scalars(
            select(Job)
            .where(Job.state == "running", Job.started_at < now() - timedelta(minutes=5))
            .with_for_update(skip_locked=True)
        )
        for job in stuck:
            finish(job, "error", JobResult(outcome="blocked", detail="执行器超时或失联"))
        candidates = db.scalars(
            select(Job)
            .where(Job.state == "queued", Job.publish_after <= now())
            .order_by(Job.publish_after, Job.created_at)
            .limit(80)
            .with_for_update(skip_locked=True)
        )
        for job in candidates:
            waiting, stop = dependency(job, db)
            if stop:
                state = "cancelled" if stop == "cancelled" else "completed"
                detail = "任务已取消" if stop == "cancelled" else "前置用例未通过"
                finish(
                    job,
                    state,
                    JobResult(outcome="not_run" if stop == "cancelled" else "blocked", detail=detail),
                )
                continue
            job.publish_after = now() + timedelta(seconds=2 if waiting else 12)
            if waiting:
                job.wait_reason = "等待前置用例"
            else:
                ready.append((job.id, job.queue))
    for job_id, queue in ready:
        try:
            send(job_id, queue)
        except Exception:
            log.warning("Dispatch failed for %s", job_id, exc_info=True)


def reserve(connection, job):
    if not job.resource_group or connection.dialect.name != "postgresql":
        return True
    lock = func.hashtextextended("autoqa-resource:" + job.resource_group, 0)
    return connection.scalar(select(func.pg_try_advisory_xact_lock(lock)))


def gather(job, db):
    release = db.get(Release, job.release_id)
    data = ReleaseInput.model_validate(release.data)
    config = state(db)
    target = targets_for(config).get(data.target)
    if not target or (
        "target" in job.payload and target != Target.model_validate(job.payload["target"])
    ):
        detail = "测试环境已变更或停用，请核对后重新提交"
        if job.queue == "planner":
            raise ValueError(detail)
        return runners.Execution(JobResult(outcome="blocked", detail=detail))
    spec = (
        evidence.load_spec(evidence.read(db.get(Artifact, data.openapi_artifact_id).key))
        if data.openapi_artifact_id
        else None
    )
    if job.queue == "planner":
        model = model_for(config)
        return planner.generate(
            data, target, spec, (model["base_url"], model["name"], model_key_for(config))
        )
    case = Case.model_validate(job.payload["case"])
    names = {step.secret for step in case.steps} | {request.bearer_secret for request in case.requests}
    if case.load:
        names.add(case.load.bearer_secret)
    secrets = secret_values(config, (names - {None}) & target.secret_names)
    if case.kind == "api":
        return runners.api_test(case, target, spec, secrets)
    if case.kind == "load":
        if not target.performance_enabled:
            return runners.Execution(JobResult(outcome="blocked", detail="测试环境已关闭性能测试"))
        return runners.performance_test(case, target, secrets)
    reference = next((ref for ref in data.references if ref.name == case.reference), None)
    if case.kind == "visual":
        baseline = evidence.read(db.get(Artifact, reference.artifact_id).key)
        return runners.browser_test(case, target, reference, baseline, secrets)
    return runners.browser_test(case, target, None, None, secrets)


@celery.task(name="autoqa.execute")
def execute(job_id):
    wrote = []
    try:
        with engine.begin() as lock:
            with transaction() as db:
                job = db.get(Job, job_id, with_for_update=True)
                if not job or job.state != "queued":
                    return
                waiting, stop = dependency(job, db)
                if waiting or stop:
                    return
                if not reserve(lock, job):
                    job.wait_reason = "等待测试环境或共享资源"
                    job.publish_after = now() + timedelta(seconds=3)
                    return
                job.state = "running"
                job.wait_reason = ""
                job.started_at = now()
            with transaction() as db:
                job = db.get(Job, job_id)
                output = gather(job, db)
            with transaction() as db:
                job = db.get(Job, job_id, with_for_update=True)
                if job.state != "running":
                    return
                run = db.get(Run, job.run_id) if job.run_id else None
                if run and run.cancel_requested:
                    finish(
                        job,
                        "cancelled",
                        JobResult(outcome="not_run", detail="已请求取消，本次结果已丢弃"),
                    )
                elif job.queue == "planner":
                    plan = Plan(release_id=job.release_id, draft=output.model_dump(mode="json"))
                    db.add(plan)
                    db.flush()
                    finish(
                        job,
                        "completed",
                        JobResult(
                            outcome="passed", detail="计划草稿已生成", metrics={"plan_id": plan.id}
                        ),
                    )
                else:
                    for name, (blob, media_type) in output.files.items():
                        artifact = evidence.add(
                            db,
                            release_id=job.release_id,
                            data=blob,
                            kind="evidence",
                            name=name,
                            media_type=media_type,
                        )
                        wrote.append(artifact.key)
                        output.result.artifacts[name] = artifact.id
                    finish(job, "completed", output.result)
    except Exception as error:
        if isinstance(error, planner.PlanningError):
            log.warning("Planning failed for %s: %s", job_id, error)
        else:
            log.exception("Execution failed for %s", job_id)
        for key in wrote:
            try:
                evidence.delete(key)
            except Exception:
                log.warning("Evidence cleanup failed for %s", job_id)
        with transaction() as db:
            job = db.get(Job, job_id, with_for_update=True)
            if job and job.state == "running":
                detail = (
                    "计划生成失败，请检查模型配置或手动编辑" if job.queue == "planner" else "执行器异常"
                )
                if isinstance(error, planner.PlanningError):
                    detail = str(error)
                finish(job, "error", JobResult(outcome="blocked", detail=detail))
    finally:
        if inline:
            dispatch()
