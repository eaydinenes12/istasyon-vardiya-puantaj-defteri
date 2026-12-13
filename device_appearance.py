"""Device-local presentation preferences, independent of the desktop HTTP port."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


_LIMITS = {"vp-appearance": 512, "vp-workspace-brand-v1": 2_210_000,
           "vp-ring-position-v1": 160, "vp-dashboard": 10_000}


def directory(database):
    base = os.environ.get("LOCALAPPDATA") or Path.home() / ".config"
    identity = os.path.normcase(str(Path(database).resolve()))
    return Path(base) / "VardiyaPuantajUI" / hashlib.sha256(os.fsencode(identity)).hexdigest()[:24]


def _validate(key, value):
    if not isinstance(key, str) or key not in _LIMITS:
        raise ValueError("Bilinmeyen görünüm tercihi.")
    if value is None:
        return
    if not isinstance(value, str) or len(value.encode("utf-8")) > _LIMITS[key]:
        raise ValueError("Görünüm tercihi geçersiz veya çok büyük.")
    obj = json.loads(value)
    if not isinstance(obj, dict):
        raise ValueError("Görünüm tercihi nesne olmalıdır.")
    if key == "vp-appearance":
        valid = not obj.keys() - {"theme", "accent", "size", "palette"} and all(
            isinstance(v, str) and re.fullmatch(r"[a-z]{0,20}", v) for v in obj.values())
    elif key == "vp-ring-position-v1":
        valid = obj.keys() == {"x", "y"} and all(type(v) in (float, int) and 0 <= v <= 1 for v in obj.values())
    elif key == "vp-dashboard":
        valid = not obj.keys() - {"hidden", "order"} and all(
            isinstance(items, list) and len(items) <= 48 and
            all(isinstance(s, str) and 0 < len(s) <= 80 for s in items) for items in obj.values())
    else:
        valid = (not obj.keys() - {"mode", "name", "accent", "background", "watermark", "logo", "picture"}
                 and obj.get("mode") in ("none", "personal", "company")
                 and isinstance(obj.get("name", ""), str) and len(obj.get("name", "")) <= 60
                 and isinstance(obj.get("watermark", False), bool)
                 and all(isinstance(s, str) and (not s or re.fullmatch(r"#[a-fA-F0-9]{6}", s))
                         for s in (obj.get("accent", ""), obj.get("background", "")))
                 and all(isinstance(s, str) and len(s) <= 1_100_000 and
                         (not s or re.fullmatch(r"data:image/(?:webp|png);base64,[A-Za-z0-9+/]+={0,2}", s))
                         for s in (obj.get("picture", ""), obj.get("logo", ""))))
    if not valid:
        raise ValueError("Görünüm tercihindeki alanlar geçersiz.")


def save(folder, key, value):
    _validate(key, value)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (key + ".json")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write("null" if value is None else value)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load(folder):
    saved = {}
    for key, limit in _LIMITS.items():
        try:
            with (folder / (key + ".json")).open("rb") as handle:
                raw = handle.read(limit + 1)
        except FileNotFoundError:
            continue
        value = None if raw == b"null" else raw.decode("utf-8")
        _validate(key, value)
        saved[key] = value
    return saved
