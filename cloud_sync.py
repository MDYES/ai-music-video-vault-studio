"""Zero-config Kling AI & Google Flow Vault sync with persistent local sessions & 3-layer dedup."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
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

PLATFORM_CONFIGS: dict[str, dict[str, Any]] = {
    "kling": {
        "label": "Kling AI",
        "login_url": "https://app.klingai.com/global/",
        "assets_urls": [
            "https://app.klingai.com/global/my-assets",
            "https://app.klingai.com/global/",
        ],
        "host_hints": ("klingai.com", "kwai", "kling"),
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


def _profile_dir(platform: str, vault_dir: Path | None = None) -> Path:
    clean = "google_flow" if platform in ("flow", "google_flow", "google-flow") else "kling"
    if vault_dir is None:
        return config.SYNC_PROFILE_DIR / clean
    return Path(vault_dir).expanduser().resolve() / "_catalog" / ".sync_profile" / clean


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
    prof = _profile_dir(platform, vault_dir=vault_dir)
    if bool(p_info.get("connected")) and prof.exists():
        return True
    # Also recognize populated persistent Chromium profile directory
    return (prof / "Default").exists()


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


def connect_platform_interactive(
    platform: str,
    timeout_sec: int = 180,
    vault_dir: Path | None = None,
) -> dict[str, Any]:
    """Open a visible persistent Chromium profile once so the user signs into Kling or Flow cleanly."""
    if platform not in PLATFORM_CONFIGS:
        return {"platform": platform, "connected": False, "error": f"Onbekend platform: {platform}"}
    if not HAS_PLAYWRIGHT:
        return {
            "platform": platform,
            "connected": False,
            "error": "Playwright niet geïnstalleerd. Draai ./install_to_mac_vault.sh --reinstall-pip",
        }

    cfg = PLATFORM_CONFIGS[platform]
    prof = _profile_dir(platform, vault_dir=vault_dir)
    prof.mkdir(parents=True, exist_ok=True)
    connected = False

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(prof),
            headless=False,
            viewport={"width": 1280, "height": 840},
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(cfg["login_url"], wait_until="domcontentloaded", timeout=30000)
            deadline = time.monotonic() + max(15, int(timeout_sec))
            while time.monotonic() < deadline:
                if page.is_closed():
                    break
                cur_url = page.url or ""
                try:
                    txt = page.inner_text("body")
                except Exception:
                    txt = ""
                on_target = any(h in cur_url.lower() for h in ("klingai.com", "labs.google"))
                if on_target and not _page_needs_user_auth(cur_url, txt):
                    # Confirm sign-in state via non-login URL + visible content
                    if platform == "google_flow" and ("/fx/tools/flow" in cur_url.lower()) and "sign in" not in txt[:500].lower():
                        connected = True
                        break
                    if platform == "kling" and ("klingai.com" in cur_url.lower()) and "sign in" not in txt[:500].lower() and "log in" not in txt[:500].lower():
                        connected = True
                        break
                time.sleep(1.0)
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    state = load_sync_state(vault_dir=vault_dir)
    plats = state.setdefault("platforms", {})
    plats[platform] = {
        "connected": connected,
        "connected_at": _utc_now() if connected else (plats.get(platform) or {}).get("connected_at", ""),
        "last_sync_at": (plats.get(platform) or {}).get("last_sync_at", ""),
    }
    save_sync_state(state, vault_dir=vault_dir)
    return {"platform": platform, "connected": connected, "profile_dir": str(prof)}


def sync_platform(
    conn: Any,
    platform: str,
    vault_dir: Path | None = None,
    headless: bool = True,
    max_scrolls: int = 8,
) -> dict[str, Any]:
    """Scan all remote Kling or Google Flow creations + prompts against the Vault without duplicates."""
    if platform not in PLATFORM_CONFIGS:
        return {"platform": platform, "status": "error", "imported": 0, "duplicates": 0, "prompts_enriched": 0, "errors": [f"Onbekend platform: {platform}"]}

    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    if not HAS_PLAYWRIGHT:
        return {
            "platform": platform,
            "status": "missing_playwright",
            "needs_login": False,
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "errors": ["Playwright ontbreekt in .venv — draai ./install_to_mac_vault.sh --reinstall-pip"],
        }

    prof = _profile_dir(platform, vault_dir=v_dir)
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

    cfg = PLATFORM_CONFIGS[platform]
    captured_payloads: list[Any] = []
    dom_cards: list[dict[str, Any]] = []
    needs_login = False

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(prof),
            headless=headless,
            viewport={"width": 1280, "height": 840},
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            def _on_response(resp: Any) -> None:
                try:
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "json" not in ctype:
                        return
                    if not any(h in resp.url.lower() for h in cfg["host_hints"]):
                        return
                    data = resp.json()
                    captured_payloads.append(data)
                except Exception:
                    return

            page.on("response", _on_response)

            for target_url in cfg["assets_urls"]:
                page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1800)
                cur_url = page.url or ""
                try:
                    body_txt = page.inner_text("body")
                except Exception:
                    body_txt = ""
                if _page_needs_user_auth(cur_url, body_txt):
                    needs_login = True
                    break

                for _ in range(max(1, int(max_scrolls))):
                    page.mouse.wheel(0, 1400)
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
                state.setdefault("platforms", {})[platform] = {"connected": False, "needs_login": True}
                save_sync_state(state, vault_dir=v_dir)
                return {
                    "platform": platform,
                    "status": "needs_login",
                    "needs_login": True,
                    "imported": 0,
                    "duplicates": 0,
                    "prompts_enriched": 0,
                    "found_remote": 0,
                    "errors": [f"{cfg['label']} vraagt om een verse login (klik Koppel {cfg['label']})."],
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
        "last_sync_at": _utc_now(),
        "last_imported": rec["imported"],
        "last_duplicates": rec["duplicates"],
        "last_found_remote": rec["found_remote"],
    }
    save_sync_state(state, vault_dir=v_dir)
    rec["platform"] = platform
    rec["status"] = "ok"
    rec["needs_login"] = False
    return rec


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
        "duplicates": 0,
        "prompts_enriched": 0,
        "needs_login": [],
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
            summary["platforms"][plat] = {"status": "needs_login", "imported": 0, "duplicates": 0}
            continue
        res = sync_platform(conn, plat, vault_dir=v_dir, headless=True)
        summary["platforms"][plat] = res
        summary["cloud_imported"] += int(res.get("imported", 0))
        summary["duplicates"] += int(res.get("duplicates", 0))
        summary["prompts_enriched"] += int(res.get("prompts_enriched", 0))
        if res.get("needs_login"):
            summary["needs_login"].append(plat)
        summary["errors"].extend(res.get("errors") or [])

    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-config Kling & Google Flow Vault Sync")
    parser.add_argument("--login", choices=("kling", "google_flow"), help="1x interactief inloggen in lokaal profiel")
    parser.add_argument("--sync", action="store_true", help="Sync standaard paden + gekoppelde cloud-bronnen")
    parser.add_argument("--auto-on-start", action="store_true", help="Alleen syncen als auto_sync_on_startup aan staat")
    args = parser.parse_args(argv)

    config.ensure_dirs()
    if args.login:
        res = connect_platform_interactive(args.login)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("connected") else 1

    if args.auto_on_start:
        saved = db.load_studio_settings()
        if not bool(saved.get("auto_sync_on_startup", False)):
            return 0
        if not (is_platform_connected("kling") or is_platform_connected("google_flow")):
            return 0

    conn = db.get_conn()
    try:
        res = sync_all_sources(conn, include_local_scan=True)
        print(json.dumps(res, ensure_ascii=False))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
