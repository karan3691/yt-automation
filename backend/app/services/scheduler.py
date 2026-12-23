import fcntl
import sqlite3
import threading
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import env
from app.db import (
    Candidate,
    Channel,
    Job,
    Project,
    Render,
    Report,
    Trend,
    Upload,
    engine,
    latest,
    log,
    now,
    preferences,
    stamp,
    storage_path,
)
from . import analytics, discovery, sample, youtube
from .media import ProductionError, clean_render_intermediates
from .pipeline import render_project, stage
from .provider_io import RetryLater

ACTIVE = ("queued", "running", "paused")
STAGES = (
    "Discovered",
    "Researching",
    "Scripting",
    "Acquiring Media",
    "Generating Voice",
    "Editing",
    "Quality Review",
    "Ready",
    "Uploading",
    "Scheduled",
    "Published",
)


def enqueue(db, kind, project_id=None, data=None, run_at=None, key=None):
    key = key or f"{kind}:{project_id or '-'}:{uuid.uuid4().hex}"
    existing = db.scalar(select(Job).where(Job.key == key))
    if existing:
        return existing
    job = Job(
        key=key,
        kind=kind,
        project_id=project_id,
        data=data or {},
        run_at=run_at or stamp(),
    )
    db.add(job)
    db.flush()
    return job


def active_job(db, project_id):
    return db.scalar(
        select(Job).where(Job.project_id == project_id, Job.state.in_(ACTIVE)).limit(1)
    )


def new_project(db, candidate=None):
    if candidate:
        existing = db.scalar(
            select(Project).where(Project.candidate_id == candidate.id)
        )
        if existing:
            return existing
        trend = db.get(Trend, candidate.trend_id)
        project = Project(
            channel_id=1,
            candidate_id=candidate.id,
            title=trend.title,
            category=trend.category,
            data={
                "topic": trend.title,
                "trend_score": discovery.candidate_rating(
                    candidate, preferences(db).weights
                )[0],
            },
        )
        candidate.state = "Approved"
    else:
        existing = db.scalar(
            select(Project).where(
                Project.data["sample"].as_boolean().is_(True),
                Project.candidate_id.is_(None),
            )
        )
        if existing:
            return existing
        project = Project(
            channel_id=1,
            title=sample.TOPIC,
            category=sample.CATEGORY,
            data={"topic": sample.TOPIC, "sample": True},
        )
    db.add(project)
    db.flush()
    enqueue(db, "produce", project.id)
    return project


def local_date(current, prefs):
    return current.astimezone(ZoneInfo(prefs.timezone)).date()


def in_zone(date, slot, zone):
    wall = datetime.combine(date, slot.replace(tzinfo=None))
    localized = wall.replace(tzinfo=zone)
    resolved = localized.astimezone(UTC)
    if resolved.astimezone(zone).replace(tzinfo=None) != wall:
        return None
    return resolved


def future_slots(prefs, current):
    zone = ZoneInfo(prefs.timezone)
    date = current.astimezone(zone).date()
    resolved = [in_zone(date, value, zone) for value in sorted(set(prefs.slots))]
    return [
        slot for slot in resolved if slot and slot > current + timedelta(minutes=10)
    ]


def daily(db, prefs, run_key):
    date = local_date(now(), prefs)
    try:
        discovery.refresh(db, prefs)
    except ProductionError as error:
        log(db, str(error), severity="warning")
    backlog = list(
        db.scalars(select(Project).where(Project.stage == "Ready").order_by(Project.id))
    )
    backlog = [p for p in backlog if not p.data.get("sample")]
    count = 0
    adjustments = analytics.learning(db)
    fresh = now() - timedelta(days=7)
    candidates = db.execute(
        select(Candidate, Trend)
        .join(Trend, Trend.id == Candidate.trend_id)
        .where(
            Candidate.state.in_(("New", "Approved")),
            Trend.category.in_(prefs.categories),
            Trend.data["last_seen"].as_string() >= fresh.isoformat(),
        )
    ).all()
    experiment = date.toordinal() % 5 == 0

    def rank(pair):
        candidate, trend = pair
        score, coverage = discovery.candidate_rating(candidate, prefs.weights)
        adjustment = 0 if experiment else adjustments.get(trend.category, 0)
        return (
            (score if score is not None else -10) + adjustment,
            coverage,
            candidate.id,
        )

    candidates.sort(key=rank, reverse=True)
    target = min(
        prefs.daily_limit, max(0, prefs.daily_limit + prefs.buffer - len(backlog))
    )
    selected_topics = []
    for candidate, trend in candidates if target else []:
        last_seen = discovery.parse_time(trend.data.get("last_seen"))
        if (
            any(
                discovery.related_title(trend.title, title) for title in selected_topics
            )
            or not last_seen
            or last_seen < fresh
        ):
            continue
        existing = db.scalar(
            select(Project).where(Project.candidate_id == candidate.id)
        )
        if existing and (existing.stage != "Deferred" or active_job(db, existing.id)):
            continue
        selected_topics.append(trend.title)
        if existing:
            existing.stage = "Discovered"
            job = enqueue(db, "produce", existing.id)
        else:
            project = new_project(db, candidate)
            job = active_job(db, project.id)
        job.data = {"cycle": run_key, "date": str(date), "target": target}
        count += 1
        if count >= min(15, target * 3):
            break
    enqueue(
        db,
        "dispatch",
        data={"cycle": run_key, "date": str(date), "target": target},
        key=f"dispatch:{run_key}",
    )
    log(
        db,
        f"Daily production queued {count} research candidates",
        target=target,
        scores=adjustments,
        experiment=experiment,
    )
    db.commit()


def dispatch(db, prefs, job):
    jobs = list(
        db.scalars(
            select(Job).where(
                Job.kind == "produce",
                Job.data["cycle"].as_string() == job.data["cycle"],
            )
        )
    )
    if any(item.state in ACTIVE for item in jobs):
        job.state = "queued"
        job.run_at = (now() + timedelta(seconds=30)).isoformat()
        return
    eligible = list(
        db.scalars(select(Project).where(Project.stage == "Ready").order_by(Project.id))
    )
    eligible = [
        p
        for p in eligible
        if not p.data.get("sample")
        and p.data.get("voice_provider") == "kokoro"
        and (
            (latest(db, Report, p.id) and ((latest(db, Report, p.id).data or {}).get("engagement_review") or {}).get("engagement_passed") is not False)
        )
    ]
    usable = sum(
        1
        for item in jobs
        if item.state == "done" and db.get(Project, item.project_id).stage == "Ready"
    )
    scheduled = 0
    channel = db.get(Channel, 1)
    if (
        prefs.mode == "autopilot"
        and prefs.public_enabled
        and channel.external_id
        and youtube.env.youtube_public_project_verified
    ):
        reserved = set(
            db.scalars(select(Upload.publish_at).where(Upload.publish_at.is_not(None)))
        )
        reserved.update(
            j.data.get("publish_at")
            for j in db.scalars(
                select(Job).where(Job.kind == "upload", Job.state.in_(ACTIVE))
            )
        )
        slots = [
            slot.isoformat()
            for slot in future_slots(prefs, now())
            if slot.isoformat() not in reserved
        ]
        ready = [p for p in eligible if active_job(db, p.id) is None]
        for project, slot in zip(
            ready[: prefs.daily_limit], slots[: prefs.daily_limit]
        ):
            project.approved = True
            enqueue(
                db,
                "upload",
                project.id,
                {"publish_at": slot, "date": str(local_date(now(), prefs))},
            )
            scheduled += 1
    reasons = [
        {"project": item.project_id, "reason": item.error}
        for item in jobs
        if item.error
    ]
    log(
        db,
        f"Daily summary: {usable} ready, {scheduled} queued for YouTube",
        target=job.data["target"],
        attempts=len(jobs),
        rejected=reasons,
    )


def backup():
    if engine.dialect.name != "sqlite" or engine.url.database in (None, ":memory:"):
        return
    directory = storage_path("backups")
    directory.mkdir(exist_ok=True)
    path = directory / f"{now().date()}.sqlite3"
    with (
        sqlite3.connect(engine.url.database) as source,
        sqlite3.connect(path) as target,
    ):
        source.backup(target)
    for old in sorted(directory.glob("*.sqlite3"), reverse=True)[7:]:
        old.unlink()


def recurring(db, prefs):
    if not prefs.recurring or prefs.paused:
        return
    current = now()
    zone = ZoneInfo(prefs.timezone)
    local = current.astimezone(zone)
    epoch = int(current.timestamp()) // 10800
    enqueue(db, "trends", key=f"trends:{epoch}")
    if local.time().replace(tzinfo=None) >= prefs.production_time.replace(tzinfo=None):
        day = local.date().isoformat()
        enqueue(db, "daily", key=f"daily:{day}")
        enqueue(db, "backup", key=f"backup:{day}")
    if db.get(Channel, 1).external_id:
        enqueue(db, "analytics", key=f"analytics:{epoch}")


def handle(db, job, prefs):
    project = db.get(Project, job.project_id) if job.project_id else None
    if (
        job.kind == "produce"
        and project
        and db.scalar(
            select(Render.id)
            .where(
                Render.project_id == project.id,
                Render.data["state"].as_string() == "completed",
                Render.data["version"].as_integer() == project.version,
                Render.data["request_id"].as_integer() == job.id,
            )
            .limit(1)
        )
    ):
        try:
            clean_render_intermediates(
                storage_path("rendered", str(project.id), str(project.version))
            )
        except OSError:
            pass
        return
    if (
        job.data.get("date")
        and job.data["date"] != str(local_date(now(), prefs))
        and not (job.kind == "produce" and job.data.get("render_started"))
    ):
        if project and project.stage == "Discovered":
            stage(db, project, "Deferred")
        job.state = "skipped"
        job.error = "Expired daily cycle; manual retry is available"
        return
    if job.kind == "produce":
        day_target = job.data.get("cycle")
        if day_target:
            peers = list(
                db.scalars(
                    select(Job).where(
                        Job.kind == "produce",
                        Job.data["cycle"].as_string() == day_target,
                    )
                )
            )
            ready = sum(
                db.get(Project, peer.project_id).stage == "Ready"
                for peer in peers
                if peer.state == "done"
            )
            if ready >= job.data.get("target", prefs.daily_limit):
                job.state = "skipped"
                stage(db, project, "Deferred")
                return
        if not job.data.get("render_started"):
            job.data = {**job.data, "render_started": True}
            db.commit()
        render_project(
            db,
            project,
            prefs.model_copy(update=job.data.get("overrides", {})),
            regenerate=job.data.get("regenerate", False),
            request_id=job.id,
        )
    elif job.kind == "upload":
        day = local_date(now(), prefs)
        uploads = list(db.scalars(select(Upload)))
        used = sum(
            local_date(
                discovery.parse_time(row.data.get("completed_at") or row.created), prefs
            )
            == day
            and row.project_id != project.id
            for row in uploads
            if row.youtube_id
        )
        if used >= prefs.daily_limit:
            raise ProductionError("Daily upload limit reached")
        youtube.ensure_publishable(
            db, project, job.data.get("publish_at"), job.data.get("authorized", False)
        )
        stage(db, project, "Uploading")
        youtube.upload_project(
            db, project, job.data.get("publish_at"), job.data.get("authorized", False)
        )
    elif job.kind == "unschedule":
        youtube.clear_schedule(
            db,
            project,
            db.scalar(select(Upload).where(Upload.project_id == project.id)),
        )
    elif job.kind == "trends":
        job.data = {
            **job.data,
            "results": discovery.refresh(db, prefs, force=job.data.get("force", False)),
        }
    elif job.kind == "daily":
        daily(db, prefs, job.key)
    elif job.kind == "dispatch":
        dispatch(db, prefs, job)
    elif job.kind == "analytics":
        job.data = {**job.data, "unavailable": analytics.collect(db, prefs)}
    elif job.kind == "backup":
        backup()
    elif job.kind == "hook_compare":
        from .hook_preview import render_comparison

        job.data = {**job.data, "previews": render_comparison(db, job, project, prefs)}
    elif job.kind == "clip":
        from .clipping import analyze

        job.data = {
            **job.data,
            "clips": analyze(db, job.data["asset_id"], job.data.get("focus", "")),
        }
    else:
        raise ProductionError("Unknown job type")


def recover(db):
    for job in db.scalars(select(Job).where(Job.state == "running")).all():
        job.state = "queued"
        job.error = "Recovered after restart"
        job.attempts = max(0, job.attempts - 1)
    for render in db.scalars(select(Render)).all():
        if render.data.get("state") == "running":
            render.data = {**render.data, "state": "interrupted"}
    db.commit()


def tick(db):
    prefs = preferences(db)
    recurring(db, prefs)
    db.commit()
    statement = (
        select(Job)
        .where(Job.state == "queued", Job.run_at <= stamp())
        .order_by(Job.run_at, Job.id)
    )
    if prefs.paused:
        statement = statement.where(Job.kind.in_(("unschedule", "backup")))
    job = db.scalar(statement.limit(1))
    if job is None:
        return
    started_at = stamp()
    job.state = "running"
    job.attempts += 1
    db.commit()
    try:
        handle(db, job, prefs)
        if job.state == "running":
            job.state = "done"
        if job.state == "done":
            job.error = None
    except Exception as error:
        db.rollback()
        message = (
            str(error)
            if isinstance(error, ProductionError)
            else f"{type(error).__name__}: operation failed"
        )
        job.error = message
        should_wait = "paused" in message.lower() and job.kind == "upload"
        can_retry = not isinstance(error, youtube.UncertainUpload) and (
            isinstance(error, RetryLater)
            or not isinstance(error, ProductionError)
            or (
                job.kind in {"produce", "hook_compare"}
                and message.startswith("ffmpeg failed:")
            )
            or any(
                term in message
                for term in (
                    "connection",
                    "HTTP 429",
                    "HTTP 500",
                    "HTTP 502",
                    "HTTP 503",
                    "HTTP 504",
                    "time limit",
                )
            )
        )
        job.state = (
            "queued"
            if should_wait or (job.attempts < env.job_retry_limit and can_retry)
            else "failed"
        )
        if isinstance(error, RetryLater):
            job.run_at = max(
                now(), datetime.fromtimestamp(error.retry_at, UTC)
            ).isoformat()
        else:
            job.run_at = (
                now() + timedelta(seconds=15 * 2 ** min(job.attempts, 4))
            ).isoformat()
        if (
            job.project_id
            and job.kind in ("upload", "produce")
            and job.state == "failed"
        ):
            project = db.get(Project, job.project_id)
            upload = db.scalar(select(Upload).where(Upload.project_id == project.id))
            if job.kind == "produce":
                prior_report = latest(db, Report, project.id)
                if not prior_report or prior_report.created < started_at:
                    db.add(
                        Report(
                            project_id=project.id,
                            score=0,
                            passed=False,
                            data={
                                "checks": {project.stage: False},
                                "warnings": [],
                                "failures": [message],
                                "issues": [error.issue]
                                if getattr(error, "issue", None)
                                else [],
                            },
                        )
                    )
            project.stage = (
                (upload.stage if upload and upload.youtube_id else "Upload issue")
                if job.kind == "upload"
                else "Failed"
            )
        log(db, message, job.project_id, "error", job=job.id, kind=job.kind)
    db.commit()


class Worker:
    def __init__(self):
        self.stop = threading.Event()
        self.thread = threading.Thread(
            target=self.loop, name="autopilot-worker", daemon=True
        )

    def loop(self):
        with storage_path(".worker.lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            with Session(engine) as db:
                recover(db)
            while not self.stop.is_set():
                try:
                    with Session(engine) as db:
                        tick(db)
                except Exception as error:
                    with Session(engine) as db:
                        log(
                            db,
                            f"Scheduler error: {type(error).__name__}",
                            severity="error",
                        )
                        db.commit()
                    self.stop.wait(10)
                self.stop.wait(1)
