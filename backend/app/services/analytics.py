from datetime import timedelta
from statistics import median
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.db import Analytics, Channel, Project, Upload, log, now, stamp
from .discovery import parse_time
from .media import ProductionError
from .youtube import ANALYTICS, MONEY, REPORT, oauth_headers, request, verify_upload


def report(start, end, metrics, scope=REPORT, **params):
    response = request(
        "GET",
        ANALYTICS,
        headers=oauth_headers(scope),
        params={
            "ids": "channel==MINE",
            "startDate": start,
            "endDate": end,
            "metrics": metrics,
            **params,
        },
    ).json()
    columns = [column["name"] for column in response.get("columnHeaders", [])]
    return [dict(zip(columns, row)) for row in response.get("rows", [])]


def put(db, key, data, project_id=None):
    entry = db.scalar(select(Analytics).where(Analytics.key == key))
    if entry is None:
        entry = Analytics(key=key, project_id=project_id)
        db.add(entry)
    entry.data = {**data, "fetched_at": stamp()}
    db.commit()


def collect(db, prefs):
    channel = db.get(Channel, 1)
    if not channel.external_id:
        raise ProductionError("Connect YouTube to retrieve channel analytics")
    today = now().astimezone(ZoneInfo("America/Los_Angeles")).date()
    since = (today - timedelta(days=29)).isoformat()
    until = today.isoformat()
    queries = {
        "daily": {
            "metrics": "views,likes,comments,shares,subscribersGained,averageViewDuration,averageViewPercentage",
            "dimensions": "day",
            "sort": "day",
        },
        "engagement": {"metrics": "engagedViews", "dimensions": "day", "sort": "day"},
        "countries": {
            "metrics": "views",
            "dimensions": "country",
            "sort": "-views",
            "maxResults": "10",
        },
        "videos": {
            "metrics": "views,engagedViews,likes,comments,shares,averageViewDuration,averageViewPercentage,subscribersGained",
            "dimensions": "video",
            "sort": "-views",
            "maxResults": "50",
        },
    }
    if channel.data.get("monetary"):
        queries["revenue"] = {
            "metrics": "estimatedRevenue",
            "dimensions": "day",
            "sort": "day",
            "scope": MONEY,
        }
    unavailable = {}
    video_rows = {}
    for key, query in queries.items():
        try:
            rows = report(since, until, **query)
            if key == "videos":
                video_rows = {str(row.get("video")): row for row in rows if row.get("video")}
            put(db, key, {"rows": rows, "range": [since, until]})
        except ProductionError as error:
            unavailable[key] = str(error)
    put(db, "availability", {"unavailable": unavailable})
    for upload in db.scalars(
        select(Upload).where(Upload.youtube_id.is_not(None))
    ).all():
        project = db.get(Project, upload.project_id)
        try:
            video = verify_upload(db, project, upload)
        except ProductionError as error:
            log(db, str(error), project.id, "warning")
            db.commit()
            continue
        if upload.stage != "Published":
            continue
        date = parse_time(upload.data.get("snippet_published_at"))
        if not date:
            continue
        age = (now() - date).total_seconds() / 3600
        metrics = {
            k: int(v)
            for k, v in video.get("statistics", {}).items()
            if str(v).isdigit()
        }
        report_row = video_rows.get(upload.youtube_id, {})
        for metric in ("engagedViews", "averageViewDuration", "averageViewPercentage", "subscribersGained"):
            value = report_row.get(metric)
            if value is not None:
                try:
                    metrics[metric] = float(value)
                except (TypeError, ValueError):
                    pass
        payload = {
            "video_id": upload.youtube_id,
            "age_hours": age,
            "published_at": date.isoformat(),
            "metrics": metrics,
            "category": project.category,
            "topic": project.data["topic"],
            "hook": project.data["metadata"]["hook"],
            "duration": project.data["duration"],
            "style": project.data["style"],
            "voice": project.data["voice"],
            "trend_score": project.data.get("trend_score"),
        }
        put(db, f"current:{project.id}", payload, project.id)
        for mark in (24, 168):
            key = f"{mark}h:{project.id}"
            if mark <= age <= mark + 6 and not db.scalar(
                select(Analytics.id).where(Analytics.key == key)
            ):
                put(db, key, payload, project.id)
    return unavailable


def learning(db):
    rows = [
        entry.data
        for entry in db.scalars(select(Analytics).where(Analytics.key.like("24h:%")))
        if entry.data.get("metrics", {}).get("engagedViews") is not None
        or entry.data.get("metrics", {}).get("viewCount") is not None
    ]
    if len(rows) < 12:
        return {}
    def rate(row):
        metrics = row.get("metrics", {})
        views = metrics.get("engagedViews", metrics.get("viewCount", 0))
        return views / max(1, row.get("age_hours", 0))

    baseline = median(rate(row) for row in rows)
    if not baseline:
        return {}
    adjustments = {}
    for dimension in ("category", "hook", "style"):
        labels = {row.get(dimension) for row in rows if row.get(dimension)}
        for label in labels:
            group = [rate(row) for row in rows if row.get(dimension) == label]
            if len(group) >= 4:
                key = label if dimension == "category" else f"{dimension.title()} · {label}"
                adjustments[key] = round(max(-5, min(5, (median(group) / baseline - 1) * 3)), 1)
    return adjustments
