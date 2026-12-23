import json
import re
import shutil

from sqlalchemy import delete, select

from app.config import env
from app.db import (
    Asset,
    Candidate,
    Claim,
    Experiment,
    License,
    Project,
    Reference,
    Render,
    Report,
    Research,
    Scene,
    Script,
    Trend,
    Voiceover,
    latest,
    log,
    stamp,
    storage_path,
)
from . import editorial, media_quality, sample
from .discovery import gather_evidence, related_title, similarity, youtube_search
from .media import (
    ProductionError, clean_render_intermediates, compose, engagement_review, quality, rights_ok, sha,
)
from .provider_io import RetryLater
from .storage_files import atomic_json, fingerprint, read_json
from .visual_history import VERSION as PICTURE_FINGERPRINT_VERSION, VisualHistory


def stage(db, project, name):
    project.stage = name
    log(db, name, project.id)
    db.commit()


def records(db, model, project_id):
    return list(
        db.scalars(
            select(model).where(model.project_id == project_id).order_by(model.id)
        )
    )


def set_scenes(db, project, scenes):
    db.execute(delete(Scene).where(Scene.project_id == project.id))
    for index, scene in enumerate(scenes):
        db.add(Scene(project_id=project.id, position=index, data=scene))


def storage_used():
    used = 0
    for path in env.storage.rglob("*"):
        try:
            if path.is_file():
                used += path.stat().st_size
        except FileNotFoundError:
            continue
    return used


def check_space(prefs, additional=0):
    free = shutil.disk_usage(env.storage).free
    used = storage_used()
    if (
        free < 400 * 1024**2 + additional
        or used + additional > prefs.storage_gb * 1024**3
    ):
        raise ProductionError("Storage limit reached or insufficient free disk space")


def load_assets(db, scenes, music_id):
    asset_ids = {s.get("asset_id") for s in scenes if s.get("asset_id")}
    if music_id:
        asset_ids.add(music_id)
    assets = {}
    for asset_id in asset_ids:
        asset = db.get(Asset, asset_id)
        license_row = db.scalar(select(License).where(License.asset_id == asset_id))
        if not asset or not license_row:
            raise ProductionError(
                "A selected media asset has no verified rights record"
            )
        manifest = {**asset.view(), **license_row.data}
        path = storage_path(manifest["path"])
        if not rights_ok(manifest) or not path.is_file() or sha(path) != asset.checksum:
            raise ProductionError("A source asset failed the rights or checksum check")
        if any(scene.get("asset_id") == asset_id for scene in scenes) and manifest[
            "kind"
        ] not in {"image", "video"}:
            raise ProductionError("Select an image or video for each visual scene")
        asset_shot_type = editorial.resolve_shot_type(None, manifest["kind"])
        for number, scene in enumerate(scenes, 1):
            if scene.get("asset_id") == asset_id and scene.get("shot_type") not in (None, asset_shot_type):
                raise ProductionError(
                    f"Scene {number} requires a {scene['shot_type']} shot. Choose a matching file or clear the scene asset."
                )
        if asset_id == music_id and manifest["kind"] != "audio":
            raise ProductionError("Select a licensed audio asset for background music")
        assets[asset_id] = manifest
    return assets


def check_scene_media(scenes, assets, quality_cache=None):
    quality_cache = {} if quality_cache is None else quality_cache
    failures = []
    for index, scene in enumerate(scenes, 1):
        asset = assets.get(scene.get("asset_id"))
        if asset is None:
            continue
        verdict = media_quality.for_scene(asset, scene, quality_cache)
        scene["media_quality"] = verdict
        if verdict["status"] != "pass":
            failures.append(
                f"Scene {index} ({asset['name']}) failed media quality. {verdict['reason']}."
            )
    return failures


def check_scene_visuals(scenes, assets, history):
    visuals, failures = [], []
    for number, scene in enumerate(scenes, 1):
        asset = assets.get(scene.get("asset_id"))
        if not asset or (scene.get("media_quality") or {}).get("status") != "pass":
            continue
        try:
            signature = history.for_asset(asset, scene)
        except (ProductionError, OSError, KeyError, ValueError) as error:
            failures.append(f"Scene {number} ({asset['name']}) could not be checked for reused visuals. {error}.")
            continue
        signature.scene = number
        if previous := history.match(signature):
            failures.append(f"Scene {number} ({asset['name']}) repeats a visual. {previous.reason()}.")
        visuals.append(signature.record())
    return visuals, failures


def metadata(project, draft, sources, assets, visual_scenes=None):
    hashtags = list(
        dict.fromkeys("#" + re.sub(r"[^A-Za-z0-9]", "", s)[:35] for s in draft.hashtags)
    )
    links = "\n".join(f"{s['title']} — {s['url']}" for s in sources)
    attribution = "\n".join(
        f"{s['attribution']} — {s['source_url']} ({s['license']})"
        for s in assets
        if s.get("attribution")
    )
    override = project.data.get("metadata_edit", {})
    body = "\n\n".join(
        s
        for s in [
            override.get("description") or draft.description,
            " ".join(h for h in hashtags if len(h) > 1),
            "Sources\n" + links if links else "",
            attribution,
        ]
        if s
    )
    return {
        "title": override.get("title") or draft.titles[0],
        "alternatives": draft.titles,
        "description": body,
        "categoryId": "27",
        "defaultLanguage": env.target_language,
        "madeForKids": project.data.get("madeForKids", False),
        "containsSyntheticMedia": project.data.get("synthetic", False),
        "tags": [tag[1:] for tag in hashtags],
        "topic": project.data["topic"],
        "hook": draft.hook_type,
        "visual_plan": [
            {
                "scene": index + 1,
                "direction": scene.get("visual"),
                "shot_type": scene.get("shot_type"),
                "shot_intent": scene.get("shot_intent"),
                "search_query": scene.get("search_query"),
                "search_result": scene.get("asset_search"),
                "media_check": scene.get("media_check"),
                "media_quality": scene.get("media_quality"),
                "source": scene.get("visual_source_url"),
                "video_references": scene.get("video_references", []),
            }
            for index, scene in enumerate(visual_scenes or [])
        ],
    }


def references(db, topic, prefs):
    if not env.youtube_api_key.get_secret_value():
        return []
    result = {}
    for query in (topic, f"{topic} explained"):
        try:
            for row in youtube_search(db, query, prefs, recent=True):
                result[row.external_id] = vars(row)
        except ProductionError as error:
            log(db, str(error), severity="warning")
    return sorted(
        result.values(), key=lambda row: similarity(row["title"], topic), reverse=True
    )[:12]


def scene_video_references(db, prefs, scenes):
    """Return clickable YouTube research references; never treat them as reusable media."""
    if not env.youtube_api_key.get_secret_value():
        return []
    found = []
    for index, scene in enumerate(scenes):
        query = str(scene.get("search_query") or "").strip()
        if not query:
            query = " ".join(
                re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", scene.get("narration", ""))[:12]
            )
        if not query:
            continue
        try:
            rows = youtube_search(db, query, prefs, recent=False)
        except ProductionError as error:
            log(db, f"Scene {index + 1} YouTube references unavailable: {error}", severity="warning")
            break
        selected = sorted(rows, key=lambda row: similarity(row.title, query), reverse=True)[:3]
        scene["video_references"] = [
            {"title": row.title, "url": row.url, "license": row.engagement.get("license")}
            for row in selected
        ]
        found.extend(
            {
                **vars(row),
                "publisher": f"YouTube reference · Scene {index + 1}",
                "scene": index + 1,
                "search_query": query,
                "use": "reference only; media rights must be cleared separately",
            }
            for row in selected
        )
    return found


def bundled_sample_claims(draft):
    """True when a sample still carries the bundled, already reviewed claims.

    The bundled sources and claims were checked when the sample was written.
    A narration edit changes words, not the claim list, so it must not send the
    sample back through a single local judge call that can fail at random.
    """
    bundled = editorial.Draft.model_validate(sample.SCRIPT)
    return [claim.model_dump() for claim in draft.claims] == [
        claim.model_dump() for claim in bundled.claims
    ]


def prepare_render(db, project, prefs, *, regenerate=False):
    is_sample = project.data.get("sample", False)
    current = latest(db, Script, project.id)
    stage(db, project, "Researching")
    if is_sample:
        sources, refs = sample.SOURCES, []
    elif current and not regenerate:
        sources = [row.data for row in records(db, Research, project.id)]
        refs = [row.data for row in records(db, Reference, project.id)]
    else:
        candidate = db.get(Candidate, project.candidate_id)
        trend = db.get(Trend, candidate.trend_id)
        nearby = db.scalars(
            select(Trend)
            .where(Trend.category == trend.category, Trend.id != trend.id)
            .order_by(Trend.id.desc())
            .limit(120)
        )
        signals = [*trend.data.get("signals", [])]
        for other in nearby:
            if (
                related_title(trend.title, other.title)
                or similarity(trend.title, other.title) >= 0.43
            ):
                signals.extend(other.data.get("signals", [])[:2])
        signals = list({signal["url"]: signal for signal in signals}.values())
        sources = gather_evidence(trend.title, signals)
        refs = references(db, trend.title, prefs)
    if not is_sample:
        supplied = project.data.get("supplemental_sources", [])
        # Existing claim indices refer to the persisted research order.
        combined = (
            [*sources, *supplied]
            if current and not regenerate
            else [*supplied, *sources]
        )
        sources = list({row["url"]: row for row in combined}.values())[:7]
    for model, rows in ((Research, sources), (Reference, refs)):
        db.execute(delete(model).where(model.project_id == project.id))
        db.add_all(model(project_id=project.id, data=row) for row in rows)
    db.commit()
    stage(db, project, "Scripting")
    if is_sample and (not current or regenerate):
        draft = editorial.Draft.model_validate(sample.SCRIPT)
        project.data = {**project.data, "synthetic": True}
    elif current and not regenerate:
        draft = editorial.Draft.model_validate(current.data)
        stored = sorted(records(db, Scene, project.id), key=lambda row: row.position)
        if stored:
            draft.scenes = [
                editorial.SceneInput.model_validate(
                    {
                        key: row.data[key]
                        for key in editorial.SceneInput.model_fields
                        if key in row.data
                    }
                )
                for row in stored
            ]
    else:
        try:
            draft = editorial.generate(
                db,
                prefs,
                project.data["topic"],
                sources,
                refs,
                editorial.hook_for(project.id),
            )
        except editorial.DraftValidationError as error:
            # Keep the rejected text available for a local revision, with its evidence already saved.
            if not current:
                db.add(Script(project_id=project.id, data=error.draft.model_dump()))
                set_scenes(
                    db, project, [scene.model_dump() for scene in error.draft.scenes]
                )
                db.commit()
            raise
    narration = editorial.validate_draft(draft, sources, project.data["topic"])
    sample_baseline = is_sample and bundled_sample_claims(draft)
    if project.data.get("metadata_edit"):
        draft.titles[0] = project.data["metadata_edit"]["title"]
        draft.description = (
            project.data["metadata_edit"].get("description") or draft.description
        )
        sample_baseline = (
            sample_baseline
            and draft.titles[0] == sample.SCRIPT["titles"][0]
            and draft.description == sample.SCRIPT["description"]
        )
    prior_editorial_pass = bool(
        current
        and not regenerate
        and project.version > 0
        and project.data.get("narration") == narration
        and db.scalar(
            select(Report.id)
            .where(Report.project_id == project.id, Report.passed.is_(True))
            .limit(1)
        )
    )
    verdict = (
        editorial.Verification(
            suitable=True,
            original=True,
            title_accurate=True,
            fully_supported=True,
            hook_relevant=True,
            coherent=True,
            unsupported_claims=[],
            contradictions=[],
        )
        if sample_baseline or prior_editorial_pass
        else editorial.verify(db, prefs, project.data["topic"], draft, sources)
    )
    if (
        not editorial.editorial_passes(verdict)
        and not is_sample
        and (not current or regenerate)
        and not project.data.get("metadata_edit")
    ):
        try:
            revised = editorial.generate(
                db,
                prefs,
                project.data["topic"],
                sources,
                refs,
                draft.hook_type,
                feedback=verdict.model_dump(),
            )
            revised_narration = editorial.validate_draft(
                revised, sources, project.data["topic"]
            )
            revised_verdict = editorial.verify(
                db, prefs, project.data["topic"], revised, sources
            )
            draft, narration, verdict = revised, revised_narration, revised_verdict
        except ProductionError as error:
            log(db, f"Editorial correction unavailable: {error}", project.id, "warning")
    editor = dict(verdict.model_dump())
    failure = not editorial.editorial_passes(verdict)
    for scene in draft.scenes:
        if scene.shot_type is None:
            asset = db.get(Asset, scene.asset_id) if scene.asset_id else None
            scene.shot_type = editorial.resolve_shot_type(None, asset.data.get("kind") if asset else None)
    draft_scenes = [s.model_dump() for s in draft.scenes]
    scene_refs = scene_video_references(db, prefs, draft_scenes)
    if scene_refs:
        db.execute(delete(Reference).where(Reference.project_id == project.id))
        unique_refs = {row["url"]: row for row in [*refs, *scene_refs]}
        db.add_all(
            Reference(project_id=project.id, data=row)
            for row in unique_refs.values()
        )
    db.add(Script(project_id=project.id, data=draft.model_dump()))
    set_scenes(db, project, draft_scenes)
    db.execute(delete(Claim).where(Claim.project_id == project.id))
    for claim in draft.claims:
        db.add(
            Claim(
                project_id=project.id,
                data={
                    "claim": claim.text,
                    "sources": [sources[i]["url"] for i in claim.sources],
                    "published": [sources[i].get("published") for i in claim.sources],
                    "confidence": "unverified"
                    if failure
                    else "editor-reviewed sample"
                    if sample_baseline
                    else "model corroborated",
                    "status": "rejected" if failure else "supported",
                    "contradictions": verdict.contradictions,
                },
            )
        )
    db.commit()
    if failure:
        db.add(
            Report(
                project_id=project.id,
                passed=False,
                score=0,
                data={
                    "checks": editor,
                    "failures": [*verdict.unsupported_claims, *verdict.contradictions],
                    "warnings": [],
                },
            )
        )
        db.commit()
        raise ProductionError(
            "Editorial verification failed. See the project's quality report."
        )
    return draft, sources, narration, sample_baseline, draft_scenes


def render_input_key(db, project, prefs, regenerate, request_id):
    script = latest(db, Script, project.id)
    # The saved script and applied scene fields change on an edit. Scheduling,
    # publishing toggles and autosaved drafts are outside the render inputs.
    scenes = sorted(records(db, Scene, project.id), key=lambda row: row.position)
    return fingerprint(
        {
            "format": 2,
            "version": project.version,
            "category": project.category,
            "script": script.id if script else None,
            "scenes": [
                {
                    key: row.data[key]
                    for key in editorial.SceneInput.model_fields
                    if key in row.data
                }
                for row in scenes
            ],
            "project": {
                key: project.data.get(key)
                for key in (
                    "topic",
                    "sample",
                    "metadata_edit",
                    "supplemental_sources",
                    "music_id",
                    "madeForKids",
                    "synthetic",
                )
            },
            "prefs": prefs.model_dump(
                mode="json",
                include={
                    "model",
                    "model_provider",
                    "voice",
                    "voice_provider",
                    "speed",
                    "pronunciations",
                    "style",
                    "caption_font",
                    "caption_size",
                    "caption_box",
                    "caption_highlight",
                    "hook_overlay",
                    "scene_transitions",
                    "default_music_id",
                    "media_providers",
                    "media_archives",
                },
            ),
            "regenerate": regenerate,
            "regeneration_request": request_id if regenerate else None,
        }
    )


def default_audio_assets(db, project, prefs):
    """Resolve explicit or default licensed background music and optional SFX."""
    music_id = project.data.get("music_id") or getattr(prefs, "default_music_id", None)
    sfx_id = project.data.get("sfx_id")
    if music_id and sfx_id:
        return music_id, sfx_id
    rows = db.execute(
        select(Asset, License)
        .join(License, License.asset_id == Asset.id)
        .where(Asset.approved.is_(True))
        .order_by(Asset.id.desc())
    ).all()
    for asset, license_row in rows:
        if asset.data.get("kind") != "audio":
            continue
        manifest = {**asset.view(), **license_row.data}
        path = storage_path(manifest["path"])
        if not rights_ok(manifest) or not path.is_file() or sha(path) != asset.checksum:
            continue
        name = str(asset.data.get("name", "")).casefold()
        is_sfx = any(tag in name for tag in ("sfx", "whoosh", "riser", "chime", "transition"))
        if is_sfx and not sfx_id:
            sfx_id = asset.id
        elif not is_sfx and not music_id:
            music_id = asset.id
        if music_id and sfx_id:
            break
    return music_id, sfx_id


def render_project(db, project, prefs, *, regenerate=False, request_id=None):
    check_space(prefs, 120 * 1024**2)
    is_sample = project.data.get("sample", False)
    version = project.version + 1
    final_directory = storage_path("rendered", str(project.id), str(version))
    directory = final_directory.with_name(f"{version}.working")
    # A crash between the directory rename and database commit can leave a
    # sealed render at the next version. Move it back into the resumable workspace.
    if final_directory.is_dir() and not directory.exists():
        final_directory.replace(directory)
    plan_path = directory / ".render-plan.json"
    plan = read_json(plan_path)
    identity = render_input_key(db, project, prefs, regenerate, request_id)
    if isinstance(plan, dict) and plan.get("identity") == identity:
        draft = editorial.Draft.model_validate(plan["draft"])
        sources = plan["sources"]
        narration = plan["narration"]
        sample_baseline = plan["sample_baseline"]
        draft_scenes = plan["scenes"]
        log(db, "Resuming saved render work", project.id, version=version)
    else:
        if directory.is_dir():
            shutil.rmtree(directory)
        draft, sources, narration, sample_baseline, draft_scenes = prepare_render(
            db, project, prefs, regenerate=regenerate
        )
        plan = {
            "identity": render_input_key(db, project, prefs, regenerate, request_id),
            "draft": draft.model_dump(),
            "sources": sources,
            "narration": narration,
            "sample_baseline": sample_baseline,
            "scenes": draft_scenes,
            "rejected": {},
        }
        atomic_json(plan_path, plan)

    def save_plan():
        atomic_json(plan_path, plan)

    visual_history = VisualHistory(db, project.id)
    # Reuse only automatic selections whose licensed file still verifies.
    for index, scene in enumerate(draft_scenes):
        if not scene.get("asset_id") or not scene.get("asset_search"):
            continue
        try:
            restored = load_assets(db, [scene], None)[scene["asset_id"]]
            if previous := visual_history.match(visual_history.for_asset(restored, scene)):
                raise ProductionError(previous.reason())
        except (ProductionError, OSError, KeyError, ValueError):
            draft_scenes[index] = draft.scenes[index].model_dump()
            plan["rejected"].pop(str(index), None)
    save_plan()
    stage(db, project, "Acquiring Media")
    # Old renders may have persisted synthetic illustration assets. They are
    # not valid scene media for the photo/video production path.
    for scene in draft_scenes:
        asset_id = scene.get("asset_id")
        if not asset_id:
            continue
        license_row = db.scalar(select(License).where(License.asset_id == asset_id))
        asset = db.get(Asset, asset_id)
        if (license_row and license_row.data.get("acquisition") == "generated") or (
            asset and asset.data.get("illustration_label")
        ):
            scene.pop("asset_id", None)
    from .acquisition import acquire_scene_media

    quality_cache = {}
    try:
        acquire_scene_media(
            db,
            prefs,
            project.data["topic"],
            draft_scenes,
            category=project.category,
            quality_cache=quality_cache,
            rejected_candidates=plan["rejected"],
            checkpoint=save_plan,
            visual_history=visual_history,
        )
    except RetryLater:
        save_plan()
        raise
    except (OSError, ValueError, ProductionError) as error:
        log(
            db,
            f"Scene media acquisition failed: {error}",
            project_id=project.id,
            severity="warning",
        )
    music_id, sfx_id = default_audio_assets(db, project, prefs)
    assets = load_assets(db, draft_scenes, music_id)
    if sfx_id and sfx_id not in assets:
        assets.update(load_assets(db, [], sfx_id))
    stage(db, project, "Checking Media Quality")
    failures = check_scene_media(draft_scenes, assets, quality_cache)
    visuals, duplicate_failures = check_scene_visuals(draft_scenes, assets, visual_history)
    save_plan()
    for index, scene in enumerate(draft_scenes, 1):
        if not scene.get("asset_id"):
            search = scene.get("asset_search", {})
            details = ". ".join(search.get("reasons", [])[:2]) or search.get(
                "status", "No results"
            )
            failures.append(
                f"Scene {index} needs an eligible licensed {scene['shot_type']}. {details}."
            )
    if failures or duplicate_failures:
        db.add(
            Report(
                project_id=project.id,
                passed=False,
                score=0,
                data={
                    "checks": {
                        "Scene media quality": not failures,
                        **({"Distinct scene visuals": False} if duplicate_failures else {}),
                    },
                    "failures": [*failures, *duplicate_failures],
                    "warnings": [],
                },
            )
        )
        db.commit()
        raise ProductionError("Rendering stopped. " + " ".join([*failures, *duplicate_failures]))
    stage(db, project, "Generating Voice")
    render = Render(
        project_id=project.id,
        data={"state": "running", "version": version, "request_id": request_id},
    )
    db.add(render)
    db.commit()
    try:
        stage(db, project, "Editing")
        timeline, cues = compose(
            draft_scenes,
            directory,
            prefs,
            project.category,
            assets,
            assets.get(music_id),
            topic=project.data["topic"],
            resume=True,
            sfx=assets.get(sfx_id),
        )
        stage(db, project, "Quality Review")
        video = directory / "short.mp4"
        duration, checks, fingerprint = quality(video, timeline, cues)
        digest = sha(video)
        earlier = db.scalars(
            select(Project).where(Project.id != project.id, Project.version > 0)
        ).all()
        checks.update(
            {
                "Media rights and attribution": True,
                "Editorial verification": True,
                "Original narration": not any(
                    similarity(narration, p.data.get("narration", "")) >= 0.68
                    for p in earlier
                ),
                "Unique file": not any(p.data.get("sha256") == digest for p in earlier),
                "Unique topic": not any(
                    not p.data.get("sample")
                    and not is_sample
                    and related_title(project.data["topic"], p.data.get("topic", ""))
                    for p in earlier
                ),
            }
        )
        statuses = [
            scene.get("media_check", {}).get("status") for scene in draft_scenes
        ]
        checks["Scene media matches narration"] = all(
            status in {"match", "unavailable", "error", "operator-override"}
            for status in statuses
        )
        checks["Scene media quality"] = all(
            (scene.get("media_quality") or {}).get("status") == "pass"
            for scene in draft_scenes
        )
        checks["Distinct scene visuals"] = True
        warnings = []
        if visual_history.unavailable:
            warnings.append(f"{visual_history.unavailable} earlier scene visuals were unavailable for comparison")
        if any(status in {"unavailable", "error"} for status in statuses):
            warnings.append(
                "Some scene media was not checked by a vision model. Install one and set OLLAMA_VISION_MODEL to enable the check."
            )
        if "operator-override" in statuses:
            warnings.append(
                "An operator-chosen scene asset did not match the scene brief. Review it in the editor."
            )
        for previous in earlier:
            previous_fp = previous.data.get("perceptual_hash")
            if (
                previous_fp
                and (int(previous_fp, 16) ^ int(fingerprint, 16)).bit_count() <= 3
            ):
                warnings.append(
                    "Opening frame is visually similar to a previous project"
                )
                break
        asset_ids = {int(a["id"]) for a in assets.values()}
        if asset_ids and any(
            asset_ids & set(p.data.get("source_asset_ids", [])) for p in earlier
        ):
            warnings.append("Some licensed footage has been used previously")
        if not sample_baseline:
            warnings.append("Editorial evidence was assessed by a model")
        if prefs.voice_provider == "say":
            warnings.append(
                "macOS system voice is restricted to local previews in this application"
            )
        meta = metadata(project, draft, sources, list(assets.values()), draft_scenes)
        manifests = [dict(asset, path=None) for asset in assets.values()]
        manifests.append(
            {
                "kind": "voice",
                "provider": prefs.voice_provider,
                "voice": prefs.voice,
                "license": "Apache-2.0"
                if prefs.voice_provider == "kokoro"
                else "Local preview only",
                "source_url": "https://huggingface.co/hexgrad/Kokoro-82M"
                if prefs.voice_provider == "kokoro"
                else "https://www.apple.com/legal/sla/",
                "checksum": sha(directory / "narration.wav"),
            }
        )
        review = engagement_review(timeline, cues)
        checks["Engagement pacing"] = review["engagement_passed"]
        fails = [key for key, passed in checks.items() if not passed]
        technical_score = round(100 * (len(checks) - len(fails)) / len(checks))
        engagement_score = review["engagement_score"]
        score = (
            technical_score
            if not review["warnings"]
            else min(technical_score, engagement_score, 95)
        )
        passed = not fails and score >= prefs.quality and review["engagement_passed"]
        report = {
            "checks": checks,
            "engagement_review": review,
            "technical_score": technical_score,
            "engagement_score": engagement_score,
            "score": score,
            "passed": passed,
            "warnings": warnings,
            "failures": fails,
            "fixes": [f"Review and re-render: {failure}" for failure in fails],
        }
        for name, payload in (
            ("timeline", timeline),
            ("metadata", meta),
            ("rights", manifests),
            ("quality", report),
            ("sources", sources),
        ):
            (directory / f"{name}.json").write_text(
                json.dumps(payload, indent=2, ensure_ascii=False)
            )
        if final_directory.exists():
            shutil.rmtree(final_directory)
        directory.replace(final_directory)
        db.add(Report(project_id=project.id, score=score, passed=passed, data=report))
        db.add(
            Voiceover(
                project_id=project.id,
                data={
                    "checksum": manifests[-1]["checksum"],
                    "voice": prefs.voice,
                    "provider": prefs.voice_provider,
                    "duration": timeline[-1]["end"],
                },
            )
        )
        set_scenes(db, project, timeline)
        render.data = {
            **render.data,
            "state": "completed",
            "picture_fingerprint_version": PICTURE_FINGERPRINT_VERSION,
            "visuals": visuals,
        }
        project.title = meta["title"]
        project.version = version
        project.approved = False
        project.data = {
            **project.data,
            "metadata": meta,
            "duration": duration,
            "narration": narration,
            "sha256": digest,
            "perceptual_hash": fingerprint,
            "source_asset_ids": sorted(asset_ids),
            "voice": prefs.voice,
            "voice_provider": prefs.voice_provider,
            "style": prefs.style,
            "quality": score,
            "engagement_score": engagement_score,
            "rights_status": "Verified visuals",
            "rendered_at": stamp(),
        }
        if not is_sample and not latest(db, Experiment, project.id):
            db.add(
                Experiment(
                    project_id=project.id,
                    data={
                        "hook": draft.hook_type,
                        "exploration": project.id % 5 == 0,
                        "style": prefs.style,
                    },
                )
            )
        stage(db, project, "Ready" if passed else "Rejected")
    except Exception:
        db.rollback()
        if project.version < version:
            render.data = {**render.data, "state": "failed"}
            db.commit()
        raise
    try:
        clean_render_intermediates(final_directory)
    except OSError as error:
        log(
            db,
            f"Could not remove completed render scratch files: {error}",
            project.id,
            "warning",
        )
        db.commit()
