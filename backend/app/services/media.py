import functools
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import wave
from array import array
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.config import env
from app.db import storage_path

from .picture_hash import difference_hash
from .render_steps import RenderSteps

WIDTH, HEIGHT, FPS = 1080, 1920, 30
MIN_DURATION, MAX_DURATION = 25, 50
ALLOWED_LICENSES = {
    "Original",
    "User-owned",
    "Creator-authorized",
    "Public domain",
    "CC0",
    "CC BY",
    "CC BY-SA",
    "Commercial stock",
}


class ProductionError(Exception):
    pass


def run(*args, cwd=None, timeout=240):
    try:
        result = subprocess.run(
            args, cwd=cwd, capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError as error:
        raise ProductionError(f"Required executable is missing: {args[0]}") from error
    except subprocess.TimeoutExpired as error:
        raise ProductionError(f"{args[0]} exceeded its time limit") from error
    if result.returncode:
        detail = " ".join(result.stderr.strip().splitlines()[-3:])[:420]
        raise ProductionError(f"{args[0]} failed: {detail}")
    return result.stdout, result.stderr


def ffmpeg(*args, **kwargs):
    kwargs.setdefault("timeout", env.ffmpeg_timeout_seconds)
    restricted = []
    for option in args:
        if option == "-i":
            restricted.extend(("-protocol_whitelist", "file,pipe"))
        restricted.append(option)
    return run(
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-y",
        "-filter_threads",
        "2",
        *restricted,
        **kwargs,
    )


def probe(path):
    output, _ = run(
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-format_whitelist",
        "mov,matroska,webm,image2,png_pipe,jpeg_pipe,webp_pipe,mp3,wav,ogg,aiff",
        "-show_streams",
        "-show_format",
        "-of",
        "json",
        str(path),
        timeout=30,
    )
    return json.loads(output)


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def rights_ok(data):
    return (
        data.get("license") in ALLOWED_LICENSES
        and data.get("approved") is True
        and data.get("commercial") is True
        and data.get("modifications") is True
        and bool(data.get("evidence"))
        and bool(data.get("creator"))
        and bool(data.get("source_url"))
        and bool(data.get("verified_at"))
        and (
            data.get("license") not in {"CC BY", "CC BY-SA"}
            or bool(data.get("attribution"))
        )
    )


PHRASE_CONNECTORS = {
    "a",
    "an",
    "the",
    "as",
    "at",
    "by",
    "for",
    "from",
    "in",
    "into",
    "of",
    "on",
    "than",
    "through",
    "to",
    "toward",
    "with",
    "and",
    "or",
    "but",
    "that",
    "this",
    "those",
}


def phrase_groups(text, width=6):
    groups = []
    for sentence in re.split(r"(?<=[.!?,;])\s+", text.strip()):
        words = sentence.split()
        while len(words) > width:
            parts = math.ceil(len(words) / width)
            target = math.ceil(len(words) / parts)
            lower = max(2, target - 2, len(words) - (parts - 1) * width)
            upper = min(width, len(words) - 2)

            def break_cost(index):
                last = words[index - 1].casefold().strip(".,;!?")
                next_word = words[index].casefold().strip(".,;!?")
                clause_boundary = next_word in {
                    "as",
                    "because",
                    "but",
                    "so",
                    "when",
                    "while",
                }
                return (
                    (4 if last in PHRASE_CONNECTORS else 0)
                    + abs(index - target)
                    - (2 if clause_boundary else 0)
                )

            index = min(range(lower, upper + 1), key=break_cost, default=target)
            groups.append(" ".join(words[:index]))
            words = words[index:]
        if words:
            if groups and len(words) == 1 and len(groups[-1].split()) < width:
                groups[-1] = f"{groups[-1]} {' '.join(words)}"
            else:
                groups.append(" ".join(words))
    merged = []
    for group in groups:
        if (
            merged
            and len(merged[-1].split()) == 1
            and len(group.split()) < width
            and not merged[-1].endswith((".", "!", "?"))
        ):
            merged[-1] = f"{merged[-1]} {group}"
        else:
            merged.append(group)
    return merged


@functools.lru_cache(maxsize=1)
def kokoro():
    from kokoro_onnx import Kokoro

    directory = storage_path("models")
    model = directory / "kokoro-v1.0.int8.onnx"
    voices = directory / "voices-v1.0.bin"
    if not model.is_file() or not voices.is_file():
        raise ProductionError("Kokoro model files are missing. Run scripts/setup.sh.")
    return Kokoro(str(model), str(voices))


def speak(text, output, prefs, rate=1):
    for term, replacement in getattr(prefs, "pronunciations", {}).items():
        text = re.sub(
            rf"(?<!\w){re.escape(term)}(?!\w)", lambda _: replacement, text, flags=re.I
        )
    if prefs.voice_provider == "say":
        if not shutil.which("say"):
            raise ProductionError("The macOS voice provider is unavailable")
        with output.with_suffix(".txt").open("w", encoding="utf-8") as stream:
            stream.write(text)
        run(
            "say",
            "-v",
            "Samantha",
            "-r",
            str(round(175 * prefs.speed * rate)),
            "-f",
            str(output.with_suffix(".txt")),
            "-o",
            str(output.with_suffix(".aiff")),
            timeout=30,
        )
        ffmpeg(
            "-loglevel",
            "error",
            "-i",
            str(output.with_suffix(".aiff")),
            "-ar",
            "24000",
            "-ac",
            "1",
            str(output),
        )
        return
    try:
        import numpy as np

        samples, sample_rate = kokoro().create(
            text,
            voice=prefs.voice,
            speed=prefs.speed * rate,
            lang="en-gb" if prefs.voice.startswith("b") else "en-us",
        )
        raw = np.clip(samples * 32767, -32768, 32767).astype("<i2").tobytes()
    except ImportError as error:
        raise ProductionError(
            "Kokoro dependencies are missing. Run scripts/setup.sh."
        ) from error
    write_wav(output, raw, sample_rate)


def write_wav(path, raw, rate=24000):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(raw)


def tighten_phrase_audio(raw):
    """Trim only short edge silence and keep padding for soft consonants."""
    samples = array("h", raw)
    if sys.byteorder != "little":
        samples.byteswap()
    block = 240  # 10 ms of 24 kHz PCM
    audible = []
    for begin in range(0, len(samples), block):
        window = samples[begin : begin + block]
        if sum(abs(value) for value in window) >= 115 * len(window):
            audible.append(begin)
    if not audible:
        return raw
    first = min(6_000, max(0, audible[0] - 960))
    last = max(len(samples) - 7_200, min(len(samples), audible[-1] + 1_920))
    return raw[first * 2 : last * 2]


def align_cues_with_whisper(wav_path, timeline, cues):
    """Align caption cue boundaries to spoken word timestamps when faster-whisper is installed."""
    if not timeline or not cues:
        return cues
    try:
        import numpy as np
        from .clipping import whisper

        with wave.open(str(wav_path)) as audio:
            rate = audio.getframerate()
            samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        if len(samples) < rate * 0.5 or float(np.max(np.abs(samples))) < 0.01:
            return cues
        if rate != 16000:
            # Resample cleanly via linear interpolation for 24 kHz -> 16 kHz alignment.
            target_len = int(len(samples) * 16000 / rate)
            samples = np.interp(
                np.linspace(0, len(samples) - 1, target_len),
                np.arange(len(samples)),
                samples,
            ).astype(np.float32)
        segments, _ = whisper().transcribe(
            samples, vad_filter=False, language="en", word_timestamps=True
        )
        words_found = [
            {"start": float(w.start), "end": float(w.end), "word": w.word.strip()}
            for seg in segments
            for w in (seg.words or [])
            if w.word.strip()
        ]
    except Exception:
        return cues

    expected_words = sum(max(1, len(line.split())) for _, _, line in cues)
    if len(words_found) < max(3, expected_words // 3):
        return cues

    aligned = []
    cue_idx = 0
    for scene in timeline:
        s_start, s_end = float(scene["start"]), float(scene["end"])
        scene_cues = []
        while cue_idx < len(cues) and cues[cue_idx][1] <= s_end + 0.02:
            scene_cues.append(cues[cue_idx])
            cue_idx += 1
        if not scene_cues:
            continue
        window = [w for w in words_found if w["end"] >= s_start - 0.12 and w["start"] <= s_end + 0.12]
        total_tokens = sum(max(1, len(text.split())) for _, _, text in scene_cues)
        if len(window) < max(1, total_tokens // 2):
            aligned.extend(scene_cues)
            continue
        cursor = s_start
        w_pos = 0
        for pos, (orig_start, orig_end, text) in enumerate(scene_cues):
            count = max(1, len(text.split()))
            remaining_cues = len(scene_cues) - pos - 1
            if pos == len(scene_cues) - 1:
                end = s_end
            else:
                target_idx = min(len(window) - remaining_cues - 1, w_pos + count - 1)
                if target_idx >= w_pos:
                    candidate_end = min(s_end - 0.18 * remaining_cues, max(cursor + 0.18, window[target_idx]["end"] + 0.04))
                    w_pos = target_idx + 1
                    end = candidate_end
                else:
                    end = min(s_end - 0.18 * remaining_cues, max(cursor + 0.18, orig_end))
            aligned.append((cursor, end, text))
            cursor = end
    return aligned if len(aligned) == len(cues) else cues


def build_audio(scenes, directory, prefs, rate=1, *, steps=None):
    frames, cues, timeline = bytearray(), [], []
    for index, scene in enumerate(scenes):
        text = scene["narration"].strip()
        spoken = phrase_groups(text, 4)
        captions = phrase_groups(scene.get("caption") or text, 4)
        if scene.get("caption") and len(captions) != len(spoken):
            raise ProductionError(
                "Edited captions must retain the scene's number of phrase groups"
            )
        start = len(frames) / 48000
        name = f"voice-{index}-{float(rate).hex()}.wav" if steps else f"voice-{index}.wav"
        path = directory / name
        saved = steps and steps.get(name, [name])
        if not saved:
            try:
                speak(text, path, prefs, rate)
            except (OSError, RuntimeError, ProductionError):
                speak(text, path, prefs, rate)
        with wave.open(str(path)) as audio:
            if (
                audio.getframerate(),
                audio.getnchannels(),
                audio.getsampwidth(),
            ) != (24000, 1, 2):
                raise ProductionError("Narration has an unexpected PCM format")
            raw = audio.readframes(audio.getnframes())
        frames.extend(tighten_phrase_audio(raw))
        if steps and not saved:
            steps.save(name, [name])
        scene_end = (len(frames) + 3520) / 48000
        word_weights = [max(1, len(group.split())) for group in spoken]
        total_words = sum(word_weights)
        cursor = start
        for phrase, caption, weight in zip(spoken, captions, word_weights):
            end = (
                scene_end
                if phrase == spoken[-1]
                else cursor + (scene_end - start) * weight / total_words
            )
            cues.append((cursor, end, caption))
            cursor = end
        frames.extend(b"\0" * 3520)
        padding = (-len(frames)) % 1600
        frames.extend(b"\0" * padding)
        timeline.append(
            {
                **scene,
                "id": index + 1,
                "start": start,
                "end": len(frames) / 48000,
                "transition": "cut",
                "source": scene.get("asset_id") or "unassigned media",
                "crop": scene.get("crop", 0.5),
                "animation": "slow zoom",
                "subtitle": "phrase",
                "sound_effect": None,
            }
        )
    wav_path = directory / "narration.wav"
    write_wav(wav_path, frames)
    cues = align_cues_with_whisper(wav_path, timeline, cues)
    return timeline, cues


def timecode(seconds, precision):
    ticks = round(seconds * 10**precision)
    seconds, fraction = divmod(ticks, 10**precision)
    h, rem = divmod(seconds, 3600)
    mins, s = divmod(rem, 60)
    if precision == 3:
        return f"{h:02}:{mins:02}:{s:02},{fraction:03}"
    return f"{h}:{mins:02}:{s:02}.{fraction:02}"


def caption_text(text):
    words = text.split()
    if len(text) <= 22 or len(words) < 2:
        return text
    split = min(
        range(1, len(words)),
        key=lambda i: abs(len(" ".join(words[:i])) - len(text) / 2),
    )
    return " ".join(words[:split]) + "\n" + " ".join(words[split:])


def captions_for(cues, directory, prefs=None):
    caption_font = prefs.caption_font if prefs else "Arial"
    caption_size = prefs.caption_size if prefs else 58
    border_style = 3 if prefs and prefs.caption_box else 1
    highlight = prefs is None or prefs.caption_highlight
    srt = []
    ass = [
        f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{caption_font},{caption_size},&H00FFFFFF,&H0000DAFF,&H00110F0D,&H80000000,-1,0,0,0,100,100,0,0,{border_style},4,2,2,115,160,365,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""
    ]
    for index, (start, end, raw) in enumerate(cues, 1):
        text = caption_text(raw)
        srt.append(f"{index}\n{timecode(start, 3)} --> {timecode(end, 3)}\n{text}\n")
        safe = text.translate(str.maketrans({"\\": "／", "{": "(", "}": ")"})).replace(
            "\n", r"\N"
        )
        if highlight:
            safe = re.sub(r"\S+$", lambda m: r"{\c&H00DAFF&}" + m[0], safe)
        ass.append(
            f"Dialogue: 0,{timecode(start, 2)},{timecode(end, 2)},Default,,0,0,0,,{safe}"
        )
    (directory / "captions.srt").write_text("\n".join(srt), encoding="utf-8")
    (directory / "captions.ass").write_text("\n".join(ass) + "\n", encoding="utf-8")


def font(size, bold=False, family="Arial"):
    custom = {
        "Helvetica": "/System/Library/Fonts/Helvetica.ttc",
        "DejaVu Sans": f"DejaVuSans{'-Bold' if bold else ''}.ttf",
    }
    candidates = [
        f"/System/Library/Fonts/Supplemental/Arial{' Bold' if bold else ''}.ttf",
        f"DejaVuSans{'-Bold' if bold else ''}.ttf",
    ]
    if family in custom:
        candidates.insert(0, custom[family])
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def scene_label(scene, index):
    label = str(scene.get("label", "")).strip()
    if label and not re.fullmatch(r"(?:scene\s*)?\d+", label, re.I):
        return label
    sentence = re.split(
        r"(?<=[.!?])\s+", scene.get("narration", "").strip(), maxsplit=1
    )[0]
    return " ".join(sentence.rstrip(".!?").split()[:5]) or f"Scene {index + 1}"


def engagement_review(timeline, cues):
    intro = timeline[0]
    hook = re.split(r"(?<=[.!?])\s+", intro["narration"].strip(), maxsplit=1)[0]
    groups = len(phrase_groups(hook, 4))
    hook_end = cues[groups - 1][1] if 0 < groups <= len(cues) else intro["end"]
    first_cut = intro["end"]
    durations = [float(scene["end"]) - float(scene["start"]) for scene in timeline]
    max_scene = max(durations) if durations else first_cut
    headline = scene_label(intro, 0)
    scene_count = len(timeline)

    penalty = 0
    if hook_end > 2.2:
        penalty += min(30, round((hook_end - 2.2) * 18))
    if first_cut > 4.0:
        penalty += min(25, round((first_cut - 4.0) * 10))
    if max_scene > 5.0:
        penalty += min(20, round((max_scene - 5.0) * 8))
    if scene_count < 6:
        penalty += min(15, (6 - scene_count) * 7)
    if len(headline.split()) > 6:
        penalty += 10
    engagement_score = max(0, 100 - penalty)
    engagement_passed = hook_end <= 2.2 and first_cut <= 4.0

    return {
        "hook": hook,
        "hook_finish": round(hook_end, 2),
        "first_cut": round(first_cut, 2),
        "max_scene": round(max_scene, 2),
        "scene_count": scene_count,
        "headline": headline,
        "engagement_score": engagement_score,
        "engagement_passed": engagement_passed,
        "warnings": [
            message
            for condition, message in (
                (
                    hook_end > 2.2,
                    "The spoken hook finishes after 2.2s. Shorten the opening line to 6 words or fewer.",
                ),
                (
                    first_cut > 4.0,
                    "The first scene lasts over 4.0s. Cut to the next visual sooner.",
                ),
                (
                    max_scene > 5.0,
                    "A scene runs over 5.0s. Split long narration into tighter visual beats.",
                ),
                (
                    scene_count < 6,
                    "Fewer than 6 scenes may feel slow on Shorts. Aim for 6–8 rapid beats.",
                ),
                (
                    len(headline.split()) > 6,
                    "The opening headline is long for a phone screen. Aim for six words or fewer.",
                ),
            )
            if condition
        ],
    }


def encode_with_fallback(*args, output, cwd):
    options = (
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(FPS),
        "-threads",
        "3",
        "-movflags",
        "+faststart",
    )
    for codec in [
        ("-c:v", "libx264", "-preset", "veryfast", "-crf", "19"),
        ("-c:v", "h264_videotoolbox", "-b:v", "5M"),
    ]:
        try:
            ffmpeg("-loglevel", "error", *args, *codec, *options, output, cwd=cwd)
            return
        except ProductionError as error:
            last = error
    raise last


@functools.lru_cache(maxsize=1)
def has_subtitle_filter():
    listing, _ = run("ffmpeg", "-hide_banner", "-filters")
    return bool(re.search(r"\bsubtitles\s+V->V", listing))


def raster_captions(cues, directory, prefs):
    face = font(prefs.caption_size, True, prefs.caption_font)
    files = []
    for index, (start, end, raw) in enumerate(cues):
        filename = f"caption-{index}.png"
        image = Image.new("RGBA", (850, 190))
        draw = ImageDraw.Draw(image)
        lines = caption_text(raw).splitlines()
        for j, line in enumerate(lines):
            y = 156 - (len(lines) - 1 - j) * 64
            x = (850 - draw.textlength(line, font=face)) / 2
            if prefs.caption_box:
                draw.rounded_rectangle(
                    (x - 12, y - prefs.caption_size, 850 - x + 12, y + 12),
                    radius=8,
                    fill=(10, 12, 14, 210),
                )
            chunks = [line]
            if prefs.caption_highlight and j == len(lines) - 1:
                head, space, last = line.rpartition(" ")
                chunks = [head + space, last] if space else ["", line]
            for k, chunk in enumerate(chunks):
                draw.text(
                    (x, y),
                    chunk,
                    font=face,
                    anchor="ls",
                    stroke_width=4,
                    stroke_fill="#131518",
                    fill="#ffdc53" if k else "white",
                )
                x += draw.textlength(chunk, font=face)
        image.save(directory / filename)
        next_start = cues[index + 1][0] if index + 1 < len(cues) else end
        files.append(
            f"file '{filename}'\noption framerate 30\nduration {max(1 / 30, next_start - start):.7f}"
        )
    files.append(f"file '{filename}'\noption framerate 30")
    (directory / "caption-frames.ffconcat").write_text(
        "ffconcat version 1.0\n" + "\n".join(files) + "\n"
    )


def render_hook_overlay(headline, directory, prefs):
    """Render a high-contrast 0.0–2.4s opening headline banner for the upper safe zone."""
    words = headline.strip().split()[:6]
    text = " ".join(words).upper()
    if not text:
        return None
    image = Image.new("RGBA", (900, 220), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    face = font(56, True, getattr(prefs, "caption_font", "Arial"))
    lines = caption_text(text).splitlines()[:2]
    widths = [draw.textlength(line, font=face) for line in lines]
    box_w = min(876, max(widths) + 56)
    box_h = len(lines) * 68 + 34
    left = (900 - box_w) / 2
    top = (220 - box_h) / 2
    draw.rounded_rectangle(
        (left, top, left + box_w, top + box_h),
        radius=18,
        fill=(14, 16, 20, 200),
        outline=(255, 220, 83, 210),
        width=3,
    )
    for idx, line in enumerate(lines):
        y = top + 20 + idx * 68 + 50
        x = (900 - draw.textlength(line, font=face)) / 2
        draw.text(
            (x, y),
            line,
            font=face,
            anchor="ls",
            stroke_width=4,
            stroke_fill="#111317",
            fill="#ffdc53" if idx == 0 and len(lines) > 1 else "#ffffff",
        )
    path = directory / "hook-overlay.png"
    image.save(path)
    return path


def scene_motion(scene, index):
    direction = str(scene.get("visual", "")).casefold()
    if "pull back" in direction or "zoom out" in direction:
        zoom = "max(1.0,1.10-on*0.00042)"
        x, y = "iw/2-iw/zoom/2", "ih/2-ih/zoom/2"
        label = "dynamic pull back"
    else:
        zoom = "min(1.12,1+on*0.00048)"
        if "pan left" in direction:
            x = "max(0,iw-iw/zoom-min(on*0.75,iw-iw/zoom))"
            label = "dynamic pan left"
        elif "pan right" in direction:
            x = "min(iw-iw/zoom,on*0.75)"
            label = "dynamic pan right"
        else:
            x = "iw/2-iw/zoom/2"
            x = "iw/2-iw/zoom/2+min(on*0.35,iw-iw/zoom)" if index % 2 else x
            label = "dynamic drift right" if index % 2 else "dynamic push in"
        if "tilt up" in direction:
            y = "max(0,ih-ih/zoom-min(on*0.75,ih-ih/zoom))"
            label = "dynamic tilt up"
        elif "tilt down" in direction:
            y = "min(ih-ih/zoom,on*0.75)"
            label = "dynamic tilt down"
        else:
            y = "ih/2-ih/zoom/2"
    return (
        f"zoompan=z='{zoom}':x='{x}':y='{y}':d=1500:"
        f"s={WIDTH}x{HEIGHT}:fps={FPS},setsar=1",
        label,
    )


def visual_filter(style, focus):
    if style in {"Documentary explainer", "Visual comparison"}:
        return (
            "split=2[base][subject];"
            "[base]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,boxblur=25:2[back];"
            "[subject]scale=1080:1920:force_original_aspect_ratio=decrease[front];"
            "[back][front]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    return (
        f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={WIDTH}:{HEIGHT}:(iw-ow)*{focus}:(ih-oh)/2,setsar=1"
    )


def fit_narration(scenes, directory, prefs, preview, *, steps=None):
    rate = 1.0
    build = functools.partial(build_audio, steps=steps) if steps else build_audio
    timeline, cues = build(scenes, directory, prefs, rate)
    if preview:
        return timeline, cues
    for _ in range(2):
        duration = timeline[-1]["end"]
        if MIN_DURATION + 0.1 <= duration <= MAX_DURATION - 0.1:
            break
        target = (
            MIN_DURATION + 2.5 if duration < MIN_DURATION + 0.1 else MAX_DURATION - 1.5
        )
        corrected_rate = max(0.72, min(1.35, rate * duration / target))
        if math.isclose(rate, corrected_rate, abs_tol=0.01):
            break
        rate = corrected_rate
        timeline, cues = build(scenes, directory, prefs, rate)
    return timeline, cues


def scene_video_range(scene, asset):
    start = float(scene.get("trim_start", 0))
    duration = float(asset["duration"])
    end = float(scene.get("trim_end") or duration)
    if not (0 <= start < end <= duration + 0.05 and math.isfinite(end)):
        raise ProductionError("Scene trim is outside the licensed source")
    return start, end


TRANSITION_DURATION = 0.18
SCENE_TRANSITIONS = ("fade", "smoothleft", "smoothright", "dissolve")


def compose(
    scenes,
    directory,
    prefs,
    category,
    assets,
    music=None,
    *,
    topic="",
    preview=False,
    resume=False,
    sfx=None,
):
    directory.mkdir(parents=True, exist_ok=True)
    steps = (
        RenderSteps(
            directory,
            {
                "version": 3,
                "scenes": scenes,
                "prefs": prefs.model_dump(
                    mode="json",
                    include={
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
                    },
                ),
                "assets": {
                    str(key): value["checksum"] for key, value in assets.items()
                },
                "music": music["checksum"] if music else None,
                "sfx": sfx["checksum"] if sfx else None,
                "preview": preview,
            },
        )
        if resume
        else None
    )
    mux_files = ["short.mp4", "narration.wav", "captions.ass", "captions.srt"]
    completed = steps and steps.get("mux", mux_files)
    if completed:
        finish_composition(directory, steps)
        return tuple(completed)
    narration = steps and steps.get("narration", ["narration.wav"])
    if narration:
        timeline, cues = narration
    else:
        timeline, cues = fit_narration(scenes, directory, prefs, preview, steps=steps)
        if steps:
            steps.save("narration", ["narration.wav"], [timeline, cues])
    duration = timeline[-1]["end"]
    captions_for(cues, directory, prefs)
    if not preview and not MIN_DURATION <= duration <= MAX_DURATION:
        raise ProductionError(
            f"Narration ran {duration:.1f}s. Edit the script to target 25–50 seconds."
        )
    use_transitions = (
        getattr(prefs, "scene_transitions", True)
        and len(timeline) > 1
        and all((s["end"] - s["start"]) >= 0.6 for s in timeline)
    )
    fade_pad = TRANSITION_DURATION if use_transitions else 0.0
    files = []
    scene_outputs = []
    for index, scene in enumerate(timeline):
        length = scene["end"] - scene["start"]
        encode_length = length + (fade_pad if index < len(timeline) - 1 else 0.0)
        transition_name = (
            SCENE_TRANSITIONS[index % len(SCENE_TRANSITIONS)]
            if use_transitions and index < len(timeline) - 1
            else "cut"
        )
        scene["transition"] = transition_name
        output = f"scene-{index}.mp4"
        scene_outputs.append(output)
        saved_scene = steps and steps.get(output, [output])
        if (
            saved_scene
            and (saved_scene["start"], saved_scene["end"]) == (scene["start"], scene["end"])
            and saved_scene.get("transition") == transition_name
        ):
            timeline[index] = saved_scene
            files.append(f"file '{output}'")
            continue
        asset = assets.get(scene.get("asset_id"))
        if asset:
            source = str(storage_path(asset["path"]))
            if asset["kind"] == "image":
                inputs = ("-i", source) if index == 0 else ("-loop", "1", "-i", source)
            else:
                begin, stop = scene_video_range(scene, asset)
                trimmed = f"trim-{index}.mp4"
                if not steps or not steps.get(trimmed, [trimmed]):
                    encode_with_fallback(
                        "-ss",
                        str(begin),
                        "-i",
                        source,
                        "-map",
                        "0:V:0",
                        "-t",
                        str(stop - begin),
                        "-an",
                        output=trimmed,
                        cwd=directory,
                    )
                    if steps:
                        steps.save(trimmed, [trimmed])
                inputs = ("-stream_loop", "-1", "-i", trimmed)
            focus = scene.get("crop")
            if focus is None:
                # Vary the crop window so consecutive stills do not all share
                # the same centered framing.
                focus = (0.5, 0.4, 0.6, 0.34)[index % 4]
            focus = max(0.0, min(1.0, float(focus)))
            if (
                asset["kind"] == "video"
                and prefs.style == "Talking-head commentary"
                and focus == 0.5
            ):
                from .clipping import face_focal_point

                detected = face_focal_point(source, begin, stop)
                if detected is not None:
                    focus = detected
                    scene["crop"] = focus
                    scene["face_center"] = True
            if asset["kind"] == "video":
                motion, motion_label = f"fps={FPS}", "source motion"
            else:
                motion, motion_label = scene_motion(scene, index)
            video_filter = f"{visual_filter(prefs.style, focus)},{motion}"
            scene["animation"] = motion_label
            scene["framing"] = (
                "fit with background blur"
                if prefs.style in {"Documentary explainer", "Visual comparison"}
                else "fill with focal position"
            )
        else:
            label = scene_label(scene, index)
            raise ProductionError(
                f"Scene {index + 1} ({label}) has no licensed photo or video. "
                "Connect a stock provider or import approved scene media, then render again."
            )
        filters = ("-vf", f"{video_filter},format=yuv420p")
        encode_with_fallback(
            *inputs,
            *filters,
            "-t",
            str(encode_length),
            "-an",
            output=output,
            cwd=directory,
        )
        if steps:
            steps.save(output, [output], scene)
        files.append(f"file '{output}'")
    (directory / "concat.txt").write_text("\n".join(files) + "\n")

    inputs = []
    if use_transitions:
        for output in scene_outputs:
            inputs.extend(["-i", output])
        narr_idx = len(scene_outputs)
    else:
        inputs.extend(["-f", "concat", "-safe", "1", "-i", "concat.txt"])
        narr_idx = 1
    inputs.extend(["-i", "narration.wav"])
    next_idx = narr_idx + 1

    music_idx = None
    if music:
        music_idx = next_idx
        inputs.extend(["-stream_loop", "-1", "-i", str(storage_path(music["path"]))])
        next_idx += 1

    sfx_idx = None
    if sfx:
        sfx_idx = next_idx
        inputs.extend(["-i", str(storage_path(sfx["path"]))])
        next_idx += 1

    hook_idx = None
    if getattr(prefs, "hook_overlay", True):
        hook_path = render_hook_overlay(scene_label(timeline[0], 0), directory, prefs)
        if hook_path:
            hook_idx = next_idx
            inputs.extend(["-loop", "1", "-i", hook_path.name])
            next_idx += 1

    cap_idx = None
    if not has_subtitle_filter():
        raster_captions(cues, directory, prefs)
        # The image sequence is rendered to a short video first. Used directly as
        # a filter input, the last frames of the sequence were dropped when the
        # video came from a concat list, so the final scene lost its captions.
        ffmpeg(
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            "caption-frames.ffconcat",
            "-c:v",
            "qtrle",
            "-pix_fmt",
            "argb",
            "-r",
            str(FPS),
            "-t",
            f"{duration:.3f}",
            "captions.mov",
            cwd=directory,
        )
        cap_idx = next_idx
        inputs.extend(["-i", "captions.mov"])
        next_idx += 1

    filter_parts = []
    if use_transitions:
        curr_v = "0:v"
        for i in range(1, len(timeline)):
            out_v = f"vx{i}"
            t_name = timeline[i - 1]["transition"]
            offset = round(timeline[i - 1]["end"], 3)
            filter_parts.append(
                f"[{curr_v}][{i}:v]xfade=transition={t_name}:duration={TRANSITION_DURATION}:offset={offset}[{out_v}]"
            )
            curr_v = out_v
        v_stream = f"[{curr_v}]"
    else:
        v_stream = "[0:v]"

    if hook_idx is not None:
        filter_parts.append(
            f"{v_stream}[{hook_idx}:v]overlay=90:240:enable='between(t,0,2.4)'[vhook]"
        )
        v_stream = "[vhook]"

    if cap_idx is not None:
        filter_parts.append(
            f"{v_stream}[{cap_idx}:v]overlay=115:1365,scale=in_range=full:out_range=tv,format=yuv420p[v]"
        )
    else:
        filter_parts.append(
            f"{v_stream}subtitles=captions.ass,scale=in_range=full:out_range=tv,format=yuv420p[v]"
        )

    if music_idx is not None or sfx_idx is not None:
        audio_streams = []
        if music_idx is not None:
            filter_parts.append(
                f"[{narr_idx}:a]asplit[voice][key];"
                f"[{music_idx}:a]volume=0.16,afade=t=in:d=0.4,afade=t=out:st={max(0, duration - 0.6):.3f}:d=0.6[bed];"
                "[bed][key]sidechaincompress=threshold=0.025:ratio=8[duck]"
            )
            audio_streams = ["[voice]", "[duck]"]
        else:
            audio_streams = [f"[{narr_idx}:a]"]
        if sfx_idx is not None:
            filter_parts.append(f"[{sfx_idx}:a]volume=0.22[sfx]")
            audio_streams.append("[sfx]")
        filter_parts.append(
            f"{''.join(audio_streams)}amix=inputs={len(audio_streams)}:duration=first:normalize=0,"
            "highpass=f=70,loudnorm=I=-16:TP=-1.5:LRA=9[a]"
        )
        audio_map = ["-map", "[v]", "-map", "[a]"]
    else:
        audio_map = [
            "-map",
            "[v]",
            "-af",
            "highpass=f=70,loudnorm=I=-16:TP=-1.5:LRA=9",
            "-map",
            f"{narr_idx}:a:0",
        ]

    filters = [
        "-filter_complex_threads",
        "2",
        "-filter_complex",
        ";".join(filter_parts),
        *audio_map,
    ]
    encode_with_fallback(
        *inputs,
        *filters,
        "-c:a",
        "aac",
        "-ar",
        "48000",
        "-b:a",
        "160k",
        "-t",
        str(duration),
        output="short.mp4",
        cwd=directory,
    )
    if steps:
        steps.save("mux", mux_files, [timeline, cues])
    finish_composition(directory, steps)
    return timeline, cues


def finish_composition(directory, steps):
    if steps and steps.get("poster", ["short.mp4", "poster.png"]):
        return
    ffmpeg(
        "-loglevel",
        "error",
        "-ss",
        "0.18",
        "-i",
        "short.mp4",
        "-frames:v",
        "1",
        "-vf",
        "scale=450:800",
        "poster.png",
        cwd=directory,
    )
    if steps:
        steps.save("poster", ["short.mp4", "poster.png"])
    else:
        clean_render_intermediates(directory)


def clean_render_intermediates(directory):
    for path in directory.iterdir():
        if path.name.startswith(
            ("scene-", "trim-", "voice-", "caption-")
        ) or path.name in {
            "concat.txt",
            "captions.mov",
            "hook-overlay.png",
            ".render-steps.json",
            ".render-plan.json",
        }:
            path.unlink(missing_ok=True)


def frame_fingerprint(video):
    frame = video.with_name("fingerprint.png")
    ffmpeg(
        "-loglevel",
        "error",
        "-ss",
        "2",
        "-i",
        str(video),
        "-frames:v",
        "1",
        "-vf",
        "scale=9:8",
        str(frame),
    )
    with Image.open(frame) as picture:
        signature = difference_hash(picture)
    frame.unlink()
    return signature


def quality(video, timeline, cues):
    info = probe(video)
    streams = {s["codec_type"]: s for s in info["streams"]}
    picture, sound = streams.get("video", {}), streams.get("audio", {})
    duration = float(info["format"]["duration"])
    _, analysis = ffmpeg(
        "-i",
        str(video),
        "-vf",
        "blackdetect=d=0.35:pix_th=0.08",
        "-af",
        "silencedetect=n=-45dB:d=1.3,volumedetect",
        "-f",
        "null",
        "-",
    )
    peak = re.search(r"max_volume: (-?[\d.]+) dB", analysis)
    checks = {
        "Format": (
            picture.get("width"),
            picture.get("height"),
            picture.get("codec_name"),
            picture.get("pix_fmt"),
            picture.get("avg_frame_rate"),
            sound.get("codec_name"),
        )
        == (WIDTH, HEIGHT, "h264", "yuv420p", "30/1", "aac"),
        "Duration": MIN_DURATION <= duration <= MAX_DURATION,
        "Video decodes": not re.search(
            r"corrupt|invalid nal|error while decoding", analysis, re.I
        ),
        "No extended black screens": "black_start:" not in analysis,
        "No extended silence": "silence_start:" not in analysis,
        "Audio headroom": bool(peak and float(peak[1]) <= -0.1),
        "Narration and picture sync": abs(float(sound.get("duration", 0)) - duration)
        < 0.15
        and abs(timeline[-1]["end"] - duration) < 0.15,
        "Caption boundaries": all(
            0 <= start < end <= duration + 0.1
            and len(caption_text(line).splitlines()) <= 2
            and max(map(len, caption_text(line).splitlines())) <= 33
            for start, end, line in cues
        ),
    }
    return duration, checks, frame_fingerprint(video)
