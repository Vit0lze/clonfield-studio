from __future__ import annotations

import re
import threading
import uuid
from pathlib import Path

import yaml

from factory.core import DATA

DIR = DATA / "music"  # the audio files and the manifest of what is installed
MANIFEST = DIR / "library.yaml"
STARTER = Path(__file__).with_name("starter.yaml")  # what `factory music fetch --starter` installs
_lock = threading.Lock()


def _manifest() -> list[dict]:
    data = yaml.safe_load(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else None
    if data is None:
        return []
    if not isinstance(data, list) or any(not isinstance(t, dict) or not isinstance(t.get("id"), str)
                                         or not isinstance(t.get("file"), str) for t in data):
        raise ValueError("Invalid music library manifest; the existing file was preserved.")
    return data


def tracks() -> list[dict]:
    return [t for t in _manifest() if (DIR / t["file"]).exists()]


def save(items: list[dict]) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    part = DIR / f".library-{uuid.uuid4().hex}.part"
    try:
        part.write_text(yaml.safe_dump(items, sort_keys=False, allow_unicode=True), encoding="utf-8")
        part.replace(MANIFEST)
    finally:
        part.unlink(missing_ok=True)


def upsert(track: dict) -> None:
    """Keep unavailable tracks in the manifest when another track is imported."""
    with _lock:
        save([t for t in _manifest() if t["id"] != track["id"]] + [track])


def pick(choice: str | None, mood_text: str = "") -> dict | None:
    """The episode's track: `music` naming a track id wins, "none" means silence, otherwise the track whose moods
    share the most words with the episode's mood text (ties go to the first track marked `default`)."""
    items = tracks()
    if not items or choice == "none":
        return None
    by_id = {t["id"]: t for t in items}
    if choice in by_id:
        return by_id[choice]
    words = set(re.findall(r"\w+", f"{choice or ''} {mood_text}".lower()))
    return max(
        items, key=lambda t: (len(words & set(" ".join(t.get("moods", [])).lower().split())), t.get("default", False))
    )
