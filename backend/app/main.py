import re
import secrets
import shutil
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import CATEGORIES, ROOT, STYLES, VOICES, Preferences, env
from .db import (
    Analytics,
    Asset,
    Audit,
    Candidate,
    Channel,
    Claim,
    Job,
    License,
    Project,
    Provider,
    Reference,
    Report,
    Research,
    Scene,
    Script,
    Settings,
    Trend,
    Upload,
    Usage,
    engine,
    initialize,
    latest,
    log,
    now,
    preferences,
    stamp,
    storage_path,
)
from .services import analytics, scheduler, youtube
from .services.discovery import (
    candidate_rating,
    parse_time,
    related_title,
    supplemental_article,
)
from .services.editorial import SceneInput, resolve_shot_type
from .services.media import ALLOWED_LICENSES, ProductionError, probe, rights_ok, sha
from .services.vision import vision_status
from .services.vision import vision_status
from .services.pipeline import check_space, records, set_scenes, storage_used

DIST = ROOT / "frontend/dist"


@asynccontextmanager
async def lifespan(_):
    initialize()
    worker = scheduler.Worker()
    worker.thread.start()
    yield
    worker.stop.set()
    worker.thread.join(timeout=2)


app = FastAPI(
    title="Shorts Autopilot",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"]
)


@app.middleware("http")
async def protect_local(request: Request, next_handler):
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        allowed = {
            f"http://{host}:{port}"
            for host in ("localhost", "127.0.0.1")
            for port in (env.port, 5173)
        }
        if request.headers.get("x-autopilot-request") != "1" or (
            origin and origin not in allowed
        ):
            return JSONResponse(
                {"detail": "Use the local dashboard or the documented API header"},
                status_code=403,
            )
    response = await next_handler(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/") and "/files/" not in request.url.path:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(ProductionError)
def expected_error(_, error):
    return JSONResponse({"detail": str(error)}, status_code=409)


@app.exception_handler(RequestValidationError)
def invalid_request(_, error):
    return JSONResponse(
        {
            "detail": " · ".join(
                ".".join(map(str, e["loc"])) + " " + e["msg"] for e in error.errors()
            )[:420]
        },
        status_code=422,
    )


def database():
    with Session(engine) as db:
        yield db


def find(db, model, id):
    item = db.get(model, id)
    if item is None:
        raise HTTPException(404, "Record not found")
    return item


def upload_for(db, project_id):
    return db.scalar(select(Upload).where(Upload.project_id == project_id))


def editable(db, project):
    if scheduler.active_job(db, project.id):
        raise ProductionError("Wait for the active job or cancel it before editing")
    if upload_for(db, project.id):
        raise ProductionError(
            "This render has a YouTube upload record. Edit its metadata in YouTube Studio."
        )


def project_view(db, project):
    paths = {}
    upload = upload_for(db, project.id)
    if project.version:
        for label in (
            "short.mp4",
            "captions.srt",
            "captions.ass",
            "metadata.json",
            "quality.json",
            "rights.json",
            "sources.json",
            "timeline.json",
            "diagram-0.png",
            "poster.png",
        ):
            if storage_path(
                "rendered", str(project.id), str(project.version), label
            ).is_file():
                paths[label] = f"/api/projects/{project.id}/files/{label}"
    return {
        **project.view(),
        "files": paths,
        "upload": upload.view() if upload else None,
    }


def usage(db):
    from zoneinfo import ZoneInfo

    day = now().date().isoformat()
    pacific = now().astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()
    rows = db.execute(
        select(Usage.bucket, func.sum(Usage.units))
        .where(
            ((Usage.bucket == "openai-usd") & (Usage.day == day))
            | (Usage.bucket.like("youtube-%") & (Usage.day == pacific))
        )
        .group_by(Usage.bucket)
    )
    return {bucket: total for bucket, total in rows}


@app.get("/api/health")
def health(db: Session = Depends(database)):
    return {
        "status": "ok",
        "database": db.get(Settings, 1) is not None,
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "ffprobe": shutil.which("ffprobe") is not None,
        "voice_model": storage_path("models", "kokoro-v1.0.int8.onnx").is_file(),
        "publishing": preferences(db).mode,
    }


@app.get("/api/settings")
def get_settings(db: Session = Depends(database)):
    from .services.acquisition import provider_configuration

    return {
        "preferences": preferences(db).model_dump(mode="json"),
        "channel": db.get(Channel, 1).view(),
        "categories": list(CATEGORIES),
        "styles": STYLES,
        "voices": VOICES,
        "youtube_key_configured": bool(env.youtube_api_key.get_secret_value()),
        "stock_media_configured": bool(
            env.pexels_api_key.get_secret_value()
            or env.optional_stock_media_api_key.get_secret_value()
        ),
        "media_providers": provider_configuration(),
        "scene_check": vision_status(),
        "oauth_client_configured": bool(env.google_oauth_client_path),
        "public_project_verified": env.youtube_public_project_verified,
        "usage": usage(db),
        "quota": {
            "search": env.youtube_search_limit,
            "uploads": env.youtube_upload_limit,
            "general": env.youtube_general_limit,
        },
        "storage_bytes": storage_used(),
    }


class SettingsInput(BaseModel):
    preferences: Preferences
    authorize_public: bool = False


@app.put("/api/settings")
def save_settings(body: SettingsInput, db: Session = Depends(database)):
    old = preferences(db)
    prefs = body.preferences
    if prefs.public_enabled and not old.public_enabled and not body.authorize_public:
        raise ProductionError("Explicit public publishing authorization is required")
    if prefs.public_enabled and (
        not env.youtube_public_project_verified or not db.get(Channel, 1).external_id
    ):
        raise ProductionError(
            "Connect the channel and configure an audited YouTube API project"
        )
    if prefs.mode == "autopilot" and not prefs.public_enabled:
        raise ProductionError("Enable public publishing before selecting Autopilot")
    db.get(Settings, 1).data = prefs.model_dump(mode="json")
    log(
        db,
        "Channel settings updated",
        mode=prefs.mode,
        public_enabled=prefs.public_enabled,
    )
    db.commit()
    return get_settings(db)


@app.post("/api/pause")
def pause(body: dict, db: Session = Depends(database)):
    settings = db.get(Settings, 1)
    paused = body.get("paused")
    if not isinstance(paused, bool):
        raise HTTPException(422, "Paused must be true or false")
    settings.data = {**settings.data, "paused": paused}
    log(db, "Automation paused" if paused else "Automation resumed")
    db.commit()
    return settings.data


@app.post("/api/youtube/connect")
def connect(body: dict):
    return {"url": youtube.begin_auth(monetary=body.get("monetary") is True)}


@app.get("/api/youtube/callback")
def callback(state: str = "", code: str = "", db: Session = Depends(database)):
    from urllib.parse import urlencode

    try:
        youtube.finish_auth(db, state, code)
    except ProductionError as error:
        return RedirectResponse("/settings?" + urlencode({"connection": str(error)}))
    return RedirectResponse("/settings?connection=YouTube+channel+connected")


@app.get("/api/trends")
def trends(db: Session = Depends(database)):
    prefs = preferences(db)
    cutoff = (now() - timedelta(days=10)).isoformat()
    rows = db.execute(
        select(Candidate, Trend)
        .join(Trend, Candidate.trend_id == Trend.id)
        .where(
            Trend.data["last_seen"].as_string() > cutoff,
            Trend.category.in_(prefs.categories),
        )
    )
    adjustments = analytics.learning(db)
    ranked = []
    for candidate, trend in rows:
        score, coverage = candidate_rating(candidate, prefs.weights)
        ranked.append(
            {
                **trend.view(),
                **candidate.view(),
                "score": score,
                "score_coverage": coverage,
                "adjustment": adjustments.get(trend.category, 0),
            }
        )

    def rank(topic):
        return (
            topic["score"] if topic["score"] is not None else -1,
            topic["score_coverage"],
            topic["id"],
        )

    eligible = []
    for topic in sorted(ranked, key=rank, reverse=True)[:400]:
        duplicate = next(
            (
                row
                for row in eligible
                if row["category"] == topic["category"]
                and related_title(row["title"], topic["title"])
            ),
            None,
        )
        if duplicate:
            combined = [*duplicate["signals"], *topic.get("signals", [])]
            combined_signals = list(
                {signal["url"]: signal for signal in combined}.values()
            )[:15]
            if topic["state"] == "Approved" and duplicate["state"] != "Approved":
                # Keep the strongest rating in the group and route actions to the approved candidate.
                duplicate["score_basis_title"] = duplicate["title"]
                duplicate.update(
                    {
                        key: topic[key]
                        for key in ("id", "trend_id", "title", "state", "eligibility")
                    }
                )
            duplicate["signals"] = combined_signals
            continue
        eligible.append(topic)
    eligible = sorted(eligible, key=rank, reverse=True)[:200]
    return {
        "trends": eligible,
        "providers": [provider.view() for provider in db.scalars(select(Provider))],
    }


@app.post("/api/tasks/{kind}")
def create_task(kind: str, db: Session = Depends(database)):
    if kind not in {"trends", "daily", "analytics", "backup"}:
        raise HTTPException(404, "Unsupported task")
    running = db.scalar(
        select(Job).where(Job.kind == kind, Job.state.in_(scheduler.ACTIVE)).limit(1)
    )
    job = running or scheduler.enqueue(
        db, kind, data={"force": True} if kind == "trends" else {}
    )
    db.commit()
    return job.view()


@app.get("/api/jobs")
def get_jobs(db: Session = Depends(database)):
    rows = db.scalars(select(Job).order_by(Job.id.desc()).limit(180))
    return [row.view() for row in rows]


@app.post("/api/jobs/{job_id}/{action}")
def job_action(job_id: int, action: str, db: Session = Depends(database)):
    job = find(db, Job, job_id)
    if action == "pause" and job.state == "queued":
        job.state = "paused"
    elif action == "cancel" and job.state in ("queued", "paused"):
        job.state = "skipped"
        job.error = "Canceled by user"
    elif action == "resume" and job.state in ("paused", "failed", "skipped"):
        if job.project_id and scheduler.active_job(db, job.project_id) not in (
            None,
            job,
        ):
            raise ProductionError("Another job is active for this project")
        job.state, job.attempts, job.run_at, job.error = "queued", 0, stamp(), None
        if job.kind == "produce":
            job.data = {k: v for k, v in job.data.items() if k not in {"date", "cycle"}}
    else:
        raise ProductionError("Action unavailable for this job state")
    log(db, f"Job {action}", job.project_id, job=job.id)
    db.commit()
    return job.view()


@app.post("/api/trends/{candidate_id}/{action}")
def trend_action(candidate_id: int, action: str, db: Session = Depends(database)):
    candidate = find(db, Candidate, candidate_id)
    if action in ("approve", "reject"):
        candidate.state = "Approved" if action == "approve" else "Rejected"
        log(db, f"Topic {candidate.state.lower()}", candidate=candidate.id)
        db.commit()
        return candidate.view()
    if action != "generate":
        raise HTTPException(404, "Unknown topic action")
    if candidate.state == "Rejected":
        raise ProductionError("Approve the topic before generating")
    trend = db.get(Trend, candidate.trend_id)
    if trend.category not in preferences(db).categories:
        raise ProductionError(
            "Enable this topic category in Settings before generating"
        )
    existing = db.scalar(select(Project.id).where(Project.candidate_id == candidate.id))
    project = scheduler.new_project(db, candidate)
    db.commit()
    return {**project.view(), "job_queued": existing is None}


@app.post("/api/sample")
def make_sample(db: Session = Depends(database)):
    project = scheduler.new_project(db)
    db.commit()
    return project.view()


@app.get("/api/projects")
def projects(db: Session = Depends(database)):
    return [
        project_view(db, project)
        for project in db.scalars(
            select(Project).order_by(Project.id.desc()).limit(120)
        )
    ]


@app.get("/api/projects/{id}")
def project_detail(id: int, db: Session = Depends(database)):
    project = find(db, Project, id)
    report = latest(db, Report, id)
    script = latest(db, Script, id)
    snapshots = list(db.scalars(select(Analytics).where(Analytics.project_id == id)))
    performance = {row.key.split(":", 1)[0]: row.data for row in snapshots}
    upload = upload_for(db, id)
    if upload and upload.youtube_id:
        video_report = db.scalar(select(Analytics).where(Analytics.key == "videos"))
        if video_report:
            performance["video_report"] = next(
                (
                    row
                    for row in video_report.data.get("rows", [])
                    if row.get("video") == upload.youtube_id
                ),
                None,
            )
    timeline = []
    if project.version:
        import json

        path = storage_path("rendered", str(id), str(project.version), "timeline.json")
        if path.is_file():
            timeline = json.loads(path.read_text())
    def present_scene(scene):
        asset_id = scene.get("asset_id")
        asset = db.get(Asset, asset_id) if scene.get("shot_type") is None and asset_id else None
        return {
            **scene,
            "shot_type": resolve_shot_type(scene.get("shot_type"), asset.data.get("kind") if asset else None),
            "shot_intent": scene.get("shot_intent", ""),
        }

    view = project_view(db, project)
    if draft := view.get("editor_draft"):
        view["editor_draft"] = {**draft, "scenes": [present_scene(scene) for scene in draft["scenes"]]}
    return {
        **view,
        "timeline": timeline,
        "script_description": script.data.get("description") if script else None,
        "performance": performance,
        "report": report.view() if report else None,
        "scenes": [present_scene(row.view()) for row in sorted(records(db, Scene, id), key=lambda row: row.position)],
        "claims": [row.data for row in records(db, Claim, id)],
        "research": list(
            {
                row["url"]: row
                for row in [
                    *project.data.get("supplemental_sources", []),
                    *(record.data for record in records(db, Research, id)),
                ]
            }.values()
        ),
        "references": [row.data for row in records(db, Reference, id)],
    }


class SupportingSource(BaseModel):
    url: str = Field(min_length=12, max_length=650)


@app.post("/api/projects/{id}/sources")
def add_supporting_source(
    id: int, body: SupportingSource, db: Session = Depends(database)
):
    project = find(db, Project, id)
    editable(db, project)
    supplied = project.data.get("supplemental_sources", [])
    if any(row["url"] == body.url for row in supplied):
        raise ProductionError("This source is already attached")
    if len(supplied) >= 4:
        raise ProductionError("A project can hold up to four additional sources")
    context = " ".join(row["excerpt"] for row in supplied[:1])
    source = supplemental_article(body.url, project.data["topic"], context)
    project.data = {**project.data, "supplemental_sources": [*supplied, source]}
    log(db, "Added supporting source", id)
    db.commit()
    return source


class ProjectEdit(BaseModel):
    title: str = Field(min_length=5, max_length=100)
    description: str = Field(max_length=3500)
    scenes: list[SceneInput] = Field(default_factory=list, max_length=8)
    music_id: int | None = Field(default=None, ge=1)
    voice: str | None = None
    synthetic: bool = False
    made_for_kids: bool = False

    @field_validator("title")
    @classmethod
    def safe_title(cls, title):
        if any(c in title for c in "<>\n\r"):
            raise ValueError("Invalid title characters")
        return title


class EditorScene(SceneInput):
    label: str = Field(max_length=65)
    narration: str = Field(max_length=500)


class DraftEdit(BaseModel):
    title: str = Field(max_length=100)
    description: str = Field(max_length=3500)
    scenes: list[EditorScene] = Field(max_length=8)
    music_id: int | None = Field(default=None, ge=1)
    voice: str | None = None
    synthetic: bool = False
    made_for_kids: bool = False
    base_version: int = Field(ge=0)


@app.put("/api/projects/{id}/draft")
def autosave_draft(id: int, body: DraftEdit, db: Session = Depends(database)):
    project = find(db, Project, id)
    editable(db, project)
    if body.base_version != project.version:
        raise ProductionError("A new render is ready. Reload before editing it.")
    saved_at = stamp()
    project.data = {
        **project.data,
        "editor_draft": {**body.model_dump(), "saved_at": saved_at},
    }
    db.commit()
    return {"saved_at": saved_at}


@app.delete("/api/projects/{id}/draft")
def discard_draft(id: int, db: Session = Depends(database)):
    project = find(db, Project, id)
    editable(db, project)
    project.data = {
        key: value for key, value in project.data.items() if key != "editor_draft"
    }
    db.commit()
    return {"discarded": True}


class HookComparison(BaseModel):
    opening: SceneInput
    alternative: str = Field(min_length=3, max_length=95)
    voice: str | None = None


@app.post("/api/projects/{id}/hook-comparisons")
def create_hook_comparison(
    id: int, body: HookComparison, db: Session = Depends(database)
):
    project = find(db, Project, id)
    editable(db, project)
    if body.voice and body.voice not in VOICES:
        raise ProductionError("Unknown voice")
    if (
        len(body.opening.narration.split()) > 42
        or len(body.alternative.strip().split()) > 14
    ):
        raise ProductionError(
            "Use at most 42 words in scene one and 14 words in the alternative opening"
        )
    job = scheduler.enqueue(db, "hook_compare", id, body.model_dump())
    db.commit()
    return job.view()


@app.get("/api/projects/{id}/hook-comparisons/{job_id}/{variant}")
def hook_comparison_file(
    id: int, job_id: int, variant: str, db: Session = Depends(database)
):
    job = find(db, Job, job_id)
    if (
        job.project_id != id
        or job.kind != "hook_compare"
        or job.state != "done"
        or variant not in {"a", "b"}
    ):
        raise HTTPException(404, "Opening preview not found")
    path = storage_path("hook-previews", str(id), str(job_id), variant, "short.mp4")
    if not path.is_file():
        raise HTTPException(404, "Opening preview not found")
    return FileResponse(path, media_type="video/mp4")


@app.put("/api/projects/{id}")
def edit(id: int, body: ProjectEdit, db: Session = Depends(database)):
    project = find(db, Project, id)
    editable(db, project)
    if body.scenes and len(body.scenes) < 3:
        raise ProductionError("Keep at least three scenes")
    if body.scenes:
        set_scenes(db, project, [scene.model_dump() for scene in body.scenes])
        project.stage = "Needs render"
        project.approved = False
    if body.voice and body.voice not in VOICES:
        raise ProductionError("Unknown voice")
    project.data = {
        **{key: value for key, value in project.data.items() if key != "editor_draft"},
        "metadata_edit": {"title": body.title, "description": body.description},
        "draft_voice": body.voice,
        "music_id": body.music_id,
        "synthetic": body.synthetic,
        "madeForKids": body.made_for_kids,
    }
    project.title = body.title
    if project.version:
        project.stage = "Needs render"
        project.approved = False
    log(db, "Scene and metadata changes saved", id)
    db.commit()
    return project.view()


class Action(BaseModel):
    authorize: bool = False
    publish_at: str | None = None
    voice: str | None = None
    regenerate: bool = False


@app.post("/api/projects/{id}/{action}")
def project_action(id: int, action: str, body: Action, db: Session = Depends(database)):
    project = find(db, Project, id)
    if action in ("render", "approve", "reject"):
        editable(db, project)
        if action == "render":
            overrides = {}
            if body.voice:
                if body.voice not in VOICES:
                    raise ProductionError("Unknown voice")
                overrides = {"voice": body.voice, "voice_provider": "kokoro"}
            job = scheduler.enqueue(
                db,
                "produce",
                id,
                {"regenerate": body.regenerate, "overrides": overrides},
            )
            project.stage = "Discovered"
            project.approved = False
            db.commit()
            return job.view()
        if action == "approve" and project.stage != "Ready":
            raise ProductionError("Approve a render that passed quality review")
        project.approved = action == "approve"
        if action == "reject":
            project.stage = "Rejected"
        log(db, f"Project {action} confirmed", id)
        db.commit()
        return project.view()
    if scheduler.active_job(db, id):
        raise ProductionError("An active job already exists for this project")
    if action == "unschedule":
        upload = upload_for(db, id)
        if not upload or upload.stage != "Scheduled":
            raise ProductionError("No schedule exists to clear")
        job = scheduler.enqueue(db, "unschedule", id)
    elif action == "upload":
        if not body.authorize:
            raise ProductionError("Confirm the intended YouTube upload")
        at = parse_time(body.publish_at)
        if body.publish_at and (not at or at <= now() + timedelta(minutes=10)):
            raise ProductionError(
                "Choose a schedule at least ten minutes in the future"
            )
        youtube.ensure_publishable(db, project, at, authorized=True)
        job = scheduler.enqueue(
            db,
            "upload",
            id,
            {"authorized": True, "publish_at": at.isoformat() if at else None},
        )
    else:
        raise HTTPException(404, "Unknown action")
    db.commit()
    return job.view()


@app.get("/api/projects/{id}/files/{name}")
def files(id: int, name: str, download: bool = False, db: Session = Depends(database)):
    project = find(db, Project, id)
    if not re.fullmatch(
        r"short\.mp4|captions\.(srt|ass)|(metadata|quality|rights|sources|timeline)\.json|(?:diagram-0|poster)\.png",
        name,
    ):
        raise HTTPException(404, "File not found")
    path = storage_path("rendered", str(id), str(project.version), name)
    if not path.is_file():
        raise HTTPException(404, "File not found")
    # The file name is stable across renders, so the browser must revalidate
    # instead of replaying an older cached video or poster.
    return FileResponse(
        path,
        filename=name if download else None,
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


@app.get("/api/media")
def media_list(db: Session = Depends(database)):
    rows = db.execute(
        select(Asset, License).join(License).order_by(Asset.id.desc()).limit(180)
    )
    projects = list(db.scalars(select(Project)))
    generated_owner = {
        asset_id: project.id
        for project in projects
        for asset_id in project.data.get("source_asset_ids", [])
        if project.data.get("sample")
    }
    assets = []
    for asset, license_row in rows:
        data = {**asset.view(), **license_row.data}
        if data.get("acquisition") == "generated":
            owner = re.fullmatch(r"local://project/(\d+)", data.get("source_url", ""))
            data["project_id"] = (
                int(owner[1]) if owner else generated_owner.get(asset.id)
            )
        assets.append(data)
    return assets


@app.post("/api/media")
def media_create(
    file: UploadFile = File(),
    license_name: str = Form(),
    source: str = Form(),
    creator: str = Form(),
    evidence: str = Form(),
    attribution: str = Form(""),
    commercial: bool = Form(False),
    modifications: bool = Form(False),
    approved: bool = Form(False),
    db: Session = Depends(database),
):
    if (
        not source.startswith(("https://", "local://"))
        or license_name not in ALLOWED_LICENSES
    ):
        raise ProductionError("Provide a supported license name and source URL")
    limit = 600 * 1024**2
    check_space(preferences(db), min(limit, file.size or limit))
    token = secrets.token_hex(16)
    extension = Path(file.filename or "").suffix.lower()
    if extension not in (
        ".mp4",
        ".mov",
        ".webm",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".m4a",
        ".mp3",
        ".wav",
        ".ogg",
    ):
        raise ProductionError("Unsupported media format")
    path = storage_path("source_media", token + extension)
    path.parent.mkdir(exist_ok=True)
    digest = None
    try:
        with path.open("wb") as target:
            count = 0
            while chunk := file.file.read(1024**2):
                count += len(chunk)
                if count > limit:
                    raise ProductionError("Media exceeds the 600 MB import limit")
                target.write(chunk)
        digest = sha(path)
        if db.scalar(select(Asset.id).where(Asset.checksum == digest)):
            raise ProductionError("This source is already in the rights registry")
        info = probe(path)
        audio = any(s["codec_type"] == "audio" for s in info["streams"])
        video = any(s["codec_type"] == "video" for s in info["streams"])
        kind = (
            "image"
            if extension in (".jpg", ".jpeg", ".png", ".webp") and video
            else "video"
            if video
            else "audio"
            if audio
            else None
        )
        if not kind:
            raise ProductionError("No supported media stream found")
        if kind == "image":
            from PIL import Image

            with Image.open(path) as image:
                image.verify()
        license_record = {
            "license": license_name,
            "source_url": source[:500],
            "creator": creator.strip()[:250],
            "evidence": evidence.strip()[:1500],
            "attribution": attribution.strip()[:500],
            "commercial": commercial,
            "modifications": modifications,
            "acquisition": "operator import",
            "verified_at": stamp() if approved else None,
            "approved": approved,
        }
        asset = Asset(
            checksum=digest,
            approved=rights_ok(license_record),
            data={
                "kind": kind,
                "path": str(path.relative_to(env.storage)),
                "name": Path(file.filename or path.name).name[:200],
                "duration": float(info["format"].get("duration", 0)),
            },
        )
        license_record["approved"] = asset.approved
        db.add(asset)
        db.flush()
        db.add(License(asset_id=asset.id, data=license_record))
        log(db, "Media imported", asset=asset.id, approved=asset.approved)
        db.commit()
        return asset.view()
    except Exception:
        path.unlink(missing_ok=True)
        raise


class CommonsImport(BaseModel):
    url: str = Field(min_length=30, max_length=600)


@app.post("/api/media/commons")
def media_commons(body: CommonsImport, db: Session = Depends(database)):
    import httpx
    from .services.acquisition import import_commons

    try:
        return import_commons(db, preferences(db), body.url).view()
    except (httpx.HTTPError, OSError) as error:
        raise ProductionError("Wikimedia did not supply a usable media file") from error


class RightsReview(BaseModel):
    evidence: str = Field(min_length=3, max_length=1500)
    attribution: str = Field(default="", max_length=500)
    commercial: bool
    modifications: bool
    approved: bool


@app.put("/api/media/{id}/rights")
def review_rights(id: int, body: RightsReview, db: Session = Depends(database)):
    asset = find(db, Asset, id)
    license_record = db.scalar(select(License).where(License.asset_id == id))
    if not license_record:
        raise HTTPException(404, "License record not found")
    if license_record.data.get("acquisition") != "operator import":
        raise ProductionError(
            "This asset's rights evidence was recorded by its provider"
        )
    data = {
        **license_record.data,
        **body.model_dump(),
        "verified_at": stamp() if body.approved else None,
    }
    asset.approved = rights_ok(data)
    license_record.data = {**data, "approved": asset.approved}
    log(db, "Media rights reviewed", asset=id, approved=asset.approved)
    db.commit()
    return {**asset.view(), **license_record.data}


@app.post("/api/media/{id}/clip")
def clip(id: int, body: dict, db: Session = Depends(database)):
    asset = find(db, Asset, id)
    if not asset.approved or asset.data["kind"] != "video":
        raise ProductionError("Select a verified video to analyze clips")
    job = scheduler.enqueue(
        db, "clip", data={"asset_id": id, "focus": str(body.get("focus", ""))[:200]}
    )
    db.commit()
    return job.view()


@app.get("/api/media/{id}/clips/{index}")
def clip_file(id: int, index: int, db: Session = Depends(database)):
    find(db, Asset, id)
    path = storage_path("clips", str(id), f"clip-{index}.mp4")
    if index not in range(3) or not path.is_file():
        raise HTTPException(404, "Clip not found")
    return FileResponse(path, media_type="video/mp4")


@app.get("/api/analytics")
def analytics_view(db: Session = Depends(database)):
    return {
        "series": {row.key: row.data for row in db.scalars(select(Analytics))},
        "learning": analytics.learning(db),
    }


@app.get("/api/logs")
def logs(severity: str = "", q: str = "", db: Session = Depends(database)):
    statement = select(Audit)
    if severity:
        statement = statement.where(Audit.severity == severity)
    if q:
        statement = statement.where(Audit.message.icontains(q[:150], autoescape=True))
    return [
        record.view()
        for record in db.scalars(statement.order_by(Audit.id.desc()).limit(160))
    ]


if (DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="frontend")


@app.get("/{page:path}")
def frontend(page: str):
    if page.startswith("api/"):
        raise HTTPException(404, "API endpoint not found")
    index = DIST / "index.html"
    if not index.is_file():
        return JSONResponse(
            {"detail": "Run npm --prefix frontend run build, or use scripts/dev.sh"},
            status_code=503,
        )
    return FileResponse(index)
