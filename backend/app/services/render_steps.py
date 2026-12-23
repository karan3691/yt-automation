"""Verified on-disk checkpoints for work completed by the renderer."""

import hashlib

from .storage_files import atomic_json, fingerprint, read_json


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class RenderSteps:
    def __init__(self, directory, inputs):
        self.directory = directory
        self.path = directory / ".render-steps.json"
        self.identity = fingerprint(inputs)
        saved = read_json(self.path)
        self.entries = {}
        if (
            isinstance(saved, dict)
            and saved.get("identity") == self.identity
            and isinstance(saved.get("steps"), dict)
        ):
            self.entries = saved["steps"]

    def get(self, step, files):
        record = self.entries.get(step)
        if not isinstance(record, dict) or not isinstance(record.get("files"), dict):
            return None
        if set(record["files"]) != set(files):
            return None
        try:
            for name in files:
                if file_digest(self.directory / name) != record["files"][name]:
                    return None
        except OSError:
            return None
        return record.get("data")

    def save(self, step, files, data=True):
        self.entries[step] = {
            "files": {name: file_digest(self.directory / name) for name in files},
            "data": data,
        }
        atomic_json(self.path, {"identity": self.identity, "steps": self.entries})
