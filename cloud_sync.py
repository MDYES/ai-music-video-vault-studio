"""Zero-config Kling AI & Google Flow Vault sync with persistent local sessions & 3-layer dedup."""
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
_PLAYWRIGHT_PY_CACHE: str | None = None

PLATFORM_CONFIGS: dict[str, dict[str, Any]] = {
    "kling": {
        "label": "Kling AI",
        "login_url": "https://app.klingai.com/global/my-assets",
        "assets_urls": [
            "https://app.klingai.com/global/my-assets",
            "https://app.klingai.com/global/",
        ],
        "host_hints": ("klingai.com", "kuaishou", "kwai", "kling", "bs-cdn", "kwaicdn"),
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
    """Unwrap one level of JSON-encoded strings inside arrays/dicts (e.g. Google batchexecute chunks)."""
    if depth >= 2:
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


def _profile_dir(
    platform: str,
    vault_dir: Path | None = None,
    channel: str | None = None,
) -> Path:
    clean = "google_flow" if platform in ("flow", "google_flow", "google-flow") else "kling"
    folder = f"{clean}_chrome" if channel == "chrome" else clean
    if vault_dir is None:
        return config.SYNC_PROFILE_DIR / folder
    return Path(vault_dir).expanduser().resolve() / "_catalog" / ".sync_profile" / folder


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
    for sub_k in ("inputs", "taskInfo", "task_info", "arguments", "metadata", "params", "generationRequest"):
        sub = node.get(sub_k)
        if isinstance(sub, dict):
            for k in _PROMPT_KEYS:
                val = sub.get(k)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        elif isinstance(sub, list):
            for entry in sub:
                if isinstance(entry, dict) and str(entry.get("name") or "").lower() == "prompt":
                    val = str(entry.get("value") or "").strip()
                    if val:
                        return val
    return inherited_prompt.strip()


def _extract_id_from_dict(node: dict[str, Any], inherited_id: str = "") -> str:
    for k in _ID_KEYS:
        val = node.get(k)
        if val is not None and str(val).strip():
            return str(val).strip()
    return inherited_id.strip()


def _is_candidate_media_url(url: str) -> bool:
    u = (url or "").strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        return False
    if _UI_ASSET_NOISE_RE.search(u):
        return False
    low = u.lower()
    if _MEDIA_EXT_HINT_RE.search(low):
        return True
    return any(
        tok in low
        for tok in (
            "bs-cdn",
            "kling",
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
    seen_keys: set[tuple[str, str]],
    item: dict[str, Any],
) -> None:
    url = str(item.get("url") or "").strip()
    sid = str(item.get("source_id") or "").strip()
    if not url or not _is_candidate_media_url(url):
        return
    clean_url_path = urllib.parse.urlsplit(url).path
    dedup_key = (sid or clean_url_path, clean_url_path)
    if dedup_key in seen_keys:
        return
    seen_keys.add(dedup_key)
    out.append(item)


def extract_kling_assets_from_payloads(
    payloads: list[Any],
    dom_items: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Extract normalized Kling videos, stills, Elements & prompts from intercepted API payloads + DOM cards."""
    out: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    def _walk(node: Any, inh_prompt: str = "", inh_id: str = "", inh_tags: list[str] | None = None) -> None:
        if isinstance(node, list):
            for el in node:
                _walk(el, inh_prompt=inh_prompt, inh_id=inh_id, inh_tags=inh_tags)
            return
        if not isinstance(node, dict):
            return

        # Structured Kling Element (subject/character reference)
        if isinstance(node.get("resource"), dict) and any(
            k in node["resource"] for k in ("cover", "secondary", "video")
        ):
            for norm_el in mcp_importer.normalize_mcp_items(node, default_platform="kling"):
                _append_unique_item(out, seen_keys, norm_el)
            return

        cur_prompt = _extract_prompt_from_dict(node, inh_prompt)
        cur_id = _extract_id_from_dict(node, inh_id)
        cur_tags = mcp_importer._clean_tags(node.get("tags") or inh_tags)

        # Primary video/image fields on Kling task / work / history objects
        vid_url = str(
            node.get("urlWithoutWatermark")
            or node.get("videoUrl")
            or node.get("video_url")
            or ""
        ).strip()
        res_obj = node.get("resource") if isinstance(node.get("resource"), dict) else None
        if not vid_url and res_obj:
            cand_res = str(res_obj.get("resource") or res_obj.get("url") or "").strip()
            if cand_res and mcp_importer._infer_media_type(cand_res) == "video":
                vid_url = cand_res

        if vid_url and _is_candidate_media_url(vid_url):
            _append_unique_item(
                out,
                seen_keys,
                {
                    "url": vid_url,
                    "prompt": cur_prompt,
                    "platform": "kling",
                    "source_id": f"kling:work:{cur_id}" if cur_id else "",
                    "filename": str(node.get("filename") or f"kling_{cur_id or 'clip'}"),
                    "media_type": "video",
                    "tags": list(cur_tags),
                    "category": "video",
                },
            )
        else:
            img_url = str(
                node.get("imageUrl")
                or node.get("image_url")
                or (res_obj.get("resource") if res_obj else "")
                or (res_obj.get("url") if res_obj else "")
                or node.get("url")
                or node.get("downloadUrl")
                or node.get("download_url")
                or ""
            ).strip()
            if img_url and _is_candidate_media_url(img_url):
                mtype = mcp_importer._infer_media_type(
                    img_url,
                    str(node.get("mediaType") or node.get("type") or ""),
                )
                prefix = "kling:work" if mtype == "video" else "kling:still"
                _append_unique_item(
                    out,
                    seen_keys,
                    {
                        "url": img_url,
                        "prompt": cur_prompt,
                        "platform": "kling",
                        "source_id": f"{prefix}:{cur_id}" if cur_id else "",
                        "filename": str(node.get("filename") or f"kling_{cur_id or mtype}"),
                        "media_type": mtype,
                        "tags": list(cur_tags),
                        "category": "still" if mtype == "image" else "video",
                    },
                )

        # Recurse into child containers (works, results, data, history, list, etc.)
        for k, v in node.items():
            if k in ("resource",) and vid_url:
                continue
            if isinstance(v, (dict, list)):
                _walk(v, inh_prompt=cur_prompt, inh_id=cur_id, inh_tags=cur_tags)

    for payload in payloads:
        _walk(payload)

    for idx, card in enumerate(dom_items or [], start=1):
        if not isinstance(card, dict):
            continue
        url = str(card.get("url") or "").strip()
        if not _is_candidate_media_url(url):
            continue
        mtype = mcp_importer._infer_media_type(url, str(card.get("media_type") or ""))
        sid = str(card.get("source_id") or "").strip() or f"kling:dom:{idx}"
        _append_unique_item(
            out,
            seen_keys,
            {
                "url": url,
                "prompt": str(card.get("prompt") or "").strip(),
                "platform": "kling",
                "source_id": sid,
                "filename": str(card.get("filename") or f"kling_dom_{idx}"),
                "media_type": mtype,
                "tags": mcp_importer._clean_tags(card.get("tags")),
                "category": "still" if mtype == "image" else "video",
            },
        )
    return out


def extract_flow_assets_from_payloads(
    payloads: list[Any],
    dom_items: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Extract normalized Google Flow videos, stills & prompts from intercepted JSON responses + DOM cards."""
    out: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    def _walk(node: Any, inh_prompt: str = "", inh_id: str = "", inh_tags: list[str] | None = None) -> None:
        if isinstance(node, list):
            for el in node:
                _walk(el, inh_prompt=inh_prompt, inh_id=inh_id, inh_tags=inh_tags)
            return
        if not isinstance(node, dict):
            return

        cur_prompt = _extract_prompt_from_dict(node, inh_prompt)
        cur_id = _extract_id_from_dict(node, inh_id)
        cur_tags = mcp_importer._clean_tags(node.get("tags") or inh_tags)

        vid_url = str(
            node.get("videoUrl")
            or node.get("video_url")
            or node.get("fifeUrl")
            or ""
        ).strip()
        candidate_url = vid_url or str(
            node.get("mediaUrl")
            or node.get("media_url")
            or node.get("imageUrl")
            or node.get("image_url")
            or node.get("signedUrl")
            or node.get("downloadUrl")
            or node.get("download_url")
            or node.get("url")
            or ""
        ).strip()

        if candidate_url and _is_candidate_media_url(candidate_url):
            mtype = mcp_importer._infer_media_type(
                candidate_url,
                str(node.get("mimeType") or node.get("mediaType") or node.get("type") or ""),
            )
            _append_unique_item(
                out,
                seen_keys,
                {
                    "url": candidate_url,
                    "prompt": cur_prompt,
                    "platform": "google_flow",
                    "source_id": f"google_flow:{cur_id}" if cur_id else "",
                    "filename": str(node.get("filename") or node.get("title") or f"flow_{cur_id or mtype}"),
                    "media_type": mtype,
                    "tags": list(cur_tags),
                    "category": "still" if mtype == "image" else "video",
                },
            )

        for v in node.values():
            if isinstance(v, (dict, list)):
                _walk(v, inh_prompt=cur_prompt, inh_id=cur_id, inh_tags=cur_tags)

    for payload in payloads:
        _walk(payload)

    for idx, card in enumerate(dom_items or [], start=1):
        if not isinstance(card, dict):
            continue
        url = str(card.get("url") or "").strip()
        if not _is_candidate_media_url(url):
            continue
        mtype = mcp_importer._infer_media_type(url, str(card.get("media_type") or ""))
        sid = str(card.get("source_id") or "").strip() or f"google_flow:dom:{idx}"
        _append_unique_item(
            out,
            seen_keys,
            {
                "url": url,
                "prompt": str(card.get("prompt") or "").strip(),
                "platform": "google_flow",
                "source_id": sid,
                "filename": str(card.get("filename") or f"flow_dom_{idx}"),
                "media_type": mtype,
                "tags": mcp_importer._clean_tags(card.get("tags")),
                "category": "still" if mtype == "image" else "video",
            },
        )
    return out


def reconcile_cloud_items(
    conn: Any,
    items: list[dict[str, Any]],
    vault_dir: Path | None = None,
    downloader: Callable[[str, Path, int, str], tuple[Path, str]] | None = None,
) -> dict[str, Any]:
    """Compare remote items against catalog.db before downloading; import missing & enrich prompts."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    pre_dups = 0
    pre_enriched = 0
    missing_items: list[dict[str, Any]] = []

    for item in items:
        sid = str(item.get("source_id") or "").strip()
        surl = str(item.get("url") or "").strip()
        existing = db.find_asset_by_source_or_hash(conn, source_id=sid, source_url=surl)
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

    if missing_items:
        imp = mcp_importer.import_mcp_assets(
            conn,
            missing_items,
            vault_dir=v_dir,
            downloader=downloader,
        )
    else:
        imp = {
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "errors": [],
            "imported_ids": [],
        }

    return {
        "found_remote": len(items),
        "imported": int(imp.get("imported", 0)),
        "duplicates": pre_dups + int(imp.get("duplicates", 0)),
        "prompts_enriched": pre_enriched + int(imp.get("prompts_enriched", 0)),
        "errors": list(imp.get("errors") or []),
        "imported_ids": list(imp.get("imported_ids") or []),
    }


def _page_needs_user_auth(url: str, body_text: str) -> bool:
    low_url = (url or "").lower()
    low_body = (body_text or "")[:3000].lower()
    if any(tok in low_url for tok in ("accounts.google.com", "/login", "/signin", "oauth")):
        return True
    if any(
        tok in low_body
        for tok in (
            "sign in to continue",
            "log in to continue",
            "verify you are human",
            "captcha",
            "turnstile",
        )
    ):
        return True
    return False


def _connect_platform_in_process(
    platform: str,
    timeout_sec: int = 240,
    vault_dir: Path | None = None,
) -> dict[str, Any]:
    """Launch visible Chromium with persistent profile and wait cleanly until the user finishes signing in."""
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
    prof = _profile_dir(platform, vault_dir=v_dir)
    prof.mkdir(parents=True, exist_ok=True)
    connected = False
    saw_target_domain = False
    has_auth_cookie = False
    last_url = ""
    last_txt = ""

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(prof),
            headless=False,
            viewport={"width": 1280, "height": 860},
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.goto(cfg["login_url"], wait_until="domcontentloaded", timeout=35000)
            except Exception:
                pass

            deadline = time.monotonic() + max(30, int(timeout_sec))
            if platform == "kling":
                banner_msg = (
                    "AI Video Vault — Log in bij Kling AI (tip: gebruik e-mail + wachtwoord/code "
                    "als Google-login wordt geblokkeerd) en sluit daarna dit venster zodra je je creaties ziet."
                )
            else:
                banner_msg = (
                    f"AI Video Vault — Log in bij {cfg['label']} en sluit daarna dit browservenster "
                    "zodra je je eigen creaties ziet."
                )
            while time.monotonic() < deadline:
                try:
                    live_pages = [p for p in ctx.pages if not p.is_closed()]
                except Exception:
                    break
                if not live_pages:
                    break
                cur_page = live_pages[-1]
                try:
                    cur_url = cur_page.url or ""
                    if cur_url and not cur_url.startswith("about:"):
                        last_url = cur_url
                        low_u = cur_url.lower()
                        if any(h in low_u for h in ("klingai.com", "labs.google")):
                            saw_target_domain = True
                except Exception:
                    cur_url = ""

                try:
                    body_txt = cur_page.inner_text("body")
                    if body_txt:
                        last_txt = body_txt[:2000]
                except Exception:
                    pass

                try:
                    cookies = ctx.cookies()
                    domain_cookies = [
                        c for c in cookies
                        if any(
                            dom in str(c.get("domain") or "").lower()
                            for dom in (
                                ("klingai.com", "kwai", "kuaishou")
                                if platform == "kling"
                                else ("labs.google", "google.com")
                            )
                        )
                    ]
                    if len(domain_cookies) >= 2:
                        has_auth_cookie = True
                except Exception:
                    pass

                try:
                    cur_page.evaluate(
                        """(msg) => {
                            if (!document.body || document.getElementById('__vault_sync_hint')) return;
                            const bar = document.createElement('div');
                            bar.id = '__vault_sync_hint';
                            bar.textContent = msg;
                            bar.style.cssText = 'position:fixed;top:10px;left:50%;transform:translateX(-50%);z-index:2147483647;background:#09090b;color:#22d3ee;border:1.5px solid #22d3ee;border-radius:8px;padding:8px 14px;font:600 13px/1.3 -apple-system,sans-serif;box-shadow:0 8px 24px rgba(0,0,0,0.55);pointer-events:none;';
                            document.body.appendChild(bar);
                        }""",
                        banner_msg,
                    )
                except Exception:
                    pass

                time.sleep(0.8)
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    has_prof = (prof / "Default").exists()
    ended_on_login = _page_needs_user_auth(last_url, last_txt)
    if saw_target_domain and (has_auth_cookie or (has_prof and not ended_on_login)):
        connected = True

    state = load_sync_state(vault_dir=v_dir)
    plats = state.setdefault("platforms", {})
    prev = plats.get(platform) or {}
    plats[platform] = {
        "connected": connected,
        "needs_login": (not connected),
        "browser_channel": "",
        "connected_at": _utc_now() if connected else prev.get("connected_at", ""),
        "last_sync_at": prev.get("last_sync_at", ""),
    }
    save_sync_state(state, vault_dir=v_dir)
    return {
        "platform": platform,
        "connected": connected,
        "browser_channel": "",
        "profile_dir": str(prof),
        "saw_target_domain": saw_target_domain,
        "error": "" if connected else f"Login voor {cfg['label']} niet afgerond of venster gesloten vóór inloggen.",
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
        str(Path(__file__).resolve()),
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


def _sync_platform_in_process(
    conn: Any,
    platform: str,
    vault_dir: Path | None = None,
    headless: bool = True,
    max_scrolls: int = 8,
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

    browser_channel = _platform_channel(platform, vault_dir=v_dir)
    prof = _profile_dir(platform, vault_dir=v_dir, channel=browser_channel or None)
    if not is_platform_connected(platform, vault_dir=v_dir):
        return {
            "platform": platform,
            "status": "needs_login",
            "needs_login": True,
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "errors": [],
        }

    pending_state = load_sync_state(vault_dir=v_dir)
    pending_entry = (pending_state.get("pending_logins") or {}).get(platform)
    if isinstance(pending_entry, dict) and pending_entry.get("pid"):
        try:
            _terminate_pid_gracefully(int(pending_entry["pid"]), timeout_sec=4.0)
        except Exception:
            pass
        (pending_state.get("pending_logins") or {}).pop(platform, None)
        save_sync_state(pending_state, vault_dir=v_dir)

    cfg = PLATFORM_CONFIGS[platform]
    captured_payloads: list[Any] = []
    captured_resp_count = 0
    dom_cards: list[dict[str, Any]] = []
    needs_login = False

    with sync_playwright() as pw:
        launch_kwargs: dict[str, Any] = {
            "headless": headless,
            "viewport": {"width": 1280, "height": 840},
        }
        if browser_channel == "chrome" and find_system_chrome():
            launch_kwargs["channel"] = "chrome"
        try:
            ctx = pw.chromium.launch_persistent_context(str(prof), **launch_kwargs)
        except Exception as exc:
            err_msg = (
                f"Kon Google Chrome-profiel niet openen voor sync (sluit open Vault-Chrome vensters met ⌘Q en probeer opnieuw): {exc}"
                if browser_channel == "chrome"
                else f"Kon browser-profiel niet openen voor sync: {exc}"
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
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            def _on_response(resp: Any) -> None:
                nonlocal captured_resp_count
                try:
                    if int(resp.status or 0) >= 400:
                        return
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if any(b in ctype for b in ("image/", "video/", "audio/", "font/", "css")):
                        return
                    if not any(t in ctype for t in ("json", "javascript", "text/plain")):
                        return
                    url_low = (resp.url or "").lower()
                    if not any(h in url_low for h in cfg["host_hints"]):
                        return
                    raw_txt = resp.text()
                    if not raw_txt or len(raw_txt) > 8_000_000:
                        return
                    parsed_list = _parse_json_response_text(raw_txt)
                    if parsed_list:
                        captured_resp_count += 1
                        captured_payloads.extend(parsed_list)
                except Exception:
                    return

            page.on("response", _on_response)

            for target_url in cfg["assets_urls"]:
                try:
                    page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                except Exception:
                    continue
                page.wait_for_timeout(2200)
                cur_url = page.url or ""
                try:
                    body_txt = page.inner_text("body")
                except Exception:
                    body_txt = ""
                if _page_needs_user_auth(cur_url, body_txt):
                    needs_login = True
                    break

                # Best-effort tab switching on Kling my-assets to reveal Elements/Videos/Images feeds
                if platform == "kling":
                    for tab_label in ("Elements", "Videos", "Images"):
                        try:
                            loc = page.get_by_text(tab_label, exact=False).first
                            if loc and loc.is_visible(timeout=500):
                                loc.click(timeout=1200)
                                page.wait_for_timeout(900)
                        except Exception:
                            pass

                for _ in range(max(1, int(max_scrolls))):
                    try:
                        page.mouse.wheel(0, 1400)
                    except Exception:
                        pass
                    page.wait_for_timeout(700)

                try:
                    scraped = page.evaluate(
                        """() => {
                            const out = [];
                            const seen = new Set();
                            document.querySelectorAll('video, img').forEach(el => {
                                const src = el.currentSrc || el.src || '';
                                if (!src || seen.has(src)) return;
                                const w = el.naturalWidth || el.videoWidth || el.clientWidth || 0;
                                if (el.tagName === 'IMG' && w > 0 && w < 120) return;
                                seen.add(src);
                                const card = el.closest('[data-id], [data-task-id], article, li, div');
                                const txt = card ? (card.getAttribute('aria-label') || card.innerText || '') : '';
                                out.push({
                                    url: src,
                                    media_type: el.tagName === 'VIDEO' ? 'video' : 'image',
                                    prompt: String(txt).trim().slice(0, 400),
                                });
                            });
                            return out;
                        }"""
                    )
                    if isinstance(scraped, list):
                        dom_cards.extend(scraped)
                except Exception:
                    pass

            if needs_login:
                state = load_sync_state(vault_dir=v_dir)
                state.setdefault("platforms", {})[platform] = {
                    "connected": False,
                    "needs_login": True,
                    "browser_channel": browser_channel,
                }
                save_sync_state(state, vault_dir=v_dir)
                return {
                    "platform": platform,
                    "status": "needs_login",
                    "needs_login": True,
                    "imported": 0,
                    "duplicates": 0,
                    "prompts_enriched": 0,
                    "found_remote": 0,
                    "captured_responses": captured_resp_count,
                    "dom_cards": len(dom_cards),
                    "errors": [f"{cfg['label']} vraagt om een verse login (klik ↻ {cfg['label']})."],
                }

            if platform == "kling":
                items = extract_kling_assets_from_payloads(captured_payloads, dom_items=dom_cards)
            else:
                items = extract_flow_assets_from_payloads(captured_payloads, dom_items=dom_cards)

            def _pw_downloader(url: str, tmp_dir: Path, timeout: int, media_type: str) -> tuple[Path, str]:
                resp = ctx.request.get(url, timeout=max(5000, int(timeout) * 1000))
                if not resp.ok:
                    raise RuntimeError(f"HTTP {resp.status} bij downloaden van {url}")
                raw_bytes = resp.body()
                ct = (resp.headers.get("content-type") or "")
                ext = mcp_importer._guess_extension(url, ct, raw_bytes[:32], media_type)
                tmp_dir.mkdir(parents=True, exist_ok=True)
                fd_path = tmp_dir / f"cloud_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}{ext}"
                fd_path.write_bytes(raw_bytes)
                return fd_path, ext

            rec = reconcile_cloud_items(conn, items, vault_dir=v_dir, downloader=_pw_downloader)
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    state = load_sync_state(vault_dir=v_dir)
    plats = state.setdefault("platforms", {})
    plats[platform] = {
        "connected": True,
        "needs_login": False,
        "browser_channel": browser_channel,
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
    if rec["found_remote"] == 0:
        rec["status_note"] = (
            f"Geen remote creaties opgepikt bij {cfg['label']} "
            f"(responses={captured_resp_count}, DOM={len(dom_cards)} — controleer login via ↻ {cfg['label']})."
        )
    else:
        rec["status_note"] = ""
    return rec


def sync_platform(
    conn: Any,
    platform: str,
    vault_dir: Path | None = None,
    headless: bool = True,
    max_scrolls: int = 8,
    use_subprocess: bool = True,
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
    if not is_platform_connected(platform, vault_dir=v_dir):
        return {
            "platform": platform,
            "status": "needs_login",
            "needs_login": True,
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "found_remote": 0,
            "errors": [],
        }

    if not use_subprocess:
        return _sync_platform_in_process(
            conn,
            platform,
            vault_dir=v_dir,
            headless=headless,
            max_scrolls=max_scrolls,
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
        str(Path(__file__).resolve()),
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
            timeout=180,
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
) -> dict[str, Any]:
    """Run standard local Vault scan + connected Kling & Google Flow sync with zero config."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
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

    for plat in sources:
        if not is_platform_connected(plat, vault_dir=v_dir):
            summary["needs_login"].append(plat)
            summary["platforms"][plat] = {"status": "needs_login", "needs_login": True, "imported": 0, "duplicates": 0, "found_remote": 0}
            continue
        res = sync_platform(conn, plat, vault_dir=v_dir, headless=True)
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

    return summary


def main(argv: list[str] | None = None) -> int:
    import importlib
    import os

    parser = argparse.ArgumentParser(description="Zero-config Kling & Google Flow Vault Sync")
    parser.add_argument("--login", choices=("kling", "google_flow"), help="1x interactief inloggen in lokaal profiel")
    parser.add_argument("--sync-platform", choices=("kling", "google_flow"), help="Sync één cloud-platform")
    parser.add_argument("--sync", action="store_true", help="Sync standaard paden + gekoppelde cloud-bronnen")
    parser.add_argument("--auto-on-start", action="store_true", help="Alleen syncen als auto_sync_on_startup aan staat")
    parser.add_argument("--vault-dir", default=None, help="Standaard of aangepast Vault-pad")
    parser.add_argument("--timeout", type=int, default=240, help="Login timeout in seconden")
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


if __name__ == "__main__":
    raise SystemExit(main())
