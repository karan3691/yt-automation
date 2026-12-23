import re
from datetime import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
CATEGORIES = {
    "Scientific discoveries": "science scientists scientific discovery research physicists chemistry laboratory particles molecule physics quantum",
    "Unusual inventions": "invention inventions patent device prototype gadget inventor",
    "Engineering": "engineering engineer bridge turbine battery fusion construction materials structure reactor manufacturing",
    "Technology and AI": "technology robot robotics artificial intelligence software computing chip semiconductor ai algorithm",
    "Animal behavior": "animal animals bird birds whale whales species marine octopus mammal mammals wildlife behavior",
    "Interesting historical events": "history ancient archaeology excavation historical archaeology civilization",
    "Extraordinary natural phenomena": "volcano earthquake aurora storm lightning ocean glacier meteor weather",
    "Psychology and human behavior": "psychology brain memory cognition behavior perception",
    "Business and luxury": "business luxury markets brands economy",
    "Educational podcast commentary": "podcast interview conversation lecture",
}
WEIGHTS = dict(
    momentum=25,
    engagement=20,
    story=15,
    visual=15,
    audience=10,
    competition=10,
    channel=5,
)
STYLES = (
    "Documentary explainer",
    "Science storytelling",
    "Cinematic discovery",
    "Talking-head commentary",
    "Visual comparison",
)
VOICES = ("af_heart", "af_bella", "am_michael", "bf_emma", "bm_george")
HOOKS = (
    "Curiosity gap",
    "Unexpected fact",
    "Counterintuitive observation",
    "Question",
    "Mini mystery",
    "Visual-first explanation",
)


class Environment(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")
    youtube_api_key: SecretStr = SecretStr("")
    google_oauth_client_path: str = ""
    optional_llm_api_key: SecretStr = SecretStr("")
    optional_stock_media_api_key: SecretStr = SecretStr("")
    pexels_api_key: SecretStr = SecretStr("")
    pixabay_api_key: SecretStr = SecretStr("")
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3:4b"
    ollama_vision_model: str = ""
    database_url: str = ""
    storage_directory: Path = Path("storage")
    target_region: str = "US"
    target_language: str = "en"
    target_timezone: str = "America/New_York"
    daily_video_limit: int = 5
    minimum_quality_score: int = 85
    max_daily_cost: float = 0
    max_monthly_cost: float = 0
    publish_mode: Literal["dry_run", "review", "autopilot"] = "dry_run"
    auto_publish_enabled: bool = False
    max_concurrent_render_jobs: int = Field(default=1, ge=1, le=1)
    max_storage_gb: float = 8
    voice_provider: Literal["kokoro", "say"] = "kokoro"
    youtube_public_project_verified: bool = False
    youtube_search_limit: int = 100
    youtube_upload_limit: int = 100
    youtube_general_limit: int = 10000
    port: int = 8642
    job_retry_limit: int = Field(default=3, ge=1, le=10)
    model_timeout_seconds: int = Field(default=240, ge=30, le=1200)
    ffmpeg_timeout_seconds: int = Field(default=240, ge=30, le=1800)
    feed_timeout_seconds: int = Field(default=10, ge=3, le=60)

    @property
    def storage(self) -> Path:
        return (ROOT / self.storage_directory).resolve()


env = Environment()


def https_media_url(value):
    parts = urlsplit(value)
    if (
        parts.scheme != "https" or not parts.hostname or parts.username is not None
        or parts.password is not None or parts.port not in (None, 443)
    ):
        raise ValueError("Use a public HTTPS URL without credentials")
    return value


class MediaArchive(BaseModel):
    category: str
    name: str = Field(min_length=1, max_length=80)
    source: str = Field(min_length=1, max_length=1000)

    @field_validator("category")
    @classmethod
    def known_category(cls, value):
        if value not in CATEGORIES:
            raise ValueError("Unrecognized archive category")
        return value

    @field_validator("name", "source", mode="before")
    @classmethod
    def trim_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("source")
    @classmethod
    def supported_source(cls, value):
        if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", value):
            return value
        return https_media_url(value)


class Preferences(BaseModel):
    channel_name: str = Field(default="Discovery Lab", min_length=1, max_length=80)
    regions: list[str] = Field(
        default_factory=lambda: list(
            dict.fromkeys([env.target_region, "US", "GB", "CA", "AU"])
        ),
        min_length=1,
        max_length=10,
    )
    timezone: str = env.target_timezone
    categories: list[str] = Field(
        default_factory=lambda: list(CATEGORIES)[:4], min_length=1
    )

    @field_validator("categories")
    @classmethod
    def remove_space_default(cls, value):
        selected = list(dict.fromkeys(category for category in value if category in CATEGORIES))
        if not selected:
            selected = list(CATEGORIES)[:4]
        return selected
    slots: list[time] = Field(
        default_factory=lambda: [time(h) for h in (8, 11, 14, 17, 20)], max_length=10
    )
    production_time: time = time(5)
    daily_limit: int = Field(default=env.daily_video_limit, ge=1, le=5)
    quality: int = Field(default=env.minimum_quality_score, ge=0, le=100)
    buffer: int = Field(default=5, ge=0, le=30)
    model: str = Field(default=env.ollama_model, min_length=1, max_length=100)
    model_provider: Literal["ollama", "openai"] = "ollama"
    voice_provider: Literal["kokoro", "say"] = env.voice_provider
    voice: Literal["af_heart", "af_bella", "am_michael", "bf_emma", "bm_george"] = (
        "af_heart"
    )
    speed: float = Field(default=1, ge=0.8, le=1.25)
    caption_font: Literal["Arial", "Helvetica", "DejaVu Sans"] = "Arial"
    caption_size: int = Field(default=58, ge=40, le=64)
    caption_box: bool = False
    caption_highlight: bool = True
    hook_overlay: bool = True
    scene_transitions: bool = True
    default_music_id: int | None = Field(default=None, ge=1)
    style: str = "Cinematic discovery"

    @field_validator("style", mode="before")
    @classmethod
    def remove_legacy_visual_styles(cls, value):
        return value if value in STYLES else "Cinematic discovery"

    mode: Literal["dry_run", "review", "autopilot"] = "dry_run"
    public_enabled: bool = False
    recurring: bool = False
    paused: bool = False
    daily_cost: float = Field(default=env.max_daily_cost, ge=0)
    monthly_cost: float = Field(default=env.max_monthly_cost, ge=0)
    storage_gb: float = Field(default=env.max_storage_gb, gt=0.1)
    weights: dict[str, float] = Field(default_factory=lambda: WEIGHTS.copy())
    extra_feeds: list[str] = Field(default_factory=list, max_length=8)
    pronunciations: dict[str, str] = Field(default_factory=dict, max_length=40)
    media_providers: dict[str, bool] = Field(
        default_factory=lambda: dict.fromkeys(("commons", "pexels", "pixabay", "openverse"), True)
    )
    media_archives: list[MediaArchive] = Field(default_factory=list, max_length=30)

    @field_validator("media_providers")
    @classmethod
    def known_media_providers(cls, value):
        return {
            name: bool(value.get(name, True))
            for name in ("commons", "pexels", "pixabay", "openverse")
        }

    @field_validator("media_archives")
    @classmethod
    def unique_archives(cls, value):
        keys = {(archive.category, archive.source) for archive in value}
        if len(keys) != len(value):
            raise ValueError("An archive can only be added once per category")
        return value

    @field_validator("pronunciations")
    @classmethod
    def dictionary_terms(cls, value):
        if any(
            not 1 <= len(term) <= 80 or not 1 <= len(pronunciation.strip()) <= 100
            for term, pronunciation in value.items()
        ):
            raise ValueError("Pronunciation terms and replacements must be short text")
        return value

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (KeyError, ValueError) as error:
            raise ValueError("Enter a valid IANA timezone") from error
        return value

    @field_validator("categories", "regions")
    @classmethod
    def known_values(cls, values, info):
        if info.field_name == "categories" and set(values) - set(CATEGORIES):
            raise ValueError("Unrecognized category")
        if info.field_name == "regions" and any(
            len(v) != 2 or not v.isascii() or not v.isupper() for v in values
        ):
            raise ValueError("Use two-letter uppercase region codes")
        return list(dict.fromkeys(values))

    @field_validator("style")
    @classmethod
    def known_style(cls, value):
        if value not in STYLES:
            raise ValueError("Unrecognized style")
        return value

    @field_validator("weights")
    @classmethod
    def valid_weights(cls, value):
        if (
            value.keys() != WEIGHTS.keys()
            or any(not 0 <= v <= 100 for v in value.values())
            or abs(sum(value.values()) - 100) > 0.001
        ):
            raise ValueError("Provide all seven weights totaling 100")
        return value
