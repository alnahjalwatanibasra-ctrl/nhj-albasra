"""User configuration and app paths."""
from __future__ import annotations
import json, os
from pathlib import Path

APP_NAME = "ArjifAlNahj"
BUILD_ID = "2026.12.01.1"
MODEL = "gemini-3.5-flash-lite"
APPDATA = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / APP_NAME
CONFIG_PATH = APPDATA / "config.json"
# Start the rebuilt app with an empty index while preserving the old trial database.
DB_PATH = APPDATA / "arjif_v2.db"
DEFAULT_KEY = Path.home() / "Desktop" / "ser" / "vision_key.txt"
DEFAULT_ARCHIVE = Path.home() / "Downloads" / "أرشيف-النهج"
CACHE_DIR = APPDATA / "cache" / "pages"

def load() -> dict:
    APPDATA.mkdir(parents=True, exist_ok=True)
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    cfg.setdefault("key_file", str(DEFAULT_KEY))
    cfg.setdefault("archive_dir", str(DEFAULT_ARCHIVE))
    cfg.setdefault("model", MODEL)
    # Restore the reading model after the temporary Stable1 configuration.
    if cfg["model"] == "gemini-3.6-flash" and not cfg.get("stable1_model_migrated"):
        cfg["model"] = MODEL
        cfg["stable1_model_migrated"] = True
    # Retire the old watcher and remove its empty, unused folder when possible.
    legacy_incoming=cfg.pop("incoming_dir", None)
    cfg.pop("watch_incoming", None)
    cfg.pop("poll_seconds", None)
    for old_path in (legacy_incoming, str(DEFAULT_ARCHIVE / "وارد")):
        if old_path:
            try: Path(old_path).rmdir()
            except OSError: pass
    return cfg

def save(cfg: dict) -> None:
    APPDATA.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
