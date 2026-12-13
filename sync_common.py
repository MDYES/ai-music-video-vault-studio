"""Shared Chrome CDP, Playwright, media validation, dedup/DB reconciliation & sync orchestration helpers."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Any, Callable
import urllib.parse
import urllib.request

import config
import db
import ingest
import mcp_importer

try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    sync_playwright = None  # type: ignore[assignment]
    HAS_PLAYWRIGHT = False

_JSON_SENTINEL = "__CLOUD_SYNC_JSON__:"
_STATUS_SENTINEL = "__CLOUD_SYNC_STATUS__:"
_PLAYWRIGHT_PY_CACHE: str | None = None
SHARED_CHROME_PROFILE_NAME = "chrome_sync_profile"
CHROME_CDP_PORT = 9222
CHROME_CDP_URL = f"http://127.0.0.1:{CHROME_CDP_PORT}"
CHROME_CDP_JSON_URL = f"{CHROME_CDP_URL}/json"
MAX_PLATFORM_LOGIN_WAIT_SEC = 45
MAX_SCROLL_STEPS = 15
MAX_STALE_SCROLL_ROUNDS = 2
MAX_RECENT_CREATIONS_PER_PLATFORM = 15

PLATFORM_CONFIGS: dict[str, dict[str, Any]] = {
    "kling": {
        "label": "Kling AI",
        "login_url": "https://kling.ai/app/user-assets/materials?ac=1",
        "assets_urls": [
            "https://kling.ai/app/user-assets/materials?ac=1",
        ],
        "host_hints": (
            "kling.ai",
            "klingai.com",
            "kuaishou.com",
            "kuaishou",
            "kwai.net",
            "kwai",
            "kling",
            "bs-cdn",
            "kwaicdn",
            "yximgs.com",
        ),
    },
    "google_flow": {
        "label": "Google Flow",
        "login_url": "https://labs.google/fx/tools/flow",
        "assets_urls": [
            "https://labs.google/fx/tools/flow",
        ],
        "host_hints": ("labs.google", "aisandbox-pa.googleapis.com", "googleusercontent.com", "googleapis.com"),
    },
}

_NON_MEDIA_WEB_EXT_RE = re.compile(
    r"\.(?:js|mjs|cjs|css|html?|svg|ico|woff2?|ttf|eot|otf|json|xml|map|txt|mp3|wav|m4a|aac|ogg|flac|opus)(?:$|[?#])",
    re.IGNORECASE,
)
_UI_ASSET_NOISE_RE = re.compile(
    r"(?:avatar|favicon|logo|icon|sprite|badge|emoji|placeholder|banner|thumb_ui|/static/assets/|fonts\.|/icons/)",
    re.IGNORECASE,
)
_MEDIA_EXT_HINT_RE = re.compile(
    r"\.(?:mp4|mov|m4v|webm|mkv|png|jpe?g|webp)(?:$|[?#])",
    re.IGNORECASE,
)
_PROMPT_KEYS = (
    "prompt",
    "promptText",
    "prompt_text",
    "rawPrompt",
    "raw_prompt",
    "originPrompt",
    "origin_prompt",
    "displayPrompt",
    "display_prompt",
    "translatedPrompt",
    "translated_prompt",
    "textPrompt",
    "text_prompt",
    "userPrompt",
    "user_prompt",
    "positivePrompt",
    "positive_prompt",
    "inputPrompt",
    "input_prompt",
    "description",
    "caption",
)
_ID_KEYS = (
    "workId",
    "work_id",
    "materialId",
    "material_id",
    "worksId",
    "works_id",
    "creativeId",
    "creative_id",
    "generationId",
    "generation_id",
    "taskId",
    "task_id",
    "clipId",
    "clip_id",
    "assetId",
    "asset_id",
    "elementId",
    "mediaId",
    "media_id",
    "id",
)
_GENERIC_REMOTE_FILENAMES = {
    "video",
    "image",
    "photo",
    "media",
    "output",
    "download",
    "result",
    "asset",
    "clip",
    "still",
    "file",
    "index",
    "default",
    "preview",
    "render",
    "original",
}

PLATFORM_ADAPTERS: dict[str, dict[str, Any]] = {}


def register_platform_adapter(platform: str, adapter: dict[str, Any]) -> None:
    """Register platform-specific hooks from sync_kling / sync_flow without circular top-level imports."""
    PLATFORM_ADAPTERS[platform] = dict(adapter)


def get_platform_adapter(platform: str) -> dict[str, Any]:
    """Return the registered adapter dict for a platform, lazily loading its module if needed."""
    adapter = PLATFORM_ADAPTERS.get(platform)
    if adapter is None:
        if platform == "kling":
            import sync_kling  # noqa: F401
        elif platform == "google_flow":
            import sync_flow  # noqa: F401
        adapter = PLATFORM_ADAPTERS.get(platform)
    return adapter or {}


def _adapter_call(platform: str, hook: str, *args: Any, default: Any = None, **kwargs: Any) -> Any:
    fn = get_platform_adapter(platform).get(hook)
    if callable(fn):
        return fn(*args, **kwargs)
    return default


def _cli_script_path() -> str:
    """Always target the public cloud_sync.py facade entrypoint for Playwright subprocesses."""
    return str(Path(__file__).resolve().with_name("cloud_sync.py"))


def _host_matches_domains(host: str, domains: tuple[str, ...]) -> bool:
    h = (host or "").strip().lower()
    if not h:
        return False
    return any(h == dom or h.endswith(f".{dom}") for dom in domains)


def validate_downloaded_media_file(
    file_path: Path,
    expected_media_type: str = "",
    content_type: str = "",
) -> tuple[bool, str]:
    """Validate downloaded bytes BEFORE saving into Vault/DB: reject 0-byte, HTML/SVG/JSON, corrupt images & invalid videos."""
    p = Path(file_path)
    if not p.exists():
        return False, "bestand ontbreekt"
    try:
        size = p.stat().st_size
    except OSError as exc:
        return False, f"onleesbaar bestand: {exc}"
    if size <= 0:
        return False, "0-byte bestand"

    ct_low = (content_type or "").split(";", 1)[0].strip().lower()
    if ct_low and (
        ct_low in ("text/html", "application/xhtml+xml", "application/json", "text/plain", "application/xml", "text/xml", "image/svg+xml")
        or ct_low.startswith(("text/", "audio/"))
    ):
        return False, f"ongeldig Content-Type ({ct_low})"

    if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus"):
        return False, f"audio-only bestand afgewezen ({p.suffix.lower()})"

    try:
        with p.open("rb") as fh:
            head = fh.read(512)
    except OSError as exc:
        return False, f"leesfout: {exc}"

    stripped = head.lstrip()
    low_head = stripped[:64].lower()
    if low_head.startswith((b"<!doctype", b"<html", b"<head", b"<body", b"<svg", b"<?xml", b"{\"error", b"{\"code", b"{\"message")):
        return False, "HTML/XML/SVG/JSON ontvangen in plaats van media"
    if (
        head.startswith((b"ID3", b"fLaC"))
        or (head.startswith(b"RIFF") and len(head) >= 12 and head[8:12] == b"WAVE")
        or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    ):
        return False, "audio-only data ontvangen in plaats van video/afbeelding"

    mtype = (expected_media_type or "").strip().lower()
    if mtype not in ("image", "video"):
        ext = p.suffix.lower()
        mtype = "image" if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".gif") else "video"

    if mtype == "image":
        try:
            from PIL import Image
            with Image.open(p) as im:
                im.verify()
                if not im.format:
                    return False, "onbekend afbeeldingsformaat"
        except Exception as exc:
            return False, f"corrupte afbeelding ({type(exc).__name__})"
        return True, "ok"

    # Video validation: non-HTML container magic bytes + ffprobe check when available
    has_video_magic = (
        (len(head) >= 8 and head[4:8] == b"ftyp")  # MP4 / MOV / M4V
        or head.startswith(b"\x1a\x45\xdf\xa3")    # WebM / MKV (EBML)
        or (head.startswith(b"RIFF") and len(head) >= 12 and head[8:12] == b"AVI ")  # AVI
        or head.startswith(b"OggS")                # Ogg
        or head.startswith(b"FLV")                 # FLV
        or head.startswith(b"\x00\x00\x01\xba")    # MPEG-PS
        or (len(head) >= 189 and head[0] == 0x47 and head[188] == 0x47)  # MPEG-TS
    )
    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        try:
            proc = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=codec_type",
                    "-of",
                    "csv=p=0",
                    str(p),
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0 and "video" in (proc.stdout or "").lower():
                return True, "ok"
            return False, "ffprobe vond geen geldige videostream"
        except Exception:
            if not has_video_magic:
                return False, "ongeldige videocontainer"
            return True, "ok"

    if not has_video_magic:
        return False, "ongeldige videocontainer (geen geldige magic bytes)"
    return True, "ok"


def _find_playwright_python(vault_dir: Path | None = None) -> str | None:
    """Locate a Python interpreter (preferring Vault _catalog/.venv) that can import playwright.sync_api."""
    global _PLAYWRIGHT_PY_CACHE
    if _PLAYWRIGHT_PY_CACHE and Path(_PLAYWRIGHT_PY_CACHE).exists():
        return _PLAYWRIGHT_PY_CACHE

    candidates: list[Path] = []
    if vault_dir is not None:
        v_res = Path(vault_dir).expanduser().resolve()
        candidates.append(v_res / "_catalog" / ".venv" / "bin" / "python3")
        candidates.append(v_res / ".venv" / "bin" / "python3")
    candidates.append(config.CATALOG_DIR / ".venv" / "bin" / "python3")
    candidates.append(config.VAULT_DIR / ".venv" / "bin" / "python3")
    candidates.append(Path(sys.executable))

    seen: set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen or not cand.exists():
            continue
        seen.add(key)
        try:
            proc = subprocess.run(
                [key, "-c", "import playwright.sync_api"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0:
                _PLAYWRIGHT_PY_CACHE = key
                return key
        except Exception:
            continue
    return None


def is_playwright_available(vault_dir: Path | None = None) -> bool:
    """Return True if Playwright is importable in the resolved runtime or Vault .venv."""
    return bool(_find_playwright_python(vault_dir=vault_dir))


def _parse_subprocess_json_output(stdout: str, stderr: str = "") -> dict[str, Any] | None:
    """Extract sentinel JSON dictionary emitted by cloud_sync CLI subprocesses."""
    for raw_line in reversed((stdout or "").splitlines()):
        line = raw_line.strip()
        if line.startswith(_JSON_SENTINEL):
            payload = line[len(_JSON_SENTINEL):].strip()
            try:
                parsed = json.loads(payload)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
    for raw_line in reversed((stdout or "").splitlines()):
        line = raw_line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
    _ = stderr
    return None


def _unwrap_nested_json_strings(node: Any, depth: int = 0) -> Any:
    """Unwrap up to 3 levels of JSON-encoded strings inside arrays/dicts (e.g. Google batchexecute & Kling taskInfo)."""
    if depth >= 3:
        return node
    if isinstance(node, list):
        return [_unwrap_nested_json_strings(el, depth=depth) for el in node]
    if isinstance(node, dict):
        return {k: _unwrap_nested_json_strings(v, depth=depth) for k, v in node.items()}
    if isinstance(node, str):
        s = node.strip()
        if len(s) >= 2 and s[0] in ("{", "[") and s[-1] in ("}", "]"):
            try:
                inner = json.loads(s)
                if isinstance(inner, (dict, list)):
                    return _unwrap_nested_json_strings(inner, depth=depth + 1)
            except Exception:
                return node
    return node


def _parse_json_response_text(raw_text: str) -> list[Any]:
    """Parse normal JSON as well as Google XSSI-prefixed ()]}') and batchexecute multi-chunk payloads."""
    cleaned = (raw_text or "").lstrip("\ufeff \t\r\n")
    if not cleaned:
        return []
    cleaned = re.sub(r"^\)\]\}'\s*\n?", "", cleaned)
    if not cleaned.strip():
        return []

    out: list[Any] = []
    try:
        parsed = json.loads(cleaned)
        out.append(_unwrap_nested_json_strings(parsed))
        return out
    except Exception:
        pass

    # Multi-chunk / length-prefixed JSON lines (Google batchexecute / NDJSON)
    for line in cleaned.splitlines():
        s = line.strip()
        if not s or s[0] not in ("{", "["):
            continue
        try:
            parsed = json.loads(s)
            out.append(_unwrap_nested_json_strings(parsed))
        except Exception:
            continue
    return out


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _state_path(vault_dir: Path | None = None) -> Path:
    if vault_dir is None:
        return config.SYNC_STATE_PATH
    return Path(vault_dir).expanduser().resolve() / "_catalog" / "cloud_sync_state.json"


def find_system_chrome() -> str | None:
    """Return executable path of genuine installed Google Chrome (never Playwright Chromium/CFT), or None."""
    candidates = [
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path.home() / "Applications" / "Google Chrome.app" / "Contents/MacOS/Google Chrome",
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    for cmd_name in ("google-chrome", "google-chrome-stable"):
        found = shutil.which(cmd_name)
        if found:
            return found
    return None


def shared_chrome_profile_dir(vault_dir: Path | None = None) -> Path:
    """Return the single shared persistent Google Chrome profile directory in _catalog/chrome_sync_profile."""
    cat_dir = config.CATALOG_DIR if vault_dir is None else Path(vault_dir).expanduser().resolve() / "_catalog"
    return cat_dir / SHARED_CHROME_PROFILE_NAME


def _profile_dir(
    platform: str,
    vault_dir: Path | None = None,
    channel: str | None = None,
) -> Path:
    clean = "google_flow" if platform in ("flow", "google_flow", "google-flow") else "kling"
    cat_dir = config.CATALOG_DIR if vault_dir is None else Path(vault_dir).expanduser().resolve() / "_catalog"
    if channel == "chrome":
        # Shared persistent Chrome profile for BOTH Kling and Google Flow in _catalog/chrome_sync_profile
        return cat_dir / SHARED_CHROME_PROFILE_NAME
    if clean == "kling":
        return cat_dir / "kling_browser_profile_chromium"
    if vault_dir is None:
        return config.SYNC_PROFILE_DIR / clean
    return cat_dir / ".sync_profile" / clean


def _platform_channel(platform: str, vault_dir: Path | None = None) -> str:
    state = load_sync_state(vault_dir=vault_dir)
    p_info = (state.get("platforms") or {}).get(platform) or {}
    return "chrome" if p_info.get("browser_channel") == "chrome" else ""


def load_sync_state(vault_dir: Path | None = None) -> dict[str, Any]:
    path = _state_path(vault_dir)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"platforms": {}}


def save_sync_state(state: dict[str, Any], vault_dir: Path | None = None) -> None:
    path = _state_path(vault_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def is_platform_connected(platform: str, vault_dir: Path | None = None) -> bool:
    state = load_sync_state(vault_dir=vault_dir)
    p_info = (state.get("platforms") or {}).get(platform) or {}
    if bool(p_info.get("needs_login")):
        return False
    ch = "chrome" if p_info.get("browser_channel") == "chrome" else ""
    prof = _profile_dir(platform, vault_dir=vault_dir, channel=ch or None)
    if bool(p_info.get("connected")) and prof.exists():
        return True
    if p_info:
        return False
    # Legacy fallback when no explicit platform state entry exists yet
    return (
        (_profile_dir(platform, vault_dir=vault_dir, channel="chrome") / "Default").exists()
        or (_profile_dir(platform, vault_dir=vault_dir) / "Default").exists()
    )


def _extract_prompt_from_dict(node: dict[str, Any], inherited_prompt: str = "") -> str:
    for k in _PROMPT_KEYS:
        val = node.get(k)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for sub_k in (
        "input",
        "inputs",
        "taskInfo",
        "task_info",
        "materialInfo",
        "material_info",
        "workInfo",
        "work_info",
        "creativeInfo",
        "detail",
        "extra",
        "ext",
        "meta",
        "config",
        "arguments",
        "argumentsList",
        "metadata",
        "params",
        "generateParams",
        "generationParams",
        "generationRequest",
    ):
        sub = node.get(sub_k)
        if isinstance(sub, str) and sub.strip().startswith(("{", "[")):
            try:
                sub = json.loads(sub)
            except Exception:
                sub = None
        if isinstance(sub, dict):
            nested = _extract_prompt_from_dict(sub, "")
            if nested:
                return nested
        elif isinstance(sub, list):
            for entry in sub:
                if isinstance(entry, dict):
                    ename = str(entry.get("name") or entry.get("key") or "").strip().lower()
                    if ename in ("prompt", "text_prompt", "textprompt", "user_prompt", "positive_prompt"):
                        val = str(entry.get("value") or entry.get("text") or "").strip()
                        if val:
                            return val
    return inherited_prompt.strip()


def _extract_id_from_dict(node: dict[str, Any], inherited_id: str = "") -> str:
    for k in _ID_KEYS:
        val = node.get(k)
        if val is not None and str(val).strip():
            return str(val).strip()
    for url_k in ("pageUrl", "page_url", "detailUrl", "detail_url", "itemUrl", "item_url", "href", "link"):
        u_val = node.get(url_k)
        if isinstance(u_val, str) and u_val.strip():
            wid = _adapter_call("kling", "extract_work_id_from_url", u_val, default="")
            if wid:
                return wid
    for sub_k in ("materialInfo", "material_info", "workInfo", "work_info", "taskInfo", "task_info", "detail"):
        sub = node.get(sub_k)
        if isinstance(sub, dict):
            for k in ("workId", "work_id", "materialId", "material_id", "taskId", "task_id"):
                val = sub.get(k)
                if val is not None and str(val).strip():
                    return str(val).strip()
    return inherited_id.strip()


def _is_candidate_media_url(url: str) -> bool:
    u = (url or "").strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        return False
    if _NON_MEDIA_WEB_EXT_RE.search(urllib.parse.urlsplit(u).path or ""):
        return False
    if _UI_ASSET_NOISE_RE.search(u):
        return False
    if _adapter_call("kling", "is_official_preset_url", u, default=False):
        return False
    if _adapter_call("google_flow", "is_public_showcase_url", u, default=False):
        return False
    low = u.lower()
    if _MEDIA_EXT_HINT_RE.search(low):
        return True
    if _adapter_call("kling", "is_cdn_media_url", u, default=False):
        return True
    return any(
        tok in low
        for tok in (
            "bs-cdn",
            "kling",
            "kwai.net",
            "kuaishou",
            "kwaicdn",
            "video",
            "creations",
            "storage.googleapis.com",
            "googleusercontent.com",
            "aisandbox",
            "media",
            "download",
        )
    )


def _append_unique_item(
    out: list[dict[str, Any]],
    seen_keys: dict[tuple[str, str], dict[str, Any]] | set[tuple[str, str]],
    item: dict[str, Any],
) -> None:
    url = str(item.get("url") or "").strip()
    sid = str(item.get("source_id") or "").strip()
    wid = str(item.get("work_id") or "").strip()
    if not url or not _is_candidate_media_url(url):
        return
    clean_url_path = urllib.parse.urlsplit(url).path
    dedup_key = ("sid", sid) if sid else ("path", clean_url_path)
    path_key = ("path", clean_url_path)
    wid_key = ("wid", wid) if (wid and str(item.get("platform") or "") == "kling") else None

    if isinstance(seen_keys, dict):
        existing = seen_keys.get(dedup_key) or (seen_keys.get(wid_key) if wid_key else None) or seen_keys.get(path_key)
        if existing is not None:
            new_prompt = str(item.get("prompt") or "").strip()
            old_prompt = str(existing.get("prompt") or "").strip()
            if len(new_prompt) > len(old_prompt):
                existing["prompt"] = new_prompt
            # Upgrade DOM/thumbnail image placeholder to true video when same Kling workId resolves as video
            if (
                wid_key is not None
                and str(existing.get("media_type") or "") == "image"
                and str(item.get("media_type") or "") == "video"
            ):
                existing["url"] = url
                existing["media_type"] = "video"
                existing["category"] = "video"
                existing["source_id"] = sid or f"kling:work:{wid}"
                if item.get("filename"):
                    existing["filename"] = item["filename"]
                seen_keys[("sid", existing["source_id"])] = existing
                seen_keys[path_key] = existing
            elif sid and not existing.get("source_id"):
                existing["source_id"] = sid
                seen_keys[dedup_key] = existing
            for tk in ("work_id", "material_id"):
                if item.get(tk) and not existing.get(tk):
                    existing[tk] = item[tk]
            if wid_key is not None:
                seen_keys[wid_key] = existing
            new_tags = mcp_importer._clean_tags(item.get("tags"))
            if new_tags:
                merged_tags = mcp_importer._clean_tags(list(existing.get("tags") or []) + new_tags)
                existing["tags"] = merged_tags
            return
        seen_keys[dedup_key] = item
        seen_keys[path_key] = item
        if wid_key is not None:
            seen_keys[wid_key] = item
        out.append(item)
        return

    legacy_key = (sid or clean_url_path, clean_url_path)
    if legacy_key in seen_keys:
        return
    seen_keys.add(legacy_key)
    out.append(item)


def _classify_skip_error_reason(err_text: str) -> str:
    low = (err_text or "").lower()
    if "ongeldige download" in low:
        m = re.search(r"ongeldige download[^(]*\(([^)]+)\)", err_text, re.IGNORECASE)
        if m and m.group(1).strip():
            return f"ongeldige download ({m.group(1).strip()})"
        return "ongeldige download"
    if "http " in low or "timeout" in low or "download" in low:
        return "downloadfout"
    if "geen media" in low or "missing url" in low:
        return "geen media-URL"
    return "importfout"


def _candidate_remote_filename(item: dict[str, Any]) -> str:
    """Extract a specific non-generic remote filename (if any) from item metadata or URL path."""
    raw_name = str(item.get("filename") or "").strip()
    if not raw_name:
        surl = str(item.get("url") or "").strip()
        if surl:
            raw_path = urllib.parse.unquote(urllib.parse.urlsplit(surl).path or "")
            raw_name = Path(raw_path).name
    if not raw_name:
        return ""
    p = Path(raw_name)
    ext = p.suffix.lower()
    stem = p.stem.strip().lower()
    if ext not in (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".png", ".jpg", ".jpeg", ".webp"):
        return ""
    if len(stem) < 6 or stem in _GENERIC_REMOTE_FILENAMES:
        return ""
    return p.name


def _find_existing_vault_asset(conn: Any, item: dict[str, Any]) -> dict[str, Any] | None:
    """Match a remote cloud creation against catalog.db on source_id, source_url, workId, and filename."""
    sid = str(item.get("source_id") or "").strip()
    surl = str(item.get("url") or "").strip()
    wid = str(item.get("work_id") or "").strip()
    plat = str(item.get("platform") or "").strip().lower()
    mtype = str(item.get("media_type") or "").strip().lower()

    existing = db.find_asset_by_source_or_hash(conn, source_id=sid, source_url=surl)
    if existing is not None:
        return existing

    if wid and plat == "kling" and mtype == "image":
        # Never import a thumbnail image if the real video for the same workId is already in Vault
        existing = db.find_asset_by_source_or_hash(conn, source_id=f"kling:work:{wid}")
        if existing is not None:
            return existing

    # Compare by workId against catalog.db source_id or filename (for manually downloaded Vault clips)
    if wid and len(wid) >= 6:
        try:
            rows = conn.execute(
                "SELECT * FROM media_assets WHERE lower(filename) LIKE ? OR lower(source_id) LIKE ? LIMIT 5",
                (f"%{wid.lower()}%", f"%:{wid.lower()}"),
            ).fetchall()
            for r in rows:
                rd = dict(r)
                rmt = str(rd.get("media_type") or "").strip().lower()
                if not mtype or rmt == mtype or (plat == "kling" and mtype == "image" and rmt == "video"):
                    return rd
        except Exception:
            pass

    # Compare by exact non-generic filename against catalog.db
    cand_fname = _candidate_remote_filename(item)
    if cand_fname:
        try:
            row = conn.execute(
                "SELECT * FROM media_assets WHERE lower(filename) = lower(?) LIMIT 1",
                (cand_fname,),
            ).fetchone()
            if row is not None:
                rd = dict(row)
                rmt = str(rd.get("media_type") or "").strip().lower()
                if not mtype or rmt == mtype:
                    return rd
        except Exception:
            pass

    return None


def _limit_newest_platform_items(
    items: list[dict[str, Any]],
    platform: str,
    max_items: int = MAX_RECENT_CREATIONS_PER_PLATFORM,
) -> list[dict[str, Any]]:
    """Enforce a strict per-platform cap of the newest N own creations (default 15)."""
    cap = max(0, int(max_items))
    if not items or cap == 0:
        return []
    if platform == "kling":
        indexed = list(enumerate(items))

        def _kling_sort_key(pair: tuple[int, dict[str, Any]]) -> tuple[int, int, int]:
            idx, it = pair
            wid_num = db._extract_numeric_work_id(
                str(it.get("source_id") or it.get("work_id") or ""),
                str(it.get("filename") or ""),
            )
            return (1 if wid_num > 0 else 0, wid_num, -idx)

        indexed.sort(key=_kling_sort_key, reverse=True)
        return [it for _, it in indexed[:cap]]
    return list(items[:cap])


def reconcile_cloud_items(
    conn: Any,
    items: list[dict[str, Any]],
    vault_dir: Path | None = None,
    downloader: Callable[[str, Path, int, str], tuple[Path, str]] | None = None,
    extraction_stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare remote items against ignored_remote_assets & catalog.db before downloading; validate bytes, import missing & enrich prompts."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    pre_dups = 0
    pre_enriched = 0
    ignored_skipped = 0
    ignored_keys = db.load_ignored_remote_keys(conn)
    missing_items: list[dict[str, Any]] = []
    skipped_reasons: dict[str, int] = {
        str(k): int(v)
        for k, v in ((extraction_stats or {}).get("skipped_reasons") or {}).items()
        if int(v) > 0
    }

    for item in items:
        sid = str(item.get("source_id") or "").strip()
        surl = str(item.get("url") or "").strip()
        fpath = str(item.get("file_path") or "").strip()
        if not surl and not fpath:
            skipped_reasons["geen media-URL"] = skipped_reasons.get("geen media-URL", 0) + 1
            continue

        if ignored_keys and db.is_remote_asset_ignored(
            conn,
            db.extract_asset_remote_keys(item),
            ignored_cache=ignored_keys,
        ):
            ignored_skipped += 1
            skipped_reasons["geblokkeerd/opgeruimd"] = skipped_reasons.get("geblokkeerd/opgeruimd", 0) + 1
            continue

        existing = _find_existing_vault_asset(conn, item)
        if existing is not None:
            pre_dups += 1
            tags_str = ", ".join(mcp_importer._clean_tags(item.get("tags")))
            if db.enrich_asset_prompt_if_better(
                conn,
                existing["file_id"],
                str(item.get("prompt") or ""),
                source_id=sid,
                source_url=surl,
                tags=tags_str,
                vault_dir=v_dir,
            ):
                pre_enriched += 1
            continue
        missing_items.append(item)

    validated_dl: Callable[[str, Path, int, str], tuple[Path, str]] | None = None
    if downloader is not None:
        def _validated_downloader(url: str, tmp_dir: Path, timeout: int = 30, media_type: str = "") -> tuple[Path, str]:
            dl_path, ext_or_type = downloader(url, tmp_dir, timeout, media_type)
            eff_type = "image" if (
                str(media_type).lower() in ("image", ".png", ".jpg", ".jpeg", ".webp")
                or str(ext_or_type).lower() in ("image", ".png", ".jpg", ".jpeg", ".webp")
            ) else (
                "video" if (
                    str(media_type).lower() in ("video", ".mp4", ".mov", ".webm", ".mkv")
                    or str(ext_or_type).lower() in ("video", ".mp4", ".mov", ".webm", ".mkv")
                ) else ""
            )
            ok, reason = validate_downloaded_media_file(Path(dl_path), expected_media_type=eff_type)
            if not ok:
                try:
                    Path(dl_path).unlink(missing_ok=True)
                except OSError:
                    pass
                raise ValueError(f"Ongeldige download overgeslagen ({reason}): {url}")
            return dl_path, ext_or_type
        validated_dl = _validated_downloader

    if missing_items:
        imp = mcp_importer.import_mcp_assets(
            conn,
            missing_items,
            vault_dir=v_dir,
            downloader=validated_dl,
        )
    else:
        imp = {
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "errors": [],
            "imported_ids": [],
        }

    imported_ids = list(imp.get("imported_ids") or [])
    imported_videos = 0
    imported_images = 0
    if imported_ids:
        placeholders = ",".join("?" for _ in imported_ids)
        try:
            rows = conn.execute(
                f"SELECT media_type FROM media_assets WHERE file_id IN ({placeholders})",
                tuple(imported_ids),
            ).fetchall()
            for row in rows:
                mt = str(row[0] or "").strip().lower()
                if mt == "image":
                    imported_images += 1
                else:
                    imported_videos += 1
        except Exception:
            imported_videos = sum(1 for it in missing_items if it.get("media_type") == "video")
            imported_images = sum(1 for it in missing_items if it.get("media_type") == "image")

    imp_errors = list(imp.get("errors") or [])
    for err in imp_errors:
        rk = _classify_skip_error_reason(str(err))
        skipped_reasons[rk] = skipped_reasons.get(rk, 0) + 1

    rec: dict[str, Any] = {
        "found_remote": len(items),
        "json_items_intercepted": int((extraction_stats or {}).get("json_items_intercepted", len(items))),
        "imported": int(imp.get("imported", 0)),
        "imported_videos": imported_videos,
        "imported_images": imported_images,
        "duplicates": pre_dups + int(imp.get("duplicates", 0)),
        "prompts_enriched": pre_enriched + int(imp.get("prompts_enriched", 0)),
        "ignored_skipped": ignored_skipped,
        "skipped": sum(int(v) for v in skipped_reasons.values()),
        "skipped_reasons": skipped_reasons,
        "errors": imp_errors,
        "imported_ids": imported_ids,
    }
    return rec


def _page_needs_user_auth(
    url: str,
    body_text: str,
    platform: str = "",
    page_signals: dict[str, Any] | None = None,
) -> bool:
    """Detect login redirects, SPA login modals (Kling/Flow), or unauthenticated sessions before scraping."""
    low_url = (url or "").lower()
    low_body = (body_text or "")[:4000].lower()
    sig = page_signals if isinstance(page_signals, dict) else {}

    if any(tok in low_url for tok in ("accounts.google.com", "servicelogin", "/login", "/signin", "/sign-in", "oauth", "/auth/")):
        return True
    if any(
        tok in low_body
        for tok in (
            "sign in to continue",
            "log in to continue",
            "please sign in",
            "please log in",
            "sign in with google",
            "continue with google",
            "sign in with email",
            "sign in for free credits",
            "verify you are human",
            "captcha",
            "turnstile",
        )
    ):
        return True

    if sig.get("has_login_video") or sig.get("has_password_input"):
        return True

    if platform == "kling":
        if low_url and not _adapter_call("kling", "is_user_assets_page_url", url, default=False):
            return True
        if sig.get("has_signin_cta"):
            return True
        if any(
            tok in low_body
            for tok in ("welcome to kling", "log in / sign up", "sign in / sign up", "sign in to view your assets")
        ):
            return True
    elif platform == "google_flow":
        has_logged_in_signal = bool(
            sig.get("has_project_links")
            or sig.get("has_google_profile_icon")
            or sig.get("has_flow_api_responses")
        )
        if low_url and not _adapter_call("google_flow", "is_personal_project_url", url, default=False):
            if sig.get("has_signin_cta") and not has_logged_in_signal:
                return True
            if sig.get("has_google_auth_cookie") is False and not has_logged_in_signal:
                return True

    return False


def _fetch_chrome_cdp_targets(
    cdp_url: str = CHROME_CDP_URL,
    timeout: float = 1.5,
) -> list[dict[str, Any]] | None:
    """Query Chrome's local CDP /json endpoint via urllib.request; return list of targets if active, else None."""
    endpoint = f"{cdp_url.rstrip('/')}/json"
    try:
        with urllib.request.urlopen(endpoint, timeout=max(0.5, float(timeout))) as resp:
            if getattr(resp, "status", 200) >= 400:
                return None
            raw = resp.read().decode("utf-8", errors="ignore")
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return None


def _is_cdp_auth_redirect_url(url: str) -> bool:
    """Return True if a Chrome tab URL is currently on a Google/Kling sign-in or OAuth redirect."""
    low = (url or "").strip().lower()
    if not low or low.startswith(("about:", "chrome:", "chrome-extension:", "devtools:")):
        return True
    return any(
        tok in low
        for tok in (
            "accounts.google.com",
            "consent.google.com",
            "servicelogin",
            "/login",
            "/signin",
            "/sign-in",
            "oauth",
            "/auth/",
        )
    )


def _cdp_targets_past_login_redirects(
    targets: list[dict[str, Any]],
    urls: list[str],
) -> bool:
    """Inspect /json page targets without attaching CDP yet; return True once targets are past login redirects."""
    page_urls = [
        str(t.get("url") or "").strip()
        for t in (targets or [])
        if isinstance(t, dict) and str(t.get("type") or "page").lower() == "page"
    ]
    if not page_urls:
        return False
    if any(
        any(
            tok in u.lower()
            for tok in ("accounts.google.com", "consent.google.com", "servicelogin", "/login", "/signin", "/sign-in", "oauth")
        )
        for u in page_urls
    ):
        return False
    want_kling = any("kling.ai" in u.lower() or "klingai.com" in u.lower() for u in urls)
    want_flow = any("labs.google" in u.lower() for u in urls)
    if want_kling and not any("kling.ai" in u.lower() or "klingai.com" in u.lower() for u in page_urls):
        return False
    if want_flow and not any("labs.google" in u.lower() for u in page_urls):
        return False
    return True


def _find_or_open_platform_tab(
    context: Any,
    platform: str,
    target_url: str,
) -> tuple[Any, bool]:
    """Reuse an existing Kling or Google Flow tab inside the attached Chrome context, or open a new tab in it."""
    try:
        live_pages = [p for p in getattr(context, "pages", []) if not p.is_closed()]
    except Exception:
        live_pages = []

    best_page: Any = None
    fallback_page: Any = None
    for page in live_pages:
        try:
            u = (page.url or "").strip()
        except Exception:
            u = ""
        low = u.lower()
        if platform == "kling":
            if _adapter_call("kling", "is_user_assets_page_url", u, default=False):
                best_page = page
                break
            if fallback_page is None and ("kling.ai" in low or "klingai.com" in low):
                fallback_page = page
        elif platform == "google_flow":
            if _adapter_call("google_flow", "is_personal_project_url", u, default=False):
                best_page = page
                break
            if fallback_page is None and "labs.google" in low:
                fallback_page = page
        else:
            if target_url and low.startswith(target_url.lower().split("?", 1)[0]):
                best_page = page
                break

    reused = best_page or fallback_page
    if reused is not None:
        return reused, True
    return context.new_page(), False


def _connect_existing_chrome_cdp(
    urls: list[str] | tuple[str, ...],
    profile_dir: Path | str,
    pw: Any = None,
    cdp_url: str = CHROME_CDP_URL,
    wait_for_login: bool = True,
    timeout_sec: int = MAX_PLATFORM_LOGIN_WAIT_SEC,
    poll_interval_sec: float = 2.0,
    status_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Attach Playwright over CDP to an already-open Chrome on port 9222, or launch real macOS Chrome via `open -na` and wait via /json before attaching."""
    url_list = [str(u).strip() for u in (urls or []) if str(u).strip()]
    prof_path = Path(profile_dir).expanduser().resolve()
    prof_path.mkdir(parents=True, exist_ok=True)
    interval = max(0.05, float(poll_interval_sec))
    capped_timeout = max(5.0, min(float(timeout_sec), float(MAX_PLATFORM_LOGIN_WAIT_SEC)))
    deadline = time.monotonic() + capped_timeout

    targets = _fetch_chrome_cdp_targets(cdp_url=cdp_url)
    reused_existing = targets is not None

    if not reused_existing:
        # Only when port 9222 is NOT running yet: launch genuine macOS Google Chrome with remote debugging enabled
        cmd = [
            "open",
            "-na",
            "Google Chrome",
            "--args",
            f"--user-data-dir={prof_path}",
            f"--remote-debugging-port={CHROME_CDP_PORT}",
            *url_list,
        ]
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _emit_sync_status(
            "waiting_login",
            "Wachten op login in Chrome… zodra je bent ingelogd start de vergelijking en sync automatisch",
            status_cb=status_cb,
        )
        while time.monotonic() < deadline:
            targets = _fetch_chrome_cdp_targets(cdp_url=cdp_url)
            if targets is not None:
                if not wait_for_login or _cdp_targets_past_login_redirects(targets, url_list):
                    break
                _emit_sync_status(
                    "waiting_login",
                    "Wachten op login in Chrome… zodra je bent ingelogd start de vergelijking en sync automatisch",
                    status_cb=status_cb,
                )
            time.sleep(min(interval, max(0.05, deadline - time.monotonic())))

        if targets is None:
            raise RuntimeError(
                f"Google Chrome debugpoort {CHROME_CDP_PORT} ({cdp_url}/json) reageerde niet binnen {int(timeout_sec)}s."
            )

    if pw is None:
        raise RuntimeError("Playwright-instantie (pw) ontbreekt voor connect_over_cdp.")

    browser = pw.chromium.connect_over_cdp(cdp_url)
    contexts = list(getattr(browser, "contexts", []) or [])
    if not contexts:
        raise RuntimeError(f"Geen actieve Chrome-context gevonden op {cdp_url}.")
    context = contexts[0]
    return {
        "browser": browser,
        "context": context,
        "reused_existing": reused_existing,
        "cdp_url": cdp_url,
        "profile_dir": str(prof_path),
    }


def _connect_platform_in_process(
    platform: str,
    timeout_sec: int = 240,
    vault_dir: Path | None = None,
) -> dict[str, Any]:
    """Attach to genuine Chrome via CDP (port 9222) and verify login without ever spawning a Playwright Chromium binary."""
    if platform not in PLATFORM_CONFIGS:
        return {"platform": platform, "connected": False, "error": f"Onbekend platform: {platform}"}
    if not HAS_PLAYWRIGHT:
        return {
            "platform": platform,
            "connected": False,
            "error": (
                f"Playwright niet geïnstalleerd in {sys.executable}. "
                "Draai ./install_to_mac_vault.sh --reinstall-pip"
            ),
        }

    cfg = PLATFORM_CONFIGS[platform]
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    prof = shared_chrome_profile_dir(v_dir)
    prof.mkdir(parents=True, exist_ok=True)
    connected = False
    saw_target_domain = False

    with sync_playwright() as pw:
        cdp = _connect_existing_chrome_cdp(
            [cfg["login_url"]],
            prof,
            pw=pw,
            wait_for_login=True,
            timeout_sec=timeout_sec,
            poll_interval_sec=2.0,
        )
        browser = cdp["browser"]
        ctx = cdp["context"]
        try:
            page, reused_tab = _find_or_open_platform_tab(ctx, platform, cfg["login_url"])
            if not reused_tab:
                try:
                    page.goto(cfg["login_url"], wait_until="domcontentloaded", timeout=35000)
                except Exception:
                    pass
            wait_res = wait_for_logged_in_sessions(
                ctx,
                {platform: page},
                timeout_sec=min(int(timeout_sec), MAX_PLATFORM_LOGIN_WAIT_SEC),
                poll_interval_sec=2.0,
            )
            connected = platform in (wait_res.get("ready_platforms") or [])
            saw_target_domain = connected
        finally:
            try:
                for p in list(getattr(ctx, "pages", []) or []):
                    _clear_browser_banner(p)
            except Exception:
                pass
            try:
                # Disconnect CDP ONLY — never close the user's Chrome window or tabs
                browser.close()
            except Exception:
                pass

    state = load_sync_state(vault_dir=v_dir)
    plats = state.setdefault("platforms", {})
    prev = plats.get(platform) or {}
    plats[platform] = {
        "connected": connected,
        "needs_login": (not connected),
        "browser_channel": "chrome",
        "connected_at": _utc_now() if connected else prev.get("connected_at", ""),
        "last_sync_at": prev.get("last_sync_at", ""),
    }
    save_sync_state(state, vault_dir=v_dir)
    return {
        "platform": platform,
        "connected": connected,
        "browser_channel": "chrome",
        "profile_dir": str(prof),
        "saw_target_domain": saw_target_domain,
        "error": "" if connected else f"Login voor {cfg['label']} niet afgerond.",
    }


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _terminate_pid_gracefully(pid: int, timeout_sec: float = 6.0) -> None:
    """Ask a spawned Vault login Chrome process to quit cleanly so SQLite cookies flush and locks release."""
    if not _is_pid_alive(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except Exception:
        return

    deadline = time.monotonic() + max(0.5, float(timeout_sec))
    while time.monotonic() < deadline:
        if not _is_pid_alive(pid):
            return
        time.sleep(0.2)
    try:
        if _is_pid_alive(pid):
            os.kill(pid, signal.SIGKILL)
    except Exception:
        pass


def _cleanup_stale_singleton_locks(prof: Path) -> None:
    """Remove Chromium Singleton* lock files only when no live PID owns SingletonLock."""
    lock_path = prof / "SingletonLock"
    if lock_path.is_symlink() or lock_path.exists():
        try:
            target = os.readlink(lock_path) if lock_path.is_symlink() else ""
            m = re.search(r"-(\d+)$", target)
            if m and _is_pid_alive(int(m.group(1))):
                return
        except Exception:
            pass
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        p = prof / name
        if p.is_symlink() or p.exists():
            try:
                p.unlink()
            except Exception:
                pass


def get_pending_chrome_login(platform: str, vault_dir: Path | None = None) -> dict[str, Any] | None:
    """Return pending interactive system-Chrome login metadata if present."""
    state = load_sync_state(vault_dir=vault_dir)
    entry = (state.get("pending_logins") or {}).get(platform)
    return entry if isinstance(entry, dict) and entry else None


def start_chrome_login(platform: str, vault_dir: Path | None = None) -> dict[str, Any]:
    """Launch genuine installed Google Chrome (non-automated) into an isolated Vault profile for 1-time login."""
    if platform not in PLATFORM_CONFIGS:
        return {"platform": platform, "started": False, "error": f"Onbekend platform: {platform}"}
    chrome_bin = find_system_chrome()
    if not chrome_bin:
        return {"platform": platform, "started": False, "error": "Google Chrome niet gevonden."}

    cfg = PLATFORM_CONFIGS[platform]
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    prof = _profile_dir(platform, vault_dir=v_dir, channel="chrome")
    prof.mkdir(parents=True, exist_ok=True)

    state = load_sync_state(vault_dir=v_dir)
    pending = (state.get("pending_logins") or {}).get(platform)
    if isinstance(pending, dict) and pending.get("pid"):
        _terminate_pid_gracefully(int(pending["pid"]), timeout_sec=3.0)
    _cleanup_stale_singleton_locks(prof)

    try:
        proc = subprocess.Popen(
            [
                chrome_bin,
                f"--user-data-dir={prof}",
                f"--remote-debugging-port={CHROME_CDP_PORT}",
                "--no-first-run",
                "--no-default-browser-check",
                cfg["login_url"],
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as exc:
        return {"platform": platform, "started": False, "error": f"Kon Google Chrome niet openen: {exc}"}

    state.setdefault("pending_logins", {})[platform] = {
        "pid": int(proc.pid),
        "profile_dir": str(prof),
        "started_at": _utc_now(),
        "browser_channel": "chrome",
    }
    save_sync_state(state, vault_dir=v_dir)
    return {
        "platform": platform,
        "started": True,
        "pid": int(proc.pid),
        "profile_dir": str(prof),
        "browser_channel": "chrome",
        "error": "",
    }


def cancel_chrome_login(platform: str, vault_dir: Path | None = None) -> None:
    """Cancel an in-progress Chrome login, closing the spawned Vault Chrome PID if still open."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    state = load_sync_state(vault_dir=v_dir)
    pending = (state.get("pending_logins") or {}).pop(platform, None)
    if isinstance(pending, dict) and pending.get("pid"):
        _terminate_pid_gracefully(int(pending["pid"]), timeout_sec=4.0)
    save_sync_state(state, vault_dir=v_dir)


def finish_chrome_login(platform: str, vault_dir: Path | None = None) -> dict[str, Any]:
    """Finalize system-Chrome login: close tracked Chrome PID cleanly, verify profile files, and mark connected."""
    if platform not in PLATFORM_CONFIGS:
        return {"platform": platform, "connected": False, "error": f"Onbekend platform: {platform}"}
    cfg = PLATFORM_CONFIGS[platform]
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    state = load_sync_state(vault_dir=v_dir)
    pending = (state.get("pending_logins") or {}).pop(platform, None)
    if isinstance(pending, dict) and pending.get("pid"):
        _terminate_pid_gracefully(int(pending["pid"]), timeout_sec=6.0)

    prof = _profile_dir(platform, vault_dir=v_dir, channel="chrome")
    def_dir = prof / "Default"
    has_data = def_dir.exists() and any(
        (def_dir / rel).exists()
        for rel in ("Network/Cookies", "Cookies", "Preferences")
    )
    ok = bool(has_data)

    plats = state.setdefault("platforms", {})
    prev = plats.get(platform) or {}
    plats[platform] = {
        "connected": ok,
        "needs_login": (not ok),
        "browser_channel": "chrome",
        "connected_at": _utc_now() if ok else prev.get("connected_at", ""),
        "last_sync_at": prev.get("last_sync_at", ""),
    }
    save_sync_state(state, vault_dir=v_dir)
    return {
        "platform": platform,
        "connected": ok,
        "browser_channel": "chrome",
        "profile_dir": str(prof),
        "error": "" if ok else (
            f"Chrome-profiel voor {cfg['label']} niet gevonden — log eerst in en klik daarna op Afronden."
        ),
    }


def connect_platform_interactive(
    platform: str,
    timeout_sec: int = 240,
    vault_dir: Path | None = None,
    use_subprocess: bool = True,
    prefer_system_chrome: bool = True,
) -> dict[str, Any]:
    """Open genuine Chrome (when available) or visible Chromium once so the user signs into Kling or Flow cleanly."""
    if platform not in PLATFORM_CONFIGS:
        return {"platform": platform, "connected": False, "error": f"Onbekend platform: {platform}"}

    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    if prefer_system_chrome and find_system_chrome():
        sres = start_chrome_login(platform, vault_dir=v_dir)
        if not sres.get("started"):
            return {"platform": platform, "connected": False, "error": str(sres.get("error") or "Kon Chrome niet starten.")}
        pid = int(sres.get("pid") or 0)
        deadline = time.monotonic() + max(30, int(timeout_sec))
        while time.monotonic() < deadline and _is_pid_alive(pid):
            time.sleep(0.8)
        return finish_chrome_login(platform, vault_dir=v_dir)

    if not use_subprocess:
        return _connect_platform_in_process(platform, timeout_sec=timeout_sec, vault_dir=v_dir)

    py_exe = _find_playwright_python(vault_dir=v_dir)
    if not py_exe:
        return {
            "platform": platform,
            "connected": False,
            "error": (
                f"Playwright niet gevonden in .venv of {sys.executable}. "
                "Draai ./install_to_mac_vault.sh --reinstall-pip"
            ),
        }

    cmd = [
        py_exe,
        _cli_script_path(),
        "--login",
        platform,
        "--chromium-only",
        "--vault-dir",
        str(v_dir),
        "--timeout",
        str(max(30, int(timeout_sec))),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=max(60, int(timeout_sec) + 30),
        )
    except subprocess.TimeoutExpired:
        return {
            "platform": platform,
            "connected": False,
            "error": "Inlogvenster is verlopen (timeout) — probeer opnieuw en sluit het browservenster zodra je bent ingelogd.",
        }
    except Exception as exc:
        return {"platform": platform, "connected": False, "error": f"Kon login-browser niet starten: {exc}"}

    parsed = _parse_subprocess_json_output(proc.stdout, proc.stderr)
    if parsed is not None:
        return parsed
    err_tail = (proc.stderr or proc.stdout or "").strip()[-350:]
    return {
        "platform": platform,
        "connected": False,
        "error": f"Login-proces gaf geen geldige status terug: {err_tail or 'onbekende fout'}",
    }


def _emit_sync_status(
    phase: str,
    message: str,
    status_cb: Callable[[dict[str, Any]], None] | None = None,
    **extra: Any,
) -> None:
    """Emit structured live progress to callback (in-process) and stderr sentinel (subprocess)."""
    payload: dict[str, Any] = {"phase": phase, "message": message}
    payload.update(extra)
    if status_cb is not None:
        try:
            status_cb(payload)
        except Exception:
            pass
    try:
        sys.stderr.write(_STATUS_SENTINEL + json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def _settle_page_dom(page: Any, wait_ms: int = 2000) -> None:
    """Wait for domcontentloaded + bounded settle (max 3s) without blocking on idle network streams."""
    capped_ms = max(100, min(int(wait_ms), 3000))
    try:
        page.wait_for_load_state("domcontentloaded", timeout=capped_ms)
    except Exception:
        pass
    try:
        page.wait_for_timeout(capped_ms)
    except Exception:
        pass


def _set_browser_banner(page: Any, message: str, tone: str = "info") -> None:
    """Create or live-update the in-browser AI Video Vault status banner on a Chrome tab."""
    if page is None:
        return
    try:
        if hasattr(page, "is_closed") and page.is_closed():
            return
    except Exception:
        return
    if tone == "ok":
        css = (
            "position:fixed;top:10px;left:50%;transform:translateX(-50%);z-index:2147483647;"
            "background:#052e16;color:#4ade80;border:1.5px solid #4ade80;border-radius:8px;"
            "padding:8px 14px;font:600 13px/1.3 -apple-system,sans-serif;"
            "box-shadow:0 8px 24px rgba(0,0,0,0.55);pointer-events:none;"
        )
    elif tone == "warn":
        css = (
            "position:fixed;top:10px;left:50%;transform:translateX(-50%);z-index:2147483647;"
            "background:#2a1800;color:#fbbf24;border:1.5px solid #f59e0b;border-radius:8px;"
            "padding:8px 14px;font:600 13px/1.3 -apple-system,sans-serif;"
            "box-shadow:0 8px 24px rgba(0,0,0,0.55);pointer-events:none;"
        )
    else:
        css = (
            "position:fixed;top:10px;left:50%;transform:translateX(-50%);z-index:2147483647;"
            "background:#09090b;color:#22d3ee;border:1.5px solid #22d3ee;border-radius:8px;"
            "padding:8px 14px;font:600 13px/1.3 -apple-system,sans-serif;"
            "box-shadow:0 8px 24px rgba(0,0,0,0.55);pointer-events:none;"
        )
    try:
        page.evaluate(
            """({ msg, css }) => {
                if (!document.body) return;
                let bar = document.getElementById('__vault_sync_hint');
                if (!bar) {
                    bar = document.createElement('div');
                    bar.id = '__vault_sync_hint';
                    document.body.appendChild(bar);
                }
                bar.textContent = msg;
                bar.style.cssText = css;
            }""",
            {"msg": str(message), "css": css},
        )
    except Exception:
        pass


def _clear_browser_banner(page: Any) -> None:
    """Always remove the in-browser #__vault_sync_hint banner when done or timed out."""
    if page is None:
        return
    try:
        if hasattr(page, "is_closed") and page.is_closed():
            return
    except Exception:
        return
    try:
        page.evaluate(
            """() => {
                const el = document.getElementById('__vault_sync_hint');
                if (el && el.parentNode) el.parentNode.removeChild(el);
            }"""
        )
    except Exception:
        pass


def detect_page_login_signals(
    page_obj: Any,
    ctx: Any,
    platform: str,
    captured_payloads: list[Any] | None = None,
) -> dict[str, Any]:
    """Inspect visible DOM, Google profile icon, personal Flow API responses & auth cookies to verify real login state."""
    signals: dict[str, Any] = {
        "has_login_video": False,
        "has_password_input": False,
        "has_signin_cta": False,
        "has_project_links": False,
        "has_google_profile_icon": False,
        "has_flow_api_responses": False,
        "has_google_auth_cookie": None,
    }
    try:
        dom_sig = page_obj.evaluate(
            """() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 4 && r.height > 4;
                };
                let hasLoginVideo = false;
                document.querySelectorAll('video, video source').forEach(v => {
                    const s = String(v.currentSrc || v.src || v.getAttribute('src') || '').toLowerCase();
                    if (s.includes('/login/')) hasLoginVideo = true;
                });
                let hasPasswordInput = false;
                document.querySelectorAll('input[type="password"]').forEach(inp => {
                    if (isVisible(inp)) hasPasswordInput = true;
                });
                let hasSigninCta = false;
                const ctaRe = /^(?:sign\\s*in|log\\s*in|inloggen|sign\\s*in\\s*with\\s*google|continue\\s*with\\s*google|sign\\s*in\\s*with\\s*email|sign\\s*in\\s*\\/\\s*sign\\s*up|log\\s*in\\s*\\/\\s*sign\\s*up)$/i;
                document.querySelectorAll('button, a, [role="button"]').forEach(el => {
                    if (!isVisible(el)) return;
                    const txt = String(el.innerText || el.textContent || '').trim();
                    if (txt && txt.length <= 40 && ctaRe.test(txt)) {
                        hasSigninCta = true;
                    }
                });
                const hasProjectLinks = document.querySelectorAll('a[href*="/project/"], a[href*="/projects"]').length > 0;
                let hasGoogleProfileIcon = false;
                const profileSels = [
                    'a[href*="accounts.google.com/SignOutOptions"]',
                    'a[aria-label*="Google Account" i]',
                    'button[aria-label*="Google Account" i]',
                    '[aria-label*="Google-account" i]',
                    '[data-ogsr-up]',
                    'img[src*="lh3.googleusercontent.com"]',
                    'img[src*="googleusercontent.com/a/"]',
                    '[data-testid*="profile" i]',
                    '[data-testid*="avatar" i]',
                ];
                for (const sel of profileSels) {
                    document.querySelectorAll(sel).forEach(el => {
                        if (!isVisible(el)) return;
                        if (el.tagName === 'IMG') {
                            const r = el.getBoundingClientRect();
                            if (r.width >= 16 && r.width <= 96 && r.height >= 16 && r.height <= 96) {
                                hasGoogleProfileIcon = true;
                            }
                        } else {
                            hasGoogleProfileIcon = true;
                        }
                    });
                    if (hasGoogleProfileIcon) break;
                }
                return {
                    has_login_video: hasLoginVideo,
                    has_password_input: hasPasswordInput,
                    has_signin_cta: hasSigninCta,
                    has_project_links: hasProjectLinks,
                    has_google_profile_icon: hasGoogleProfileIcon,
                };
            }"""
        )
        if isinstance(dom_sig, dict):
            signals.update(dom_sig)
    except Exception:
        pass
    if platform == "google_flow":
        if captured_payloads:
            signals["has_flow_api_responses"] = any(
                isinstance(entry, dict)
                and _adapter_call("google_flow", "is_personal_api_url", str(entry.get("_source_url") or ""), default=False)
                for entry in captured_payloads
            )
        if ctx is not None:
            try:
                g_cookies = ctx.cookies()
                auth_names = {"SID", "HSID", "SSID", "APISID", "SAPISID", "__Secure-1PSID", "__Secure-3PSID"}
                signals["has_google_auth_cookie"] = any(
                    str(c.get("name") or "") in auth_names
                    and "google" in str(c.get("domain") or "").lower()
                    for c in g_cookies
                )
            except Exception:
                pass
    return signals


def is_platform_page_authenticated(
    url: str,
    body_text: str,
    platform: str,
    page_signals: dict[str, Any] | None = None,
) -> bool:
    """Return True ONLY when the tab is past the login screen and has a valid logged-in session."""
    raw_url = (url or "").strip()
    if not raw_url or raw_url.startswith(("about:", "chrome:", "data:")):
        return False
    sig = page_signals if isinstance(page_signals, dict) else {}
    if _page_needs_user_auth(raw_url, body_text, platform=platform, page_signals=sig):
        return False
    parsed = urllib.parse.urlsplit(raw_url)
    host = (parsed.hostname or "").lower()
    if platform == "kling":
        return bool(_adapter_call("kling", "is_user_assets_page_url", raw_url, default=False))
    if platform == "google_flow":
        if not (host == "labs.google" or host.endswith(".labs.google")):
            return False
        if _adapter_call("google_flow", "is_personal_project_url", raw_url, default=False):
            return True
        return bool(
            sig.get("has_project_links")
            or sig.get("has_google_profile_icon")
            or sig.get("has_flow_api_responses")
            or sig.get("has_google_auth_cookie")
        )
    return False


def wait_for_logged_in_sessions(
    ctx: Any,
    pages_by_platform: dict[str, Any],
    timeout_sec: float = MAX_PLATFORM_LOGIN_WAIT_SEC,
    poll_interval_sec: float = 2.0,
    status_cb: Callable[[dict[str, Any]], None] | None = None,
    payloads_by_platform: dict[str, list[Any]] | None = None,
) -> dict[str, Any]:
    """Poll target Chrome tab(s) up to MAX_PLATFORM_LOGIN_WAIT_SEC (45s) max; auto-advance Flow landing page & always clear banners on timeout."""
    platforms = [p for p in pages_by_platform.keys() if p in PLATFORM_CONFIGS]
    ready: dict[str, bool] = {p: False for p in platforms}
    closed: dict[str, bool] = {p: False for p in platforms}
    last_nav_attempt: dict[str, float] = {}
    effective_timeout = max(0.1, min(float(timeout_sec), float(MAX_PLATFORM_LOGIN_WAIT_SEC)))
    deadline = time.monotonic() + effective_timeout
    interval = max(0.05, float(poll_interval_sec))
    labels_txt = " & ".join(PLATFORM_CONFIGS[p]["label"] for p in platforms) or "Chrome"

    _emit_sync_status(
        "waiting_login",
        f"Wachten op login in Chrome ({labels_txt}, max. {int(round(effective_timeout))}s)… zodra je bent ingelogd start de vergelijking en sync automatisch",
        status_cb=status_cb,
        ready_platforms=[],
        pending_platforms=list(platforms),
    )

    while True:
        live_open_count = 0
        try:
            live_open_count = len([p for p in getattr(ctx, "pages", []) if not p.is_closed()])
        except Exception:
            live_open_count = len(platforms)
        oauth_popup_open = live_open_count > len(platforms)

        for plat in platforms:
            if ready[plat] or closed[plat]:
                continue
            page = pages_by_platform[plat]
            lbl = PLATFORM_CONFIGS[plat]["label"]
            try:
                if page.is_closed():
                    closed[plat] = True
                    continue
            except Exception:
                closed[plat] = True
                continue

            try:
                cur_url = page.url or ""
            except Exception:
                cur_url = ""
            try:
                body_txt = page.inner_text("body")
            except Exception:
                body_txt = ""
            plat_payloads = (payloads_by_platform or {}).get(plat)
            sig = detect_page_login_signals(page, ctx, plat, captured_payloads=plat_payloads)

            # If Kling sign-in finished on kling.ai/app (home) instead of user-assets/materials, gently route back
            if (
                plat == "kling"
                and not oauth_popup_open
                and cur_url
                and not _adapter_call("kling", "is_user_assets_page_url", cur_url, default=False)
                and _host_matches_domains(urllib.parse.urlsplit(cur_url).hostname or "", ("kling.ai", "klingai.com"))
                and not _page_needs_user_auth(cur_url, body_txt, platform="", page_signals=sig)
                and not sig.get("has_signin_cta")
                and (time.monotonic() - last_nav_attempt.get("kling", 0.0)) >= 6.0
            ):
                last_nav_attempt["kling"] = time.monotonic()
                try:
                    kling_url = get_platform_adapter("kling").get("user_assets_url") or PLATFORM_CONFIGS["kling"]["login_url"]
                    page.goto(kling_url, wait_until="domcontentloaded", timeout=15000)
                    _settle_page_dom(page, wait_ms=1500)
                    cur_url = page.url or cur_url
                    body_txt = page.inner_text("body")
                    sig = detect_page_login_signals(page, ctx, plat, captured_payloads=plat_payloads)
                except Exception:
                    pass

            # If Google Flow sits on the landing page while already signed into Google, click 'Create with Flow' / open projects automatically
            if (
                plat == "google_flow"
                and _adapter_call("google_flow", "is_landing_page_url", cur_url, default=False)
                and (
                    sig.get("has_google_profile_icon")
                    or sig.get("has_flow_api_responses")
                    or sig.get("has_project_links")
                    or (sig.get("has_google_auth_cookie") is True and not sig.get("has_signin_cta"))
                )
                and (time.monotonic() - last_nav_attempt.get("google_flow", 0.0)) >= 5.0
            ):
                last_nav_attempt["google_flow"] = time.monotonic()
                if _adapter_call("google_flow", "advance_past_landing_page", page, ctx, default=False):
                    try:
                        cur_url = page.url or cur_url
                    except Exception:
                        pass
                    try:
                        body_txt = page.inner_text("body")
                    except Exception:
                        pass
                    sig = detect_page_login_signals(page, ctx, plat, captured_payloads=plat_payloads)

            if is_platform_page_authenticated(cur_url, body_txt, plat, page_signals=sig):
                ready[plat] = True
                _set_browser_banner(
                    page,
                    f"✅ {lbl} ingelogd — AI Video Vault start direct de vergelijking en sync…",
                    tone="ok",
                )
            else:
                rem = max(1, int(round(deadline - time.monotonic())))
                _set_browser_banner(
                    page,
                    f"AI Video Vault — Log in bij {lbl} (nog {rem}s, daarna wordt {lbl} overgeslagen).",
                    tone="info",
                )

        ready_list = [p for p in platforms if ready[p]]
        pending_list = [p for p in platforms if not ready[p] and not closed[p]]
        closed_list = [p for p in platforms if closed[p]]

        if not pending_list:
            return {
                "ready_platforms": ready_list,
                "pending_platforms": [],
                "closed_platforms": closed_list,
                "timed_out": False,
                "all_closed": bool(closed_list and not ready_list),
            }

        status_parts = [
            f"{PLATFORM_CONFIGS[p]['label']}: {'✅ ingelogd' if ready[p] else '⏳ wacht op login'}"
            for p in platforms
            if not closed[p]
        ]
        _emit_sync_status(
            "waiting_login",
            "Wachten op login in Chrome… zodra je bent ingelogd start de vergelijking en sync automatisch"
            + (f" ({' • '.join(status_parts)})" if status_parts else ""),
            status_cb=status_cb,
            ready_platforms=ready_list,
            pending_platforms=pending_list,
        )

        if time.monotonic() >= deadline:
            for plat in pending_list:
                _clear_browser_banner(pages_by_platform.get(plat))
            return {
                "ready_platforms": ready_list,
                "pending_platforms": pending_list,
                "closed_platforms": closed_list,
                "timed_out": True,
                "all_closed": False,
            }

        time.sleep(min(interval, max(0.05, deadline - time.monotonic())))


def _make_platform_response_handler(
    page: Any,
    platform: str,
    captured_payloads: list[Any],
    resp_counter: dict[str, int],
) -> Callable[[Any], None]:
    """Build strict personal-only JSON response listener for Kling or Google Flow."""
    cfg = PLATFORM_CONFIGS[platform]

    def _on_response(resp: Any) -> None:
        try:
            if int(resp.status or 0) >= 400:
                return
            ctype = (resp.headers.get("content-type") or "").lower()
            if any(b in ctype for b in ("image/", "video/", "audio/", "font/", "css", "text/html")):
                return
            if ctype and not any(t in ctype for t in ("json", "javascript", "text/plain", "octet-stream")):
                return
            resp_url = resp.url or ""
            url_low = resp_url.lower()
            if not any(h in url_low for h in cfg["host_hints"]):
                return
            if platform == "kling":
                if not _adapter_call("kling", "is_personal_api_url", resp_url, default=False):
                    return
                cur_pu = page.url or ""
                if cur_pu and cur_pu != "about:blank" and not _adapter_call("kling", "is_user_assets_page_url", cur_pu, default=False):
                    return
            elif platform == "google_flow":
                if not _adapter_call("google_flow", "is_personal_api_url", resp_url, default=False):
                    return
            raw_txt = resp.text()
            if not raw_txt or len(raw_txt) > 8_000_000:
                return
            if raw_txt.lstrip("\ufeff \t\r\n")[:1] not in ("{", "[", ")"):
                return
            parsed_list = _parse_json_response_text(raw_txt)
            if parsed_list:
                resp_counter["n"] = resp_counter.get("n", 0) + 1
                for pobj in parsed_list:
                    captured_payloads.append({"_source_url": resp_url, "payload": pobj})
        except Exception:
            return

    return _on_response


def _scrape_platform_dom(page_obj: Any, platform: str, media_hint: str = "") -> list[dict[str, Any]]:
    """Scrape DOM media metadata ONLY inside personal Flow project pages (never Kling blind DOM or Flow showcase)."""
    try:
        cur_page_u = page_obj.url or ""
        if platform == "kling":
            return []
        if platform == "google_flow" and not _adapter_call("google_flow", "is_personal_project_url", cur_page_u, default=False):
            return []
        scraped = page_obj.evaluate(
            """({ pageUrl, mediaHint }) => {
                const out = [];
                const seen = new Set();
                const extractWid = (str) => {
                    if (!str) return '';
                    const m = String(str).match(/[?&](?:workId|work_id|materialId|material_id)=([^&#]+)/i);
                    return m ? decodeURIComponent(m[1]) : '';
                };
                document.querySelectorAll('video, img').forEach(el => {
                    const src = el.currentSrc || el.src || '';
                    if (!src || seen.has(src)) return;
                    const w = el.naturalWidth || el.videoWidth || el.clientWidth || 0;
                    if (el.tagName === 'IMG' && w > 0 && w < 120) return;
                    seen.add(src);
                    const card = el.closest('[data-work-id], [data-material-id], [data-id], [data-task-id], a[href*="workId"], article, li, div');
                    const linkEl = el.closest('a[href]') || (card ? card.querySelector('a[href]') : null);
                    const href = linkEl ? (linkEl.href || linkEl.getAttribute('href') || '') : '';
                    const workId = (
                        (card && (card.getAttribute('data-work-id') || card.getAttribute('data-material-id') || card.getAttribute('data-task-id') || card.getAttribute('data-id')))
                        || extractWid(href)
                        || extractWid(pageUrl)
                        || ''
                    );
                    const promptEl = card ? card.querySelector('[class*="prompt" i], [data-testid*="prompt" i], textarea') : null;
                    const promptTxt = promptEl
                        ? (promptEl.value || promptEl.innerText || promptEl.textContent || '')
                        : (card ? (card.getAttribute('aria-label') || el.getAttribute('alt') || '') : '');
                    out.push({
                        url: src,
                        media_type: el.tagName === 'VIDEO' ? 'video' : (mediaHint || 'image'),
                        work_id: String(workId).trim(),
                        item_url: String(href || '').trim(),
                        page_url: String(pageUrl || ''),
                        prompt: String(promptTxt || '').trim().slice(0, 1200),
                    });
                });
                return out;
            }""",
            {"pageUrl": cur_page_u, "mediaHint": media_hint},
        )
        return scraped if isinstance(scraped, list) else []
    except Exception:
        return []


def _make_playwright_downloader(
    ctx: Any,
    platform: str,
) -> Callable[[str, Path, int, str], tuple[Path, str]]:
    """Create a validated Playwright authenticated downloader (rejects HTML/0-byte/audio-only)."""
    def _pw_downloader(url: str, tmp_dir: Path, timeout: int, media_type: str) -> tuple[Path, str]:
        req_kwargs: dict[str, Any] = {"timeout": max(5000, int(timeout) * 1000)}
        if platform == "kling":
            req_kwargs["headers"] = {"Referer": "https://kling.ai/"}
        resp = ctx.request.get(url, **req_kwargs)
        if not resp.ok:
            raise RuntimeError(f"HTTP {resp.status} bij downloaden van {url}")
        raw_bytes = resp.body()
        ct = (resp.headers.get("content-type") or "")
        ext = mcp_importer._guess_extension(url, ct, raw_bytes[:32], media_type)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fd_path = tmp_dir / f"cloud_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}{ext}"
        fd_path.write_bytes(raw_bytes)
        ok_dl, reason_dl = validate_downloaded_media_file(
            fd_path,
            expected_media_type=media_type,
            content_type=ct,
        )
        if not ok_dl:
            try:
                fd_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise ValueError(f"Ongeldige download weggegooid ({reason_dl}): {url}")
        return fd_path, ext

    return _pw_downloader


def _finalize_platform_sync_result(
    conn: Any,
    platform: str,
    captured_payloads: list[Any],
    dom_cards: list[dict[str, Any]],
    captured_resp_count: int,
    ctx: Any,
    v_dir: Path,
    browser_channel: str,
) -> dict[str, Any]:
    """Extract personal creations, compare directly with catalog.db, download only missing items & persist state."""
    cfg = PLATFORM_CONFIGS[platform]
    extraction_stats: dict[str, Any] = {}
    if platform == "kling":
        raw_items = _adapter_call(
            "kling",
            "extract_assets",
            captured_payloads,
            dom_items=dom_cards,
            stats=extraction_stats,
            default=[],
        )
    else:
        raw_items = _adapter_call(
            platform,
            "extract_assets",
            captured_payloads,
            dom_items=dom_cards,
            default=[],
        )

    items = _limit_newest_platform_items(
        raw_items,
        platform,
        max_items=MAX_RECENT_CREATIONS_PER_PLATFORM,
    )
    capped_older = max(0, len(raw_items) - len(items))
    if capped_older > 0:
        sk = extraction_stats.setdefault("skipped_reasons", {})
        sk["ouder dan 15 nieuwste"] = int(sk.get("ouder dan 15 nieuwste", 0)) + capped_older

    downloader = _make_playwright_downloader(ctx, platform)
    rec = reconcile_cloud_items(
        conn,
        items,
        vault_dir=v_dir,
        downloader=downloader,
        extraction_stats=extraction_stats if (platform == "kling" or capped_older > 0) else None,
    )
    rec["capped_older"] = capped_older

    state = load_sync_state(vault_dir=v_dir)
    plats = state.setdefault("platforms", {})
    prev = plats.get(platform) or {}
    plats[platform] = {
        "connected": True,
        "needs_login": False,
        "browser_channel": browser_channel,
        "connected_at": prev.get("connected_at") or _utc_now(),
        "last_sync_at": _utc_now(),
        "last_imported": rec["imported"],
        "last_duplicates": rec["duplicates"],
        "last_found_remote": rec["found_remote"],
    }
    save_sync_state(state, vault_dir=v_dir)

    rec["platform"] = platform
    rec["status"] = "ok"
    rec["needs_login"] = False
    rec["captured_responses"] = captured_resp_count
    rec["dom_cards"] = len(dom_cards)
    if platform == "kling":
        endpoints_diag = _adapter_call("kling", "summarize_endpoints", captured_payloads, default="")
        rec["intercepted_endpoints"] = endpoints_diag
        debug_summary = _adapter_call("kling", "format_debug_summary", rec, default="")
        rec["debug_summary"] = debug_summary
        sys.stderr.write(debug_summary + "\n")
        sys.stderr.flush()
        rec["status_note"] = (
            f"{debug_summary} (responses={captured_resp_count})"
            if rec["found_remote"] == 0
            else debug_summary
        )
    elif rec["found_remote"] == 0:
        rec["status_note"] = (
            f"Geen eigen project-creaties gevonden bij {cfg['label']} "
            f"(responses={captured_resp_count}, DOM={len(dom_cards)})."
        )
    else:
        rec["status_note"] = (
            f"Google Flow sync: {rec['found_remote']} eigen creaties • "
            f"{rec['duplicates']} al in Vault • {rec['imported']} nieuw gedownload"
        )
    return rec


def _close_any_pending_chrome_logins(vault_dir: Path | None = None) -> None:
    """Terminate any lingering tracked Chrome login PIDs and clean stale SingletonLock files on the shared profile."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    state = load_sync_state(vault_dir=v_dir)
    pending_map = state.get("pending_logins")
    changed = False
    if isinstance(pending_map, dict) and pending_map:
        for plat in list(pending_map.keys()):
            entry = pending_map.pop(plat, None)
            changed = True
            if isinstance(entry, dict) and entry.get("pid"):
                try:
                    _terminate_pid_gracefully(int(entry["pid"]), timeout_sec=4.0)
                except Exception:
                    pass
    if changed:
        save_sync_state(state, vault_dir=v_dir)
    _cleanup_stale_singleton_locks(shared_chrome_profile_dir(v_dir))


def _login_and_sync_in_process(
    conn: Any,
    sources: tuple[str, ...] = ("kling", "google_flow"),
    vault_dir: Path | None = None,
    timeout_sec: float = MAX_PLATFORM_LOGIN_WAIT_SEC,
    poll_interval_sec: float = 2.0,
    max_scrolls: int = 8,
    status_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Attach to genuine Chrome via CDP, handle Kling & Google Flow completely independently (max 45s wait each), and always clear browser banners."""
    valid_sources = tuple(p for p in sources if p in PLATFORM_CONFIGS) or ("kling", "google_flow")
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    per_platform_timeout = max(0.1, min(float(timeout_sec), float(MAX_PLATFORM_LOGIN_WAIT_SEC)))

    summary: dict[str, Any] = {
        "local_ingested": 0,
        "local_discovered": 0,
        "cloud_imported": 0,
        "found_remote": 0,
        "duplicates": 0,
        "prompts_enriched": 0,
        "needs_login": [],
        "status_notes": [],
        "platforms": {},
        "errors": [],
        "browser_channel": "",
        "profile_dir": "",
    }

    if not HAS_PLAYWRIGHT:
        msg = f"Playwright ontbreekt in {sys.executable} — draai ./install_to_mac_vault.sh --reinstall-pip"
        summary["errors"].append(msg)
        for p in valid_sources:
            summary["platforms"][p] = {
                "platform": p,
                "status": "missing_playwright",
                "needs_login": False,
                "imported": 0,
                "duplicates": 0,
                "prompts_enriched": 0,
                "found_remote": 0,
                "errors": [msg],
            }
        return summary

    prof = shared_chrome_profile_dir(v_dir)
    prof.mkdir(parents=True, exist_ok=True)
    browser_channel = "chrome"
    summary["browser_channel"] = browser_channel
    summary["profile_dir"] = str(prof)
    target_urls = [PLATFORM_CONFIGS[p]["login_url"] for p in valid_sources]

    with sync_playwright() as pw:
        try:
            cdp = _connect_existing_chrome_cdp(
                target_urls,
                prof,
                pw=pw,
                wait_for_login=True,
                timeout_sec=int(max(5, round(per_platform_timeout))),
                poll_interval_sec=poll_interval_sec,
                status_cb=status_cb,
            )
            browser = cdp["browser"]
            ctx = cdp["context"]
            summary["reused_existing_chrome"] = bool(cdp.get("reused_existing"))
            summary["cdp_url"] = str(cdp.get("cdp_url") or CHROME_CDP_URL)
        except Exception as exc:
            err_msg = (
                f"Kon niet verbinden met Google Chrome op poort {CHROME_CDP_PORT} "
                f"(start Chrome of klik opnieuw op Inloggen & Direct Syncen): {exc}"
            )
            summary["errors"].append(err_msg)
            for p in valid_sources:
                summary["platforms"][p] = {
                    "platform": p,
                    "status": "error",
                    "needs_login": False,
                    "imported": 0,
                    "duplicates": 0,
                    "prompts_enriched": 0,
                    "found_remote": 0,
                    "errors": [err_msg],
                }
            return summary

        pages_by_platform: dict[str, Any] = {}
        try:
            payloads_by_platform: dict[str, list[Any]] = {}
            resp_counts: dict[str, dict[str, int]] = {}
            dom_cards_by_platform: dict[str, list[dict[str, Any]]] = {}

            for plat in valid_sources:
                login_url = PLATFORM_CONFIGS[plat]["login_url"]
                page, reused_tab = _find_or_open_platform_tab(ctx, plat, login_url)
                pages_by_platform[plat] = page
                payloads_by_platform[plat] = []
                resp_counts[plat] = {"n": 0}
                dom_cards_by_platform[plat] = []
                page.on(
                    "response",
                    _make_platform_response_handler(page, plat, payloads_by_platform[plat], resp_counts[plat]),
                )
                if not reused_tab:
                    try:
                        page.goto(login_url, wait_until="domcontentloaded", timeout=25000)
                        _settle_page_dom(page, wait_ms=1500)
                    except Exception:
                        pass
                elif plat == "kling" and not _adapter_call("kling", "is_user_assets_page_url", page.url or "", default=False):
                    try:
                        page.goto(login_url, wait_until="domcontentloaded", timeout=25000)
                        _settle_page_dom(page, wait_ms=1500)
                    except Exception:
                        pass

            def _record_platform_skipped(plat_key: str, reason: str) -> None:
                _clear_browser_banner(pages_by_platform.get(plat_key))
                summary["needs_login"].append(plat_key)
                summary["status_notes"].append(reason)
                summary["platforms"][plat_key] = {
                    "platform": plat_key,
                    "status": "needs_login",
                    "needs_login": True,
                    "imported": 0,
                    "duplicates": 0,
                    "prompts_enriched": 0,
                    "found_remote": 0,
                    "status_note": reason,
                    "errors": [reason],
                }
                state = load_sync_state(vault_dir=v_dir)
                state.setdefault("platforms", {})[plat_key] = {
                    "connected": False,
                    "needs_login": True,
                    "browser_channel": browser_channel,
                }
                save_sync_state(state, vault_dir=v_dir)
                _emit_sync_status(
                    "platform_skipped",
                    reason,
                    status_cb=status_cb,
                    platform=plat_key,
                )

            def _run_platform_sync_now(plat_key: str) -> None:
                lbl = PLATFORM_CONFIGS[plat_key]["label"]
                page = pages_by_platform[plat_key]
                _emit_sync_status(
                    "syncing",
                    f"Login gedetecteerd! Eigen creaties ophalen en vergelijken met Vault ({lbl})…",
                    status_cb=status_cb,
                    platform=plat_key,
                )
                _set_browser_banner(
                    page,
                    f"AI Video Vault — {lbl}: eigen creaties ophalen en vergelijken met Vault…",
                    tone="ok",
                )
                try:
                    page.bring_to_front()
                except Exception:
                    pass
                try:
                    still_needs_login = bool(
                        _adapter_call(
                            plat_key,
                            "collect_page_assets",
                            page,
                            ctx,
                            payloads_by_platform[plat_key],
                            dom_cards_by_platform[plat_key],
                            max_scrolls=max_scrolls,
                            ensure_navigate=False,
                            default=True,
                        )
                    )

                    if still_needs_login:
                        _record_platform_skipped(
                            plat_key,
                            f"{lbl}: sessie bleek niet ingelogd tijdens ophalen — overgeslagen.",
                        )
                        return

                    _set_browser_banner(
                        page,
                        f"AI Video Vault — {lbl}: vergelijken met Vault & nieuwe media opslaan…",
                        tone="info",
                    )
                    rec = _finalize_platform_sync_result(
                        conn,
                        plat_key,
                        payloads_by_platform[plat_key],
                        dom_cards_by_platform[plat_key],
                        resp_counts[plat_key].get("n", 0),
                        ctx,
                        v_dir,
                        browser_channel,
                    )
                    summary["platforms"][plat_key] = rec
                    summary["cloud_imported"] += int(rec.get("imported", 0))
                    summary["found_remote"] += int(rec.get("found_remote", 0))
                    summary["duplicates"] += int(rec.get("duplicates", 0))
                    summary["prompts_enriched"] += int(rec.get("prompts_enriched", 0))
                    if rec.get("status_note"):
                        summary["status_notes"].append(str(rec["status_note"]))
                    summary["errors"].extend(rec.get("errors") or [])
                finally:
                    _clear_browser_banner(page)

            # Phase A (0s wait): immediately sync any platform whose tab is ALREADY logged in (zero mutual blocking!)
            deferred_platforms: list[str] = []
            for plat in valid_sources:
                page = pages_by_platform[plat]
                try:
                    if page.is_closed():
                        _record_platform_skipped(plat, f"{PLATFORM_CONFIGS[plat]['label']}: tabblad gesloten vóór sync.")
                        continue
                except Exception:
                    _record_platform_skipped(plat, f"{PLATFORM_CONFIGS[plat]['label']}: tabblad onbereikbaar.")
                    continue

                try:
                    cur_url = page.url or ""
                except Exception:
                    cur_url = ""
                try:
                    body_txt = page.inner_text("body")
                except Exception:
                    body_txt = ""
                sig = detect_page_login_signals(page, ctx, plat, captured_payloads=payloads_by_platform[plat])

                if (
                    plat == "google_flow"
                    and _adapter_call("google_flow", "is_landing_page_url", cur_url, default=False)
                    and (
                        sig.get("has_google_profile_icon")
                        or sig.get("has_flow_api_responses")
                        or sig.get("has_project_links")
                        or (sig.get("has_google_auth_cookie") is True and not sig.get("has_signin_cta"))
                    )
                ):
                    if _adapter_call("google_flow", "advance_past_landing_page", page, ctx, default=False):
                        try:
                            cur_url = page.url or cur_url
                        except Exception:
                            pass
                        try:
                            body_txt = page.inner_text("body")
                        except Exception:
                            pass
                        sig = detect_page_login_signals(page, ctx, plat, captured_payloads=payloads_by_platform[plat])

                if is_platform_page_authenticated(cur_url, body_txt, plat, page_signals=sig):
                    _run_platform_sync_now(plat)
                else:
                    deferred_platforms.append(plat)

            # Phase B (independent per platform, max 45s each): wait & sync each remaining platform separately
            for plat in deferred_platforms:
                lbl = PLATFORM_CONFIGS[plat]["label"]
                page = pages_by_platform[plat]
                try:
                    page.bring_to_front()
                except Exception:
                    pass
                wait_res = wait_for_logged_in_sessions(
                    ctx,
                    {plat: page},
                    timeout_sec=per_platform_timeout,
                    poll_interval_sec=poll_interval_sec,
                    status_cb=status_cb,
                    payloads_by_platform={plat: payloads_by_platform[plat]},
                )
                if plat in (wait_res.get("ready_platforms") or []):
                    _run_platform_sync_now(plat)
                elif plat in (wait_res.get("closed_platforms") or []):
                    _record_platform_skipped(plat, f"{lbl}: venster gesloten vóór inloggen — overgeslagen.")
                else:
                    _record_platform_skipped(
                        plat,
                        f"{lbl}: geen login binnen {int(round(per_platform_timeout))}s — overgeslagen.",
                    )

            _emit_sync_status(
                "done",
                (
                    f"Gevonden: {summary['found_remote']} eigen creaties • "
                    f"{summary['duplicates']} al in Vault • "
                    f"{summary['cloud_imported']} nieuw gedownload"
                ),
                status_cb=status_cb,
                found_remote=summary["found_remote"],
                duplicates=summary["duplicates"],
                cloud_imported=summary["cloud_imported"],
            )
        finally:
            # Always clean up the in-browser banner from EVERY tab before disconnecting CDP
            seen_pages: set[int] = set()
            for p in list(pages_by_platform.values()) + list(getattr(ctx, "pages", []) or []):
                pid = id(p)
                if pid in seen_pages:
                    continue
                seen_pages.add(pid)
                _clear_browser_banner(p)
            try:
                # Disconnect CDP ONLY — NEVER close the user's open Chrome window or tabs
                browser.close()
            except Exception:
                pass

    return summary


def login_and_sync_all(
    conn: Any,
    sources: tuple[str, ...] = ("kling", "google_flow"),
    vault_dir: Path | None = None,
    include_local_scan: bool = True,
    timeout_sec: float = MAX_PLATFORM_LOGIN_WAIT_SEC,
    poll_interval_sec: float = 2.0,
    max_scrolls: int = 8,
    use_subprocess: bool = True,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Open Chrome on shared _catalog/chrome_sync_profile, handle Kling & Flow independently (max 45s wait each), and immediately sync to Vault."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    valid_sources = tuple(p for p in sources if p in PLATFORM_CONFIGS) or ("kling", "google_flow")
    capped_timeout = max(0.1, min(float(timeout_sec), float(MAX_PLATFORM_LOGIN_WAIT_SEC)))

    local_ingested = 0
    local_discovered = 0
    local_dups = 0
    local_enriched = 0
    local_errors: list[str] = []
    if include_local_scan:
        local_res = ingest.run_full_scan(vault_dir=v_dir, notify_mac=False, include_local_mcp=True)
        local_ingested = int(local_res.get("ingested", 0)) + int(local_res.get("mcp_imported", 0))
        local_discovered = int(local_res.get("discovered", 0))
        local_dups = int(local_res.get("duplicates", 0))
        local_enriched = int(local_res.get("prompts_enriched", 0))
        local_errors = list(local_res.get("errors") or [])

    if not use_subprocess:
        res = _login_and_sync_in_process(
            conn,
            sources=valid_sources,
            vault_dir=v_dir,
            timeout_sec=capped_timeout,
            poll_interval_sec=poll_interval_sec,
            max_scrolls=max_scrolls,
            status_cb=progress_cb,
        )
    else:
        py_exe = _find_playwright_python(vault_dir=v_dir)
        if not py_exe:
            msg = (
                f"Playwright ontbreekt in .venv en {sys.executable} — "
                "draai ./install_to_mac_vault.sh --reinstall-pip"
            )
            res = {
                "local_ingested": 0,
                "local_discovered": 0,
                "cloud_imported": 0,
                "found_remote": 0,
                "duplicates": 0,
                "prompts_enriched": 0,
                "needs_login": [],
                "status_notes": [],
                "platforms": {
                    p: {
                        "platform": p,
                        "status": "missing_playwright",
                        "needs_login": False,
                        "imported": 0,
                        "duplicates": 0,
                        "prompts_enriched": 0,
                        "found_remote": 0,
                        "errors": [msg],
                    }
                    for p in valid_sources
                },
                "errors": [msg],
            }
        else:
            cmd = [
                py_exe,
                _cli_script_path(),
                "--login-and-sync",
                "--sources",
                ",".join(valid_sources),
                "--vault-dir",
                str(v_dir),
                "--timeout",
                str(max(1, int(round(capped_timeout)))),
                "--poll-interval",
                str(max(0.2, float(poll_interval_sec))),
                "--max-scrolls",
                str(max(1, min(int(max_scrolls), MAX_SCROLL_STEPS))),
            ]
            stderr_lines: list[str] = []
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    bufsize=1,
                )
                assert proc.stderr is not None
                for raw_err in proc.stderr:
                    line = raw_err.rstrip("\r\n")
                    stderr_lines.append(line)
                    if line.startswith(_STATUS_SENTINEL) and progress_cb is not None:
                        try:
                            payload = json.loads(line[len(_STATUS_SENTINEL):].strip())
                            if isinstance(payload, dict):
                                progress_cb(payload)
                        except Exception:
                            pass
                stdout_txt = proc.stdout.read() if proc.stdout is not None else ""
                proc.wait(timeout=max(60, int(round(capped_timeout)) * len(valid_sources) + 120))
                parsed = _parse_subprocess_json_output(stdout_txt, "\n".join(stderr_lines))
                if parsed is not None:
                    res = parsed
                else:
                    err_tail = ("\n".join(stderr_lines) or stdout_txt).strip()[-350:]
                    res = {
                        "local_ingested": 0,
                        "local_discovered": 0,
                        "cloud_imported": 0,
                        "found_remote": 0,
                        "duplicates": 0,
                        "prompts_enriched": 0,
                        "needs_login": list(valid_sources),
                        "status_notes": [],
                        "platforms": {},
                        "errors": [f"Login & Sync proces gaf geen geldige uitvoer terug: {err_tail or 'onbekende fout'}"],
                    }
            except Exception as exc:
                res = {
                    "local_ingested": 0,
                    "local_discovered": 0,
                    "cloud_imported": 0,
                    "found_remote": 0,
                    "duplicates": 0,
                    "prompts_enriched": 0,
                    "needs_login": list(valid_sources),
                    "status_notes": [],
                    "platforms": {},
                    "errors": [f"Kon Login & Sync proces niet starten: {exc}"],
                }

    res["local_ingested"] = int(res.get("local_ingested", 0)) + local_ingested
    res["local_discovered"] = int(res.get("local_discovered", 0)) + local_discovered
    res["duplicates"] = int(res.get("duplicates", 0)) + local_dups
    res["prompts_enriched"] = int(res.get("prompts_enriched", 0)) + local_enriched
    res.setdefault("errors", []).extend(local_errors)
    return res


def _sync_platform_in_process(
    conn: Any,
    platform: str,
    vault_dir: Path | None = None,
    headless: bool = True,
    max_scrolls: int = 8,
    allow_interactive_relogin: bool = False,
    login_timeout_sec: int = MAX_PLATFORM_LOGIN_WAIT_SEC,
) -> dict[str, Any]:
    """Scan all remote Kling or Google Flow creations + prompts inside the Playwright process."""
    if platform not in PLATFORM_CONFIGS:
        return {
            "platform": platform,
            "status": "error",
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "errors": [f"Onbekend platform: {platform}"],
        }

    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    if not HAS_PLAYWRIGHT:
        return {
            "platform": platform,
            "status": "missing_playwright",
            "needs_login": False,
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "errors": [
                f"Playwright ontbreekt in {sys.executable} — draai ./install_to_mac_vault.sh --reinstall-pip"
            ],
        }

    browser_channel = "chrome"
    prof = shared_chrome_profile_dir(v_dir)
    prof.mkdir(parents=True, exist_ok=True)
    _maybe_finalize_pending_chrome_login(platform, vault_dir=v_dir)
    cdp_already_live = _fetch_chrome_cdp_targets() is not None
    if not cdp_already_live and not is_platform_connected(platform, vault_dir=v_dir):
        browser_opened = False
        if allow_interactive_relogin and find_system_chrome():
            sres = start_chrome_login(platform, vault_dir=v_dir)
            browser_opened = bool(sres.get("started"))
        login_msg = (
            f"Niet ingelogd op Kling / Flow ({PLATFORM_CONFIGS[platform]['label']}) — "
            "klik op '🔑 Inloggen & Direct Syncen (Kling & Flow)'"
        )
        return {
            "platform": platform,
            "status": "needs_login",
            "needs_login": True,
            "browser_opened": browser_opened,
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "status_note": login_msg,
            "errors": [login_msg],
        }

    cfg = PLATFORM_CONFIGS[platform]
    captured_payloads: list[Any] = []
    resp_counter = {"n": 0}
    dom_cards: list[dict[str, Any]] = []
    needs_login = False
    _ = headless  # Genuine macOS Chrome via CDP on port 9222 is always used (no Playwright browser launch)

    with sync_playwright() as pw:
        try:
            cdp = _connect_existing_chrome_cdp(
                [cfg["login_url"]],
                prof,
                pw=pw,
                wait_for_login=bool(allow_interactive_relogin),
                timeout_sec=max(5, min(int(login_timeout_sec), MAX_PLATFORM_LOGIN_WAIT_SEC)),
                poll_interval_sec=2.0,
            )
            browser = cdp["browser"]
            ctx = cdp["context"]
        except Exception as exc:
            err_msg = (
                f"Kon niet verbinden met Google Chrome op poort {CHROME_CDP_PORT} voor sync: {exc}"
            )
            return {
                "platform": platform,
                "status": "error",
                "needs_login": False,
                "imported": 0,
                "duplicates": 0,
                "prompts_enriched": 0,
                "found_remote": 0,
                "errors": [err_msg],
            }
        try:
            page, reused_tab = _find_or_open_platform_tab(ctx, platform, cfg["login_url"])
            page.on(
                "response",
                _make_platform_response_handler(page, platform, captured_payloads, resp_counter),
            )
            ensure_nav = (
                (not reused_tab or not _adapter_call("kling", "is_user_assets_page_url", page.url or "", default=False))
                if platform == "kling"
                else (not reused_tab)
            )
            needs_login = bool(
                _adapter_call(
                    platform,
                    "collect_page_assets",
                    page,
                    ctx,
                    captured_payloads,
                    dom_cards,
                    max_scrolls=max_scrolls,
                    ensure_navigate=ensure_nav,
                    default=True,
                )
            )

            if not needs_login:
                rec = _finalize_platform_sync_result(
                    conn,
                    platform,
                    captured_payloads,
                    dom_cards,
                    resp_counter.get("n", 0),
                    ctx,
                    v_dir,
                    browser_channel,
                )
        finally:
            try:
                for p in list(getattr(ctx, "pages", []) or []):
                    _clear_browser_banner(p)
            except Exception:
                pass
            try:
                # Disconnect CDP ONLY — NEVER close the user's Chrome window or tabs
                browser.close()
            except Exception:
                pass

    if needs_login:
        browser_opened = False
        if allow_interactive_relogin and find_system_chrome():
            sres = start_chrome_login(platform, vault_dir=v_dir)
            browser_opened = bool(sres.get("started"))
        login_msg = (
            f"Niet ingelogd op Kling / Flow ({cfg['label']}) — "
            "klik op '🔑 Inloggen & Direct Syncen (Kling & Flow)'"
        )
        state = load_sync_state(vault_dir=v_dir)
        state.setdefault("platforms", {})[platform] = {
            "connected": False,
            "needs_login": True,
            "browser_channel": "chrome" if (browser_opened or browser_channel == "chrome") else browser_channel,
        }
        save_sync_state(state, vault_dir=v_dir)
        return {
            "platform": platform,
            "status": "needs_login",
            "needs_login": True,
            "browser_opened": browser_opened,
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "captured_responses": resp_counter.get("n", 0),
            "dom_cards": len(dom_cards),
            "status_note": login_msg,
            "errors": [login_msg],
        }

    return rec


def _maybe_finalize_pending_chrome_login(platform: str, vault_dir: Path | None = None) -> None:
    """If the user logged in via an opened Chrome window and closed it (or cookies exist), finalize automatically."""
    pending = get_pending_chrome_login(platform, vault_dir=vault_dir)
    if not pending:
        return
    pid = int(pending.get("pid") or 0)
    prof = _profile_dir(platform, vault_dir=vault_dir, channel="chrome")
    def_dir = prof / "Default"
    has_cookies = def_dir.exists() and any((def_dir / rel).exists() for rel in ("Network/Cookies", "Cookies"))
    if (pid > 0 and not _is_pid_alive(pid)) or has_cookies:
        finish_chrome_login(platform, vault_dir=vault_dir)


def sync_platform(
    conn: Any,
    platform: str,
    vault_dir: Path | None = None,
    headless: bool = True,
    max_scrolls: int = 8,
    use_subprocess: bool = True,
    allow_interactive_relogin: bool = False,
) -> dict[str, Any]:
    """Scan all remote Kling or Google Flow creations + prompts against the Vault without duplicates."""
    if platform not in PLATFORM_CONFIGS:
        return {
            "platform": platform,
            "status": "error",
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "errors": [f"Onbekend platform: {platform}"],
        }

    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    _maybe_finalize_pending_chrome_login(platform, vault_dir=v_dir)
    if _fetch_chrome_cdp_targets() is None and not is_platform_connected(platform, vault_dir=v_dir):
        browser_opened = False
        if allow_interactive_relogin and find_system_chrome():
            sres = start_chrome_login(platform, vault_dir=v_dir)
            browser_opened = bool(sres.get("started"))
        login_msg = (
            f"Niet ingelogd op Kling / Flow ({PLATFORM_CONFIGS[platform]['label']}) — "
            "klik op '🔑 Inloggen & Direct Syncen (Kling & Flow)'"
        )
        return {
            "platform": platform,
            "status": "needs_login",
            "needs_login": True,
            "browser_opened": browser_opened,
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "status_note": login_msg,
            "errors": [login_msg],
        }

    if not use_subprocess:
        return _sync_platform_in_process(
            conn,
            platform,
            vault_dir=v_dir,
            headless=headless,
            max_scrolls=max_scrolls,
            allow_interactive_relogin=allow_interactive_relogin,
        )

    py_exe = _find_playwright_python(vault_dir=v_dir)
    if not py_exe:
        return {
            "platform": platform,
            "status": "missing_playwright",
            "needs_login": False,
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "errors": [
                f"Playwright ontbreekt in .venv en {sys.executable} — draai ./install_to_mac_vault.sh --reinstall-pip"
            ],
        }

    cmd = [
        py_exe,
        _cli_script_path(),
        "--sync-platform",
        platform,
        "--vault-dir",
        str(v_dir),
        "--max-scrolls",
        str(max(1, int(max_scrolls))),
    ]
    if not headless:
        cmd.append("--headed")

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=360,
        )
    except subprocess.TimeoutExpired:
        return {
            "platform": platform,
            "status": "error",
            "needs_login": False,
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "errors": [f"Timeout tijdens syncen van {PLATFORM_CONFIGS[platform]['label']}."],
        }
    except Exception as exc:
        return {
            "platform": platform,
            "status": "error",
            "needs_login": False,
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "errors": [f"Kon cloud-sync subprocess niet starten: {exc}"],
        }

    parsed = _parse_subprocess_json_output(proc.stdout, proc.stderr)
    if parsed is not None:
        return parsed
    err_tail = (proc.stderr or proc.stdout or "").strip()[-350:]
    return {
        "platform": platform,
        "status": "error",
        "needs_login": False,
        "imported": 0,
        "duplicates": 0,
        "prompts_enriched": 0,
        "found_remote": 0,
        "errors": [f"Cloud-sync fout ({platform}): {err_tail or 'geen uitvoer'}"],
    }


def sync_all_sources(
    conn: Any,
    sources: tuple[str, ...] = ("kling", "google_flow"),
    vault_dir: Path | None = None,
    include_local_scan: bool = True,
    allow_interactive_login: bool = False,
    timeout_sec: int = MAX_PLATFORM_LOGIN_WAIT_SEC,
    poll_interval_sec: float = 2.0,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run local Vault scan + Kling & Google Flow sync; optionally open Chrome on missing/expired login and auto-sync immediately."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    valid_sources = tuple(p for p in sources if p in PLATFORM_CONFIGS) or ("kling", "google_flow")
    summary: dict[str, Any] = {
        "local_ingested": 0,
        "local_discovered": 0,
        "cloud_imported": 0,
        "found_remote": 0,
        "duplicates": 0,
        "prompts_enriched": 0,
        "needs_login": [],
        "status_notes": [],
        "platforms": {},
        "errors": [],
    }

    if include_local_scan:
        local_res = ingest.run_full_scan(vault_dir=v_dir, notify_mac=False, include_local_mcp=True)
        summary["local_ingested"] = int(local_res.get("ingested", 0)) + int(local_res.get("mcp_imported", 0))
        summary["local_discovered"] = int(local_res.get("discovered", 0))
        summary["duplicates"] += int(local_res.get("duplicates", 0))
        summary["prompts_enriched"] += int(local_res.get("prompts_enriched", 0))
        summary["errors"].extend(local_res.get("errors") or [])

    # When interactive Chrome CDP sync is allowed (UI Sync button), attach once to existing Chrome on port 9222 (or open via `open -na`)
    if allow_interactive_login:
        live_res = login_and_sync_all(
            conn,
            sources=valid_sources,
            vault_dir=v_dir,
            include_local_scan=False,
            timeout_sec=timeout_sec,
            poll_interval_sec=poll_interval_sec,
            progress_cb=progress_cb,
        )
        summary["cloud_imported"] += int(live_res.get("cloud_imported", 0))
        summary["found_remote"] += int(live_res.get("found_remote", 0))
        summary["duplicates"] += int(live_res.get("duplicates", 0))
        summary["prompts_enriched"] += int(live_res.get("prompts_enriched", 0))
        summary["needs_login"] = list(live_res.get("needs_login") or [])
        summary["status_notes"].extend(live_res.get("status_notes") or [])
        summary["platforms"].update(live_res.get("platforms") or {})
        summary["errors"].extend(live_res.get("errors") or [])
        return summary

    expired_platforms: list[str] = []
    for plat in valid_sources:
        _maybe_finalize_pending_chrome_login(plat, vault_dir=v_dir)
        if not is_platform_connected(plat, vault_dir=v_dir):
            login_msg = (
                f"Niet ingelogd op Kling / Flow ({PLATFORM_CONFIGS[plat]['label']}) — "
                "klik op '🔑 Inloggen & Direct Syncen (Kling & Flow)'"
            )
            summary["needs_login"].append(plat)
            summary["status_notes"].append(login_msg)
            summary["platforms"][plat] = {
                "status": "needs_login",
                "needs_login": True,
                "imported": 0,
                "duplicates": 0,
                "found_remote": 0,
                "status_note": login_msg,
            }
            continue
        res = sync_platform(conn, plat, vault_dir=v_dir, headless=True, allow_interactive_relogin=False)
        if res.get("needs_login") and allow_interactive_login:
            expired_platforms.append(plat)
            continue
        summary["platforms"][plat] = res
        summary["cloud_imported"] += int(res.get("imported", 0))
        summary["found_remote"] += int(res.get("found_remote", 0))
        summary["duplicates"] += int(res.get("duplicates", 0))
        summary["prompts_enriched"] += int(res.get("prompts_enriched", 0))
        if res.get("status_note"):
            summary["status_notes"].append(str(res["status_note"]))
        if res.get("needs_login"):
            summary["needs_login"].append(plat)
        summary["errors"].extend(res.get("errors") or [])

    if expired_platforms and allow_interactive_login:
        live_res = login_and_sync_all(
            conn,
            sources=valid_sources,
            vault_dir=v_dir,
            include_local_scan=False,
            timeout_sec=timeout_sec,
            poll_interval_sec=poll_interval_sec,
            progress_cb=progress_cb,
        )
        for p, p_res in (live_res.get("platforms") or {}).items():
            # Avoid double-counting platforms already synced cleanly above
            if p in summary["platforms"] and summary["platforms"][p].get("status") == "ok":
                continue
            summary["platforms"][p] = p_res
            summary["cloud_imported"] += int(p_res.get("imported", 0))
            summary["found_remote"] += int(p_res.get("found_remote", 0))
            summary["duplicates"] += int(p_res.get("duplicates", 0))
            summary["prompts_enriched"] += int(p_res.get("prompts_enriched", 0))
            if p_res.get("status_note"):
                summary["status_notes"].append(str(p_res["status_note"]))
            if p_res.get("needs_login") and p not in summary["needs_login"]:
                summary["needs_login"].append(p)
            summary["errors"].extend(p_res.get("errors") or [])

    return summary


def run_cli_main(argv: list[str] | None = None) -> int:
    import importlib

    parser = argparse.ArgumentParser(description="Zero-config Kling & Google Flow Vault Sync")
    parser.add_argument("--login", choices=("kling", "google_flow"), help="1x interactief inloggen in lokaal profiel")
    parser.add_argument("--login-and-sync", action="store_true", help="Open Chrome met Kling & Flow, detecteer login automatisch en sync direct")
    parser.add_argument("--sources", default="kling,google_flow", help="Komma-gescheiden bronnen voor --login-and-sync")
    parser.add_argument("--sync-platform", choices=("kling", "google_flow"), help="Sync één cloud-platform")
    parser.add_argument("--sync", action="store_true", help="Sync standaard paden + gekoppelde cloud-bronnen")
    parser.add_argument("--auto-on-start", action="store_true", help="Alleen syncen als auto_sync_on_startup aan staat")
    parser.add_argument("--vault-dir", default=None, help="Standaard of aangepast Vault-pad")
    parser.add_argument("--timeout", type=int, default=MAX_PLATFORM_LOGIN_WAIT_SEC, help="Login timeout per platform in seconden (max 45s)")
    parser.add_argument("--poll-interval", type=float, default=2.0, help="Login poll-interval in seconden (default 2s)")
    parser.add_argument("--max-scrolls", type=int, default=8, help="Max scroll-stappen per pagina")
    parser.add_argument("--headed", action="store_true", help="Toon browservenster tijdens sync")
    parser.add_argument("--chromium-only", action="store_true", help="Forceer Playwright Chromium i.p.v. systeem-Chrome")
    args = parser.parse_args(argv)

    v_dir: Path | None = None
    if args.vault_dir:
        v_dir = Path(args.vault_dir).expanduser().resolve()
        os.environ["AI_VAULT_DIR"] = str(v_dir)
        importlib.reload(config)

    config.ensure_dirs()
    if args.login_and_sync:
        req_sources = tuple(s.strip() for s in str(args.sources or "").split(",") if s.strip() in PLATFORM_CONFIGS) or ("kling", "google_flow")
        conn = db.get_conn()
        try:
            res = _login_and_sync_in_process(
                conn,
                sources=req_sources,
                vault_dir=v_dir,
                timeout_sec=args.timeout,
                poll_interval_sec=args.poll_interval,
                max_scrolls=args.max_scrolls,
            )
            print(_JSON_SENTINEL + json.dumps(res, ensure_ascii=False))
            return 0 if not res.get("errors") or res.get("cloud_imported", 0) > 0 or res.get("found_remote", 0) > 0 else 1
        finally:
            conn.close()

    if args.login:
        res = connect_platform_interactive(
            args.login,
            timeout_sec=args.timeout,
            vault_dir=v_dir,
            use_subprocess=False,
            prefer_system_chrome=(not args.chromium_only),
        )
        print(_JSON_SENTINEL + json.dumps(res, ensure_ascii=False))
        return 0 if res.get("connected") else 1

    if args.sync_platform:
        conn = db.get_conn()
        try:
            res = _sync_platform_in_process(
                conn,
                args.sync_platform,
                vault_dir=v_dir,
                headless=(not args.headed),
                max_scrolls=args.max_scrolls,
            )
            print(_JSON_SENTINEL + json.dumps(res, ensure_ascii=False))
            return 0 if res.get("status") in ("ok", "needs_login") else 1
        finally:
            conn.close()

    if args.auto_on_start:
        saved = db.load_studio_settings()
        if not bool(saved.get("auto_sync_on_startup", False)):
            return 0
        if not (is_platform_connected("kling") or is_platform_connected("google_flow")):
            return 0

    conn = db.get_conn()
    try:
        res = sync_all_sources(conn, vault_dir=v_dir, include_local_scan=True)
        print(json.dumps(res, ensure_ascii=False))
    finally:
        conn.close()
    return 0
