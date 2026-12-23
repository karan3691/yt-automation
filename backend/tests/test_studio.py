from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import db as store
from app.config import WEIGHTS, Preferences, env
from app.db import Asset, Job, License, Project, Usage
from app.services import (
    acquisition,
    clipping,
    discovery,
    editorial,
    media,
    pipeline,
    sample,
    scheduler,
    vision,
    youtube,
)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    engine = store.make_engine(f"sqlite:///{tmp_path / 'test.sqlite3'}")
    monkeypatch.setattr(store, "engine", engine)
    monkeypatch.setattr(env, "storage_directory", tmp_path)
    store.initialize()
    yield engine
    engine.dispose()


def test_schema_migration_and_persistence(workspace):
    assert set(inspect(workspace).get_table_names()) >= {
        "alembic_version",
        "video_projects",
        "scheduled_jobs",
        "media_licenses",
        "video_analytics",
    }
    with Session(workspace) as db:
        project = scheduler.new_project(db)
        scheduler.enqueue(db, "trends", key="trends:same")
        scheduler.enqueue(db, "trends", key="trends:same")
        db.commit()
        project_id = project.id
    with Session(workspace) as db:
        assert db.get(Project, project_id).title == sample.TOPIC
        assert len(db.scalars(select(Job)).all()) == 2


def test_restart_requeues_incomplete_jobs(workspace):
    with Session(workspace) as db:
        job = scheduler.enqueue(db, "trends")
        job.state = "running"
        job.attempts = 1
        db.commit()
        scheduler.recover(db)
        assert (job.state, job.attempts) == ("queued", 0)


def test_feed_retrieval_and_cache(workspace, monkeypatch):
    document = b"""<?xml version="1.0"?>
      <rss version="2.0"><channel><title>Test</title>
      <item><title>Scientists observe a rare exoplanet</title>
      <link>https://example.com/an-exoplanet</link><description>Astronomy observation.</description>
      </item></channel></rss>"""
    monkeypatch.setattr(discovery, "fetch_public", lambda url: document)
    monkeypatch.setattr(discovery, "FEEDS", {"Mock science": "https://example.com/rss"})
    monkeypatch.setattr(env, "youtube_api_key", type(env.youtube_api_key)(""))
    rows = discovery.feed_signals("Test", "https://example.com/rss")
    assert rows[0].provider == "Test"
    assert rows[0].published is None
    with Session(workspace) as db:
        first = discovery.refresh(db, Preferences())
        assert first["Mock science"] == 1
        second = discovery.refresh(db, Preferences())
        assert second == {}
        assert db.scalar(select(store.Trend)).data["keywords"]
        assert (
            db.scalar(select(store.Candidate)).data["breakdown"]["engagement"] is None
        )


def test_dedup_and_weighted_score():
    assert discovery.related_title(
        "NASA's Roman Space Telescope first images revealed",
        "NASA releases first images from its Roman Space Telescope",
    )
    assert not discovery.related_title(
        "Rare Martian moons appear in a new telescope survey",
        "New robot can assemble solar panels without human help",
    )
    assert discovery.signature("A planet in space") == discovery.signature(
        "The planet in space"
    )
    assert (
        discovery.score_topic(dict(zip(WEIGHTS, [88, 81, 95, 92, 85, 70, 95])), WEIGHTS)
        == 86.5
    )


def test_research_follows_linked_paper_and_keeps_quantitative_captions(monkeypatch):
    topic = "The Sun contains 55% more silver than we thought"
    doi = "10.1051/0004-6361/202659578"
    article = f"""<article><p>New estimates of silver in the Sun use a model of its
    atmosphere and an analysis of spectral lines.</p>
    <p>The researchers derived a revised estimate of the Sun's abundance of silver.</p>
    <figure><figcaption>The model suggests 55 percent more silver in the Sun than in older estimates.</figcaption></figure>
    <a href="https://doi.org/{doi}">Original paper</a></article>""".encode()
    monkeypatch.setattr(discovery, "fetch_public", lambda *args, **kwargs: article)

    def papers(headline, cited):
        assert headline == topic
        assert list(cited) == [doi]
        abstract = "A detailed elemental abundance analysis across stellar models. " * 2
        return [
            dict(
                DOI="10.0000/unrelated",
                title=["Antibody Tests: More Important than We Thought"],
                abstract=abstract,
            ),
            dict(
                DOI=doi,
                title=["Ag I model atom and the 3D non-LTE solar silver abundance"],
                abstract=abstract,
                publisher="EDP Sciences",
            ),
        ]

    monkeypatch.setattr(discovery, "crossref_sources", papers)
    result = discovery.gather_evidence(
        topic,
        [
            dict(
                url="https://www.sciencedaily.com/releases/example.htm",
                title=topic,
                provider="ScienceDaily",
            )
        ],
    )
    assert [source["publisher"] for source in result] == [
        "ScienceDaily",
        "EDP Sciences",
    ]
    assert "55 percent" in result[0]["excerpt"]


def test_velocity_distinguishes_estimate_from_observation():
    signal = discovery.Signal(
        "YouTube",
        "Test",
        "https://example.com",
        (store.now() - timedelta(hours=10)).isoformat(),
        engagement={"viewCount": 500},
    )
    estimate, label = discovery.velocity(signal, None)
    assert 49.9 < estimate <= 50 and "Estimated" in label
    previous = store.Observation(
        created=(store.now() - timedelta(hours=2)).isoformat(),
        data={"engagement": {"viewCount": 300}},
    )
    measured, label = discovery.velocity(signal, previous)
    assert 99.9 < measured <= 100 and label == "Observed views/hour"


def test_youtube_reference_metadata_is_read_only(workspace, monkeypatch):
    monkeypatch.setattr(env, "youtube_api_key", type(env.youtube_api_key)("fixture"))
    responses = iter(
        [
            {"items": [{"id": {"videoId": "video-1"}}]},
            {
                "items": [
                    {
                        "id": "video-1",
                        "snippet": {
                            "title": "Planet story",
                            "publishedAt": "2026-12-01T00:00:00Z",
                            "channelTitle": "Observatory",
                        },
                        "statistics": {"viewCount": "84"},
                        "status": {"license": "creativeCommon"},
                    }
                ]
            },
        ]
    )
    monkeypatch.setattr(
        discovery.httpx,
        "get",
        lambda *a, **k: httpx.Response(200, json=next(responses)),
    )
    with Session(workspace) as db:
        [result] = discovery.youtube_search(db, "Planet story", Preferences())
        assert result.external_id == "video-1"
        assert result.engagement["license"] == "creativeCommon"
        assert "likeCount" not in result.engagement
        assert db.scalar(select(store.Asset)) is None


def test_rights_gate():
    valid = dict(
        license="CC BY",
        approved=True,
        commercial=True,
        modifications=True,
        evidence="Recorded source license",
        creator="Creator",
        source_url="https://example.com/asset",
        verified_at="2026-12-08",
        attribution="Creator / CC BY 4.0",
    )
    assert media.rights_ok(valid)
    for replacement in (
        {"license": "CC BY-NC"},
        {"evidence": ""},
        {"commercial": False},
        {"attribution": ""},
    ):
        assert not media.rights_ok(valid | replacement)


def test_media_provider_search_auth_and_required_pixabay_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(
        env, "pexels_api_key", type(env.pexels_api_key)("pexels-fixture")
    )
    monkeypatch.setattr(
        env, "pixabay_api_key", type(env.pixabay_api_key)("pixabay-fixture")
    )
    monkeypatch.setattr(env, "storage_directory", tmp_path)
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(
            200,
            json={"photos": [{"alt": "Mars sunset"}], "hits": [{"tags": "Mars sunset"}]},
            headers={"X-Ratelimit-Remaining": "99", "X-RateLimit-Remaining": "98"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(acquisition.httpx, "get", fake_get)
    assert acquisition.pexels_results("Mars sunset", "photo")[0]["alt"] == "Mars sunset"
    assert calls[0][1]["headers"]["Authorization"] == "pexels-fixture"
    assert calls[0][0].endswith("/v1/search")
    assert acquisition.pixabay_results("Mars sunset", "photo")[0]["tags"] == "Mars sunset"
    assert acquisition.pixabay_results("Mars sunset", "photo")[0]["tags"] == "Mars sunset"
    pixabay_calls = [call for call in calls if "pixabay.com" in call[0]]
    assert len(pixabay_calls) == 1
    assert pixabay_calls[0][1]["params"]["key"] == "pixabay-fixture"
    cached = next(tmp_path.rglob("pixabay-*.json"))
    assert "pixabay-fixture" not in cached.read_text()


def test_commons_search_filters_unsupported_rights_before_download():
    def page(label, url, creator="NASA/JPL-Caltech"):
        return {"imageinfo": [{"extmetadata": {
            "LicenseShortName": {"value": label}, "LicenseUrl": {"value": url},
            "Artist": {"value": creator}, "Restrictions": {"value": ""},
            "Permission": {"value": ""},
        }}]}

    assert acquisition.commons_rights_supported(page("Public domain", ""))
    assert acquisition.commons_rights_supported(page("CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/", "Photographer"))
    assert acquisition.commons_rights_supported(page("CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/", "Photographer"))
    assert acquisition.commons_rights_supported(page("CC BY-SA 3.0 IGO", "https://creativecommons.org/licenses/by-sa/3.0/igo/", "ESA"))
    assert not acquisition.commons_rights_supported(page("CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/", ""))
    assert not acquisition.commons_rights_supported(page("CC BY-NC 4.0", "https://creativecommons.org/licenses/by-nc/4.0/", "Photographer"))


def _test_photo(folder, name, tone):
    from PIL import Image, ImageDraw

    folder.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (1600, 1200), (tone, tone - 20, tone - 40))
    draw = ImageDraw.Draw(image)
    for y in range(0, 1200, 30):
        draw.line((0, y, 1600, y), fill=(40, 60, 90), width=6)
    for x in range(0, 1600, 30):
        draw.line((x, 0, x, 1200), fill=(220, 200, 160), width=4)
    image.save(folder / name)


def _visual_fixture():
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (1400, 1000), (46, 124, 167))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 600, 1400, 1000), fill=(40, 77, 37))
    draw.polygon([(97, 809), (650, 450), (1022, 120), (1106, 420), (748, 753), (377, 947)], fill=(220, 140, 71))
    draw.ellipse((174, 102, 417, 308), fill=(255, 229, 120))
    return image


def test_visual_fingerprint_matches_resized_recompressed_crop_without_matching_a_different_shot(tmp_path):
    from PIL import Image, ImageEnhance

    from app.services.picture_hash import picture_fingerprint
    from app.services.visual_history import Visual

    original = _visual_fixture()
    original.save(tmp_path / "original.png")
    copy = ImageEnhance.Brightness(original.crop((70, 50, 1330, 950)).resize((900, 650))).enhance(1.1)
    copy.save(tmp_path / "copy.jpg", quality=63)
    with Image.open(tmp_path / "copy.jpg") as picture:
        copied = Visual(media.sha(tmp_path / "copy.jpg"), "image", [picture_fingerprint(picture)])
    first = Visual(media.sha(tmp_path / "original.png"), "image", [picture_fingerprint(original)])
    assert first.checksum != copied.checksum and first.resembles(copied)
    different = Visual(None, "image", [picture_fingerprint(original.transpose(Image.Transpose.ROTATE_180))])
    assert not first.resembles(different)

    # A common first shot alone is insufficient to identify two clips as duplicates.
    a, b = first.frames[0], different.frames[0]
    another = picture_fingerprint(original.transpose(Image.Transpose.ROTATE_90))
    assert not Visual(None, "video", [a, b]).resembles(Visual(None, "video", [a, another]))
    assert Visual(None, "video", [a, b]).resembles(Visual(None, "video", [copied.frames[0], b]))


def test_visual_history_can_use_an_existing_short_with_no_source_file(workspace):
    import json

    from PIL import ImageOps

    from app.services.visual_history import VERSION, VisualHistory

    with Session(workspace) as db:
        previous = Project(channel_id=1, title="Earlier export", category=sample.CATEGORY, version=1)
        db.add(previous)
        db.commit()
        directory = store.storage_path("rendered", str(previous.id), "1")
        directory.mkdir(parents=True)
        (directory / "timeline.json").write_text(json.dumps([{"start": 0, "end": 1.2}]))
        still = env.storage / "portrait.jpg"
        ImageOps.fit(_visual_fixture(), (720, 1280)).save(still)
        media.ffmpeg(
            "-loglevel", "error", "-loop", "1", "-i", str(still), "-t", "1.2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(directory / "short.mp4"),
        )
        history = VisualHistory(db, project_id=None)
        visual = history.for_asset({"kind": "image", "path": "portrait.jpg", "checksum": media.sha(still)}, {})
        matched = history.match(visual)
        assert matched.project == "Earlier export"
        db.add(store.Render(project_id=previous.id, data={
            "version": 1, "state": "completed", "picture_fingerprint_version": VERSION,
            "visuals": [matched.record()],
        }))
        db.commit()
        (directory / "short.mp4").unlink()
        assert VisualHistory(db, project_id=None).match(visual).project == "Earlier export"
        assert not VisualHistory(db, previous.id).match(visual)


def test_scene_search_ranks_distinct_replacements_after_rejecting_a_visual_duplicate(workspace, monkeypatch):
    from PIL import Image

    from app.services.visual_history import VisualHistory

    source = _visual_fixture()
    folder = env.storage / "source_media"
    folder.mkdir()
    files = {
        "original.png": source,
        "duplicate.jpg": source.resize((1120, 800)),
        "lower.png": source.transpose(Image.Transpose.ROTATE_180),
        "stronger.png": source.transpose(Image.Transpose.ROTATE_90),
    }
    with Session(workspace) as db:
        assets = {}
        for name, picture in files.items():
            path = folder / name
            picture.save(path)
            asset = Asset(checksum=media.sha(path), approved=True, data={
                "kind": "image", "path": f"source_media/{name}", "name": name, "duration": 0,
            })
            db.add(asset)
            db.flush()
            db.add(License(asset_id=asset.id, data={"source_url": f"https://example.com/{name}"}))
            assets[name] = asset
        previous = Project(
            channel_id=1, title="Earlier river Short", category=sample.CATEGORY, version=1,
            data={"source_asset_ids": [assets["original.png"].id]},
        )
        db.add(previous)
        db.commit()
        pages = [{"title": f"File:River bank {name}"} for name in ("duplicate.jpg", "lower.png", "stronger.png")]
        monkeypatch.setattr(acquisition, "commons_search", lambda query: pages)
        monkeypatch.setattr(acquisition, "commons_rights_supported", lambda page: True)
        monkeypatch.setattr(acquisition, "import_commons", lambda db, prefs, url, page: assets[page["title"].split()[-1]])
        monkeypatch.setattr(acquisition.media_quality, "for_scene", lambda asset, *args: {
            "status": "pass", "width": 1400, "height": 1000, "brightness": 112,
            "sharpness": 75 if asset["name"] == "stronger.png" else 10,
        })
        checked = []

        def verify(scene, path, *args):
            checked.append(path.name)
            return {"status": "match", "reason": "Matching scene"}

        monkeypatch.setattr(vision, "verify", verify)
        scene = {"search_query": "river bank", "visual": "River bank scene"}
        prefs = Preferences(media_providers={"pexels": False, "pixabay": False, "openverse": False})
        picked = acquisition.acquire_scene_media(db, prefs, "River bank", [scene], visual_history=VisualHistory(db, None))
        assert picked == [assets["stronger.png"]]
        assert checked == ["stronger.png"]
        assert "Earlier river Short" in scene["asset_search"]["visual_duplicates"][0]


def test_full_render_blocks_a_manually_selected_duplicate(workspace, monkeypatch):
    folder = env.storage / "source_media"
    folder.mkdir()
    original = folder / "original.png"
    duplicate = folder / "duplicate.jpg"
    picture = _visual_fixture()
    picture.save(original)
    picture.resize((1120, 800)).save(duplicate, quality=68)
    with Session(workspace) as db:
        prior, chosen = [Asset(checksum=media.sha(path), approved=True, data={
            "kind": "image", "path": f"source_media/{path.name}", "name": path.name, "duration": 0,
        }) for path in (original, duplicate)]
        db.add_all([prior, chosen])
        db.flush()
        db.add(License(asset_id=chosen.id, data={
            "license": "Original", "source_url": "local://duplicate.jpg", "creator": "Test",
            "evidence": "Original fixture", "commercial": True, "modifications": True,
            "approved": True, "verified_at": store.stamp(),
        }))
        db.add(Project(channel_id=1, title="First Short", category=sample.CATEGORY, version=1,
                       data={"source_asset_ids": [prior.id]}))
        project = scheduler.new_project(db)
        pipeline.set_scenes(db, project, [{**scene, "shot_type": "photo", "asset_id": chosen.id} for scene in sample.SCRIPT["scenes"]])
        db.add(store.Script(project_id=project.id, data=sample.SCRIPT))
        db.commit()
        monkeypatch.setattr(pipeline, "scene_video_references", lambda *args: [])
        monkeypatch.setattr(vision, "verify", lambda *args: {"status": "unavailable"})
        monkeypatch.setattr(pipeline, "compose", lambda *args, **kwargs: pytest.fail("Duplicate reached the renderer"))
        with pytest.raises(media.ProductionError, match="earlier Short “First Short”"):
            pipeline.render_project(db, project, Preferences())
        report = store.latest(db, store.Report, project.id)
        assert report.data["checks"] == {"Scene media quality": True, "Distinct scene visuals": False}
        assert project.version == 0


def _media_check_fixture(db, monkeypatch, verdicts, *, weak_first=False):
    _test_photo(env.storage / "source_media", "a.jpg", 150)
    _test_photo(env.storage / "source_media", "b.jpg", 110)
    if weak_first:
        from PIL import Image

        Image.new("RGB", (1600, 1200)).save(env.storage / "source_media" / "a.jpg")
    first = Asset(
        checksum="a" * 64,
        approved=True,
        data={
            "kind": "image",
            "path": "source_media/a.jpg",
            "name": "River bank wide",
            "duration": 0,
        },
    )
    second = Asset(
        checksum="b" * 64,
        approved=True,
        data={
            "kind": "image",
            "path": "source_media/b.jpg",
            "name": "River bank close",
            "duration": 0,
        },
    )
    db.add_all([first, second])
    db.flush()
    db.add_all(
        [
            License(
                asset_id=first.id,
                data={
                    "license": "CC0",
                    "source_url": "https://commons.wikimedia.org/wiki/File:A.jpg",
                },
            ),
            License(
                asset_id=second.id,
                data={
                    "license": "CC0",
                    "source_url": "https://commons.wikimedia.org/wiki/File:B.jpg",
                },
            ),
        ]
    )
    db.commit()
    pages = [{"title": "File:River bank wide.jpg"}, {"title": "File:River bank close.jpg"}]
    monkeypatch.setattr(acquisition, "commons_search", lambda query: pages)
    monkeypatch.setattr(acquisition, "commons_rights_supported", lambda page: True)
    picked = {"count": 0}

    def fake_import(db_, prefs, url, page):
        picked["count"] += 1
        return first if picked["count"] == 1 else second

    monkeypatch.setattr(acquisition, "import_commons", fake_import)
    monkeypatch.setattr(vision, "verify", lambda *args: verdicts.pop(0))
    scene = {
        "label": "River bank",
        "visual": "A wide view of the river bank at sunrise.",
        "search_query": "river bank",
        "narration": "The river bank holds the morning light.",
    }
    prefs = Preferences(
        media_providers={"commons": True, "pexels": False, "pixabay": False}
    )
    acquisition.acquire_scene_media(db, prefs, "River bank erosion", [scene])
    return first, second, scene


def test_sample_narration_edits_keep_the_reviewed_claims():
    draft = editorial.Draft.model_validate(sample.SCRIPT)
    assert pipeline.bundled_sample_claims(draft)
    draft.scenes[0].narration = (
        "Why does Mars have blue sunsets? Curiosity caught that glow as the Sun dropped toward the horizon."
    )
    assert pipeline.bundled_sample_claims(draft)
    draft.claims[0].text = "Curiosity landed on Mars in 2012."
    assert not pipeline.bundled_sample_claims(draft)


def test_scene_media_check_rejects_a_mismatch(workspace, monkeypatch):
    with Session(workspace) as db:
        _first, second, scene = _media_check_fixture(
            db,
            monkeypatch,
            [
                {
                    "status": "mismatch",
                    "model": "fake-vl",
                    "reason": "A house, not a river",
                },
                {
                    "status": "match",
                    "model": "fake-vl",
                    "reason": "A river bank",
                },
            ],
        )
        assert scene.get("asset_id") == second.id
        assert scene["media_check"]["status"] == "match"
        assert scene["asset_search"]["media_kind"] == "photo"


def test_scene_search_skips_a_weak_file_before_vision(workspace, monkeypatch):
    with Session(workspace) as db:
        verdicts = [{"status": "match", "model": "fake-vl", "reason": "A river bank"}]
        _first, second, scene = _media_check_fixture(
            db, monkeypatch, verdicts, weak_first=True
        )
        assert scene["asset_id"] == second.id
        assert scene["media_quality"]["status"] == "pass"
        assert verdicts == []


@pytest.mark.parametrize(
    ("category", "expected", "wrong"),
    [
        ("Animal behavior", "Jaguar big cat", "Jaguar luxury car"),
        ("Business and luxury", "Jaguar luxury car", "Jaguar big cat"),
    ],
)
def test_scene_search_uses_project_genre_before_downloading(
    workspace, monkeypatch, category, expected, wrong
):
    calls = []
    pages = [{"title": f"File:{name}.jpg"} for name in (wrong, expected)]

    def search(query):
        calls.append(query)
        return pages

    def import_file(db, prefs, url, page):
        assert page is pages[1]
        return asset

    monkeypatch.setattr(acquisition, "commons_search", search)
    monkeypatch.setattr(acquisition, "commons_rights_supported", lambda page: True)
    monkeypatch.setattr(acquisition, "import_commons", import_file)
    monkeypatch.setattr(acquisition.media_quality, "for_scene", lambda *args: {"status": "pass"})
    monkeypatch.setattr(vision, "verify", lambda *args: {"status": "unavailable"})
    with Session(workspace) as db:
        asset = Asset(
            checksum="a" * 64,
            approved=True,
            data={"kind": "image", "path": "source_media/jaguar.jpg", "name": expected},
        )
        db.add(asset)
        db.flush()
        db.add(License(asset_id=asset.id, data={"source_url": "https://example.com/jaguar"}))
        db.commit()
        scene = {
            "search_query": "jaguar",
            "visual": "A close view of the Jaguar.",
            "narration": (
                "Some cars are named after the Jaguar."
                if category == "Animal behavior"
                else "The Jaguar takes its name from a rainforest predator."
            ),
        }
        prefs = Preferences(media_providers={"pexels": False, "pixabay": False})
        acquisition.acquire_scene_media(db, prefs, "Jaguar in motion", [scene], category=category)
        assert scene["asset_id"] == asset.id
        assert calls == ["jaguar wildlife" if category == "Animal behavior" else "jaguar car"]


@pytest.mark.parametrize(
    ("category", "query", "genre_word", "synonym", "candidate", "off_subject"),
    [
        ("Business and luxury", "watch company", "business", "corporation",
         "Watch corporation commerce district", "Restaurant commerce building"),
        ("Interesting historical events", "Pompeii artifact", "archaeology", "relic",
         "Pompeii relic in archaeological excavation", "Greek historical excavation"),
        ("Psychology and human behavior", "working memory test", "cognition", "recall",
         "Working recollection test and cognitive load", "Brain perception and psychology"),
    ],
)
def test_scene_search_expands_category_words_and_matches_synonyms(
    category, query, genre_word, synonym, candidate, off_subject
):
    from app.services.media_search import SceneMediaSearch

    scene = {"search_query": query, "narration": f"A scene about {query} and {genre_word}."}
    search = SceneMediaSearch(scene, query, category)
    assert search.queries[0] == query.lower()
    assert any(genre_word in terms.split() for terms in search.queries[1:])
    assert any(synonym in terms.split() for terms in search.queries[1:])
    assert search.score(candidate, stock=True) > 0
    assert search.score(off_subject, stock=True) == 0


def test_scene_search_respects_an_explicit_subject_sense():
    from app.services.media_search import SceneMediaSearch

    search = SceneMediaSearch({"search_query": "Jaguar automobile"}, "Jaguar", "Animal behavior")
    assert search.queries[0] == "jaguar automobile"
    assert search.score("Jaguar sedan", stock=True) > 0
    assert search.score("Jaguar spotted predator", stock=True) == 0


def test_openverse_fallback_verifies_original_rights_before_import(workspace, monkeypatch):
    import json

    from app.services import media_catalog

    photo_dir = env.storage / "fixtures"
    _test_photo(photo_dir, "jaguar.jpg", 130)
    good_source = "https://archive.example/records/cat"
    bad_source = "https://archive.example/records/changed-license"
    download = "https://archive.example/media/cat.jpg"
    license_url = "https://creativecommons.org/licenses/by/4.0/"
    calls = []

    def fetch(url, **kwargs):
        calls.append(url)
        if url.startswith(media_catalog.OPENVERSE):
            return json.dumps({"results": [
                {
                    "title": "Jaguar wildlife", "creator": "Archive photographer", "license": "by",
                    "license_url": license_url, "foreign_landing_url": source, "url": download,
                    "source": "example_archive", "tags": [{"name": "wildlife"}],
                }
                for source in (bad_source, good_source)
            ]}).encode()
        if url == bad_source:
            return b'<a rel="license" href="https://creativecommons.org/licenses/by-nc/4.0/">License</a>'
        if url == good_source:
            return f'<a rel="license" href="{license_url}deed.en">License</a>'.encode()
        assert url == download
        return (photo_dir / "jaguar.jpg").read_bytes()

    monkeypatch.setattr(media_catalog, "fetch_public", fetch)
    monkeypatch.setattr(acquisition, "commons_search", lambda query: [])
    monkeypatch.setattr(vision, "verify", lambda *args: {"status": "unavailable"})
    prefs = Preferences(media_providers={"pexels": False, "pixabay": False})
    scene = {"search_query": "jaguar", "visual": "Jaguar in the wild"}
    with Session(workspace) as db:
        [asset] = acquisition.acquire_scene_media(db, prefs, "Jaguar", [scene], category="Animal behavior")
        rights = db.scalar(select(License).where(License.asset_id == asset.id)).data
        assert rights["source_url"] == good_source
        assert rights["license"] == "CC BY" and media.rights_ok(rights)
        assert rights["collection"] == "example_archive"
        assert scene["asset_search"]["provider"] == "Openverse"
        assert scene["media_quality"]["status"] == "pass"
    assert len(calls) == 4 and "q=jaguar+wildlife" in calls[0]
    assert calls[1:] == [bad_source, good_source, download]


def test_genre_archive_catalog_takes_priority_only_in_its_genre(workspace, monkeypatch):
    import json

    from app.services import media_catalog

    photo_dir = env.storage / "fixtures"
    _test_photo(photo_dir, "pottery.jpg", 130)
    url = "https://archive.example/catalog.json"
    asset_url = "https://archive.example/media/pottery.jpg"
    calls = []

    def fetch(request_url, **kwargs):
        calls.append(request_url)
        if request_url == url:
            return json.dumps({"items": [{
                "title": "Ming dynasty pottery", "creator": "Museum photographer",
                "source_url": "https://archive.example/records/pottery", "download_url": asset_url,
                "license_url": "https://creativecommons.org/publicdomain/mark/1.0/",
            }]}).encode()
        assert request_url == asset_url
        return (photo_dir / "pottery.jpg").read_bytes()

    monkeypatch.setattr(media_catalog, "fetch_public", fetch)
    monkeypatch.setattr(acquisition, "commons_search", lambda query: calls.append("Commons") or [])
    monkeypatch.setattr(vision, "verify", lambda *args: {"status": "unavailable"})
    prefs = Preferences(
        media_providers={"openverse": False, "pexels": False, "pixabay": False},
        media_archives=[{"category": "Interesting historical events", "name": "Museum", "source": url}],
    )
    scene = {"search_query": "Ming dynasty pottery", "visual": "A pottery display"}
    with Session(workspace) as db:
        assert acquisition.acquire_scene_media(
            db, prefs, "Ming pottery", [dict(scene)], category="Business and luxury"
        ) == []
        assert calls and set(calls) == {"Commons"}
        calls.clear()
        [asset] = acquisition.acquire_scene_media(
            db, prefs, "Ming pottery", [scene], category="Interesting historical events"
        )
        rights = db.scalar(select(License).where(License.asset_id == asset.id)).data
        assert rights["license"] == "Public domain" and url in rights["evidence"]
        assert scene["asset_search"]["provider"] == "Museum"
    assert calls == [url, asset_url]


def test_existing_scene_asset_is_checked_and_kept(workspace, monkeypatch):
    with Session(workspace) as db:
        _test_photo(env.storage / "source_media", "c.jpg", 130)
        asset = Asset(
            checksum="c" * 64,
            approved=True,
            data={
                "kind": "image",
                "path": "source_media/c.jpg",
                "name": "River bank",
                "duration": 0,
            },
        )
        db.add(asset)
        db.flush()
        db.add(
            License(
                asset_id=asset.id,
                data={
                    "license": "CC0",
                    "source_url": "https://commons.wikimedia.org/wiki/File:C.jpg",
                },
            )
        )
        db.commit()
        calls = []

        def fake_verify(scene, path, kind, duration):
            calls.append(kind)
            return {"status": "mismatch", "model": "fake", "reason": "A house"}

        monkeypatch.setattr(vision, "verify", fake_verify)
        scene = {
            "label": "River bank",
            "visual": "A river bank at dawn.",
            "search_query": "river bank",
            "narration": "The river bank holds the morning light.",
            "asset_id": asset.id,
        }
        prefs = Preferences(
            media_providers={"commons": True, "pexels": False, "pixabay": False}
        )
        acquisition.acquire_scene_media(db, prefs, "River bank erosion", [scene])
        assert calls == ["image"]
        assert scene["asset_id"] == asset.id
        assert scene["media_check"]["status"] == "operator-override"


def test_scene_media_check_reports_missing_vision_model(workspace, monkeypatch):
    with Session(workspace) as db:
        first, _second, scene = _media_check_fixture(
            db,
            monkeypatch,
            [{"status": "unavailable", "model": None, "reason": "No model"}],
        )
        assert scene.get("asset_id") == first.id
        assert scene["media_check"]["status"] == "unavailable"


def test_vision_check_reads_the_model_answer(workspace, tmp_path, monkeypatch):
    from PIL import Image

    picture = tmp_path / "frame.jpg"
    Image.new("RGB", (64, 32), "white").save(picture)
    monkeypatch.setattr(vision, "_resolve_model", lambda: "fake-vl")

    def fake_post(url, **kwargs):
        assert kwargs["json"]["messages"][0]["images"]
        return httpx.Response(
            200,
            json={"message": {"content": '{"match": false, "reason": "A house"}'}},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(vision.httpx, "post", fake_post)
    verdict = vision.verify(
        {"label": "River bank", "visual": "A river bank", "narration": "The river bank in light"},
        picture,
        "photo",
        0,
    )
    assert verdict["status"] == "mismatch"
    assert verdict["reason"] == "A house"


def test_script_rejects_uncorroborated_claims():
    draft = editorial.Draft.model_validate(sample.SCRIPT)
    assert "Curiosity" in editorial.validate_draft(draft, sample.SOURCES)
    draft.claims[0].sources = [0, 0]
    with pytest.raises(media.ProductionError, match="evidence"):
        editorial.validate_draft(draft, sample.SOURCES)


def test_editorial_provider_structured_mock(workspace, monkeypatch):
    def fake_post(url, **kwargs):
        content = kwargs["json"]
        assert url.endswith("/api/chat") and content["format"]["title"] == "Draft"
        assert {"shot_type", "shot_intent"} <= set(content["format"]["$defs"]["GeneratedScene"]["required"])
        assert not content["stream"]
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": editorial.Draft.model_validate(
                        sample.SCRIPT
                    ).model_dump_json()
                }
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(editorial.httpx, "post", fake_post)
    with Session(workspace) as db:
        response = editorial.generate(
            db, Preferences(), sample.TOPIC, sample.SOURCES, [], "Question"
        )
        assert response.titles[0] == sample.TOPIC
        assert [scene.shot_type for scene in response.scenes] == ["photo", "photo", "photo", "photo", "video", "video"]
        assert all(scene.shot_intent for scene in response.scenes)


@pytest.mark.parametrize(
    ("shot_type", "visual", "expected"),
    [
        ("photo", "Moving footage of the rover with a slow pan right.", "photo"),
        ("video", "A still view of the rover on the horizon.", "video"),
        (None, "Moving footage of the rover with a slow pan right.", "photo"),
    ],
)
def test_scene_search_uses_shot_type_without_substituting_media(monkeypatch, shot_type, visual, expected):
    monkeypatch.setattr(env, "pexels_api_key", type(env.pexels_api_key)("test-pexels-key"))
    calls = []
    monkeypatch.setattr(acquisition, "pexels_results", lambda query, kind: calls.append(("Pexels", kind)) or [])
    monkeypatch.setattr(acquisition, "commons_search", lambda query: calls.append(("Commons", "photo")) or [])
    prefs = Preferences(media_providers={"pixabay": False, "openverse": False})
    scene = {"search_query": "Mars rover", "shot_type": shot_type, "visual": visual}
    assert acquisition.acquire_scene_media(None, prefs, "Mars rover", [scene]) == []
    assert ("Pexels", expected) in calls
    assert {kind for _, kind in calls} == {expected}
    assert scene["shot_type"] == expected
    assert f"licensed {expected}" in scene["asset_search"]["status"]


def test_editor_preserves_shots_in_legacy_scenes_and_saved_drafts(workspace, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "engine", workspace)
    headers = {"X-Autopilot-Request": "1"}
    client = TestClient(main.app, base_url="http://127.0.0.1:8642")
    with Session(workspace) as db:
        asset = Asset(checksum="test", approved=True, data={"kind": "video"})
        project = Project(channel_id=1, title="Test project", category=sample.CATEGORY)
        db.add_all([asset, project])
        db.flush()
        ident = project.id
        legacy = {"label": "Rover", "visual": "Slow pan across Mars", "narration": "The photograph shows the rocky Martian horizon."}
        pipeline.set_scenes(db, project, [{**legacy, "asset_id": asset.id}, legacy])
        db.commit()
    path = f"/api/projects/{ident}"
    saved = client.get(path).json()["scenes"]
    assert [scene["shot_type"] for scene in saved] == ["video", "photo"]
    assert all(scene["shot_intent"] == "" for scene in saved)
    draft_scene = {**legacy, "shot_type": "video", "shot_intent": "Show dust crossing the horizon."}
    draft = {"base_version": 0, "title": "Test project", "description": "", "scenes": [draft_scene]}
    assert client.put(f"{path}/draft", headers=headers, json=draft).status_code == 200
    restored = client.get(path).json()["editor_draft"]["scenes"][0]
    assert restored["shot_type"] == "video" and restored["shot_intent"] == draft_scene["shot_intent"]
    body = {**draft, "scenes": [draft_scene, legacy, legacy]}
    assert client.put(path, headers=headers, json=body).status_code == 200
    applied = client.get(path).json()["scenes"][0]
    assert applied["shot_type"] == "video" and applied["shot_intent"] == draft_scene["shot_intent"]
    invalid = {**draft, "scenes": [{**draft_scene, "shot_type": "clip"}]}
    assert client.put(f"{path}/draft", headers=headers, json=invalid).status_code == 422


def test_caption_srt_ass_rounding_and_injection(tmp_path):
    media.captions_for(
        [(0, 1.349, "Some {untrusted} caption text"), (1.35, 3.2, "One sentence.")],
        tmp_path,
    )
    srt = (tmp_path / "captions.srt").read_text()
    ass = (tmp_path / "captions.ass").read_text()
    assert "00:00:01,349" in srt and "0:00:01.35" in ass
    assert "{untrusted}" not in ass
    assert all(
        2 <= len(group.split()) <= 7
        for group in media.phrase_groups(
            "Here are several words in one complete sentence.", 7
        )
    )


def test_narration_rechecks_duration_after_rate_change(tmp_path, monkeypatch):
    durations = iter([21.4, 24.5, 27.7])
    rates = []

    def speak_at_rate(scenes, directory, prefs, rate):
        rates.append(rate)
        duration = next(durations)
        return [{"end": duration}], [(0, duration, "Narration")]

    monkeypatch.setattr(media, "build_audio", speak_at_rate)
    timeline, cues = media.fit_narration([], tmp_path, Preferences(), preview=False)
    assert len(rates) == 3 and rates[0] > rates[1] > rates[2] >= 0.72
    assert timeline[-1]["end"] == cues[-1][1] == 27.7


def test_timezone_gaps_and_future_slots():
    zone = ZoneInfo("America/New_York")
    assert scheduler.in_zone(date(2026, 3, 8), time(2, 30), zone) is None
    assert scheduler.in_zone(date(2026, 3, 8), time(8), zone).hour == 12
    assert scheduler.in_zone(date(2026, 12, 8), time(8), zone).hour == 13
    assert [
        s.hour
        for s in scheduler.future_slots(
            Preferences(), datetime(2026, 12, 8, 13, 0, tzinfo=UTC)
        )
    ] == [16, 19, 22, 1]


def test_transient_retry_and_pause(workspace, monkeypatch):
    monkeypatch.setattr(
        scheduler,
        "handle",
        lambda *args: (_ for _ in ()).throw(media.ProductionError("HTTP 503")),
    )
    with Session(workspace) as db:
        job = scheduler.enqueue(db, "trends")
        db.commit()
        scheduler.tick(db)
        assert job.state == "queued" and job.attempts == 1 and job.error == "HTTP 503"
        assert discovery.parse_time(job.run_at) > store.now()
        settings = db.get(store.Settings, 1)
        settings.data = {**settings.data, "paused": True}
        job.run_at = store.stamp()
        db.commit()
        scheduler.tick(db)
        assert job.attempts == 1


def test_provider_cooldown_is_shared_and_scheduler_honors_retry_after(workspace, monkeypatch):
    from email.utils import format_datetime
    from types import SimpleNamespace

    from app.services import provider_io

    now = store.now().replace(microsecond=0)
    deadline = now + timedelta(seconds=87)
    monkeypatch.setattr(provider_io, "time", SimpleNamespace(time=now.timestamp))
    endpoint = "https://pixabay.com/api/"
    response = httpx.Response(
        429, headers={"Retry-After": format_datetime(deadline, usegmt=True)},
        request=httpx.Request("GET", endpoint),
    )
    with pytest.raises(provider_io.RetryLater) as error:
        provider_io.request(endpoint, lambda: response)
    assert error.value.retry_at == deadline.timestamp()
    assert provider_io.retry_deadline({"Retry-After": "31"}, now.timestamp()) == now.timestamp() + 31
    assert provider_io.request("https://api.openverse.org/v1/images/", lambda: b"ok") == b"ok"

    def must_not_send():
        pytest.fail("A second search reached a provider during its shared cooldown")

    monkeypatch.setattr(scheduler, "handle", lambda *args: provider_io.request(endpoint, must_not_send))
    with Session(workspace) as db:
        job = scheduler.enqueue(db, "trends")
        db.commit()
        scheduler.tick(db)
        assert job.state == "queued"
        assert discovery.parse_time(job.run_at) == deadline


def test_cached_search_coalesces_concurrent_misses_and_caches_empty_results(workspace):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.services import provider_io

    start = Barrier(2)
    calls = []

    def fetch():
        calls.append(True)
        return []

    def search():
        start.wait(timeout=5)
        return provider_io.cached_search("openverse", {"q": "unmatched"}, fetch)

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert list(workers.map(lambda _: search(), range(2))) == [[], []]
    assert calls == [True]
    assert provider_io.cached_search("openverse", {"q": "unmatched"}, fetch) == []
    assert calls == [True]


def test_acquisition_reuses_saved_picks_after_provider_delay(workspace, monkeypatch):
    from app.services.provider_io import RetryLater

    _test_photo(env.storage / "source_media", "saved.jpg", 135)
    source = env.storage / "source_media" / "saved.jpg"
    monkeypatch.setattr(pipeline, "scene_video_references", lambda *args: [])
    prepare = pipeline.prepare_render
    preparations, acquisitions = [], []

    def prepare_once(*args, **kwargs):
        preparations.append(True)
        return prepare(*args, **kwargs)

    def acquire(db, prefs, topic, scenes, *, checkpoint, **kwargs):
        acquisitions.append(scenes[0].get("asset_id"))
        if len(acquisitions) in {1, 3}:
            scenes[0].update(
                asset_id=asset.id, asset_search={"provider": "Commons"},
                media_check={"status": "unavailable"},
            )
            checkpoint()
        raise RetryLater("Another scene is cooling down", store.now().timestamp() + 30)

    monkeypatch.setattr(pipeline, "prepare_render", prepare_once)
    monkeypatch.setattr(acquisition, "acquire_scene_media", acquire)
    with Session(workspace) as db:
        project = scheduler.new_project(db)
        asset = Asset(checksum=media.sha(source), approved=True, data={
            "kind": "image", "path": "source_media/saved.jpg", "name": "Saved", "duration": 0,
        })
        db.add(asset)
        db.flush()
        db.add(License(asset_id=asset.id, data={
            "license": "Original", "source_url": "local://saved.jpg", "creator": "Test",
            "evidence": "Original fixture", "commercial": True, "modifications": True,
            "approved": True, "verified_at": store.stamp(),
        }))
        db.commit()
        for _ in range(2):
            with pytest.raises(RetryLater):
                pipeline.render_project(db, project, Preferences(), request_id=29)
        assert acquisitions == [None, asset.id]
        assert preparations == [True]
        assert project.version == 0
        project.data = {**project.data, "metadata_edit": {"title": "Edited sample", "description": ""}}
        db.commit()
        monkeypatch.setattr(editorial, "verify", lambda *args: editorial.Verification(
            suitable=True, original=True, title_accurate=True, fully_supported=True,
            hook_relevant=True, coherent=True, unsupported_claims=[], contradictions=[],
        ))
        with pytest.raises(RetryLater):
            pipeline.render_project(db, project, Preferences(), request_id=29)
        assert acquisitions[-1] is None and len(preparations) == 2


def test_composition_resumes_completed_scenes_and_completed_mux(tmp_path, monkeypatch):
    voice_calls, encodes, posters = [], [], []
    fail_at = {"scene-1.mp4", "poster.png"}

    def speak(text, path, prefs, rate):
        voice_calls.append(text)
        media.write_wav(path, b"\x00\x20" * 24_000)

    def write_output(output, cwd):
        (cwd / output).write_bytes(b"partial")
        if output in fail_at:
            fail_at.remove(output)
            raise media.ProductionError(f"ffmpeg failed: {output}")
        (cwd / output).write_bytes(b"complete")

    def encode(*args, output, cwd):
        encodes.append(output)
        write_output(output, cwd)

    def ffmpeg(*args, cwd):
        posters.append(args[-1])
        write_output(args[-1], cwd)

    monkeypatch.setattr(media, "speak", speak)
    monkeypatch.setattr(media, "encode_with_fallback", encode)
    monkeypatch.setattr(media, "ffmpeg", ffmpeg)
    monkeypatch.setattr(media, "has_subtitle_filter", lambda: True)
    scenes = [
        {"asset_id": 1, "narration": "First planned scene."},
        {"asset_id": 1, "narration": "Second planned scene."},
    ]
    assets = {1: {"kind": "image", "path": "fixture.png", "checksum": "fixture"}}
    for output in ("scene-1.mp4", "poster.png"):
        with pytest.raises(media.ProductionError, match=output):
            media.compose(scenes, tmp_path, Preferences(), "", assets, preview=True, resume=True)
    timeline, _ = media.compose(scenes, tmp_path, Preferences(), "", assets, preview=True, resume=True)
    assert len(timeline) == 2
    assert voice_calls == [scene["narration"] for scene in scenes]
    assert encodes == ["scene-0.mp4", "scene-1.mp4", "scene-1.mp4", "short.mp4"]
    assert posters == ["poster.png", "poster.png"]
    assert (tmp_path / "short.mp4").read_bytes() == b"complete"


def test_recovered_completed_render_does_not_publish_another_version(workspace, monkeypatch):
    def unexpected_render(*args, **kwargs):
        pytest.fail("A worker replayed a render that had already committed")

    monkeypatch.setattr(scheduler, "render_project", unexpected_render)
    with Session(workspace) as db:
        project = scheduler.new_project(db)
        job = db.scalar(select(Job).where(Job.project_id == project.id))
        project.version = 1
        project.stage = "Ready"
        db.add(store.Render(project_id=project.id, data={
            "state": "completed", "version": 1, "request_id": job.id,
        }))
        db.commit()
        scheduler.tick(db)
        assert job.state == "done"
        assert project.version == 1


def test_quota_and_budget(workspace):
    with Session(workspace) as db:
        discovery.use_quota(db, "search", {"search": 1})
        with pytest.raises(media.ProductionError, match="quota"):
            discovery.use_quota(db, "search", {"search": 1})
        with pytest.raises(media.ProductionError, match="spending"):
            editorial.reserve_budget(
                db, Preferences(daily_cost=0, monthly_cost=0), 0.005
            )
        editorial.reserve_budget(
            db, Preferences(daily_cost=0.02, monthly_cost=0.02), 0.012
        )
        with pytest.raises(media.ProductionError, match="spending"):
            editorial.reserve_budget(
                db, Preferences(daily_cost=0.02, monthly_cost=0.02), 0.012
            )
        assert len(db.scalars(select(Usage)).all()) == 2


def test_oauth_refresh_and_scope(monkeypatch):
    captured = []
    saved = {
        "access_token": "old",
        "refresh_token": "refresh",
        "scope": youtube.READ,
        "expires_at": (store.now() - timedelta(minutes=2)).isoformat(),
    }
    monkeypatch.setattr(youtube, "get_saved", lambda: dict(saved))
    monkeypatch.setattr(youtube, "save", lambda token: captured.append(token))
    monkeypatch.setattr(
        youtube,
        "exchange",
        lambda **kw: {
            "access_token": "new",
            "expires_at": (store.now() + timedelta(hours=1)).isoformat(),
        },
    )
    assert youtube.access() == "new"
    assert captured[0]["refresh_token"] == "refresh"
    with pytest.raises(media.ProductionError, match="permission"):
        youtube.access(youtube.UPLOAD)


def test_oauth_pkce_state_is_one_time(monkeypatch, workspace):
    from urllib.parse import parse_qs, urlparse

    monkeypatch.setattr(youtube, "configuration", lambda: ("id", "secret"))
    params = parse_qs(urlparse(youtube.begin_auth()).query)
    state = params["state"][0]
    assert params["code_challenge_method"] == ["S256"]
    with Session(workspace) as db:
        with pytest.raises(media.ProductionError, match="expired"):
            youtube.finish_auth(db, state, "")
        with pytest.raises(media.ProductionError, match="expired"):
            youtube.finish_auth(db, state, "code")


def test_resumable_upload_retry_does_not_insert_twice(workspace, monkeypatch):
    calls = []
    payload = b"abc" * 300
    folder = (
        workspace.url.database
        and Path(workspace.url.database).parent / "rendered" / "1" / "1"
    )
    folder.mkdir(parents=True)
    path = folder / "short.mp4"
    path.write_bytes(payload)

    def transport(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if method == "POST":
            return httpx.Response(
                200, headers={"location": "https://www.googleapis.com/upload/session"}
            )
        assert (
            kwargs["headers"]["Content-Range"]
            == f"bytes 0-{len(payload) - 1}/{len(payload)}"
        )
        return httpx.Response(201, json={"id": "private-id"})

    monkeypatch.setattr(youtube, "request", transport)
    monkeypatch.setattr(
        youtube, "oauth_headers", lambda _: {"Authorization": "Bearer mock"}
    )
    monkeypatch.setattr(youtube, "verify_upload", lambda *a, **k: None)
    with Session(workspace) as db:
        settings = db.get(store.Settings, 1)
        settings.data = {**settings.data, "mode": "review"}
        db.get(store.Channel, 1).external_id = "channel"
        project = Project(
            id=1,
            channel_id=1,
            title=sample.TOPIC,
            category=sample.CATEGORY,
            stage="Ready",
            version=1,
            approved=True,
            data={
                "voice_provider": "kokoro",
                "sha256": media.sha(path),
                "metadata": {
                    "title": sample.TOPIC,
                    "description": "Test",
                    "tags": ["Mars"],
                    "categoryId": "27",
                    "defaultLanguage": "en",
                    "madeForKids": False,
                    "containsSyntheticMedia": False,
                },
            },
        )
        db.add(project)
        db.flush()
        db.add(store.Report(project_id=1, score=100, passed=True))
        db.commit()
        youtube.upload_project(db, project, None, authorized=True)
        youtube.upload_project(db, project, None, authorized=True)
        assert len(calls) == 2
        assert calls[0][2]["json"]["status"]["privacyStatus"] == "private"
        upload = db.scalar(select(store.Upload))
        assert upload.youtube_id == "private-id" and upload.committed == len(payload)
        assert "session_url" not in upload.view()
        db.add(store.Upload(project_id=1, stage="Pending", fingerprint="same"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_resumable_expiry_requires_reconciliation():
    with pytest.raises(youtube.UncertainUpload, match="expired"):
        youtube.api_status(httpx.Response(404))
    assert youtube.api_status(
        httpx.Response(308, headers={"range": "bytes=0-262143"})
    ) == (None, 262144)
    with pytest.raises(media.ProductionError):
        youtube.resumable_url("https://example.com/upload")


def test_clip_candidates_keep_sentence_boundaries():
    options = clipping.clip_candidates(
        [
            {"start": 0, "end": 6, "text": "Imagine a blue sunset.", "words": []},
            {
                "start": 6,
                "end": 12,
                "text": "This is what the Curiosity rover observed.",
                "words": [],
            },
            {"start": 12, "end": 17, "text": "The dust scatters light.", "words": []},
            {
                "start": 18,
                "end": 23,
                "text": "Think about the Martian sky.",
                "words": [],
            },
        ],
        [7, 13],
        "Curiosity dust",
    )
    assert options and options[0]["start"] in {0, 6, 12}
    assert options[0]["text"].endswith(".")


def test_local_api_validation_and_dry_run(workspace, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "engine", workspace)
    client = TestClient(main.app, base_url="http://127.0.0.1:8642")
    headers = {"X-Autopilot-Request": "1"}
    assert client.get("/api/health").json()["publishing"] == "dry_run"
    media_providers = client.get("/api/settings").json()["media_providers"]
    assert media_providers["commons"]["configured"] is True
    assert media_providers["openverse"]["configured"] is True
    assert "configured" in media_providers["pexels"]
    assert "configured" in media_providers["pixabay"]
    prefs = client.get("/api/settings").json()["preferences"]
    archives = [{"name": "Museum", "category": "Interesting historical events", "source": "smithsonian"}]
    response = client.put("/api/settings", headers=headers, json={"preferences": {**prefs, "media_archives": archives}})
    assert response.status_code == 200
    assert client.get("/api/settings").json()["preferences"]["media_archives"] == archives
    assert client.post("/api/sample", json={}).status_code == 403
    assert (
        client.post(
            "/api/sample",
            json={},
            headers=headers | {"Origin": "https://outside.example"},
        ).status_code
        == 403
    )
    result = client.post("/api/sample", json={}, headers=headers)
    assert result.status_code == 200
    assert len(client.get("/api/projects").json()) == 1
    assert client.post("/api/pause", json={"paused": True}, headers=headers).json()[
        "paused"
    ]
    assert client.get("/api/settings").json()["preferences"]["paused"]


def test_end_to_end_render_then_persisted_report(workspace, monkeypatch):
    import shutil

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and FFprobe required")
    source = Path(__file__).resolve().parents[2] / "storage" / "models"
    if not (source / "kokoro-v1.0.int8.onnx").is_file():
        pytest.skip("Run setup to download Kokoro for end-to-end coverage")
    models = env.storage / "models"
    models.mkdir()
    for name in ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin"):
        shutil.copy2(source / name, models / name)
    media.kokoro.cache_clear()
    monkeypatch.setattr(
        vision,
        "verify",
        lambda *args: {
            "status": "unavailable",
            "model": None,
            "reason": "test double",
        },
    )
    try:
        with Session(workspace) as db:
            project = scheduler.new_project(db)
            db.commit()
            scheduler.tick(db)
            db.refresh(project)
            assert project.stage == "Ready", [j.error for j in db.scalars(select(Job))]
            report = store.latest(db, store.Report, project.id)
            assert report.passed and report.data["checks"]["Narration and picture sync"]
            assert report.data["checks"]["Scene media matches narration"]
            assert report.data["checks"]["Scene media quality"]
            review = report.data["engagement_review"]
            assert review["hook"] == "Mars has blue sunsets."
            assert review["hook_finish"] <= 2.2 and review["first_cut"] <= 4.0
            assert review["engagement_passed"] and report.data["engagement_score"] >= 85

            directory = (
                env.storage / "rendered" / str(project.id) / str(project.version)
            )
            assert (directory / "short.mp4").stat().st_size > 1_000_000
            assert (directory / "captions.ass").is_file() and (
                directory / "captions.srt"
            ).is_file()
            assert (directory / "metadata.json").is_file() and (
                directory / "rights.json"
            ).is_file()
            timeline = pipeline.records(db, store.Scene, project.id)
            assert timeline[0].data["start"] == 0
            assert [row.data["shot_type"] for row in timeline] == ["photo", "photo", "photo", "photo", "video", "video"]
            assert all(row.data["shot_intent"] for row in timeline)
            assert timeline[-1].data["animation"] == "source motion"
            assert all(
                before.data["end"] == after.data["start"]
                for before, after in zip(timeline, timeline[1:])
            )
    finally:
        media.kokoro.cache_clear()


def test_commons_checks_each_individual_license(monkeypatch):
    import json

    from app.services import acquisition

    response = {
        "query": {
            "pages": [
                {
                    "title": "File:Test.jpg",
                    "imageinfo": [
                        {
                            "url": "https://upload.wikimedia.org/test.jpg",
                            "mime": "image/jpeg",
                            "size": 1234,
                            "extmetadata": {
                                "Artist": {"value": "Original Creator"},
                                "LicenseShortName": {"value": "CC BY 4.0"},
                                "LicenseUrl": {
                                    "value": "https://creativecommons.org/licenses/by/4.0/"
                                },
                            },
                        }
                    ],
                }
            ]
        }
    }
    monkeypatch.setattr(
        acquisition,
        "fetch_public",
        lambda *args, **kwargs: json.dumps(response).encode(),
    )
    _, rights = acquisition.commons_file(
        "https://commons.wikimedia.org/wiki/File:Test.jpg"
    )
    assert media.rights_ok(rights) and "Original Creator" in rights["attribution"]
    response["query"]["pages"][0]["imageinfo"][0]["extmetadata"]["LicenseUrl"][
        "value"
    ] = "https://creativecommons.org/licenses/by-nc/4.0/"
    with pytest.raises(media.ProductionError, match="CC0"):
        acquisition.commons_file("https://commons.wikimedia.org/wiki/File:Test.jpg")


def test_environment_parses_documented_worker_limit(monkeypatch):
    from app.config import Environment

    monkeypatch.setenv("MAX_CONCURRENT_RENDER_JOBS", "1")
    assert Environment().max_concurrent_render_jobs == 1


def test_sentence_boundary_length_correction():
    draft = editorial.Draft.model_validate(sample.SCRIPT)
    for scene in draft.scenes:
        scene.narration += (
            " This example contains unnecessary details that can safely be omitted from the final spoken explanation."
            * 3
        )
    correction = editorial.tighten_draft(draft)
    assert len(editorial.validate_draft(correction, sample.SOURCES).split()) <= 120
    assert all(scene.narration.endswith(".") for scene in correction.scenes)


def test_daily_cycle_skips_old_work_and_caps_fresh_topics(workspace, monkeypatch):
    monkeypatch.setattr(discovery, "refresh", lambda *args, **kwargs: {})
    with Session(workspace) as db:
        topics = [
            "A telescope photographs planet rings",
            "Large turbine assembly starts",
            "Quantum particles show a measurable reaction",
            "Inventor improves the bicycle engine",
        ]
        for index, title in enumerate(topics):
            trend = store.Trend(
                title=title,
                category=sample.CATEGORY,
                signature=discovery.signature(title),
                data={"last_seen": store.stamp()},
            )
            db.add(trend)
            db.flush()
            db.add(store.Candidate(trend_id=trend.id, channel_id=1, score=99 - index))
        db.commit()
        prefs = Preferences(daily_limit=2, buffer=0)
        scheduler.daily(db, prefs, "test-cycle")
        work = db.scalars(select(Job).where(Job.kind == "produce")).all()
        assert len(work) == 4 and all(j.data["target"] == 2 for j in work)
        old = work[0]
        old.data = {**old.data, "date": "2020-01-01"}
        scheduler.handle(db, old, prefs)
        assert old.state == "skipped"
        assert db.get(Project, old.project_id).stage == "Deferred"
        assert db.scalar(select(store.Upload)) is None


def test_public_autopilot_requires_explicit_authorization(workspace, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "engine", workspace)
    monkeypatch.setattr(env, "youtube_public_project_verified", True)
    with Session(workspace) as db:
        db.get(store.Channel, 1).external_id = "fake-channel"
        db.commit()
    headers = {"X-Autopilot-Request": "1"}
    client = TestClient(main.app, base_url="http://127.0.0.1:8642")
    state = client.get("/api/settings").json()["preferences"]
    state.update(mode="autopilot", public_enabled=True)
    rejected = client.put("/api/settings", json={"preferences": state}, headers=headers)
    assert rejected.status_code == 409
    assert client.get("/api/health").json()["publishing"] == "dry_run"
    accepted = client.put(
        "/api/settings",
        json={"preferences": state, "authorize_public": True},
        headers=headers,
    )
    assert accepted.status_code == 200
    assert client.get("/api/health").json()["publishing"] == "autopilot"


def test_topic_rating_separates_unavailable_from_observed_zero():
    inputs = dict(
        momentum=90,
        engagement=None,
        story=80,
        visual=85,
        audience=75,
        competition=None,
        channel=90,
    )
    assert discovery.score_coverage(inputs, WEIGHTS) == 70
    assert discovery.score_topic(inputs, WEIGHTS) == 84.6
    assert discovery.score_coverage({**inputs, "engagement": 0}, WEIGHTS) == 90
    assert discovery.score_topic({**inputs, "engagement": 0}, WEIGHTS) == 65.8
    assert discovery.score_topic({}, WEIGHTS) is None


def test_trends_recalculates_existing_ratings_from_current_weights(
    workspace, monkeypatch
):
    from app import main

    monkeypatch.setattr(main, "engine", workspace)
    rating_rows = [
        ("A rare nebula image", {"momentum": 90, "engagement": None}, 22.5),
        ("An asteroid impact crater", {"momentum": 85, "engagement": 85}, 38.25),
        ("An old comet story", {"momentum": 100, "engagement": 100}, 100),
    ]
    with Session(workspace) as db:
        for index, (title, breakdown, legacy_score) in enumerate(rating_rows):
            timestamp = (
                (store.now() - timedelta(days=11)).isoformat()
                if index == 2
                else store.stamp()
            )
            trend = store.Trend(
                title=title,
                signature=discovery.signature(title),
                category=sample.CATEGORY,
                data={"last_seen": timestamp, "signals": []},
            )
            db.add(trend)
            db.flush()
            db.add(
                store.Candidate(
                    channel_id=1,
                    trend_id=trend.id,
                    score=legacy_score,
                    data={"breakdown": breakdown},
                )
            )
        db.commit()
    client = TestClient(main.app, base_url="http://127.0.0.1:8642")
    rows = client.get("/api/trends").json()["trends"]
    assert [row["score"] for row in rows] == [90, 85]
    assert [row["score_coverage"] for row in rows] == [25, 45]


def test_group_keeps_strongest_rating_when_another_headline_is_approved(
    workspace, monkeypatch
):
    from app import main

    monkeypatch.setattr(main, "engine", workspace)
    with Session(workspace) as db:
        for title, state, rating in [
            ("NASA's Roman Space Telescope first images revealed", "New", 90),
            (
                "NASA releases first images from its Roman Space Telescope",
                "Approved",
                75,
            ),
        ]:
            trend = store.Trend(
                title=title,
                signature=discovery.signature(title),
                category=sample.CATEGORY,
                data={"last_seen": store.stamp(), "signals": []},
            )
            db.add(trend)
            db.flush()
            candidate = store.Candidate(
                channel_id=1,
                trend_id=trend.id,
                state=state,
                score=rating,
                data={"breakdown": {"momentum": rating}, "eligibility": "Pending"},
            )
            db.add(candidate)
            db.flush()
            if state == "Approved":
                approved_id = candidate.id
        db.commit()
    client = TestClient(main.app, base_url="http://127.0.0.1:8642")
    [topic] = client.get("/api/trends").json()["trends"]
    assert topic["id"] == approved_id and topic["state"] == "Approved"
    assert topic["score"] == 90 and topic["score_coverage"] == 25
    assert "revealed" in topic["score_basis_title"]


def test_caption_groups_keep_connectors_with_their_phrase():
    phrase = "Curiosity caught that glow as the Sun dropped toward the horizon."
    groups = media.phrase_groups(phrase, 7)
    assert groups == [
        "Curiosity caught that glow",
        "as the Sun dropped toward the horizon.",
    ]


def test_autosaved_draft_preserves_approved_render_and_checks_version(
    workspace, monkeypatch
):
    from app import main

    monkeypatch.setattr(main, "engine", workspace)
    with Session(workspace) as db:
        project = Project(
            channel_id=1,
            stage="Ready",
            title="Original title",
            category=sample.CATEGORY,
            version=2,
            approved=True,
        )
        db.add(project)
        db.commit()
        ident = project.id
    headers = {"X-Autopilot-Request": "1"}
    client = TestClient(main.app, base_url="http://127.0.0.1:8642")
    draft = {
        "base_version": 2,
        "title": "A work in progress",
        "description": "",
        "scenes": [
            {"label": "", "narration": "", "visual": "signal"},
        ],
    }
    assert (
        client.put(
            f"/api/projects/{ident}/draft", headers=headers, json=draft
        ).status_code
        == 200
    )
    result = client.get(f"/api/projects/{ident}").json()
    assert (
        result["title"] == "Original title"
        and result["approved"]
        and result["stage"] == "Ready"
    )
    assert result["editor_draft"]["title"] == "A work in progress"
    assert (
        client.put(
            f"/api/projects/{ident}/draft",
            headers=headers,
            json={**draft, "base_version": 1},
        ).status_code
        == 409
    )
    assert (
        client.delete(f"/api/projects/{ident}/draft", headers=headers).status_code
        == 200
    )
    assert "editor_draft" not in client.get(f"/api/projects/{ident}").json()


def test_existing_topic_returns_project_without_claiming_new_job(
    workspace, monkeypatch
):
    from app import main

    monkeypatch.setattr(main, "engine", workspace)
    with Session(workspace) as db:
        trend = store.Trend(
            title="NASA releases telescope imagery",
            signature="nasa images",
            category=sample.CATEGORY,
            data={"last_seen": store.stamp()},
        )
        db.add(trend)
        db.flush()
        candidate = store.Candidate(trend_id=trend.id, channel_id=1, score=82)
        db.add(candidate)
        db.commit()
        ident = candidate.id
    client = TestClient(main.app, base_url="http://127.0.0.1:8642")
    url = f"/api/trends/{ident}/generate"
    headers = {"X-Autopilot-Request": "1"}
    first = client.post(url, json={}, headers=headers).json()
    second = client.post(url, json={}, headers=headers).json()
    assert first["id"] == second["id"]
    assert first["job_queued"] is True and second["job_queued"] is False
    assert len(client.get("/api/jobs").json()) == 1


def test_opening_comparison_changes_only_first_sentence_and_caption():
    from app.services.hook_preview import variant_scenes

    scene = {
        **sample.SCRIPT["scenes"][0],
        "asset_id": 27,
        "caption": "A custom caption",
    }
    original, variant = variant_scenes(scene, "Why does Mars have blue sunsets?")
    assert original == scene
    assert (
        variant["narration"]
        == "Why does Mars have blue sunsets? Curiosity caught that glow."
    )
    assert (
        variant["asset_id"] == original["asset_id"]
        and variant["label"] == original["label"]
    )
    assert variant["caption"] is None


def test_originality_report_contains_scene_and_source():
    draft = editorial.Draft.model_validate(sample.SCRIPT)
    sentence = (
        "The unusual mineral reflects narrow bands and absorbs the visible spectrum."
    )
    draft.scenes[0].narration = f"{sentence} {draft.scenes[0].narration}"
    evidence = [{**source, "excerpt": sentence} for source in sample.SOURCES]
    with pytest.raises(editorial.DraftValidationError) as raised:
        editorial.validate_draft(draft, evidence, sample.TOPIC)
    assert raised.value.issue["scene"] == 1
    assert raised.value.issue["sentence"] == sentence
    assert raised.value.issue["source_url"] == evidence[0]["url"]


def test_media_quality_gate_checks_the_pixels(tmp_path):
    from PIL import Image, ImageDraw, ImageFilter

    from app.services import media_quality

    # A normal photo: enough pixels, mid brightness, real detail.
    photo = tmp_path / "photo.png"
    image = Image.new("RGB", (1600, 2400), (92, 120, 150))
    draw = ImageDraw.Draw(image)
    for y in range(0, 2400, 40):
        draw.line((0, y, 1600, y), fill=(210, 170, 120), width=12)
    for x in range(0, 1600, 40):
        draw.line((x, 0, x, 2400), fill=(40, 60, 90), width=6)
    image.save(photo)
    verdict = media_quality.inspect(photo, "image")
    assert verdict["status"] == "pass", verdict["reason"]
    assert verdict["width"] == 1600 and verdict["height"] == 2400

    black = tmp_path / "black.png"
    Image.new("RGB", (1920, 1080)).save(black)
    verdict = media_quality.inspect(black, "image")
    assert verdict["status"] == "fail"
    assert "black" in verdict["reason"]

    small = tmp_path / "small.png"
    Image.new("RGB", (320, 200), (120, 120, 120)).save(small)
    verdict = media_quality.inspect(small, "image")
    assert verdict["status"] == "fail"
    assert "too small" in verdict["reason"]

    letterbox = tmp_path / "letterbox.png"
    boxed = Image.new("RGB", (1600, 2400))
    boxed.paste(image.resize((1600, 1800)), (0, 300))
    boxed.save(letterbox)
    verdict = media_quality.inspect(letterbox, "image")
    assert verdict["status"] == "fail"
    assert "black bars" in verdict["reason"]

    soft = tmp_path / "soft.png"
    image.filter(ImageFilter.GaussianBlur(16)).save(soft)
    verdict = media_quality.inspect(soft, "image")
    assert verdict["status"] == "fail"
    assert "sharpness" in verdict["reason"]


@pytest.mark.parametrize(
    ("video_filter", "check"),
    [
        ("null", None),
        ("setsar=2/1", "no stretch"),
        ("drawbox=color=black:t=fill:enable='between(t,0.56,0.68)'", "not black"),
        ("trim=end=0.8,tpad=stop_mode=clone:stop_duration=1.2", "not frozen"),
        ("drawbox=y=0:h=20:color=black:t=fill:enable='gte(t,0.7)',"
         "drawbox=y=ih-20:h=20:color=black:t=fill:enable='gte(t,0.7)'", "no letterbox"),
    ],
)
def test_media_quality_checks_video_and_respects_trim(tmp_path, video_filter, check):
    from app.services import media_quality

    video = tmp_path / "scene.mp4"
    media.ffmpeg(
        "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=25:d=2",
        "-vf", video_filter, "-c:v", "libx264", "-preset", "ultrafast", str(video),
    )
    verdict = media_quality.inspect(video, "video")
    if check is None:
        assert verdict["status"] == "pass", verdict["reason"]
    else:
        assert verdict["status"] == "fail", verdict["reason"]
        assert verdict["checks"][check] is False
    if check in {"not black", "not frozen", "no letterbox"}:
        clean = media_quality.inspect(video, "video", end=0.5)
        assert clean["status"] == "pass", clean["reason"]


def test_render_and_opening_preview_block_weak_operator_media(workspace, monkeypatch):
    from PIL import Image

    from app.services import hook_preview

    path = store.storage_path("source_media", "black.png")
    path.parent.mkdir(exist_ok=True)
    Image.new("RGB", (1080, 1920)).save(path)
    with Session(workspace) as db:
        project = scheduler.new_project(db)
        asset = Asset(
            checksum=media.sha(path), approved=True,
            data={"kind": "image", "path": "source_media/black.png", "name": "Black photo"},
        )
        db.add(asset)
        db.flush()
        db.add(License(asset_id=asset.id, data={
            "license": "Original", "source_url": "local://test/black.png", "creator": "Test",
            "evidence": "Original fixture", "commercial": True, "modifications": True,
            "approved": True, "verified_at": store.stamp(),
        }))
        scenes = [{**scene, "shot_type": "photo", "asset_id": asset.id} for scene in sample.SCRIPT["scenes"]]
        pipeline.set_scenes(db, project, scenes)
        db.add(store.Script(project_id=project.id, data=sample.SCRIPT))
        db.commit()
        monkeypatch.setattr(pipeline, "scene_video_references", lambda *args: [])

        def unexpected(*args, **kwargs):
            pytest.fail("Weak media reached vision or composition")

        monkeypatch.setattr(vision, "verify", unexpected)
        monkeypatch.setattr(pipeline, "compose", unexpected)
        monkeypatch.setattr(hook_preview, "compose", unexpected)
        with pytest.raises(media.ProductionError, match="Scene 1 .+ black frames"):
            pipeline.render_project(db, project, Preferences())
        report = store.latest(db, store.Report, project.id)
        assert report.data["checks"]["Scene media quality"] is False
        assert project.version == 0
        with pytest.raises(media.ProductionError, match="Scene 1 requires a video shot"):
            pipeline.load_assets(db, [{**scenes[0], "shot_type": "video"}], None)

        job = Job(data={"opening": scenes[0], "alternative": "Why is the sunset blue?"})
        with pytest.raises(media.ProductionError, match="Scene 1 .+ black frames"):
            hook_preview.render_comparison(db, job, project, Preferences())


def test_editorial_blocks_prompt_leakage_long_hooks_and_keeps_short_titles():
    draft = editorial.GeneratedDraft.model_validate(sample.SCRIPT)
    draft.description = "This is a voiceover for a video about Mars. The script must be 65–95 words."
    with pytest.raises(editorial.DraftValidationError, match="prompt instructions"):
        editorial.validate_draft(draft, sample.SOURCES, sample.TOPIC)

    draft = editorial.GeneratedDraft.model_validate(sample.SCRIPT)
    draft.scenes[0].narration = "This opening sentence clearly has far more than six spoken words right now. Mars is dusty."
    with pytest.raises(editorial.DraftValidationError, match="6 words or fewer"):
        editorial.validate_draft(draft, sample.SOURCES, sample.TOPIC)

    draft = editorial.GeneratedDraft.model_validate(sample.SCRIPT)
    draft.titles = [
        "But its star blasts UV radiation hundreds of times stronger than Earth's sun today",
        "Mars Blue Sunset",
    ]
    editorial.improve_titles(draft, sample.TOPIC)
    assert len(draft.titles) >= 3
    assert all(len(title) <= 60 for title in draft.titles)
    assert not any("UV radiation" in title for title in draft.titles)


def test_scene_search_retains_topic_anchor_in_short_fallbacks():
    from app.services.media_search import SceneMediaSearch

    scene = {
        "search_query": "A NASA 3D model of Proxima b with its star",
        "visual": "A NASA 3D model of Proxima b with its star",
        "narration": "Proxima b orbits a red dwarf star.",
    }
    search = SceneMediaSearch(scene, "Proxima Centauri b", "Scientific discoveries")
    assert all("proxima" in q.split() for q in search.queries)
    assert "nasa model" not in search.queries


def test_vision_prompt_includes_topic_and_chart_rules(tmp_path, monkeypatch):
    from PIL import Image

    picture = tmp_path / "frame.jpg"
    Image.new("RGB", (64, 32), "white").save(picture)
    monkeypatch.setattr(vision, "_resolve_model", lambda: "fake-vl")
    captured = {}

    def fake_post(url, **kwargs):
        captured["prompt"] = kwargs["json"]["messages"][0]["content"]
        return httpx.Response(
            200,
            json={"message": {"content": '{"match": false, "reason": "Multi-panel chart"}'}},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(vision.httpx, "post", fake_post)
    verdict = vision.verify(
        {"label": "Orbit", "visual": "Exoplanet orbit", "narration": "Proxima b orbits closely."},
        picture,
        "photo",
        0,
        topic="Proxima Centauri b",
    )
    assert verdict["status"] == "mismatch"
    assert "Project topic: Proxima Centauri b" in captured["prompt"]
    assert "inset boxes" in captured["prompt"]


def test_engagement_review_thresholds_and_publish_gate(workspace):
    slow_timeline = [
        {"start": 0.0, "end": 5.5, "label": "Too slow opening", "narration": "This opening line definitely takes way too long to finish speaking. Second part."},
        {"start": 5.5, "end": 12.0, "label": "Scene 2", "narration": "Second scene continues."},
        {"start": 12.0, "end": 18.0, "label": "Scene 3", "narration": "Third scene continues."},
        {"start": 18.0, "end": 26.0, "label": "Scene 4", "narration": "Fourth scene ends."},
    ]
    cues = [(0.0, 2.9, "This opening line definitely takes"), (2.9, 5.5, "way too long to finish")]
    review = media.engagement_review(slow_timeline, cues)
    assert review["engagement_passed"] is False
    assert review["engagement_score"] < 100
    assert len(review["warnings"]) >= 3

    with Session(workspace) as db:
        settings = db.get(store.Settings, 1)
        settings.data = {**settings.data, "mode": "review"}
        db.get(store.Channel, 1).external_id = "ch-1"
        project = Project(
            channel_id=1,
            title="Slow Short",
            category=sample.CATEGORY,
            stage="Ready",
            version=1,
            approved=True,
            data={"voice_provider": "kokoro"},
        )
        db.add(project)
        db.flush()
        db.add(store.Report(project_id=project.id, score=90, passed=True, data={"engagement_review": review}))
        db.commit()
        with pytest.raises(media.ProductionError, match="engagement review"):
            youtube.ensure_publishable(db, project, None, authorized=True)
