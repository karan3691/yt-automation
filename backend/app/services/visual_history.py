"""Compare scene media with the visuals already used in finished Shorts."""

import math
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from app.db import Asset, Project, Render, storage_path

from .media import ProductionError, ffmpeg, scene_video_range, sha
from .picture_hash import near_picture, picture_fingerprint, unpack_picture
from .storage_files import atomic_json, fingerprint, read_json

VERSION = 1


def video_pictures(path, start, end):
    """Decode representative frames from the section actually used in the scene."""
    frames = []
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "frame.png"
        for fraction in (0.12, 0.5, 0.85):
            output.unlink(missing_ok=True)
            ffmpeg(
                "-loglevel",
                "error",
                "-ss",
                f"{start + (end - start) * fraction:.6f}",
                "-i",
                str(path),
                "-map",
                "0:V:0",
                "-frames:v",
                "1",
                "-vf",
                "scale=384:384:force_original_aspect_ratio=decrease",
                "-threads",
                "1",
                str(output),
                timeout=45,
            )
            if output.is_file():
                with Image.open(output) as image:
                    frames.append(picture_fingerprint(image))
    if not frames:
        raise ProductionError("Could not read a frame for the visual duplicate check")
    return frames


@dataclass
class Visual:
    checksum: str | None
    kind: str
    frames: list
    project: str = ""
    scene: int | None = None

    def __post_init__(self):
        self.pictures = [unpack_picture(frame) for frame in self.frames]

    def record(self):
        return {
            "checksum": self.checksum,
            "kind": self.kind,
            "frames": self.frames,
            "scene": self.scene,
        }

    def resembles(self, other):
        if self.checksum and self.checksum == other.checksum:
            return True
        if self.kind != "video" or other.kind != "video":
            return any(near_picture(first, second) for first in self.pictures for second in other.pictures)
        matches = [
            (i, j)
            for i, first in enumerate(self.pictures)
            for j, second in enumerate(other.pictures)
            if near_picture(first, second)
        ]
        # One similar establishing frame can occur in two unrelated clips.
        return len({i for i, _ in matches}) >= 2 and len({j for _, j in matches}) >= 2

    def reason(self):
        if not self.project:
            return f"Visually matches scene {self.scene} of this Short"
        location = f"scene {self.scene} of " if self.scene else ""
        return f"Visually matches {location}the earlier Short “{self.project}”"


class VisualHistory:
    def __init__(self, db, project_id):
        self.cache = {}
        self.earlier = []
        self.exact = {}
        self.unavailable = 0
        projects = {
            p.id: p
            for p in db.scalars(
                select(Project).where(Project.version > 0, Project.id != project_id)
            )
        }
        if not projects:
            return
        snapshots = set()
        for render in db.execute(
            select(Render.project_id, Render.data).where(
                Render.project_id != project_id,
                Render.data["picture_fingerprint_version"].as_integer() == VERSION,
                Render.data["state"].as_string() == "completed",
            )
        ):
            project = projects.get(render.project_id)
            if not project:
                continue
            snapshots.add((project.id, render.data["version"]))
            self.earlier.extend(
                Visual(project=project.title, **item) for item in render.data["visuals"]
            )
        self.load_legacy(
            db, [p for p in projects.values() if (p.id, p.version) not in snapshots]
        )
        self.exact = {use.checksum: use for use in self.earlier if use.checksum}

    def load_legacy(self, db, projects):
        rendered = {}
        ids = set()
        for project in projects:
            directory = storage_path("rendered", str(project.id), str(project.version))
            timeline = read_json(directory / "timeline.json")
            if not isinstance(timeline, list) or not timeline:
                timeline = [
                    {"asset_id": ident}
                    for ident in project.data.get("source_asset_ids", [])
                ]
            rendered[project.id] = (directory / "short.mp4", timeline)
            ids.update(scene["asset_id"] for scene in timeline if scene.get("asset_id"))
        assets = {}
        id_list = list(ids)
        for offset in range(0, len(id_list), 500):
            assets.update(
                {
                    row.id: row.view()
                    for row in db.scalars(
                        select(Asset).where(
                            Asset.id.in_(id_list[offset : offset + 500])
                        )
                    )
                }
            )
        for project in projects:
            video, timeline = rendered[project.id]
            for position, scene in enumerate(timeline, 1):
                asset = assets.get(scene.get("asset_id"))
                if asset and asset.get("kind") == "audio":
                    continue
                self.add_legacy(project.title, position, video, scene, asset)

    def add_legacy(self, title, position, video, scene, asset):
        frames = []
        kind = asset["kind"] if asset else "rendered"
        if asset:
            try:
                frames = self.for_asset(asset, scene).frames
            except (
                ProductionError,
                OSError,
                ValueError,
                KeyError,
                Image.DecompressionBombError,
            ):
                pass
        if not any(frames) and video.is_file() and "start" in scene and "end" in scene:
            try:
                start, end = float(scene["start"]), float(scene["end"])
                if math.isfinite(end) and 0 <= start < end:
                    stat = video.stat()
                    frames = self.cached(
                        [str(video), stat.st_size, stat.st_mtime_ns, start, end],
                        lambda: video_pictures(video, start, end),
                    )
                    kind = "video"
            except (ProductionError, OSError, ValueError, Image.DecompressionBombError):
                pass
        if not any(frames):
            self.unavailable += 1
        self.earlier.append(
            Visual(asset["checksum"] if asset else None, kind, frames, title, position)
        )

    def cached(self, identity, sample):
        key = fingerprint([VERSION, identity])
        if key not in self.cache:
            path = storage_path("visual_fingerprints", f"{key}.json")
            saved = read_json(path)
            if not isinstance(saved, list):
                saved = sample()
                atomic_json(path, saved)
            self.cache[key] = saved
        return self.cache[key]

    def for_asset(self, asset, scene):
        kind = asset["kind"]
        checksum = asset["checksum"]
        path = storage_path(asset["path"])
        start, end = (
            scene_video_range(scene, asset) if kind == "video" else (None, None)
        )

        def sample():
            if sha(path) != checksum:
                raise ProductionError(
                    "Source checksum changed during the visual duplicate check"
                )
            if kind == "video":
                return video_pictures(path, start, end)
            with Image.open(path) as image:
                return [picture_fingerprint(image)]

        try:
            return Visual(
                checksum, kind, self.cached([checksum, kind, start, end], sample)
            )
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            raise ProductionError(
                f"Could not fingerprint scene media: {error}"
            ) from error

    def match(self, visual, current=()):
        return (
            self.exact.get(visual.checksum)
            or next(
                (previous for previous in self.earlier if visual.resembles(previous)),
                None,
            )
            or next(
                (previous for previous in current if visual.resembles(previous)), None
            )
        )
