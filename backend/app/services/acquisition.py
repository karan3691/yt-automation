import io
import json
import hashlib
import re
import secrets
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlparse

import httpx
from PIL import Image
from sqlalchemy import select

from app.config import env
from app.db import Asset, License, log, stamp, storage_path
from .discovery import clean, fetch_public
from .editorial import resolve_shot_type
from . import media_catalog, media_quality, vision
from .media import ProductionError, probe, rights_ok, sha
from .media_search import SceneMediaSearch
from .pipeline import check_space
from .provider_io import RetryLater, cached_search, request
from .storage_files import fingerprint

COMMONS = "https://commons.wikimedia.org"
MAX_DOWNLOAD = 25 * 1024**2
PEXELS = "https://api.pexels.com/v1"
PIXABAY = "https://pixabay.com/api"
MAX_VIDEO_DOWNLOAD = 120 * 1024**2
THUMBNAIL_WIDTH = 1600
CC_LICENSE = re.compile(
    r"https://creativecommons\.org/licenses/(by|by-sa)/(2\.0|2\.5|3\.0|4\.0)(?:/[a-z]{2,3})?/?$"
)
GRAPHIC_TITLE = re.compile(
    r"\b(diagram|chart|graph|plot|infographic|logo|icon|map|table|schema|\d+\s*px)\b",
    re.I,
)
PROVIDER_STATE = {
    "Pexels": {"last_error": None, "remaining": None, "reset": None},
    "Pixabay": {"last_error": None, "remaining": None, "reset": None},
}


def provider_configuration():
    pexels_key = env.pexels_api_key.get_secret_value() or env.optional_stock_media_api_key.get_secret_value()
    return {
        "commons": {"configured": True, "key_required": False, "last_error": None},
        "pexels": {"configured": bool(pexels_key), **PROVIDER_STATE["Pexels"]},
        "pixabay": {"configured": bool(env.pixabay_api_key.get_secret_value()), **PROVIDER_STATE["Pixabay"]},
        "openverse": {"configured": True, "key_required": False, **media_catalog.OPENVERSE_STATE},
    }


def commons_file(url, record=None):
    parsed = urlparse(url)
    title = unquote(parsed.path.removeprefix("/wiki/"))
    if (
        parsed.scheme != "https"
        or parsed.netloc != "commons.wikimedia.org"
        or not title.startswith("File:")
    ):
        raise ProductionError("Use a Wikimedia Commons File page URL")
    if record is not None:
        page = record
    else:
        params = urlencode(
            {
                "action": "query",
                "format": "json",
                "formatversion": 2,
                "prop": "imageinfo",
                "titles": title[:350],
                "iiprop": "url|size|mime|extmetadata",
                "iiurlwidth": THUMBNAIL_WIDTH,
                "iiextmetadatalanguage": "en",
            }
        )
        try:
            document = json.loads(
                provider_download(
                    f"{COMMONS}/w/api.php?{params}",
                    trusted=("commons.wikimedia.org",),
                )
            )
            page = document["query"]["pages"][0]
        except (OSError, ValueError, KeyError, IndexError) as error:
            raise ProductionError(
                "Could not retrieve an individual Commons file record"
            ) from error
    try:
        info = page["imageinfo"][0]
        name = page["title"].removeprefix("File:")
    except (KeyError, IndexError) as error:
        raise ProductionError("Commons search did not return image details") from error
    fields = info.get("extmetadata", {})

    def field(key):
        return clean(fields.get(key, {}).get("value", ""))

    license_url = field("LicenseUrl")
    label = field("LicenseShortName")
    creator = field("Artist")
    restrictions = field("Restrictions")
    normalized = license_url.replace(
        "http://creativecommons.org/", "https://creativecommons.org/"
    )
    license_name = commons_license(label, normalized, creator)
    evidence = f"{label} · {normalized}" if normalized else label
    credit = f"{label} ({normalized})" if normalized else label
    if not creator or restrictions or field("Permission"):
        raise ProductionError(
            "Commons rights include additional terms or lack a clear creator. Review and import the file manually."
        )
    source_url = f"{COMMONS}/wiki/{quote(page['title'].replace(' ', '_'), safe=':')}"
    # Wikimedia asks clients to use listed thumbnail sizes instead of fetching
    # full originals; this also keeps renders inside the download limit.
    download_url = info.get("thumburl") or info["url"]
    if urlparse(download_url).hostname not in {
        "upload.wikimedia.org",
        "thumb.wikimedia.org",
    }:
        raise ProductionError("Commons download URL has an unexpected host")
    info = dict(info, download_url=download_url)
    return info, {
        "license": license_name,
        "creator": creator[:250],
        "source_url": source_url,
        "acquisition": "Wikimedia Commons API",
        "evidence": evidence,
        "commercial": True,
        "modifications": True,
        "approved": True,
        "verified_at": stamp(),
        "attribution": f"{name} by {creator} · {credit} · cropped for 9:16"[
            :500
        ],
    }


def commons_license(label, license_url, creator):
    """Map Commons license metadata to a supported license name."""
    normalized = clean(license_url).replace(
        "http://creativecommons.org/", "https://creativecommons.org/"
    )
    if (
        normalized.startswith("https://creativecommons.org/publicdomain/zero/1.0/")
        and "CC0" in label.upper()
    ):
        return "CC0"
    match = CC_LICENSE.fullmatch(normalized)
    if match:
        if match.group(1) == "by" and label.upper().startswith("CC BY "):
            return "CC BY"
        if match.group(1) == "by-sa" and label.upper().startswith("CC BY-SA"):
            return "CC BY-SA"
    if label.casefold() == "public domain" and "nasa" in creator.casefold():
        return "Public domain"
    raise ProductionError(
        "Commons import supports CC0, CC BY, CC BY-SA and NASA public domain files with clear attribution"
    )


def commons_rights_supported(page):
    """Reject Commons candidates with unclear or unsupported license metadata before fetching bytes."""
    try:
        info = page["imageinfo"][0]
        fields = info.get("extmetadata") or {}
        if not isinstance(fields, dict):
            return False
    except (AttributeError, KeyError, IndexError, TypeError):
        return False
    label = clean(fields.get("LicenseShortName", {}).get("value", ""))
    license_url = clean(fields.get("LicenseUrl", {}).get("value", ""))
    creator = clean(fields.get("Artist", {}).get("value", ""))
    restrictions = clean(fields.get("Restrictions", {}).get("value", ""))
    permission = clean(fields.get("Permission", {}).get("value", ""))
    try:
        commons_license(label, license_url, creator)
    except ProductionError:
        return False
    return bool(creator and not restrictions and not permission)


def provider_download(url, **kwargs):
    return request(url, lambda: fetch_public(url, **kwargs))


def fetch_commons_media(url):
    return provider_download(url, limit=MAX_DOWNLOAD, trusted=(urlparse(url).hostname,))


def registered_asset(db, digest, kind):
    asset = db.scalar(select(Asset).where(Asset.checksum == digest).order_by(Asset.id))
    if asset is None:
        return None
    license_row = db.scalar(select(License).where(License.asset_id == asset.id))
    path = storage_path(asset.data["path"])
    if (
        asset.approved and asset.data["kind"] == kind and license_row
        and rights_ok(license_row.data) and path.is_file() and sha(path) == digest
    ):
        return asset
    raise ProductionError("This file is already in the rights registry with a different status")


def import_commons(db, prefs, url, record=None):
    info, rights = commons_file(url, record)
    check_space(prefs, min(int(info.get("size", 0)), 4 * 1024**2))
    payload = fetch_commons_media(info["download_url"])
    if len(payload) > MAX_DOWNLOAD:
        raise ProductionError("Commons preview exceeds the download safety limit")
    try:
        with Image.open(io.BytesIO(payload)) as preview:
            preview.verify()
            suffix = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}[
                preview.format
            ]
    except (KeyError, OSError, SyntaxError) as error:
        raise ProductionError("Commons preview is not a supported image") from error
    path = storage_path("source_media", secrets.token_hex(16) + suffix)
    path.parent.mkdir(exist_ok=True)
    try:
        path.write_bytes(payload)
        with Image.open(path) as image:
            image.verify()
        digest = sha(path)
        if existing := registered_asset(db, digest, "image"):
            path.unlink()
            return existing
        asset = Asset(
            checksum=digest,
            approved=True,
            data={
                "kind": "image",
                "path": str(path.relative_to(path.parent.parent)),
                "name": Path(
                    unquote(urlparse(rights["source_url"]).path)
                ).name.removeprefix("File:")[:200],
                "duration": 0,
            },
        )
        db.add(asset)
        db.flush()
        db.add(License(asset_id=asset.id, data=rights))
        log(db, "Verified Commons image acquired", asset=asset.id)
        db.commit()
        return asset
    except Exception:
        path.unlink(missing_ok=True)
        raise


def stock_results(provider, endpoint, params, cache_key, headers=None):
    def search():
        try:
            response = request(
                endpoint,
                lambda: httpx.get(endpoint, params=params, headers=headers, timeout=18),
            )
            payload = response.json()
            PROVIDER_STATE[provider].update(
                last_error=None,
                remaining=response.headers.get("X-RateLimit-Remaining"),
                reset=response.headers.get("X-RateLimit-Reset"),
            )
            if provider == "Pexels":
                return payload["videos" if "/videos/" in endpoint else "photos"]
            return payload["hits"]
        except RetryLater as error:
            PROVIDER_STATE[provider].update(last_error=str(error), remaining=None)
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            status = getattr(getattr(error, "response", None), "status_code", None)
            if status in {401, 403}:
                message = f"{provider} API key was rejected"
            elif status:
                message = f"{provider} search unavailable (HTTP {status})"
            else:
                message = f"{provider} returned an invalid search response"
            PROVIDER_STATE[provider]["last_error"] = message
            raise ProductionError(message) from error

    return cached_search(provider.lower(), cache_key, search)


def pexels_results(query, kind):
    key = (
        env.pexels_api_key.get_secret_value()
        or env.optional_stock_media_api_key.get_secret_value()
    )
    if not key:
        return []
    endpoint = f"{PEXELS}/videos/search" if kind == "video" else f"{PEXELS}/search"
    params = {"query": query[:180], "orientation": "portrait", "per_page": 15}
    account = hashlib.sha256(key.encode()).hexdigest()
    return stock_results(
        "Pexels", endpoint, params, [endpoint, params, account], {"Authorization": key}
    )


def pixabay_results(query, kind):
    key = env.pixabay_api_key.get_secret_value()
    if not key:
        return []
    endpoint = f"{PIXABAY}/videos/" if kind == "video" else f"{PIXABAY}/"
    params = {"key": key, "q": query[:100], "per_page": 20, "safesearch": "true"}
    if kind == "video":
        params.update(video_type="film", min_width=480)
    else:
        params.update(image_type="photo", orientation="vertical")
    # Keep the existing cache identifiers so updates honor Pixabay's cache window.
    cache_id = hashlib.sha256(
        (
            key
            + endpoint
            + json.dumps(
                {k: v for k, v in params.items() if k != "key"}, sort_keys=True
            )
        ).encode()
    ).hexdigest()
    return stock_results("Pixabay", endpoint, params, cache_id)


def import_pexels(db, prefs, row, kind, query):
    from .pipeline import check_space

    kind = "video" if kind == "video" else "image"
    if kind == "video":
        files = [item for item in row.get("video_files", []) if item.get("link")]
        files.sort(key=lambda item: (item.get("quality") == "hd", item.get("width", 0)), reverse=True)
        if not files:
            raise ProductionError("Pexels result has no downloadable video file")
        source_url = row.get("url", "")
        download_url = files[0]["link"]
        suffix, mime = ".mp4", "video/mp4"
        duration = float(row.get("duration", 0))
        if duration <= 0:
            raise ProductionError("Pexels video has no valid duration")
        name = f"Pexels video {row.get('id', '')} · {query[:90]}"
    else:
        source_url = row.get("url", "")
        download_url = row.get("src", {}).get("large2x") or row.get("src", {}).get("large")
        suffix, mime, duration = ".jpg", "image/jpeg", 0
        if not download_url:
            raise ProductionError("Pexels result has no large image")
        name = f"Pexels photo {row.get('id', '')} · {query[:90]}"
    parsed = urlparse(download_url)
    if parsed.scheme != "https" or parsed.hostname not in {"images.pexels.com", "videos.pexels.com"}:
        raise ProductionError("Pexels media URL is not from its approved CDN")
    limit = MAX_VIDEO_DOWNLOAD if kind == "video" else MAX_DOWNLOAD
    check_space(prefs, limit)
    payload = provider_download(download_url, limit=limit, trusted=(parsed.hostname,))
    if len(payload) > limit:
        raise ProductionError("Pexels media exceeds the download safety limit")
    path = storage_path("source_media", secrets.token_hex(16) + suffix)
    path.parent.mkdir(exist_ok=True)
    try:
        path.write_bytes(payload)
        if kind == "image":
            with Image.open(path) as image:
                image.verify()
        else:
            details = probe(path)
            stream = next((item for item in details.get("streams", []) if item.get("codec_type") == "video"), None)
            duration = min(duration, float(details.get("format", {}).get("duration", duration)))
            if not stream or duration <= 0:
                raise ProductionError("Downloaded Pexels video did not validate")
        digest = sha(path)
        creator = row.get("user", {}).get("name", "Pexels contributor")
        evidence_url = "https://www.pexels.com/license/"
        rights = {
            "license": "Commercial stock",
            "creator": creator[:250],
            "source_url": source_url,
            "acquisition": "Pexels API",
            "evidence": f"Pexels License · {evidence_url}",
            "commercial": True,
            "modifications": True,
            "approved": True,
            "verified_at": stamp(),
            "attribution": f"{name} by {creator} · Pexels License ({evidence_url})",
        }
        if not rights_ok(rights):
            raise ProductionError("Pexels result did not pass the rights check")
        if existing := registered_asset(db, digest, kind):
            path.unlink()
            return existing
        asset = Asset(
            checksum=digest,
            approved=True,
            data={"kind": kind, "path": str(path.relative_to(path.parent.parent)), "name": name[:200], "duration": duration, "mime": mime},
        )
        db.add(asset)
        db.flush()
        db.add(License(asset_id=asset.id, data=rights))
        log(db, "Pexels media acquired with license evidence", asset=asset.id)
        db.commit()
        return asset
    except Exception:
        path.unlink(missing_ok=True)
        raise


def import_pixabay(db, prefs, row, kind, query):
    kind = "video" if kind == "video" else "image"
    if kind == "video":
        media = row.get("videos", {})
        variant = media.get("medium") or media.get("small") or media.get("large")
        download_url = variant.get("url") if variant else None
        suffix, mime = ".mp4", "video/mp4"
        duration = float(row.get("duration", 0))
    else:
        download_url = row.get("largeImageURL") or row.get("webformatURL")
        suffix, mime, duration = ".jpg", "image/jpeg", 0
    if not download_url:
        raise ProductionError(f"Pixabay result has no {kind} file")
    parsed = urlparse(download_url)
    if parsed.scheme != "https" or not parsed.hostname or not (parsed.hostname == "pixabay.com" or parsed.hostname.endswith(".pixabay.com")):
        raise ProductionError("Pixabay media URL is not from its approved CDN")
    from .pipeline import check_space
    limit = MAX_VIDEO_DOWNLOAD if kind == "video" else MAX_DOWNLOAD
    check_space(prefs, limit)
    payload = provider_download(download_url, limit=limit, trusted=(parsed.hostname,))
    path = storage_path("source_media", secrets.token_hex(16) + suffix)
    path.parent.mkdir(exist_ok=True)
    try:
        path.write_bytes(payload)
        if kind == "image":
            with Image.open(path) as image:
                image.verify()
        else:
            details = probe(path)
            stream = next((item for item in details.get("streams", []) if item.get("codec_type") == "video"), None)
            media_duration = float(details.get("format", {}).get("duration", 0))
            duration = min(duration, media_duration) if duration > 0 else media_duration
            if not stream or duration <= 0:
                raise ProductionError("Downloaded Pixabay video did not validate")
        digest = sha(path)
        creator = str(row.get("user", "Pixabay contributor"))[:250]
        source_url = row.get("pageURL", "")
        if urlparse(source_url).hostname not in {"pixabay.com", "www.pixabay.com"}:
            raise ProductionError("Pixabay result has no valid source page")
        license_url = "https://pixabay.com/service/license-summary/"
        name = f"Pixabay {kind} {row.get('id', '')} · {query[:80]}"
        rights = {
            "license": "Commercial stock", "creator": creator, "source_url": source_url,
            "acquisition": "Pixabay API", "evidence": f"Pixabay Content License · {license_url}",
            "commercial": True, "modifications": True, "approved": True, "verified_at": stamp(),
            "attribution": f"{name} by {creator} via Pixabay · {license_url}",
        }
        if not rights_ok(rights):
            raise ProductionError("Pixabay result did not pass the rights check")
        if existing := registered_asset(db, digest, kind):
            path.unlink()
            return existing
        asset = Asset(checksum=digest, approved=True, data={
            "kind": kind, "path": str(path.relative_to(path.parent.parent)), "name": name[:200],
            "duration": duration, "mime": mime,
        })
        db.add(asset)
        db.flush()
        db.add(License(asset_id=asset.id, data=rights))
        log(db, "Pixabay media acquired with license evidence", asset=asset.id)
        db.commit()
        return asset
    except Exception:
        path.unlink(missing_ok=True)
        raise


def scene_queries(scene, topic, category=None):
    return SceneMediaSearch(scene, topic, category).queries


def commons_search(query):
    params = urlencode(
        {
            "action": "query",
            "format": "json",
            "formatversion": 2,
            "generator": "search",
            "gsrnamespace": 6,
            "gsrlimit": 40,
            "gsrsearch": query[:180],
            "prop": "imageinfo",
            "iiprop": "url|size|mime|extmetadata",
            "iiurlwidth": THUMBNAIL_WIDTH,
            "iiextmetadatalanguage": "en",
        }
    )
    def search():
        try:
            response = json.loads(
                provider_download(
                    f"{COMMONS}/w/api.php?{params}", trusted=("commons.wikimedia.org",)
                )
            )
            if "error" in response:
                raise ValueError("Commons returned a search error")
            return response.get("query", {}).get("pages", [])
        except (OSError, ValueError, TypeError, httpx.HTTPError) as error:
            raise ProductionError("Wikimedia Commons search unavailable") from error

    return cached_search("commons", params, search, ttl=3600)


def acquire_scene_media(
    db, prefs, topic, scenes, *, category=None, quality_cache=None,
    rejected_candidates=None, checkpoint=None, visual_history=None,
):
    """Acquire scene-matched, license-cleared media for every scene."""
    acquired, used_checksums, used_titles = [], set(), set()
    quality_cache = {} if quality_cache is None else quality_cache
    rejected_candidates = {} if rejected_candidates is None else rejected_candidates
    deferred = []
    used_visuals = []
    enabled = getattr(prefs, "media_providers", None) or {}
    archives = [
        archive for archive in getattr(prefs, "media_archives", ())
        if archive.category == category
    ]
    catalogs = {}
    stock_first = category in {
        "Business and luxury", "Psychology and human behavior", "Educational podcast commentary",
    }

    def allowed(provider):
        return bool(enabled.get(provider, True))

    def candidate_scene(scene, asset):
        return (
            {"trim_start": 0, "trim_end": min(asset.data["duration"], 8)}
            if asset.data["kind"] == "video"
            else scene
        )

    def check_quality(scene, asset):
        scene["media_quality"] = media_quality.for_scene(asset.view(), scene, quality_cache)
        return scene["media_quality"]["status"] == "pass"

    def check_media(scene, asset, kind, budget):
        """Check one picked asset against the scene brief."""
        if budget["count"] >= 6:
            return {
                "status": "unchecked",
                "model": vision.vision_model(),
                "reason": "Scene media check limit reached",
            }
        budget["count"] += 1
        verdict = vision.verify(
            {**scene, "topic": topic},
            storage_path(asset.data["path"]),
            kind,
            float(asset.data.get("duration") or 0),
        )
        scene["media_check"] = verdict
        return verdict

    def set_asset(scene, asset, provider, query, count, kind, duplicates):
        license_row = db.scalar(select(License).where(License.asset_id == asset.id))
        scene.update(
            asset_id=asset.id,
            visual_source=asset.data["name"],
            visual_source_url=license_row.data.get("source_url"),
        )
        if kind == "video":
            scene["trim_start"] = 0
            scene["trim_end"] = min(asset.data["duration"], 8)
        scene["asset_search"] = {
            "query": query,
            "provider": provider,
            "results": count,
            "media_kind": kind,
            "status": f"rights-cleared {kind} selected",
        }
        if duplicates:
            scene["asset_search"]["visual_duplicates"] = list(dict.fromkeys(duplicates))[:6]
        acquired.append(asset)
        used_checksums.add(asset.checksum)
        if checkpoint:
            checkpoint()

    providers = []
    if allowed("pexels") and (
        env.pexels_api_key.get_secret_value()
        or env.optional_stock_media_api_key.get_secret_value()
    ):
        providers.append(("Pexels", pexels_results, import_pexels))
    if allowed("pixabay") and env.pixabay_api_key.get_secret_value():
        providers.append(("Pixabay", pixabay_results, import_pixabay))

    for position, scene in enumerate(scenes, 1):
        if scene.get("asset_id"):
            asset = db.get(Asset, scene["asset_id"])
            if asset and (visual_history or (scene.get("asset_search") and scene.get("media_check"))):
                used_checksums.add(asset.checksum)
            if visual_history and asset and asset.data.get("kind") in {"image", "video"}:
                try:
                    signature = visual_history.for_asset(asset.view(), scene)
                except (ProductionError, OSError, ValueError, KeyError, Image.DecompressionBombError):
                    continue
                signature.scene = position
                used_visuals.append(signature)

    for index, scene in enumerate(scenes):
        asset = db.get(Asset, scene["asset_id"]) if scene.get("asset_id") else None
        shot_type = resolve_shot_type(scene.get("shot_type"), asset.data.get("kind") if asset else None)
        scene["shot_type"] = shot_type
        if scene.get("asset_id"):
            if scene.get("asset_search") and scene.get("media_check"):
                continue
            # Re-renders reuse the stored asset. Check it too, but keep an
            # operator choice: the editor pick wins over the model.
            if (
                asset
                and asset.data.get("kind") in {"image", "video"}
                and check_quality(scene, asset)
            ):
                verdict = check_media(
                    scene, asset, asset.data["kind"], {"count": 0}
                )
                if verdict["status"] == "mismatch":
                    scene["media_check"] = {
                        **verdict,
                        "status": "operator-override",
                        "reason": f"Operator-chosen asset: {verdict['reason']}",
                    }
            continue
        media_search = SceneMediaSearch(scene, topic, category)
        queries = media_search.queries
        if not queries:
            scene["asset_search"] = {"status": "no usable scene-specific search terms"}
            continue
        attempts, rejected, weak_files, duplicate_files = [], [], [], []
        state = {"found": 0}
        budget = {"count": 0}
        delays = []
        failed = rejected_candidates.setdefault(str(index), [])
        seen = set(failed)

        def defer(error):
            delays.append(error)
            rejected.append(str(error))

        def candidate_key(provider, kind, row):
            if isinstance(row, media_catalog.CatalogItem):
                return fingerprint([provider, kind, row.source_url, row.download_url])
            return fingerprint([provider, kind, row.get("id") or row.get("title") or row])

        def reject_candidate(key):
            failed.append(key)
            if checkpoint:
                checkpoint()

        def replacement_rank(choice):
            score, _, _, _, quality, _ = choice
            short, long = sorted((quality["width"], quality["height"]))
            brightness = quality.get("brightness_range") or [quality["brightness"]] * 2
            detail = min(short / 1080, long / 1920, 1.25)
            sharpness = min(quality["sharpness"] / 80, 1)
            exposure = min(brightness[0] - media_quality.MIN_BRIGHTNESS,
                           media_quality.MAX_BRIGHTNESS - brightness[1], 45) / 45
            return score // 3, 0.45 * detail + 0.4 * sharpness + 0.15 * exposure, score

        def pick_ranked(provider, query, count, kind, ranked, importer):
            ranked.sort(key=lambda item: item[0], reverse=True)
            if not ranked:
                rejected.append(f"{provider}: no eligible {kind} matches for this scene")
            alternatives = []

            def select_replacement():
                if len(alternatives) > 1:
                    alternatives.sort(key=replacement_rank, reverse=True)
                for _score, key, row, asset, quality, signature in alternatives:
                    verdict = check_media(scene, asset, kind, budget)
                    if verdict["status"] == "mismatch":
                        rejected.append(f"{provider}: media did not match the scene ({verdict['reason'][:90]})")
                        reject_candidate(key)
                        continue
                    if verdict["status"] == "unchecked":
                        rejected.append(verdict["reason"])
                        continue
                    scene["media_quality"] = quality
                    if signature:
                        signature.scene = index + 1
                        used_visuals.append(signature)
                    set_asset(scene, asset, provider, query, count, kind, duplicate_files)
                    return row
                alternatives.clear()
                return None

            available = [(score, candidate_key(provider, kind, row), row) for score, row in ranked]
            for score, key, row in [(score, key, row) for score, key, row in available if key not in seen][:6]:
                seen.add(key)
                try:
                    asset = importer(row)
                except RetryLater as error:
                    defer(error)
                    continue
                except (OSError, ValueError, TypeError, KeyError, SyntaxError, Image.DecompressionBombError, ProductionError, httpx.HTTPError) as error:
                    rejected.append(f"{provider}: {str(error)[:160]}")
                    continue
                if asset.data.get("kind") != ("video" if kind == "video" else "image"):
                    rejected.append(f"{provider}: returned a file that does not fit the {kind} shot")
                    continue
                if asset.checksum in used_checksums:
                    duplicate_files.append(f"{provider}: same file already selected for this Short")
                    continue
                if visual_history and (exact := visual_history.exact.get(asset.checksum)):
                    duplicate_files.append(f"{provider}: {exact.reason()}")
                    continue
                trim = candidate_scene(scene, asset)
                quality = media_quality.for_scene(asset.view(), trim, quality_cache)
                if quality["status"] != "pass":
                    weak_files.append(f"{provider}: weak file ({quality['reason'][:110]})")
                    if quality["status"] == "fail":
                        reject_candidate(key)
                    elif "time limit" in quality["reason"]:
                        defer(RetryLater(f"{provider}: media quality check timed out", time.time() + 15))
                    continue
                signature = None
                if visual_history:
                    try:
                        signature = visual_history.for_asset(asset.view(), trim)
                    except (ProductionError, OSError, ValueError, KeyError, Image.DecompressionBombError) as error:
                        rejected.append(f"{provider}: visual fingerprint unavailable ({str(error)[:100]})")
                        continue
                    if previous := visual_history.match(signature, used_visuals):
                        duplicate_files.append(f"{provider}: {previous.reason()}")
                        continue
                alternatives.append((score, key, row, asset, quality, signature))
                if not duplicate_files or len(alternatives) == 3:
                    if selected := select_replacement():
                        return selected
            return select_replacement()

        def try_stock(query, kind):
            for provider, search, importer in providers:
                try:
                    rows = search(query, kind)
                except RetryLater as error:
                    defer(error)
                    continue
                except ProductionError as error:
                    rejected.append(f"{provider}: {error}")
                    continue
                if not rows:
                    rejected.append(f"{provider}: no {kind} results for this query")
                    continue
                state["found"] = max(state["found"], len(rows))
                ranked = []
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    if provider == "Pexels":
                        searchable = " ".join(
                            [str(row.get("alt", "")), str(row.get("url", ""))]
                        )
                    else:
                        searchable = " ".join(
                            [str(row.get("tags", "")), str(row.get("pageURL", ""))]
                        )
                    score = media_search.score(searchable, stock=True)
                    if score:
                        ranked.append((score, row))
                if pick_ranked(
                    provider, query, len(rows), kind, ranked,
                    lambda row: importer(db, prefs, row, kind, query),
                ) is not None:
                    return True
            return False

        def try_commons(query):
            if not allowed("commons"):
                return False
            try:
                candidates = commons_search(query)
            except RetryLater as error:
                defer(error)
                return False
            except ProductionError as error:
                rejected.append(str(error))
                return False
            state["found"] = max(state["found"], len(candidates))
            ranked = []
            for page in candidates:
                if not isinstance(page, dict):
                    continue
                title = page.get("title")
                if not isinstance(title, str) or not title or title in used_titles:
                    continue
                if GRAPHIC_TITLE.search(title):
                    continue
                if not commons_rights_supported(page):
                    continue
                info = (page.get("imageinfo") or [{}])[0]
                description = clean(
                    info.get("extmetadata", {})
                    .get("ImageDescription", {})
                    .get("value", "")
                )
                score = media_search.score(title, description)
                if score:
                    ranked.append((score, page))
            picked = pick_ranked(
                "Wikimedia Commons", query, len(candidates), "photo", ranked,
                lambda page: import_commons(
                    db, prefs, f"{COMMONS}/wiki/{quote(page['title'].replace(' ', '_'), safe=':')}", page
                ),
            )
            if picked is not None:
                used_titles.add(picked["title"])
                return True
            return False

        def try_catalog(query, kind, archive=None):
            source = archive.source if archive else None
            archive_url = source if urlparse(source or "").scheme == "https" else None
            provider = archive.name if archive else "Openverse"
            if not archive_url and (kind == "video" or not allowed("openverse")):
                return False
            try:
                if archive_url:
                    if archive_url not in catalogs:
                        try:
                            catalogs[archive_url] = media_catalog.archive_catalog(archive_url)
                        except ProductionError as error:
                            catalogs[archive_url] = error
                    items = catalogs[archive_url]
                    if isinstance(items, ProductionError):
                        raise items
                else:
                    items = media_catalog.openverse_results(query, source)
            except RetryLater as error:
                defer(error)
                return False
            except ProductionError as error:
                rejected.append(f"{provider}: {error}")
                return False
            items = [item for item in items if item.kind == ("video" if kind == "video" else "image")]
            state["found"] = max(state["found"], len(items))
            ranked = []
            for item in items:
                if not GRAPHIC_TITLE.search(item.title):
                    score = media_search.score(item.title, item.description)
                    if score:
                        ranked.append((score, item))

            def import_item(item):
                if not archive_url and urlparse(item.source_url).hostname == "commons.wikimedia.org":
                    return import_commons(db, prefs, item.source_url)
                acquisition = f"Archive · {provider}" if archive_url else "Openverse"
                return media_catalog.import_catalog_item(
                    db, prefs, item, acquisition, archive_url=archive_url
                )

            return pick_ranked(provider, query, len(items), kind, ranked, import_item) is not None

        for query in queries:
            attempts.append(query)
            if any(try_catalog(query, shot_type, archive) for archive in archives):
                break
            if shot_type == "video":
                if try_stock(query, "video"):
                    break
                continue
            if stock_first and try_stock(query, "photo"):
                break
            if try_commons(query) or try_catalog(query, "photo"):
                break
            if not stock_first and try_stock(query, "photo"):
                break
        if not scene.get("asset_id"):
            scene["asset_search"] = {
                "query": queries[0],
                "queries": attempts,
                "results": state["found"],
                "status": f"no eligible licensed {shot_type}; render blocked",
                "reasons": list(dict.fromkeys([*duplicate_files, *weak_files, *rejected]))[:5],
            }
            if delays:
                deferred.append((index + 1, min(delays, key=lambda error: error.retry_at)))
    if deferred:
        retry_at = max(error.retry_at for _index, error in deferred)
        details = ", ".join(f"scene {index} ({error})" for index, error in deferred)
        raise RetryLater(f"Media acquisition waiting to retry {details}", retry_at)
    return acquired
