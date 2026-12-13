"""Google Flow URL filters, payload extraction, landing-page navigation & page collection."""
from __future__ import annotations

import re
import time
from typing import Any
import urllib.parse

import mcp_importer
import sync_common

FLOW_PROJECTS_URL = "https://labs.google/fx/tools/flow/projects"

_FLOW_PUBLIC_SHOWCASE_RE = re.compile(
    r"(?:gstatic\.com/aitestkitchen/website/flow/landing_page|"
    r"/website/flow/|/landing_page/|/landing_hero|/landing_video|"
    r"/(?:showcase|gallery|featured|explore|examples?|samples?|marketing|filmmakers?|promo|demo)/|"
    r"\.svg(?:$|[?#]))",
    re.IGNORECASE,
)
_FLOW_PUBLIC_API_DENY_RE = re.compile(
    r"(?:/|^|[?&_-])(landing|showcase|gallery|featured|explore|examples?|samples?|marketing|public|promo|config|flags|telemetry)(?:[/?.&_-]|$)",
    re.IGNORECASE,
)
_FLOW_PERSONAL_API_ALLOW_RE = re.compile(
    r"(?:aisandbox-pa\.googleapis\.com|/fx/api/|trpc|project|workflow|generation|media|clip|video|image|batch|asset|history)",
    re.IGNORECASE,
)
_FLOW_PUBLIC_NODE_CHANNELS = {
    "showcase",
    "gallery",
    "landing",
    "featured",
    "explore",
    "example",
    "examples",
    "sample",
    "samples",
    "marketing",
    "public",
}


def is_flow_public_showcase_url(url: str) -> bool:
    """Return True if a URL belongs to Google Flow's public landing page, marketing showcase, or SVG UI."""
    raw = (url or "").strip()
    if not raw:
        return True
    return bool(_FLOW_PUBLIC_SHOWCASE_RE.search(raw))


def is_flow_landing_page_url(url: str) -> bool:
    """Return True when a Google Flow URL is the top-level marketing/entry landing page (not inside a project)."""
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if not (host == "labs.google" or host.endswith(".labs.google")):
        return False
    path = (parsed.path or "").rstrip("/").lower()
    return path.endswith("/tools/flow") and "/project/" not in path and "/projects" not in path


def is_flow_personal_project_url(url: str) -> bool:
    """Return True ONLY when a Flow URL points inside a user's personal Flow project workspace (not landing/showcase)."""
    raw = (url or "").strip()
    if not raw or is_flow_public_showcase_url(raw):
        return False
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if not (host == "labs.google" or host.endswith(".labs.google")):
        return False
    path = (parsed.path or "").lower()
    if any(tok in path for tok in ("/showcase", "/gallery", "/explore", "/landing", "/about")):
        return False
    clean_path = path.rstrip("/")
    return "/project/" in path or "/projects/" in path or clean_path.endswith("/projects")


def is_flow_personal_api_url(url: str) -> bool:
    """Return True ONLY for personal Google Flow project/generation API endpoints (never public showcase/landing)."""
    raw = (url or "").strip()
    if not raw or is_flow_public_showcase_url(raw):
        return False
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if not any(
        host == dom or host.endswith(f".{dom}")
        for dom in ("labs.google", "googleapis.com")
    ):
        return False
    if _FLOW_PUBLIC_API_DENY_RE.search(parsed.path or ""):
        return False
    return bool(_FLOW_PERSONAL_API_ALLOW_RE.search(raw))


def _is_flow_public_showcase_node(node: dict[str, Any]) -> bool:
    """Return True if a Google Flow payload node belongs to public showcase/landing examples rather than a personal project."""
    for flag_k in ("isShowcase", "is_showcase", "isFeatured", "is_featured", "isExample", "is_example", "isSample", "is_sample", "isPublic", "is_public"):
        if node.get(flag_k) is True:
            return True
    for ch_k in ("channel", "section", "feedType", "feed_type", "tab", "category", "sourceType", "source_type"):
        val = str(node.get(ch_k) or "").strip().lower()
        if val in _FLOW_PUBLIC_NODE_CHANNELS:
            return True
    for url_k in ("_source_url", "api_url", "apiUrl", "pageUrl", "page_url"):
        u = str(node.get(url_k) or "").strip()
        if not u:
            continue
        if url_k in ("pageUrl", "page_url"):
            if not is_flow_personal_project_url(u):
                return True
        else:
            if not is_flow_personal_api_url(u):
                return True
    return False


def extract_flow_assets_from_payloads(
    payloads: list[Any],
    dom_items: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Extract normalized personal Google Flow project videos, stills & prompts; reject public landing/showcase slop."""
    out: list[dict[str, Any]] = []
    seen_keys: dict[tuple[str, str], dict[str, Any]] = {}

    def _walk(node: Any, inh_prompt: str = "", inh_id: str = "", inh_tags: list[str] | None = None) -> None:
        if isinstance(node, list):
            for el in node:
                _walk(el, inh_prompt=inh_prompt, inh_id=inh_id, inh_tags=inh_tags)
            return
        if not isinstance(node, dict):
            return

        if _is_flow_public_showcase_node(node):
            return

        if "_source_url" in node and "payload" in node:
            src_u = str(node.get("_source_url") or "")
            if not is_flow_personal_api_url(src_u):
                return
            _walk(node["payload"], inh_prompt=inh_prompt, inh_id=inh_id, inh_tags=inh_tags)
            return

        cur_prompt = sync_common._extract_prompt_from_dict(node, inh_prompt)
        cur_id = sync_common._extract_id_from_dict(node, inh_id)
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

        if candidate_url and not is_flow_public_showcase_url(candidate_url) and sync_common._is_candidate_media_url(candidate_url):
            mtype = mcp_importer._infer_media_type(
                candidate_url,
                str(node.get("mimeType") or node.get("mediaType") or node.get("type") or ""),
            )
            sync_common._append_unique_item(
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

        skip_child_keys = {"thumbnail", "thumb", "poster", "cover"} if vid_url else set()
        for k, v in node.items():
            if k in skip_child_keys:
                continue
            if isinstance(v, (dict, list)):
                _walk(v, inh_prompt=cur_prompt, inh_id=cur_id, inh_tags=cur_tags)

    for payload in payloads:
        _walk(payload)

    for idx, card in enumerate(dom_items or [], start=1):
        if not isinstance(card, dict):
            continue
        page_u = str(card.get("page_url") or card.get("pageUrl") or "").strip()
        if page_u and not is_flow_personal_project_url(page_u):
            continue
        url = str(card.get("url") or "").strip()
        if is_flow_public_showcase_url(url) or not sync_common._is_candidate_media_url(url):
            continue
        mtype = mcp_importer._infer_media_type(url, str(card.get("media_type") or ""))
        sid = str(card.get("source_id") or "").strip() or f"google_flow:dom:{idx}"
        sync_common._append_unique_item(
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


def _advance_flow_past_landing_page(page: Any, ctx: Any = None) -> bool:
    """When Google Flow sits on the landing page while logged into Google, auto-click 'Create with Flow' or navigate to projects."""
    _ = ctx
    try:
        cur_u = (page.url or "").strip()
    except Exception:
        return False
    if is_flow_personal_project_url(cur_u) and "/project/" in cur_u.lower():
        return False

    sync_common._set_browser_banner(page, "AI Video Vault — Google Flow automatisch openen…", tone="info")
    clicked = False
    cta_labels = (
        "Create with Flow",
        "Open Flow",
        "My projects",
        "Projects",
        "Start creating",
        "Launch Flow",
        "Get started",
    )
    for btn_lbl in cta_labels:
        for finder in (
            lambda l=btn_lbl: page.get_by_role("button", name=l).first,
            lambda l=btn_lbl: page.get_by_role("link", name=l).first,
            lambda l=btn_lbl: page.get_by_text(l, exact=False).first,
        ):
            try:
                loc = finder()
                if loc and loc.is_visible(timeout=500):
                    loc.click(timeout=1500)
                    clicked = True
                    sync_common._settle_page_dom(page, wait_ms=2500)
                    break
            except Exception:
                continue
        if clicked:
            break

    try:
        after_u = (page.url or "").strip()
    except Exception:
        after_u = cur_u
    if is_flow_personal_project_url(after_u):
        return True

    # Fallback: check DOM for any personal project/projects link, or navigate directly to FLOW_PROJECTS_URL
    direct_target = ""
    try:
        found = page.evaluate(
            """() => {
                const a = document.querySelector('a[href*="/project/"], a[href*="/projects"]');
                return a ? (a.href || a.getAttribute('href') || '') : '';
            }"""
        )
        if isinstance(found, str) and found.strip() and is_flow_personal_project_url(found.strip()):
            direct_target = found.strip()
    except Exception:
        pass

    if not direct_target and is_flow_landing_page_url(after_u):
        direct_target = FLOW_PROJECTS_URL

    if direct_target:
        try:
            page.goto(direct_target, wait_until="domcontentloaded", timeout=15000)
            sync_common._settle_page_dom(page, wait_ms=2000)
            return True
        except Exception:
            pass
    return clicked


def _collect_flow_page_assets(
    page: Any,
    ctx: Any,
    captured_payloads: list[Any],
    dom_cards: list[dict[str, Any]],
    max_scrolls: int = 8,
    ensure_navigate: bool = False,
) -> bool:
    """Collect personal Google Flow project media & prompts ONLY (never public landing/showcase). Returns needs_login."""
    flow_root = sync_common.PLATFORM_CONFIGS["google_flow"]["login_url"]
    sync_common._set_browser_banner(page, "AI Video Vault — Google Flow projecten laden…", tone="info")
    cur_start = (page.url or "").strip()
    if ensure_navigate or not cur_start.lower().startswith("https://labs.google"):
        if not is_flow_personal_project_url(cur_start):
            try:
                page.goto(flow_root, wait_until="domcontentloaded", timeout=25000)
            except Exception:
                pass
            sync_common._settle_page_dom(page, wait_ms=2500)

    # Wait briefly if Google Flow is still finishing an OAuth/session redirect onto labs.google
    redirect_deadline = time.monotonic() + 8.0
    while time.monotonic() < redirect_deadline:
        cur_u = (page.url or "").strip()
        if cur_u.lower().startswith("https://labs.google") and not sync_common._is_cdp_auth_redirect_url(cur_u):
            break
        page.wait_for_timeout(500)

    cur_url = page.url or ""
    try:
        body_txt = page.inner_text("body")
    except Exception:
        body_txt = ""
    sig = sync_common.detect_page_login_signals(page, ctx, "google_flow", captured_payloads=captured_payloads)
    if sync_common._page_needs_user_auth(
        cur_url,
        body_txt,
        platform="google_flow",
        page_signals=sig,
    ):
        return True

    # Auto-advance past the landing page labs.google/fx/tools/flow when logged into Google
    if is_flow_landing_page_url(cur_url):
        _advance_flow_past_landing_page(page, ctx)
        cur_url = page.url or cur_url

    project_urls: list[str] = []
    if is_flow_personal_project_url(cur_url) and "/project/" in cur_url.lower():
        # Reused tab already on a personal Flow project: reload once so our attached response listener captures project JSON
        if not captured_payloads:
            try:
                page.reload(wait_until="domcontentloaded", timeout=20000)
                sync_common._settle_page_dom(page, wait_ms=2000)
            except Exception:
                pass
        project_urls.append(page.url or cur_url)
    else:
        try:
            found_links = page.evaluate(
                """() => {
                    const urls = [];
                    const seen = new Set();
                    document.querySelectorAll('a[href*="/project/"]').forEach(a => {
                        const h = a.href || '';
                        if (h && !seen.has(h)) {
                            seen.add(h);
                            urls.push(h);
                        }
                    });
                    return urls;
                }"""
            )
            if isinstance(found_links, list):
                for u in found_links:
                    if isinstance(u, str) and is_flow_personal_project_url(u) and u not in project_urls:
                        project_urls.append(u)
        except Exception:
            pass
        if is_flow_personal_project_url(page.url or "") and (page.url or "") not in project_urls:
            project_urls.append(page.url or "")

    flow_after_url = page.url or ""
    try:
        flow_after_txt = page.inner_text("body")
    except Exception:
        flow_after_txt = ""
    if not project_urls and not captured_payloads and sync_common._page_needs_user_auth(
        flow_after_url,
        flow_after_txt,
        platform="google_flow",
        page_signals=sync_common.detect_page_login_signals(page, ctx, "google_flow", captured_payloads=captured_payloads),
    ):
        return True

    def _count_flow_dom_media() -> int:
        try:
            return int(page.evaluate("""() => document.querySelectorAll('video, img').length""") or 0)
        except Exception:
            return 0

    max_scroll_rounds = max(1, min(int(max_scrolls), sync_common.MAX_SCROLL_STEPS))
    for proj_idx, proj_u in enumerate(project_urls[:12], start=1):
        try:
            sync_common._set_browser_banner(
                page,
                f"AI Video Vault — Google Flow project {proj_idx}/{min(len(project_urls), 12)} scannen…",
                tone="info",
            )
            if (page.url or "") != proj_u:
                page.goto(proj_u, wait_until="domcontentloaded", timeout=20000)
                sync_common._settle_page_dom(page, wait_ms=2000)
            if not is_flow_personal_project_url(page.url or ""):
                continue
            prev_api_n = len(extract_flow_assets_from_payloads(captured_payloads))
            prev_dom_n = _count_flow_dom_media()
            stale_rounds = 0
            for _ in range(max_scroll_rounds):
                try:
                    page.mouse.wheel(0, 1400)
                except Exception:
                    pass
                sync_common._settle_page_dom(page, wait_ms=700)
                cur_api_n = len(extract_flow_assets_from_payloads(captured_payloads))
                cur_dom_n = _count_flow_dom_media()
                if cur_api_n >= sync_common.MAX_RECENT_CREATIONS_PER_PLATFORM * 2:
                    break
                if cur_api_n <= prev_api_n and cur_dom_n <= prev_dom_n:
                    stale_rounds += 1
                    if stale_rounds >= sync_common.MAX_STALE_SCROLL_ROUNDS:
                        break
                else:
                    stale_rounds = 0
                    prev_api_n = cur_api_n
                    prev_dom_n = cur_dom_n
            dom_cards.extend(sync_common._scrape_platform_dom(page, "google_flow"))
        except Exception:
            continue

    return False


sync_common.register_platform_adapter(
    "google_flow",
    {
        "projects_url": FLOW_PROJECTS_URL,
        "is_public_showcase_url": is_flow_public_showcase_url,
        "is_landing_page_url": is_flow_landing_page_url,
        "is_personal_project_url": is_flow_personal_project_url,
        "is_personal_api_url": is_flow_personal_api_url,
        "extract_assets": extract_flow_assets_from_payloads,
        "advance_past_landing_page": _advance_flow_past_landing_page,
        "collect_page_assets": _collect_flow_page_assets,
    },
)
