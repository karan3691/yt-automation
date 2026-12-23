import re

from app.db import storage_path

from .media import ProductionError, compose
from .pipeline import check_scene_media, check_space, load_assets


def variant_scenes(opening, alternative):
    original = opening["narration"].strip()
    _, *context = re.split(r"(?<=[.!?])\s+", original, maxsplit=1)
    replacement = alternative.strip()
    if not replacement.endswith((".", "!", "?")):
        replacement += "."
    return opening, {
        **opening,
        "narration": " ".join([replacement, *context]),
        "caption": None,
    }


def render_comparison(db, job, project, prefs):
    check_space(prefs, 100 * 1024**2)
    variants = variant_scenes(job.data["opening"], job.data["alternative"])
    assets = load_assets(db, variants, None)
    failures = check_scene_media([variants[0]], assets)
    if failures:
        raise ProductionError(failures[0])
    voice = job.data.get("voice")
    if voice:
        prefs = prefs.model_copy(update={"voice": voice, "voice_provider": "kokoro"})
    directory = storage_path("hook-previews", str(project.id), str(job.id))
    results = []
    for name, scene in zip(("a", "b"), variants):
        timeline, _ = compose(
            [scene],
            directory / name,
            prefs,
            project.category,
            assets,
            topic=project.data["topic"],
            preview=True,
        )
        duration = timeline[0]["end"]
        if duration > 18:
            raise ProductionError("Each opening preview must be at most 18 seconds")
        results.append(
            {
                "name": name.upper(),
                "duration": round(duration, 2),
                "url": f"/api/projects/{project.id}/hook-comparisons/{job.id}/{name}",
            }
        )
    return results
