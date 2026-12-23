import base64
import hashlib
import json
import re
import secrets
import threading
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode, urlparse

import httpx
import keyring
from sqlalchemy import select

from app.config import ROOT, env
from app.db import (
    Channel,
    Report,
    Upload,
    latest,
    log,
    now,
    preferences,
    stamp,
    storage_path,
)
from .discovery import API, parse_time, use_quota
from .media import ProductionError, sha
from .pipeline import load_assets, records
from app.db import Scene

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
INSERT = "https://www.googleapis.com/upload/youtube/v3/videos"
ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"
READ = "https://www.googleapis.com/auth/youtube.readonly"
UPLOAD = "https://www.googleapis.com/auth/youtube.upload"
SCHEDULE = "https://www.googleapis.com/auth/youtube.force-ssl"
REPORT = "https://www.googleapis.com/auth/yt-analytics.readonly"
MONEY = "https://www.googleapis.com/auth/yt-analytics-monetary.readonly"
KEYCHAIN = "Shorts Autopilot YouTube OAuth"
SLOT = hashlib.sha256(str(env.storage).encode()).hexdigest()[:16]
REDIRECT = f"http://127.0.0.1:{env.port}/api/youtube/callback"
CHUNK = 1024 * 1024
oauth_lock = threading.Lock()
states = {}


class UncertainUpload(ProductionError):
    pass


def configuration():
    if not env.google_oauth_client_path:
        raise ProductionError(
            "Set GOOGLE_OAUTH_CLIENT_PATH to a Google Desktop OAuth client JSON file"
        )
    try:
        path = (
            (ROOT / env.google_oauth_client_path).expanduser()
            if not env.google_oauth_client_path.startswith("~")
            else Path(env.google_oauth_client_path).expanduser()
        )
        config = json.loads(path.read_text())["installed"]
        return config["client_id"], config["client_secret"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ProductionError(
            "Google OAuth client JSON is unreadable or is not a Desktop client"
        ) from error


def begin_auth(monetary=False):
    client_id, _ = configuration()
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    state = secrets.token_urlsafe(32)
    scopes = [READ, UPLOAD, REPORT]
    if env.youtube_public_project_verified:
        scopes.append(SCHEDULE)
    if monetary:
        scopes.append(MONEY)
    with oauth_lock:
        for old in list(states):
            if states[old][1] < now():
                states.pop(old)
        states[state] = (verifier, now() + timedelta(minutes=10), scopes)
    return (
        AUTH
        + "?"
        + urlencode(
            dict(
                client_id=client_id,
                redirect_uri=REDIRECT,
                response_type="code",
                scope=" ".join(scopes),
                access_type="offline",
                prompt="consent",
                state=state,
                code_challenge=challenge,
                code_challenge_method="S256",
            )
        )
    )


def request(method, url, *, allowed=(), **kwargs):
    try:
        with httpx.Client(
            timeout=httpx.Timeout(45, connect=10),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            response = client.request(method, url, **kwargs)
    except httpx.HTTPError as error:
        raise ProductionError("Google API connection interrupted") from error
    if response.status_code not in allowed and not response.is_success:
        raise ProductionError(f"Google API returned HTTP {response.status_code}")
    return response


def exchange(**fields):
    client_id, secret = configuration()
    response = request(
        "POST", TOKEN, data={"client_id": client_id, "client_secret": secret, **fields}
    )
    token = response.json()
    if not token.get("access_token"):
        raise ProductionError("Google did not return an access token")
    token["expires_at"] = (
        now() + timedelta(seconds=int(token["expires_in"]))
    ).isoformat()
    return token


def get_saved():
    try:
        raw = keyring.get_password(KEYCHAIN, SLOT)
        return json.loads(raw) if raw else {}
    except (keyring.errors.KeyringError, ValueError) as error:
        raise ProductionError("The local credential store is unavailable") from error


def save(token):
    try:
        keyring.set_password(KEYCHAIN, SLOT, json.dumps(token))
    except keyring.errors.KeyringError as error:
        raise ProductionError(
            "Could not save the OAuth token to the local credential store"
        ) from error


def access(required=READ):
    with oauth_lock:
        saved = get_saved()
        if not saved or required not in saved.get("scope", "").split():
            raise ProductionError(
                "Connect YouTube and grant the requested permission in Settings"
            )
        if parse_time(saved["expires_at"]) <= now() + timedelta(seconds=60):
            fresh = exchange(
                grant_type="refresh_token", refresh_token=saved["refresh_token"]
            )
            saved.update(fresh)
            save(saved)
        return saved["access_token"]


def oauth_headers(scope=READ):
    return {"Authorization": f"Bearer {access(scope)}"}


def owned(db, endpoint, scope=READ, method="GET", body=None, **params):
    use_quota(db, "general")
    return request(
        method,
        f"{API}/{endpoint}",
        headers=oauth_headers(scope),
        params=params,
        json=body,
    ).json()


def finish_auth(db, state, code):
    with oauth_lock:
        pending = states.pop(state, None)
    if not pending or pending[1] <= now() or not code:
        raise ProductionError("The authorization request expired or was declined")
    token = exchange(
        grant_type="authorization_code",
        code=code,
        redirect_uri=REDIRECT,
        code_verifier=pending[0],
    )
    if not token.get("refresh_token"):
        raise ProductionError(
            "Google did not grant offline access. Reconnect and grant consent."
        )
    if READ not in token.get("scope", "").split():
        raise ProductionError(
            "YouTube read permission is required to verify the connected channel"
        )
    use_quota(db, "general")
    response = request(
        "GET",
        f"{API}/channels",
        params={"part": "snippet,contentDetails,statistics", "mine": "true"},
        headers={"Authorization": f"Bearer {token['access_token']}"},
    ).json()
    channels = response.get("items", [])
    if len(channels) != 1:
        raise ProductionError(
            "Choose a Google account with exactly one authorized YouTube channel"
        )
    info = channels[0]
    channel = db.get(Channel, 1)
    if (
        channel.external_id
        and channel.external_id != info["id"]
        and db.scalar(select(Upload.id).limit(1))
    ):
        raise ProductionError(
            "This workspace already contains uploads for another channel"
        )
    with oauth_lock:
        save(token)
    channel.external_id = info["id"]
    channel.data = {
        "title": info["snippet"]["title"],
        "uploads_playlist": info["contentDetails"]["relatedPlaylists"]["uploads"],
        "subscribers": info["statistics"].get("subscriberCount"),
        "monetary": MONEY in token.get("scope", "").split(),
    }
    log(db, "YouTube channel connected")
    db.commit()


def resumable_url(url):
    parsed = urlparse(url or "")
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"www.googleapis.com", "upload.youtube.com"}
        or parsed.username
        or parsed.password
        or parsed.port not in {None, 443}
    ):
        raise ProductionError("Google returned an invalid upload session endpoint")
    return url


def api_status(response):
    if response.status_code == 308:
        match = re.fullmatch(r"bytes=0-(\d+)", response.headers.get("range", ""))
        return None, int(match[1]) + 1 if match else 0
    if response.status_code in (404, 410):
        raise UncertainUpload(
            "Upload session expired. Reconcile with YouTube before retrying."
        )
    resource = response.json()
    if not resource.get("id"):
        raise UncertainUpload(
            "Upload completed without a YouTube video ID. Reconciliation required."
        )
    return resource, None


def ensure_publishable(db, project, publish_at, authorized=False):
    prefs = preferences(db)
    if prefs.paused:
        raise ProductionError("Uploads are paused")
    if prefs.mode == "dry_run":
        raise ProductionError("Switch to Review or Autopilot before uploading")
    channel = db.get(Channel, project.channel_id)
    if not channel.external_id:
        raise ProductionError("Connect a YouTube channel in Settings")
    if (not authorized and prefs.mode != "autopilot") or not project.approved:
        raise ProductionError("Approve the rendered video and authorize this upload")
    report = latest(db, Report, project.id)
    if (
        not report
        or not report.passed
        or report.score < prefs.quality
        or project.version < 1
    ):
        raise ProductionError("This project has no eligible finished render")
    review = (report.data or {}).get("engagement_review") or {}
    if review.get("engagement_passed") is False:
        raise ProductionError(
            "Opening hook or first-cut pacing failed engagement review"
        )
    if project.data.get("voice_provider") != "kokoro":
        raise ProductionError(
            "Re-render with the verified Kokoro voice before uploading"
        )
    if project.data.get("share_alike"):
        raise ProductionError(
            "Review and satisfy share-alike distribution requirements before uploading"
        )
    scenes = [row.data for row in records(db, Scene, project.id)]
    assets = load_assets(db, scenes, project.data.get("music_id"))
    if any(a.get("license") == "CC BY-SA" for a in assets.values()):
        raise ProductionError(
            "Share-alike media requires a compatible distribution license"
        )
    if publish_at and (
        not prefs.public_enabled or not env.youtube_public_project_verified
    ):
        raise ProductionError(
            "Public scheduling requires explicit authorization and a YouTube-audited API project"
        )
    if publish_at and project.data.get("sample"):
        raise ProductionError("The sample can be used for a private upload test only")
    return prefs, channel


def reconcile(db, channel, upload):
    if not channel.data.get("uploads_playlist"):
        return False
    listing = owned(
        db,
        "playlistItems",
        part="contentDetails",
        maxResults=50,
        playlistId=channel.data["uploads_playlist"],
    )
    ids = [row["contentDetails"]["videoId"] for row in listing.get("items", [])]
    if not ids:
        return False
    videos = owned(db, "videos", part="snippet,status", id=",".join(ids)).get(
        "items", []
    )
    for item in videos:
        if upload.data.get("marker") in item["snippet"].get("tags", []):
            upload.youtube_id = item["id"]
            upload.stage = "Uploaded privately"
            upload.session_url = None
            db.commit()
            return True
    return False


def upload_project(db, project, publish_at, authorized=False):
    _, channel = ensure_publishable(db, project, publish_at, authorized)
    metadata = project.data["metadata"]
    directory = storage_path("rendered", str(project.id), str(project.version))
    path = directory / "short.mp4"
    if not path.is_file() or sha(path) != project.data.get("sha256"):
        raise ProductionError("Render has changed since quality review")
    fingerprint = project.data["sha256"]
    upload = db.scalar(select(Upload).where(Upload.project_id == project.id))
    if upload and upload.fingerprint != fingerprint:
        raise ProductionError(
            "An upload already exists for a different version of this project"
        )
    if upload is None:
        marker = f"shorts-autopilot-{secrets.token_hex(10)}"
        upload = Upload(
            project_id=project.id,
            fingerprint=fingerprint,
            stage="Pending",
            publish_at=publish_at,
            data={"marker": marker, "size": path.stat().st_size},
        )
        db.add(upload)
        db.commit()
    upload.publish_at = publish_at
    if (
        upload.stage == "Reconciliation required"
        and not upload.youtube_id
        and not reconcile(db, channel, upload)
    ):
        raise UncertainUpload(
            "No matching item was returned by the channel's recent uploads. Session remains blocked."
        )
    size = path.stat().st_size
    if not upload.youtube_id:
        headers = oauth_headers(UPLOAD)
        if upload.session_url:
            status = request(
                "PUT",
                resumable_url(upload.session_url),
                allowed=(308, 404, 410),
                headers={
                    **headers,
                    "Content-Length": "0",
                    "Content-Range": f"bytes */{size}",
                },
            )
            try:
                video, offset = api_status(status)
            except UncertainUpload:
                if reconcile(db, channel, upload):
                    video, offset = {"id": upload.youtube_id}, None
                else:
                    upload.stage = "Reconciliation required"
                    db.commit()
                    raise
        else:
            use_quota(db, "uploads")
            status = {
                "privacyStatus": "private",
                "selfDeclaredMadeForKids": metadata["madeForKids"],
                "containsSyntheticMedia": metadata["containsSyntheticMedia"],
            }
            result = request(
                "POST",
                INSERT,
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={
                    **headers,
                    "X-Upload-Content-Length": str(size),
                    "X-Upload-Content-Type": "video/mp4",
                },
                json={
                    "status": status,
                    "snippet": {
                        k: metadata[k]
                        for k in (
                            "title",
                            "description",
                            "categoryId",
                            "defaultLanguage",
                        )
                    }
                    | {"tags": [*metadata["tags"], upload.data["marker"]]},
                },
            )
            upload.session_url = resumable_url(result.headers.get("location"))
            upload.stage = "Uploading"
            db.commit()
            video, offset = None, 0
        with path.open("rb") as stream:
            while video is None:
                db.expire_all()
                if preferences(db).paused:
                    raise ProductionError("Upload paused; the saved session can resume")
                stream.seek(offset)
                chunk = stream.read(CHUNK)
                if not chunk:
                    raise UncertainUpload(
                        "Upload endpoint did not return a video ID after the last chunk"
                    )
                end = offset + len(chunk) - 1
                response = request(
                    "PUT",
                    resumable_url(upload.session_url),
                    allowed=(308, 404, 410),
                    headers={
                        **headers,
                        "Content-Type": "video/mp4",
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{size}",
                    },
                    content=chunk,
                )
                try:
                    video, committed = api_status(response)
                except UncertainUpload:
                    upload.stage = "Reconciliation required"
                    db.commit()
                    raise
                if committed is not None:
                    if not offset < committed <= end + 1:
                        raise ProductionError(
                            "Upload server did not advance the byte offset"
                        )
                    offset = committed
                upload.committed = size if video else offset
                db.commit()
        upload.youtube_id = video["id"]
        upload.committed = size
        upload.data = {**upload.data, "completed_at": stamp()}
        upload.stage = "Uploaded privately"
        upload.session_url = None
        project.stage = upload.stage
        db.commit()
    if publish_at:
        current = verify_upload(db, project, upload)
        current_status = current["status"]
        if current_status.get("privacyStatus") == "public":
            raise ProductionError("This YouTube video is already public")
        if parse_time(current_status.get("publishAt")) == parse_time(publish_at):
            return
        db.expire_all()
        ensure_publishable(db, project, publish_at, authorized)
        if parse_time(publish_at) <= now() + timedelta(minutes=5):
            upload.publish_at = None
            upload.stage = project.stage = "Uploaded privately"
            log(
                db, "Publication slot expired. Video is private.", project.id, "warning"
            )
            db.commit()
            return
        owned(
            db,
            "videos",
            scope=SCHEDULE,
            method="PUT",
            part="status",
            body={
                "id": upload.youtube_id,
                "status": {
                    "privacyStatus": "private",
                    "publishAt": publish_at,
                    "selfDeclaredMadeForKids": metadata["madeForKids"],
                    "containsSyntheticMedia": metadata["containsSyntheticMedia"],
                },
            },
        )
    verify_upload(db, project, upload, expected=publish_at)


def verify_upload(db, project, upload, expected=None):
    info = owned(
        db, "videos", part="status,snippet,statistics", id=upload.youtube_id
    ).get("items", [])
    if not info:
        raise ProductionError(
            "YouTube did not return the uploaded video during verification"
        )
    video = info[0]
    status = video["status"]
    privacy = status.get("privacyStatus")
    if privacy == "public":
        upload.stage = "Published"
    elif status.get("uploadStatus") in {"failed", "rejected", "deleted"}:
        upload.stage = "Rejected by YouTube"
    elif status.get("publishAt") and parse_time(status["publishAt"]) > now():
        upload.stage = "Scheduled"
    else:
        upload.stage = "Uploaded privately"
    upload.publish_at = status.get("publishAt")
    upload.data = {
        **upload.data,
        "privacy": privacy,
        "processing": status.get("uploadStatus"),
        "checked_at": stamp(),
        "snippet_published_at": video.get("snippet", {}).get("publishedAt"),
    }
    if upload.stage == "Published" and "publication_observed_at" not in upload.data:
        upload.data = {**upload.data, "publication_observed_at": stamp()}
    project.stage = upload.stage
    log(
        db,
        "YouTube status verified",
        project.id,
        stage=upload.stage,
        youtube_id=upload.youtube_id,
    )
    if expected and upload.stage == "Uploaded privately":
        log(
            db,
            "YouTube kept the video private. Check audit eligibility or schedule it in YouTube Studio.",
            project.id,
            "warning",
        )
    db.commit()
    return video


def clear_schedule(db, project, upload):
    if not upload.youtube_id or upload.stage != "Scheduled":
        raise ProductionError("This video has no YouTube schedule to clear")
    meta = project.data["metadata"]
    owned(
        db,
        "videos",
        scope=SCHEDULE,
        method="PUT",
        part="status",
        body={
            "id": upload.youtube_id,
            "status": {
                "privacyStatus": "private",
                "selfDeclaredMadeForKids": meta["madeForKids"],
                "containsSyntheticMedia": meta["containsSyntheticMedia"],
            },
        },
    )
    verify_upload(db, project, upload)
    if upload.stage == "Scheduled":
        raise ProductionError(
            "YouTube still reports a schedule. Check the video in YouTube Studio."
        )
