import math
import re
import wave
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from app.db import Asset, License, storage_path
from sqlalchemy import select

from .media import ProductionError, encode_with_fallback, ffmpeg, probe, rights_ok, sha


@lru_cache(maxsize=1)
def whisper():
    try:
        from faster_whisper import WhisperModel
    except ImportError as error:
        raise ProductionError(
            "Install the clipping extra to enable transcription"
        ) from error
    return WhisperModel(
        "base.en", device="cpu", compute_type="int8", cpu_threads=4, num_workers=1
    )


def subtitle_segments(path):
    import numpy as np

    with TemporaryDirectory(prefix="shorts-whisper-") as temporary:
        decoded = Path(temporary) / "source.wav"
        ffmpeg(
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-vn",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(decoded),
        )
        with wave.open(str(decoded)) as audio:
            samples = (
                np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(
                    np.float32
                )
                / 32768
            )
    segments, _ = whisper().transcribe(
        samples, vad_filter=True, language="en", word_timestamps=True
    )
    return [
        {
            "start": s.start,
            "end": s.end,
            "text": s.text.strip(),
            "words": [
                {"start": w.start, "end": w.end, "word": w.word.strip()}
                for w in s.words or []
            ],
        }
        for s in segments
    ]


def scene_boundaries(path):
    from scenedetect import AdaptiveDetector, detect

    return [a.get_seconds() for a, _ in detect(str(path), AdaptiveDetector())]


def clip_candidates(segments, cuts, focus):
    focus_words = set(re.findall(r"\w+", focus.casefold()))
    results = []
    for i, first in enumerate(segments):
        if (
            i
            and not re.search(r"[.!?][\"']?$", segments[i - 1]["text"])
            and first["start"] - segments[i - 1]["end"] < 0.6
        ):
            continue
        for j in range(i, min(i + 12, len(segments))):
            last = segments[j]
            duration = last["end"] - first["start"]
            if duration > 50:
                break
            if duration < 12 or not re.search(r"[.!?][\"']?$", last["text"]):
                continue
            text = " ".join(row["text"] for row in segments[i : j + 1])
            tokens = re.findall(r"\w+", text.casefold())
            relevance = (
                len(focus_words & set(tokens)) / max(1, len(focus_words))
                if focus_words
                else 0.5
            )
            gaps = sum(
                max(0, b["start"] - a["end"])
                for a, b in zip(segments[i:j], segments[i + 1 : j + 1])
            )
            clarity = max(0, 1 - gaps / duration)
            hook = (
                0.75
                if re.search(
                    r"[?]|\b(how|why|imagine|but|because|turns out)\b",
                    first["text"],
                    re.I,
                )
                else 0.35
            )
            visuals = min(
                0.9,
                0.45 + 0.2 * sum(first["start"] < cut < last["end"] for cut in cuts),
            )
            score = round(
                100
                * (
                    0.28 * relevance
                    + 0.25 * clarity
                    + 0.2 * hook
                    + 0.15 * visuals
                    + 0.12 * math.exp(-abs(duration - 30) / 20)
                )
            )
            results.append(
                {
                    "start": first["start"],
                    "end": last["end"],
                    "score": score,
                    "text": text,
                    "dimensions": {
                        "relevance": relevance,
                        "clarity": clarity,
                        "hook": hook,
                        "visuals": visuals,
                    },
                    "words": [
                        word for row in segments[i : j + 1] for word in row["words"]
                    ],
                }
            )
    selected = []
    for option in sorted(results, key=lambda x: x["score"], reverse=True):
        if all(
            option["end"] <= x["start"] or option["start"] >= x["end"] for x in selected
        ):
            selected.append(option)
            if len(selected) == 3:
                break
    return selected


def analyze(db, asset_id, focus):
    asset = db.get(Asset, asset_id)
    license_row = db.scalar(select(License).where(License.asset_id == asset_id))
    if (
        not asset
        or not license_row
        or not rights_ok({**asset.view(), **license_row.data})
        or asset.data["kind"] != "video"
    ):
        raise ProductionError("Clipping requires a verified video asset")
    source = storage_path(asset.data["path"])
    if sha(source) != asset.checksum:
        raise ProductionError("Source checksum failed")
    info = probe(source)
    if float(info["format"]["duration"]) > 3600:
        raise ProductionError("Clip analysis supports at most one hour per source")
    segments = subtitle_segments(source)
    cuts = scene_boundaries(source)
    clips = clip_candidates(segments, cuts, focus)
    target = storage_path("clips", str(asset_id))
    target.mkdir(parents=True, exist_ok=True)
    for index, clip in enumerate(clips):
        output = f"clip-{index}.mp4"
        encode_with_fallback(
            "-ss",
            str(clip["start"]),
            "-i",
            str(source),
            "-t",
            str(clip["end"] - clip["start"]),
            "-vf",
            "scale=1080:1920:force_original_aspect_ratio=decrease,"
            "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1",
            "-c:a",
            "aac",
            output=output,
            cwd=target,
        )
        clip["url"] = f"/api/media/{asset_id}/clips/{index}"
    return clips


def face_focal_point(path, start, end):
    """Return a stable horizontal center for detectable faces across the trim."""
    try:
        import cv2
    except ImportError:
        return None
    from statistics import median

    cascade_file = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    detector = cv2.CascadeClassifier(cascade_file)
    reader = cv2.VideoCapture(str(path))
    positions = []
    try:
        for fraction in (0.14, 0.30, 0.46, 0.62, 0.78, 0.90):
            reader.set(cv2.CAP_PROP_POS_MSEC, 1000 * (start + (end - start) * fraction))
            exists, frame = reader.read()
            if not exists:
                continue
            height, width = frame.shape[:2]
            scale = min(1, 640 / width)
            grey = cv2.cvtColor(
                cv2.resize(frame, (int(width * scale), int(height * scale))),
                cv2.COLOR_BGR2GRAY,
            )
            faces = detector.detectMultiScale(
                grey, scaleFactor=1.12, minNeighbors=5, minSize=(35, 35)
            )
            if len(faces):
                x, _, face_width, _ = max(faces, key=lambda face: face[2] * face[3])
                positions.append((x + face_width / 2) / grey.shape[1])
    finally:
        reader.release()
    return float(median(positions)) if len(positions) >= 2 else None
