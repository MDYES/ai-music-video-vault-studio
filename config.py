"""Dynamic path configuration for AI Video Vault — Alchemist Studio."""
from __future__ import annotations

import os
from pathlib import Path
import time


def resolve_paths() -> tuple[Path, Path]:
    """Resolve (VAULT_DIR, CATALOG_DIR) dynamically for macOS vault & automated tests."""
    env_vault = os.environ.get("AI_VAULT_DIR", "").strip()
    if env_vault:
        vault = Path(env_vault).expanduser().resolve()
        return vault, vault / "_catalog"

    local_dir = Path(__file__).resolve().parent
    if (local_dir / "catalog.db").exists() or local_dir.name == "_catalog":
        return local_dir.parent, local_dir

    default_vault = Path("/Users/marc/Documents/ai_music_video_vault")
    return default_vault, default_vault / "_catalog"


VAULT_DIR, CATALOG_DIR = resolve_paths()
DOWNLOADS_DIR = Path(os.environ.get("AI_DOWNLOADS_DIR", str(Path.home() / "Downloads"))).expanduser()

DB_PATH = CATALOG_DIR / "catalog.db"
JSON_PATH = CATALOG_DIR / "catalog.json"
MANIFEST_PATH = CATALOG_DIR / "agent_selection.json"
SCENES_JSON_PATH = CATALOG_DIR / "scenes.json"
SETTINGS_JSON_PATH = CATALOG_DIR / "studio_settings.json"

INBOX_DIR = VAULT_DIR / "00_inbox"
REFERENCES_CHAR_DIR = VAULT_DIR / "01_references" / "characters"
REFERENCES_ENV_DIR = VAULT_DIR / "01_references" / "environments"
REFERENCES_LOOK_DIR = VAULT_DIR / "01_references" / "style_looks"
STILLS_DIR = VAULT_DIR / "02_stills_keyframes"
CLIPS_DIR = VAULT_DIR / "03_video_clips" / "uncategorized_broll"
AUDIO_STEMS_DIR = VAULT_DIR / "04_audio_stems"
EXPORTS_DIR = VAULT_DIR / "05_exports"
HYPERFRAMES_STUDIO_PREFIX = "hf_studio_"
HYPERFRAMES_STUDIO_DIR = EXPORTS_DIR / "hyperframes_studio"  # Legacy fallback alias


def build_hyperframes_studio_dir(
    timestamp: str | int | None = None,
    exports_dir: Path | None = None,
) -> Path:
    """Return a unique HyperFrames Studio project folder (`05_exports/hf_studio_<timestamp>`)."""
    base = Path(exports_dir).expanduser().resolve() if exports_dir is not None else EXPORTS_DIR
    raw_stamp = str(timestamp).strip() if timestamp is not None and str(timestamp).strip() else str(int(time.time() * 1000))
    safe_stamp = "".join(ch for ch in raw_stamp if ch.isalnum() or ch in ("-", "_")) or str(int(time.time() * 1000))
    return base / f"{HYPERFRAMES_STUDIO_PREFIX}{safe_stamp}"

# Primary music directory is Marc's real 04_audio_stems folder; also discover _music/ if present
MUSIC_DIR = AUDIO_STEMS_DIR
LEGACY_MUSIC_DIR = VAULT_DIR / "_music"

PROJECTS_DIR = CATALOG_DIR / "projects"
CACHE_DIR = CATALOG_DIR / "cache"
SEGMENTS_CACHE_DIR = CACHE_DIR / "segments"
THUMBS_CACHE_DIR = CACHE_DIR / "thumbs"
MINI_PREVIEWS_DIR = CACHE_DIR / "mini_previews"
MCP_TMP_DIR = CACHE_DIR / "mcp_tmp"
SYNC_PROFILE_DIR = CATALOG_DIR / ".sync_profile"
SYNC_STATE_PATH = CATALOG_DIR / "cloud_sync_state.json"

SUPPORTED_AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".aiff"}


def ensure_dirs() -> None:
    """Create Marc's real vault folders & studio directories safely if missing."""
    for d in (
        CATALOG_DIR,
        INBOX_DIR,
        REFERENCES_CHAR_DIR,
        REFERENCES_ENV_DIR,
        REFERENCES_LOOK_DIR,
        STILLS_DIR,
        CLIPS_DIR,
        AUDIO_STEMS_DIR,
        EXPORTS_DIR,
        PROJECTS_DIR,
        CACHE_DIR,
        SEGMENTS_CACHE_DIR,
        THUMBS_CACHE_DIR,
        MINI_PREVIEWS_DIR,
        MCP_TMP_DIR,
        SYNC_PROFILE_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)
