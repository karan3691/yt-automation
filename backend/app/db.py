from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import (
    JSON,
    ForeignKey,
    String,
    UniqueConstraint,
    create_engine,
    event,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from .config import ROOT, Preferences, env


def now() -> datetime:
    return datetime.now(UTC)


def stamp() -> str:
    return now().isoformat()


class Base(DeclarativeBase):
    pass


class Record:
    id: Mapped[int] = mapped_column(primary_key=True)
    created: Mapped[str] = mapped_column(String(40), default=stamp, index=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)

    def view(self):
        return {
            **self.data,
            **{
                c.name: getattr(self, c.name)
                for c in self.__table__.columns
                if c.name != "data"
            },
        }


class Channel(Record, Base):
    __tablename__ = "channel_profiles"
    external_id: Mapped[str | None] = mapped_column(String(80), unique=True)


class Settings(Record, Base):
    __tablename__ = "application_settings"


class Provider(Record, Base):
    __tablename__ = "trend_sources"
    name: Mapped[str] = mapped_column(unique=True)


class Trend(Record, Base):
    __tablename__ = "trends"
    title: Mapped[str]
    category: Mapped[str] = mapped_column(index=True)
    signature: Mapped[str] = mapped_column(unique=True)


class Observation(Record, Base):
    __tablename__ = "trend_observations"
    trend_id: Mapped[int] = mapped_column(ForeignKey("trends.id"), index=True)
    external_key: Mapped[str] = mapped_column(index=True)


class Candidate(Record, Base):
    __tablename__ = "topic_candidates"
    __table_args__ = (UniqueConstraint("channel_id", "trend_id"),)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channel_profiles.id"))
    trend_id: Mapped[int] = mapped_column(ForeignKey("trends.id"), index=True)
    state: Mapped[str] = mapped_column(default="New")
    score: Mapped[float] = mapped_column(index=True)


class Project(Record, Base):
    __tablename__ = "video_projects"
    channel_id: Mapped[int] = mapped_column(ForeignKey("channel_profiles.id"))
    candidate_id: Mapped[int | None] = mapped_column(
        ForeignKey("topic_candidates.id"), unique=True
    )
    stage: Mapped[str] = mapped_column(index=True, default="Discovered")
    title: Mapped[str]
    category: Mapped[str]
    version: Mapped[int] = mapped_column(default=0)
    approved: Mapped[bool] = mapped_column(default=False)


class ProjectRecord(Record):
    project_id: Mapped[int] = mapped_column(ForeignKey("video_projects.id"), index=True)


class Research(ProjectRecord, Base):
    __tablename__ = "research_sources"


class Claim(ProjectRecord, Base):
    __tablename__ = "verified_claims"


class Reference(ProjectRecord, Base):
    __tablename__ = "source_videos"


class Asset(Record, Base):
    __tablename__ = "media_assets"
    checksum: Mapped[str] = mapped_column(String(64), index=True)
    approved: Mapped[bool]


class License(Record, Base):
    __tablename__ = "media_licenses"
    asset_id: Mapped[int] = mapped_column(ForeignKey("media_assets.id"), unique=True)


class Script(ProjectRecord, Base):
    __tablename__ = "scripts"


class Voiceover(ProjectRecord, Base):
    __tablename__ = "voiceovers"


class Scene(ProjectRecord, Base):
    __tablename__ = "video_scenes"
    position: Mapped[int]


class Render(ProjectRecord, Base):
    __tablename__ = "render_jobs"


class Report(ProjectRecord, Base):
    __tablename__ = "quality_reports"
    score: Mapped[int]
    passed: Mapped[bool]


class Upload(ProjectRecord, Base):
    __tablename__ = "uploads"
    project_id: Mapped[int] = mapped_column(
        ForeignKey("video_projects.id"), unique=True
    )
    youtube_id: Mapped[str | None] = mapped_column(unique=True)
    fingerprint: Mapped[str] = mapped_column(unique=True)
    stage: Mapped[str]
    session_url: Mapped[str | None]
    publish_at: Mapped[str | None]
    committed: Mapped[int] = mapped_column(default=0)

    def view(self):
        return {k: v for k, v in super().view().items() if k != "session_url"}


class Job(Record, Base):
    __tablename__ = "scheduled_jobs"
    key: Mapped[str] = mapped_column(unique=True)
    kind: Mapped[str]
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("video_projects.id"), index=True
    )
    state: Mapped[str] = mapped_column(default="queued", index=True)
    run_at: Mapped[str] = mapped_column(default=stamp, index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None]


class Analytics(Record, Base):
    __tablename__ = "video_analytics"
    key: Mapped[str] = mapped_column(unique=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("video_projects.id"))


class Experiment(ProjectRecord, Base):
    __tablename__ = "experiments"


class Usage(Record, Base):
    __tablename__ = "provider_usage"
    bucket: Mapped[str] = mapped_column(index=True)
    day: Mapped[str] = mapped_column(index=True)
    units: Mapped[float]


class Audit(Record, Base):
    __tablename__ = "audit_logs"
    severity: Mapped[str] = mapped_column(index=True)
    message: Mapped[str]
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("video_projects.id"), index=True
    )


def make_engine(url):
    engine = create_engine(url)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def sqlite_settings(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=10000")
            connection.execute("PRAGMA journal_mode=WAL")

    return engine


env.storage.mkdir(parents=True, exist_ok=True, mode=0o700)
engine = make_engine(
    env.database_url or f"sqlite:///{env.storage / 'autopilot.sqlite3'}"
)


def migrate():
    from alembic import command
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", str(ROOT / "backend/migrations"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


def initialize():
    migrate()
    with Session(engine) as db:
        if db.get(Settings, 1) is None:
            db.add(
                Settings(
                    id=1,
                    data=Preferences(
                        mode="review" if env.publish_mode == "review" else "dry_run"
                    ).model_dump(mode="json"),
                )
            )
        if db.get(Channel, 1) is None:
            db.add(Channel(id=1, data={}))
        db.commit()


def preferences(db):
    return Preferences.model_validate(db.get(Settings, 1).data)


def log(db, message, project_id=None, severity="info", **data):
    db.add(Audit(message=message, project_id=project_id, severity=severity, data=data))


def latest(db, model, project_id):
    return db.scalar(
        select(model)
        .where(model.project_id == project_id)
        .order_by(model.id.desc())
        .limit(1)
    )


def storage_path(*parts: str) -> Path:
    path = env.storage.joinpath(*parts).resolve()
    if not path.is_relative_to(env.storage):
        raise ValueError("Invalid storage path")
    return path
