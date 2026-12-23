"""Check that chosen scene media shows the scene's real subject and action.

The check uses a local Ollama vision model. It looks at a contact sheet: one
photo, or three frames from a clip. A mismatch rejects that candidate so the
acquirer tries the next one.
"""

import base64
import functools
import io
import json
import tempfile
from pathlib import Path

import httpx
from PIL import Image

from app.config import env
from .media import ProductionError, ffmpeg

PROMPT = """You check media for a YouTube Short. The picture shows one photo, or three frames from one clip.
Project topic: {topic}
Scene label: {label}
Shot type: {shot_type}
Shot intent: {shot_intent}
Visual direction: {visual}
Narration: {narration}

Answer with JSON only, in this shape:
{{"match": true, "subject": "what is visible", "reason": "short reason"}}

Set match to true ONLY when the media cleanly and directly shows the named subject and supports the shot intent.
Set match to false when ANY of these apply:
1. The image is dominated by text labels (such as A/B/C callouts), inset boxes, multi-panel figures, date stamps, diagrams, charts, maps, logos, screenshots, or text pages.
2. It shows a different named subject or system (e.g. a different planet/star system, or an unrelated building/workshop/person instead of the requested natural/space/science subject).
3. It is only a vague, generic, or tangential match (like a generic workshop, random sky, or unrelated lab) rather than clearly depicting what the scene asks for.
"""


def _base():
    base = httpx.URL(env.ollama_base_url)
    if base.host not in ("localhost", "127.0.0.1", "::1"):
        raise ProductionError("Ollama must use a loopback address")
    return str(base).rstrip("/")


def installed_models():
    try:
        response = httpx.get(f"{_base()}/api/tags", timeout=5)
        response.raise_for_status()
        return [row["name"] for row in response.json().get("models", [])]
    except (httpx.HTTPError, ValueError, KeyError, ProductionError):
        return []


def supports_vision(name):
    try:
        response = httpx.post(
            f"{_base()}/api/show", json={"model": name}, timeout=8
        )
        response.raise_for_status()
        capabilities = response.json().get("capabilities")
        if capabilities:
            return "vision" in capabilities
    except (httpx.HTTPError, ValueError, ProductionError):
        pass
    # Older Ollama builds do not report capabilities, so fall back to known names.
    return any(
        tag in name.lower()
        for tag in ("vl", "llava", "moondream", "vision", "llama3.2-vision", "gemma3")
    )


@functools.lru_cache(maxsize=1)
def _resolve_model():
    names = installed_models()
    override = env.ollama_vision_model.strip()
    if override:
        return override if override in names else None
    for name in names:
        if supports_vision(name):
            return name
    return None


def vision_model():
    return _resolve_model()


def vision_status():
    """Report the model used for the scene media check."""
    model = vision_model()
    return {
        "model": model,
        "available": bool(model),
        "detail": (
            f"Scene media is checked with {model}"
            if model
            else "No vision model is installed. Run `ollama pull qwen2.5vl:3b` or set OLLAMA_VISION_MODEL."
        ),
    }


def contact_sheet(path, kind, duration):
    """Return JPEG bytes: one photo, or three frames from a clip."""
    with tempfile.TemporaryDirectory() as folder:
        frames = []
        if kind == "video":
            for index, fraction in enumerate((0.15, 0.5, 0.85)):
                frame = Path(folder) / f"frame-{index}.jpg"
                ffmpeg(
                    "-ss",
                    f"{max(0.0, float(duration) * fraction):.2f}",
                    "-i",
                    str(path),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=640:-2",
                    "-q:v",
                    "3",
                    str(frame),
                    timeout=60,
                )
                frames.append(frame)
        else:
            frames.append(Path(path))
        pictures = []
        for frame in frames:
            with Image.open(frame) as picture:
                image = picture.convert("RGB")
                image.thumbnail((640, 640))
                pictures.append(image.copy())
    size = 640
    sheet = Image.new("RGB", (size * len(pictures), size), "black")
    for index, picture in enumerate(pictures):
        left = index * size + (size - picture.width) // 2
        top = (size - picture.height) // 2
        sheet.paste(picture, (left, top))
    buffer = io.BytesIO()
    sheet.save(buffer, format="JPEG", quality=82)
    return buffer.getvalue()


def verify(scene, path, kind, duration, *, topic=""):
    """Return a verdict for one selected asset."""
    model = vision_model()
    if not model:
        return {
            "status": "unavailable",
            "model": None,
            "reason": "No local vision model is installed",
        }
    try:
        image = contact_sheet(path, kind, duration)
        response = httpx.post(
            f"{_base()}/api/chat",
            timeout=env.model_timeout_seconds,
            json={
                "model": model,
                "stream": False,
                "format": "json",
                "messages": [
                    {
                        "role": "user",
                        "content": PROMPT.format(
                            topic=str(topic or scene.get("topic") or scene.get("label", ""))[:160],
                            label=str(scene.get("label", ""))[:120],
                            shot_type=scene.get("shot_type") or ("video" if kind == "video" else "photo"),
                            shot_intent=str(scene.get("shot_intent") or "")[:140],
                            visual=str(scene.get("visual", ""))[:300],
                            narration=str(scene.get("narration", ""))[:400],
                        ),
                        "images": [base64.b64encode(image).decode("ascii")],
                    }
                ],
                "options": {"temperature": 0, "num_predict": 200},
                "keep_alive": "30s",
            },
        )
        response.raise_for_status()
        answer = json.loads(response.json()["message"]["content"])
        matched = answer.get("match") is True
    except (httpx.HTTPError, ValueError, KeyError, OSError, ProductionError) as error:
        return {
            "status": "error",
            "model": model,
            "reason": f"Scene media check failed: {str(error)[:180]}",
        }
    return {
        "status": "match" if matched else "mismatch",
        "model": model,
        "reason": str(answer.get("reason", answer.get("subject", "")))[:240],
    }
