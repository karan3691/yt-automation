"""Atomic JSON records shared by caches and render checkpoints."""

import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile


def atomic_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", dir=path.parent, encoding="utf-8", delete=False
    ) as target:
        temporary = Path(target.name)
        try:
            json.dump(payload, target, ensure_ascii=False)
            target.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def fingerprint(payload):
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
