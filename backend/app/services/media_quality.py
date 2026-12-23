"""Check the decoded visual media before it can be used in a scene."""

import math
import re
import tempfile
from pathlib import Path

from PIL import Image, ImageFilter, ImageStat

from app.db import storage_path

from .media import ProductionError, ffmpeg, probe, scene_video_range

MIN_SHORT_SIDE = 480
MIN_LONG_SIDE = 1080
MAX_ASPECT_RATIO = 4.0
MIN_BRIGHTNESS = 26
MAX_BRIGHTNESS = 232
MIN_CONTRAST = 6.0
MIN_SHARPNESS = 8.0
BLACK_FRAME = 14.0
BAR_LEVEL = 12
BAR_FLAT = 6.0
LAPLACIAN = ImageFilter.Kernel(
    (3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), scale=1, offset=128
)


def _frame_metrics(picture):
    if picture.has_transparency_data:
        rgba = picture.convert("RGBA")
        gray = Image.new("RGB", rgba.size)
        gray.paste(rgba, mask=rgba.getchannel("A"))
        gray = gray.convert("L")
    else:
        gray = picture.convert("L")
    width, height = gray.size
    side = min(width, height, 640)
    # Inspect the center and four off-center regions at the encoded resolution.
    sharpness = 0.0
    for x, y in ((0.5, 0.5), (0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75)):
        left, top = round((width - side) * x), round((height - side) * y)
        if side >= 3:
            detail = gray.crop((left, top, left + side, top + side)).filter(LAPLACIAN)
            # Pillow leaves the outermost pixels of a filtered image unchanged.
            sharpness = max(
                sharpness,
                ImageStat.Stat(detail.crop((1, 1, side - 1, side - 1))).var[0],
            )
    gray.thumbnail((320, 320))
    stats = ImageStat.Stat(gray)
    return stats.mean[0], stats.stddev[0], sharpness, _bars(gray)


def _bars(gray):
    """Require opposing flat black bands with a visible inner edge."""

    def has_band(image):
        wide, high = image.size
        profile = image.resize((1, high), Image.Resampling.BOX).get_flattened_data()
        limit = high // 2
        edge = next((i for i in range(limit) if profile[i] > BAR_LEVEL), limit)
        if not max(2, math.ceil(high * 0.02)) <= edge < limit:
            return False
        band = ImageStat.Stat(image.crop((0, 0, wide, edge)))
        inner = ImageStat.Stat(image.crop((0, edge, wide, edge + max(2, high // 50))))
        return band.stddev[0] <= BAR_FLAT and inner.mean[0] >= BAR_LEVEL + 10

    bars = []
    if has_band(gray) and has_band(gray.transpose(Image.Transpose.FLIP_TOP_BOTTOM)):
        bars.extend(("top", "bottom"))
    rotated = gray.transpose(Image.Transpose.ROTATE_90)
    if has_band(rotated) and has_band(
        rotated.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    ):
        bars.extend(("left", "right"))
    return bars


def _video_metrics(path, start, length):
    # Decode the full trim for temporal defects, keeping the detection filters small.
    # The trim filter bounds the detector input before FFmpeg's output processing.
    freeze_seconds = min(1.0, length / 2)
    progress, analysis = ffmpeg(
        "-loglevel",
        "info",
        "-nostats",
        "-progress",
        "pipe:1",
        "-xerror",
        "-ss",
        f"{start:.6f}",
        "-t",
        f"{length:.6f}",
        "-i",
        str(path),
        "-map",
        "0:V:0",
        "-vf",
        (
            f"trim=duration={length:.6f},scale=320:320:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"blackdetect=d=0:pix_th=0.065:pic_th=0.98,freezedetect=n=0.001:d={freeze_seconds:.6f}"
        ),
        "-fps_mode",
        "passthrough",
        "-an",
        "-sn",
        "-dn",
        "-f",
        "null",
        "-",
    )
    frames = re.findall(r"^frame=\s*(\d+)", progress, re.MULTILINE)
    if not frames or int(frames[-1]) == 0:
        raise ProductionError("No video frames could be read in the scene trim")
    black = "black_start:" in analysis
    frozen = int(frames[-1]) == 1 or "lavfi.freezedetect.freeze_start:" in analysis

    metrics = []
    with tempfile.TemporaryDirectory() as folder:
        frame = Path(folder) / "frame.png"
        # Keep a frame near the start and sample across the rest for spatial defects.
        for fraction in (0, 0.4, 0.75):
            frame.unlink(missing_ok=True)
            ffmpeg(
                "-loglevel",
                "error",
                "-xerror",
                "-ss",
                f"{start + length * fraction:.6f}",
                "-i",
                str(path),
                "-map",
                "0:V:0",
                "-frames:v",
                "1",
                "-threads",
                "1",
                str(frame),
                timeout=60,
            )
            if not frame.is_file():
                raise ProductionError(
                    "Could not read a frame at the requested position"
                )
            with Image.open(frame) as picture:
                metrics.append(_frame_metrics(picture))
    return metrics, black, frozen


def inspect(path, kind, duration=0, *, start=0, end=None):
    """Return measurements and an explicit pass, fail, or read error."""
    path = Path(path)
    checks = {}
    result = {"status": "pass", "kind": kind, "checks": checks, "reason": ""}
    failures = []
    try:
        info = probe(path)
        stream = next(
            row
            for row in info["streams"]
            if row.get("codec_type") == "video"
            and not row.get("disposition", {}).get("attached_pic")
        )
        width, height = int(stream["width"]), int(stream["height"])
        ratio = stream.get("sample_aspect_ratio") or "N/A"
        result.update(width=width, height=height, sample_aspect_ratio=ratio)
        short, long = sorted((width, height))
        checks["native resolution"] = short >= MIN_SHORT_SIDE and long >= MIN_LONG_SIDE
        if not checks["native resolution"]:
            failures.append(
                f"resolution {width}x{height} is too small "
                f"(needs {MIN_SHORT_SIDE}px short side and {MIN_LONG_SIDE}px long side)"
            )
        checks["supported frame shape"] = short > 0 and long / short <= MAX_ASPECT_RATIO
        if not checks["supported frame shape"]:
            failures.append(
                f"frame shape {width}x{height} is outside the supported range"
            )

        checks["no stretch"] = True
        if ratio not in {"N/A", "0:1"}:
            horizontal, vertical = (int(value) for value in ratio.split(":"))
            checks["no stretch"] = horizontal == vertical and horizontal > 0
        if not checks["no stretch"]:
            failures.append(f"pixel aspect ratio {ratio} stretches the picture")

        # A rejected file needs no further decoding.
        if failures:
            return {**result, "status": "fail", "reason": ", ".join(failures)}

        if kind == "video":
            source_duration = next(
                (
                    float(value)
                    for value in (
                        stream.get("duration"),
                        info.get("format", {}).get("duration"),
                        duration,
                    )
                    if value not in (None, "N/A", "", 0)
                ),
                0.0,
            )
            end = float(end if end is not None else duration or source_duration)
            if not (0 <= start < end <= source_duration + 0.05 and math.isfinite(end)):
                raise ProductionError("Scene trim is outside the source video duration")
            result["trim"] = {"start": start, "end": end}
            metrics, black, frozen = _video_metrics(path, start, end - start)
        elif kind == "image":
            with Image.open(path) as picture:
                if getattr(picture, "is_animated", False):
                    raise ProductionError("Import animated images as video")
                metrics = [_frame_metrics(picture)]
            black = frozen = False
        else:
            raise ProductionError("Source is neither a photo nor a video")
    except (
        ProductionError,
        OSError,
        ValueError,
        KeyError,
        StopIteration,
        Image.DecompressionBombError,
    ) as error:
        reason = str(error) or "No usable visual stream found"
        return {
            **result,
            "status": "error",
            "reason": f"Could not check media: {reason}",
        }

    luma, contrast, sharpness, bars_by_frame = zip(*metrics)
    bars = sorted({side for frame in bars_by_frame for side in frame})
    result.update(
        brightness=round(sum(luma) / len(luma), 1),
        brightness_range=[round(min(luma), 1), round(max(luma), 1)],
        contrast=round(min(contrast), 1),
        sharpness=round(min(sharpness), 1),
        bars=bars,
    )
    checks["not black"] = not black and min(luma) >= BLACK_FRAME
    if not checks["not black"]:
        failures.append("black frames")
    checks["brightness"] = min(luma) >= MIN_BRIGHTNESS and max(luma) <= MAX_BRIGHTNESS
    if not checks["brightness"]:
        low, high = result["brightness_range"]
        failures.append(
            f"brightness spans {low:g}–{high:g} (needs {MIN_BRIGHTNESS}–{MAX_BRIGHTNESS})"
        )
    checks["contrast"] = min(contrast) >= MIN_CONTRAST
    if not checks["contrast"]:
        failures.append(f"contrast {result['contrast']} is too flat")
    checks["sharpness"] = min(sharpness) >= MIN_SHARPNESS
    if not checks["sharpness"]:
        failures.append(f"sharpness {result['sharpness']} is too low")
    checks["no letterbox"] = not bars
    if bars:
        failures.append("black bars on " + " and ".join(bars))
    if kind == "video":
        checks["not frozen"] = not frozen
        if frozen:
            failures.append("frozen frames")

    return {
        **result,
        "status": "fail" if failures else "pass",
        "reason": ", ".join(failures),
    }


def for_scene(asset, scene, cache):
    """Reuse a verdict only for the same file and trim within this render."""
    kind = asset["kind"]
    start, end = (0, None)
    if kind == "video":
        try:
            start, end = scene_video_range(scene, asset)
        except ProductionError as error:
            return {"status": "error", "kind": kind, "checks": {}, "reason": str(error)}
    key = (asset["checksum"], kind, start, end)
    if key not in cache:
        cache[key] = inspect(storage_path(asset["path"]), kind, start=start, end=end)
    return cache[key]
