"""Search Openverse and import media from public archive catalogs."""

import io
import json
import math
import re
import secrets
from typing import Literal
from urllib.parse import urlencode

import httpx
from bs4 import BeautifulSoup
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select

from app.config import https_media_url
from app.db import Asset, License, log, stamp, storage_path

from .discovery import clean, fetch_public
from .media import ProductionError, probe, rights_ok, sha
from .provider_io import RetryLater, cached_search, request

OPENVERSE = "https://api.openverse.org/v1/images/"
OPENVERSE_STATE = {"last_error": None}
LICENSES = {
    "cc0": "CC0",
    "pdm": "Public domain",
    "by": "CC BY",
    "by-sa": "CC BY-SA",
}
LICENSE_PATH = re.compile(
    r"https?://creativecommons\.org/(?:(licenses)/(by|by-sa)/(2\.0|2\.5|3\.0|4\.0)"
    r"|(publicdomain)/(zero|mark)/(1\.0))(?:/deed(?:\.[a-zA-Z_-]+)?)?/?"
)


def license_reference(url):
    parsed = LICENSE_PATH.fullmatch(url)
    if not parsed:
        raise ValueError(
            "A supported Creative Commons license or public domain mark is required"
        )
    family = parsed[1] or parsed[4]
    name = parsed[2] or parsed[5]
    version = parsed[3] or parsed[6]
    code = {"zero": "cc0", "mark": "pdm"}.get(name, name)
    return code, f"https://creativecommons.org/{family}/{name}/{version}/"


class CatalogItem(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=350)
    creator: str = Field(min_length=1, max_length=250)
    source_url: str = Field(max_length=500)
    download_url: str = Field(max_length=2000)
    license_url: str = Field(max_length=200)
    description: str = Field(default="", max_length=3000)
    kind: Literal["image", "video"] = "image"
    collection: str = Field(default="", max_length=100)

    @field_validator("source_url", "download_url")
    @classmethod
    def validate_url(cls, value):
        return https_media_url(value)

    @field_validator("license_url")
    @classmethod
    def normalize_license(cls, value):
        return license_reference(value)[1]


def openverse_results(query, collection=None):
    params = {"q": query[:180], "page_size": 20, "license": ",".join(LICENSES)}
    if collection:
        params["source"] = collection
    url = f"{OPENVERSE}?{urlencode(params)}"

    def search():
        try:
            payload = json.loads(
                request(url, lambda: fetch_public(url, trusted=("api.openverse.org",)))
            )
            rows = payload["results"]
            if not isinstance(rows, list):
                raise ValueError("Invalid results")
        except RetryLater as error:
            OPENVERSE_STATE["last_error"] = str(error)
            raise
        except httpx.HTTPStatusError as error:
            message = (
                f"Openverse search unavailable (HTTP {error.response.status_code})"
            )
            OPENVERSE_STATE["last_error"] = message
            raise ProductionError(message) from error
        except (
            ProductionError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            httpx.HTTPError,
        ) as error:
            message = "Openverse search unavailable"
            OPENVERSE_STATE["last_error"] = message
            raise ProductionError(message) from error
        OPENVERSE_STATE["last_error"] = None
        return rows

    rows = cached_search("openverse", params, search, ttl=3600)
    items = []
    for row in rows:
        if not isinstance(row, dict) or row.get("mature"):
            continue
        try:
            code, license_url = license_reference(row.get("license_url") or "")
            if code != row.get("license"):
                continue
            tags = (
                tag.get("name")
                for tag in (row.get("tags") or [])
                if isinstance(tag, dict)
            )
            items.append(
                CatalogItem(
                    title=clean(row.get("title") or "")[:350],
                    creator=clean(row.get("creator") or "")[:250],
                    source_url=row.get("foreign_landing_url"),
                    download_url=row.get("url"),
                    license_url=license_url,
                    description=" ".join(tag for tag in tags if isinstance(tag, str))[
                        :3000
                    ],
                    collection=row.get("source") or row.get("provider") or "",
                )
            )
        except (ValueError, TypeError):
            continue
    return items


def archive_catalog(url):
    def search():
        try:
            payload = request(url, lambda: fetch_public(url, limit=2_000_000))
            items = json.loads(payload)["items"]
            if not isinstance(items, list):
                raise ValueError("Expected a list of media items")
            return items
        except RetryLater:
            raise
        except (
            ProductionError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            httpx.HTTPError,
        ) as error:
            raise ProductionError(
                "Archive catalog is unavailable or does not contain an items list"
            ) from error

    items = cached_search("archive", url, search, ttl=900)
    valid = []
    for item in items:
        try:
            valid.append(CatalogItem.model_validate(item))
        except ValidationError:
            continue
    return valid


def confirm_openverse_license(item):
    """Confirm the indexed license against a declaration on the original record."""
    try:
        source = request(
            item.source_url, lambda: fetch_public(item.source_url, limit=4_000_000)
        )
    except RetryLater:
        raise
    except (ProductionError, OSError, ValueError, httpx.HTTPError) as error:
        raise ProductionError(
            "Could not verify the license on the original Openverse source"
        ) from error
    page = BeautifulSoup(source, "html.parser")
    declarations = set()
    for tag in page.select(
        'a[rel~="license"], link[rel~="license"], [itemprop~="license"]'
    ):
        if value := tag.get("href") or tag.get("content"):
            try:
                declarations.add(license_reference(str(value))[1])
            except ValueError:
                continue
    if declarations != {item.license_url}:
        raise ProductionError(
            "The original Openverse source does not confirm the indexed license"
        )


def import_catalog_item(db, prefs, item, provider, *, archive_url=None):
    # Archive manifests are supplied by the operator as the rights record.
    if archive_url is None:
        confirm_openverse_license(item)
    from .pipeline import check_space

    limit = (25 if item.kind == "image" else 120) * 1024**2
    check_space(prefs, limit)
    payload = request(
        item.download_url, lambda: fetch_public(item.download_url, limit=limit)
    )
    suffix = ".mp4"
    if item.kind == "image":
        try:
            with Image.open(io.BytesIO(payload)) as image:
                suffix = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}[image.format]
                image.verify()
        except (KeyError, OSError, SyntaxError, Image.DecompressionBombError) as error:
            raise ProductionError(
                "Catalog download is not a supported image"
            ) from error

    code, license_url = license_reference(item.license_url)
    license_name = LICENSES[code]
    evidence_source = archive_url or item.source_url
    rights = {
        "license": license_name,
        "creator": item.creator,
        "source_url": item.source_url,
        "acquisition": provider,
        "evidence": f"License {license_url} · Record {evidence_source}",
        "commercial": True,
        "modifications": True,
        "approved": True,
        "verified_at": stamp(),
        "attribution": f"{item.title} by {item.creator} · {license_name} ({license_url}) · cropped for 9:16",
    }
    if item.collection:
        rights["collection"] = item.collection
    path = storage_path("source_media", secrets.token_hex(16) + suffix)
    path.parent.mkdir(exist_ok=True)
    try:
        path.write_bytes(payload)
        duration = 0.0
        if item.kind == "video":
            info = probe(path)
            format_info = info.get("format", {})
            duration = float(format_info.get("duration") or 0)
            if not (
                0 < duration
                and math.isfinite(duration)
                and {"mov", "matroska", "webm"}
                & set(format_info.get("format_name", "").split(","))
                and any(
                    stream.get("codec_type") == "video"
                    for stream in info.get("streams", [])
                )
            ):
                raise ProductionError("Archive download is not a supported video")
        digest = sha(path)
        existing = db.scalar(select(Asset).where(Asset.checksum == digest))
        if existing:
            path.unlink()
            license_row = db.scalar(
                select(License).where(License.asset_id == existing.id)
            )
            if (
                existing.approved
                and existing.data.get("kind") == item.kind
                and license_row
                and rights_ok(license_row.data)
            ):
                return existing
            raise ProductionError(
                "This file is already in the rights registry with a different status"
            )

        asset = Asset(
            checksum=digest,
            approved=True,
            data={
                "kind": item.kind,
                "path": str(path.relative_to(path.parent.parent)),
                "name": item.title[:200],
                "duration": duration,
            },
        )
        db.add(asset)
        db.flush()
        db.add(License(asset_id=asset.id, data=rights))
        log(db, f"Media acquired from {provider}", asset=asset.id)
        db.commit()
        return asset
    except Exception:
        db.rollback()
        path.unlink(missing_ok=True)
        raise
