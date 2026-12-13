"""Kling AI URL filters, MCP/payload parsing, debug diagnostics & page collection."""
from __future__ import annotations

import re
from typing import Any
import urllib.parse

import db
import mcp_importer
import sync_common

KLING_USER_ASSETS_BASE_URL = "https://kling.ai/app/user-assets/materials"
KLING_USER_ASSETS_URL = "https://kling.ai/app/user-assets/materials?ac=1"
KLING_CDN_DOMAINS = (
    "kling.ai",
    "klingai.com",
    "kwai.net",
    "kuaishou.com",
    "kwaicdn.com",
    "kwai.com",
    "yximgs.com",
)

_KLING_OFFICIAL_PRESET_ID_RE = re.compile(r"^(?:kling:(?:still|work|element):)?o_\d+$", re.IGNORECASE)
_KLING_PUBLIC_PATH_DENY_RE = re.compile(
    r"(?:/|^|[?&_-])("
    r"explore|inspiration|community|recommend|discover|plaza|showcase|trending|public|"
    r"square|creative[-_]?circle|leaderboard|featured|banner|home[-_]?feed|hot[-_]?works|"
    r"popular|gallery|templates?|feed/public|activity|shorts"
    r")(?:[/?.&_-]|$)",
    re.IGNORECASE,
)
_KLING_PERSONAL_API_ALLOW_RE = re.compile(
    r"(?:user[-_]?assets?|materials?|my[-_]?assets?|personal|works?(?:/detail|/list|/info|/get|/personal)?|"
    r"tasks?(?:/detail|/list|/info|/history|/status|/query)?|creations?|creatives?|elements?|generations?|"
    r"history|album|collection|assets?(?:/list|/detail|/get|/query)?|media(?:/list|/detail)?|library|folder|"
    r"records?|outputs?|studio|graphql|user/|mine|space|ugc)",
    re.IGNORECASE,
)
_KLING_NON_ASSET_API_RE = re.compile(
    r"(?:/|^)(?:telemetry|beacon|metrics|analytics|i18n|locales?|abtest|experiments?|config|flags|"
    r"notifications?|unread|billing|payment|vip|membership|coupon|pricing)(?:/|$|[?])",
    re.IGNORECASE,
)
_KLING_PUBLIC_NODE_CHANNELS = {
    "explore",
    "inspiration",
    "community",
    "recommend",
    "discover",
    "plaza",
    "showcase",
    "public",
    "trending",
    "square",
    "popular",
    "featured",
}
_KLING_PROMO_MEDIA_RE = re.compile(
    r"(?:/ai_portal/|/kling/element/|/login/[^/]*\.(?:mp4|mov|webm|m4v|jpg|jpeg|png|webp)|"
    r"skill[-_](?:danjia[-_]|phase\d+[-_])?covers|/kling-web/assets/|home-background|home-title|\.svg(?:$|[?#]))",
    re.IGNORECASE,
)
_KLING_CONTAINER_LIST_KEYS = (
    "works",
    "materials",
    "items",
    "list",
    "records",
    "results",
    "generations",
    "elements",
    "creations",
    "history",
    "data",
)
_KLING_SKIP_AFTER_LEAF_KEYS = {
    "resource",
    "cover",
    "thumbnail",
    "thumb",
    "poster",
    "previewImage",
    "firstFrame",
    "lastFrame",
    "startFrame",
    "endFrame",
    "inputImage",
    "refImage",
    "referenceImage",
    "taskInfo",
    "task_info",
    "inputs",
    "arguments",
    "argumentsList",
    "params",
    "metadata",
    "meta",
    "extra",
    "ext",
    "config",
}


def is_kling_user_assets_page_url(url: str) -> bool:
    """Return True ONLY for the user's personal Kling library under kling.ai/.../user-assets/materials."""
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if not sync_common._host_matches_domains(host, ("kling.ai", "klingai.com")):
        return False
    path = (parsed.path or "").lower()
    if _KLING_PUBLIC_PATH_DENY_RE.search(path):
        return False
    return "/user-assets/materials" in path


def _is_kling_official_preset_id(raw_id: str) -> bool:
    """Return True for Kling official preset/template IDs such as '0', 'o_136', or 'kling:still:o_136'."""
    clean = (raw_id or "").strip()
    if not clean:
        return False
    return clean == "0" or bool(_KLING_OFFICIAL_PRESET_ID_RE.match(clean))


def _is_kling_official_preset_url(url: str) -> bool:
    """Return True if a Kling CDN URL points to promo/ai_portal or base64-encoded /kimg/ kling/element/ presets."""
    raw = (url or "").strip()
    if not raw:
        return False
    if _KLING_PROMO_MEDIA_RE.search(raw):
        return True
    decoded = db._decode_kling_kimg_payload(raw)
    if decoded:
        low = decoded.lower()
        if "kling/element/" in low or "ai_portal/" in low:
            return True
    return False


def is_kling_cdn_media_url(url: str) -> bool:
    """Return True for media URLs hosted on official Kling/Kuaishou CDN domains (excluding promo/UI/web/preset assets)."""
    raw = (url or "").strip()
    if not (raw.startswith("http://") or raw.startswith("https://")):
        return False
    if sync_common._UI_ASSET_NOISE_RE.search(raw) or _is_kling_official_preset_url(raw):
        return False
    parsed = urllib.parse.urlsplit(raw)
    if not sync_common._host_matches_domains(parsed.hostname or "", KLING_CDN_DOMAINS):
        return False
    if sync_common._NON_MEDIA_WEB_EXT_RE.search(parsed.path or ""):
        return False
    return True


def is_kling_personal_api_url(url: str) -> bool:
    """Return True ONLY for Kling personal user-assets/materials API endpoints; reject public explore/feed APIs."""
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if not sync_common._host_matches_domains(host, KLING_CDN_DOMAINS):
        return False
    path = parsed.path or ""
    query = parsed.query or ""
    path_and_query = f"{path}?{query}"
    if _KLING_PUBLIC_PATH_DENY_RE.search(path):
        return False
    if _KLING_PUBLIC_PATH_DENY_RE.search(query):
        return False
    if _KLING_PROMO_MEDIA_RE.search(path):
        return False
    if _KLING_NON_ASSET_API_RE.search(path):
        return False
    if _KLING_PERSONAL_API_ALLOW_RE.search(path):
        return True
    qs = urllib.parse.parse_qs(query)
    for key in ("workId", "work_id", "materialId", "material_id", "taskId", "task_id"):
        if qs.get(key):
            return True
    return "/user-assets/materials" in path_and_query.lower()


def extract_kling_work_id_from_url(url: str) -> str:
    """Extract workId or materialId from a Kling URL such as .../user-assets/materials?ac=1&workId=328910811325023."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw)
    qs = urllib.parse.parse_qs(parsed.query or "")
    for key in ("workId", "work_id", "materialId", "material_id", "taskId", "task_id"):
        vals = qs.get(key)
        if vals and str(vals[0]).strip():
            return str(vals[0]).strip()
    return ""


def _infer_kling_media_type(url: str, node: dict[str, Any] | None = None, hint: str = "") -> str:
    """Infer exact 'video' vs 'image' type for Kling works/materials, even on extensionless CDN URLs."""
    u_low = (url or "").strip().lower()
    u_path = urllib.parse.urlsplit(u_low).path
    if re.search(r"\.(?:mp4|mov|m4v|webm|mkv)(?:$|[?#])", u_low):
        return "video"
    if re.search(r"\.(?:png|jpe?g|webp|bmp|tiff|gif)(?:$|[?#])", u_low):
        return "image"

    hint_parts: list[str] = [str(hint or "")]
    if isinstance(node, dict):
        for tk in (
            "mediaType",
            "media_type",
            "materialType",
            "material_type",
            "contentType",
            "content_type",
            "assetType",
            "asset_type",
            "workType",
            "work_type",
            "taskType",
            "task_type",
            "bizType",
            "biz_type",
            "category",
            "mimeType",
            "mime_type",
            "type",
        ):
            v = node.get(tk)
            if isinstance(v, str) and v.strip():
                hint_parts.append(v.strip())
        for sub_k in ("resource", "taskInfo", "task_info", "workInfo", "work_info", "materialInfo", "material_info"):
            sub = node.get(sub_k)
            if isinstance(sub, dict):
                for tk in ("type", "mediaType", "contentType", "mimeType", "taskType", "workType"):
                    v = sub.get(tk)
                    if isinstance(v, str) and v.strip():
                        hint_parts.append(v.strip())

    joined = " ".join(hint_parts).lower()
    if any(
        tok in joined
        for tok in ("video", "mp4", "mov", "webm", "m2v", "i2v", "t2v", "v2v", "img2vid", "image2vid", "text2vid", "motion", "lipsync", "lip_sync")
    ):
        return "video"
    if any(
        tok in joined
        for tok in ("image", "img", "photo", "still", "picture", "pic", "t2i", "i2i", "text2img", "img2img", "png", "jpeg", "jpg", "webp")
    ):
        return "image"

    if isinstance(node, dict):
        res_obj = node.get("resource") if isinstance(node.get("resource"), dict) else {}
        for dk in ("duration", "durationMs", "duration_ms", "videoDuration", "video_duration"):
            dv = node.get(dk) if node.get(dk) is not None else res_obj.get(dk)
            try:
                if dv is not None and float(dv) > 0:
                    return "video"
            except (TypeError, ValueError):
                pass
        if any(node.get(k) for k in ("urlWithoutWatermark", "noWatermarkUrl", "videoUrl", "video_url", "playUrl", "mp4Url")):
            return "video"
        if any(node.get(k) for k in ("imageUrl", "image_url", "originImageUrl", "origin_image_url", "imgUrl", "picUrl", "photoUrl")):
            return "image"

    host = (urllib.parse.urlsplit(u_low).hostname or "").lower()
    if re.match(r"^v\d+[-.]", host) or "txmov" in host or any(tok in u_path for tok in ("/video", "m2v_", "i2v_", "t2v_", "v2v_")):
        return "video"
    if re.match(r"^p\d+[-.]", host) or any(tok in u_path for tok in ("/image", "/img", "/photo", "t2i_", "i2i_")):
        return "image"

    return mcp_importer._infer_media_type(url, joined)


def _is_kling_public_feed_node(node: dict[str, Any]) -> bool:
    """Return True if a Kling payload node explicitly belongs to a public explore/community feed."""
    for flag_k in ("isPublicFeed", "is_public_feed", "fromCommunity", "from_community", "isExplore", "is_explore"):
        if node.get(flag_k) is True:
            return True
    for ch_k in ("channel", "feedType", "feed_type", "tab", "sourceType", "source_type", "scene"):
        val = str(node.get(ch_k) or "").strip().lower()
        if val in _KLING_PUBLIC_NODE_CHANNELS:
            return True
    for url_k in ("_source_url", "api_url", "apiUrl", "pageUrl", "page_url"):
        u = str(node.get(url_k) or "").strip()
        if not u:
            continue
        if url_k in ("pageUrl", "page_url"):
            if not is_kling_user_assets_page_url(u):
                return True
        else:
            if not is_kling_personal_api_url(u):
                return True
    return False


def _collect_kling_node_media_urls(node: dict[str, Any]) -> tuple[str, str, list[str]]:
    """Return (video_url, image_url, rejected_urls) extracted from a single Kling work/material dict."""
    rejected: list[str] = []

    def _pick_first(cands: list[str]) -> str:
        for raw in cands:
            u = str(raw or "").strip()
            if not (u.startswith("http://") or u.startswith("https://")):
                continue
            if sync_common._is_candidate_media_url(u):
                return u
            rejected.append(u)
        return ""

    res_val = node.get("resource")
    res_obj = res_val if isinstance(res_val, dict) else None
    res_str = res_val.strip() if isinstance(res_val, str) else ""

    vid_cands: list[str] = [
        node.get("urlWithoutWatermark") or "",
        node.get("noWatermarkUrl") or "",
        node.get("no_watermark_url") or "",
        node.get("videoUrl") or "",
        node.get("video_url") or "",
        node.get("playUrl") or "",
        node.get("play_url") or "",
        node.get("mp4Url") or "",
        node.get("mp4_url") or "",
        node.get("streamUrl") or "",
        node.get("stream_url") or "",
        node.get("watermarkedUrl") or "",
    ]
    if res_obj:
        vid_cands.extend(
            [
                res_obj.get("urlWithoutWatermark") or "",
                res_obj.get("noWatermarkUrl") or "",
                res_obj.get("videoUrl") or "",
                res_obj.get("video_url") or "",
                res_obj.get("playUrl") or "",
                res_obj.get("mp4Url") or "",
            ]
        )

    img_cands: list[str] = [
        node.get("imageUrl") or "",
        node.get("image_url") or "",
        node.get("originImageUrl") or "",
        node.get("origin_image_url") or "",
        node.get("originalUrl") or "",
        node.get("original_url") or "",
        node.get("imgUrl") or "",
        node.get("img_url") or "",
        node.get("picUrl") or "",
        node.get("pic_url") or "",
        node.get("photoUrl") or "",
        node.get("photo_url") or "",
    ]
    if res_obj:
        img_cands.extend(
            [
                res_obj.get("imageUrl") or "",
                res_obj.get("image_url") or "",
                res_obj.get("originImageUrl") or "",
                res_obj.get("originalUrl") or "",
            ]
        )

    generic_cands: list[str] = [
        node.get("materialUrl") or "",
        node.get("material_url") or "",
        node.get("mediaUrl") or "",
        node.get("media_url") or "",
        node.get("fileUrl") or "",
        node.get("file_url") or "",
        node.get("assetUrl") or "",
        node.get("asset_url") or "",
        node.get("cdnUrl") or "",
        node.get("cdn_url") or "",
        node.get("resourceUrl") or "",
        node.get("resource_url") or "",
        node.get("sourceUrl") or "",
        node.get("source_url") or "",
        node.get("originUrl") or "",
        node.get("origin_url") or "",
        node.get("downloadUrl") or "",
        node.get("download_url") or "",
        node.get("url") or "",
        res_str,
    ]
    if res_obj:
        generic_cands.extend(
            [
                res_obj.get("resource") or "",
                res_obj.get("originUrl") or "",
                res_obj.get("origin_url") or "",
                res_obj.get("url") or "",
                res_obj.get("downloadUrl") or "",
                res_obj.get("mediaUrl") or "",
                res_obj.get("cdnUrl") or "",
                res_obj.get("fileUrl") or "",
                res_obj.get("sourceUrl") or "",
            ]
        )

    # For explicit image/still records only, allow nested cover/coverUrl when no direct imageUrl/resource exists
    cover_val = node.get("cover")
    cover_cands: list[str] = []
    if isinstance(cover_val, str) and cover_val.strip():
        cover_cands.append(cover_val.strip())
    elif isinstance(cover_val, dict):
        for ck in ("originUrl", "origin_url", "imageUrl", "image_url", "resource", "url"):
            if cover_val.get(ck):
                cover_cands.append(str(cover_val[ck]))
    for ck in ("coverUrl", "cover_url"):
        if node.get(ck):
            cover_cands.append(str(node[ck]))
    if cover_cands and _infer_kling_media_type("", node=node) == "image":
        img_cands.extend(cover_cands)

    # Also support direct single-work lists like videos:[{url:...}] or images:[{url:...}]
    for list_k, target_list in (("videos", vid_cands), ("images", img_cands), ("resources", generic_cands)):
        arr = node.get(list_k)
        if isinstance(arr, list) and len(arr) == 1:
            first = arr[0]
            if isinstance(first, str):
                target_list.append(first)
            elif isinstance(first, dict):
                for fk in ("urlWithoutWatermark", "videoUrl", "imageUrl", "resource", "url", "downloadUrl"):
                    if first.get(fk):
                        target_list.append(str(first[fk]))

    vid_url = _pick_first(vid_cands)
    if vid_url:
        return vid_url, "", rejected

    img_url = _pick_first(img_cands)
    if img_url:
        if _infer_kling_media_type(img_url, node=node) == "video":
            return img_url, "", rejected
        return "", img_url, rejected

    gen_url = _pick_first(generic_cands)
    if gen_url:
        if _infer_kling_media_type(gen_url, node=node) == "video":
            return gen_url, "", rejected
        return "", gen_url, rejected

    return "", "", rejected


def extract_kling_assets_from_payloads(
    payloads: list[Any],
    dom_items: list[dict[str, Any]] | None = None,
    stats: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Extract normalized personal Kling user-assets/materials videos, stills, Elements & prompts.

    Strictly rejects any payload or DOM card originating from public feeds, explore/inspiration
    pages, or non-user-assets endpoints. Supports empty prompts (e.g. Image-to-Video without text)
    and hydrates prompts across list + workId detail payloads.
    """
    out: list[dict[str, Any]] = []
    seen_keys: dict[tuple[str, str], dict[str, Any]] = {}
    prompt_by_wid: dict[str, str] = {}
    json_work_nodes_seen = 0
    missing_url_wids: list[str] = []
    promo_blocked_count = 0
    public_rejected_count = 0
    dom_seen_count = 0

    def _record_prompt(key_id: str, prompt_txt: str) -> None:
        k = (key_id or "").strip()
        p = (prompt_txt or "").strip()
        if k and p and len(p) > len(prompt_by_wid.get(k, "")):
            prompt_by_wid[k] = p

    def _has_direct_work_id(node: dict[str, Any]) -> bool:
        for k in ("workId", "work_id", "materialId", "material_id", "worksId", "works_id", "creativeId", "generationId"):
            val = node.get(k)
            if val is not None and str(val).strip():
                return True
        return False

    def _is_container_node(node: dict[str, Any]) -> bool:
        return any(isinstance(node.get(k), list) for k in _KLING_CONTAINER_LIST_KEYS)

    def _walk(node: Any, inh_prompt: str = "", inh_id: str = "", inh_tags: list[str] | None = None) -> None:
        nonlocal json_work_nodes_seen, promo_blocked_count, public_rejected_count
        if isinstance(node, list):
            for el in node:
                _walk(el, inh_prompt=inh_prompt, inh_id=inh_id, inh_tags=inh_tags)
            return
        if not isinstance(node, dict):
            return

        if _is_kling_public_feed_node(node):
            public_rejected_count += 1
            return

        # Support wrapped payloads {"_source_url": api_url, "payload": actual_json}
        if "_source_url" in node and "payload" in node:
            src_u = str(node.get("_source_url") or "")
            if not is_kling_personal_api_url(src_u):
                public_rejected_count += 1
                return
            url_wid = extract_kling_work_id_from_url(src_u)
            _walk(node["payload"], inh_prompt=inh_prompt, inh_id=url_wid or inh_id, inh_tags=inh_tags)
            return

        has_work_id_direct = _has_direct_work_id(node)

        # Structured Kling Element (subject/character reference — never hijack personal workId/materialId or official o_* presets)
        if (
            not has_work_id_direct
            and isinstance(node.get("resource"), dict)
            and any(k in node["resource"] for k in ("cover", "secondary", "video"))
        ):
            el_id = sync_common._extract_id_from_dict(node, inh_id)
            if (
                _is_kling_official_preset_id(el_id)
                or node.get("isOfficial") is True
                or node.get("is_official") is True
                or node.get("official") is True
            ):
                promo_blocked_count += 1
                return
            for norm_el in mcp_importer.normalize_mcp_items(node, default_platform="kling"):
                if _is_kling_official_preset_id(str(norm_el.get("source_id") or "")) or _is_kling_official_preset_url(str(norm_el.get("url") or "")):
                    promo_blocked_count += 1
                    continue
                json_work_nodes_seen += 1
                sync_common._append_unique_item(out, seen_keys, norm_el)
            return

        cur_prompt = sync_common._extract_prompt_from_dict(node, inh_prompt)
        cur_id = sync_common._extract_id_from_dict(node, inh_id)
        work_id = str(node.get("workId") or node.get("work_id") or node.get("worksId") or node.get("works_id") or "").strip() or (
            cur_id if cur_id and cur_id.isdigit() else ""
        )
        material_id = str(node.get("materialId") or node.get("material_id") or "").strip()
        cur_tags = mcp_importer._clean_tags(node.get("tags") or inh_tags)

        if cur_prompt:
            _record_prompt(work_id, cur_prompt)
            _record_prompt(material_id, cur_prompt)
            _record_prompt(cur_id, cur_prompt)

        vid_url, img_url, rejected_urls = _collect_kling_node_media_urls(node)
        emitted_leaf = False

        if vid_url:
            eff_id = work_id or material_id or cur_id
            if _is_kling_official_preset_id(eff_id) or (not eff_id and not cur_prompt):
                promo_blocked_count += 1
                return
            json_work_nodes_seen += 1
            emitted_leaf = True
            sync_common._append_unique_item(
                out,
                seen_keys,
                {
                    "url": vid_url,
                    "prompt": cur_prompt,
                    "platform": "kling",
                    "source_id": f"kling:work:{eff_id}" if eff_id else "",
                    "work_id": work_id or eff_id,
                    "material_id": material_id,
                    "filename": str(node.get("filename") or f"kling_{eff_id or 'clip'}"),
                    "media_type": "video",
                    "tags": list(cur_tags),
                    "category": "video",
                },
            )
        elif img_url:
            eff_id = work_id or material_id or cur_id
            if _is_kling_official_preset_id(eff_id) or (not eff_id and not cur_prompt):
                promo_blocked_count += 1
                return
            json_work_nodes_seen += 1
            emitted_leaf = True
            mtype = _infer_kling_media_type(img_url, node=node)
            prefix = "kling:work" if mtype == "video" else "kling:still"
            sync_common._append_unique_item(
                out,
                seen_keys,
                {
                    "url": img_url,
                    "prompt": cur_prompt,
                    "platform": "kling",
                    "source_id": f"{prefix}:{eff_id}" if eff_id else "",
                    "work_id": work_id or eff_id,
                    "material_id": material_id,
                    "filename": str(node.get("filename") or f"kling_{eff_id or mtype}"),
                    "media_type": mtype,
                    "tags": list(cur_tags),
                    "category": "still" if mtype == "image" else "video",
                },
            )
        elif has_work_id_direct and not _is_container_node(node):
            miss_key = work_id or material_id or cur_id
            if _is_kling_official_preset_id(miss_key):
                promo_blocked_count += 1
                return
            json_work_nodes_seen += 1
            if rejected_urls:
                promo_blocked_count += 1
            elif miss_key:
                missing_url_wids.append(miss_key)
        elif rejected_urls and not _is_container_node(node):
            promo_blocked_count += 1

        # Recurse into child containers (works, materials, results, data, history, list, etc.)
        skip_child_keys = _KLING_SKIP_AFTER_LEAF_KEYS if emitted_leaf else set()
        for k, v in node.items():
            if k in skip_child_keys:
                continue
            if isinstance(v, (dict, list)):
                _walk(v, inh_prompt=cur_prompt, inh_id=cur_id, inh_tags=cur_tags)

    for payload in payloads:
        _walk(payload)

    # NEVER invent media items from blind DOM scraping (API JSON only).
    # Optional dom_items may ONLY enrich missing prompts on personal API items that already share a workId.
    for card in dom_items or []:
        if not isinstance(card, dict):
            continue
        page_u = str(card.get("page_url") or card.get("pageUrl") or "").strip()
        if page_u and not is_kling_user_assets_page_url(page_u):
            continue
        item_u = str(card.get("item_url") or card.get("href") or "").strip()
        if item_u and _KLING_PUBLIC_PATH_DENY_RE.search(item_u):
            continue
        dom_seen_count += 1
        wid = (
            str(card.get("work_id") or card.get("workId") or card.get("material_id") or card.get("materialId") or "").strip()
            or extract_kling_work_id_from_url(item_u)
            or extract_kling_work_id_from_url(page_u)
        )
        card_prompt = str(card.get("prompt") or "").strip()
        if wid and wid != "0" and card_prompt:
            _record_prompt(wid, card_prompt)

    # Hydrate prompts from detail JSON / card metadata across matching workId / materialId
    resolved_ids: set[str] = set()
    for it in out:
        for id_k in ("work_id", "material_id"):
            iv = str(it.get(id_k) or "").strip()
            if iv:
                resolved_ids.add(iv)
                better_p = prompt_by_wid.get(iv, "")
                if len(better_p) > len(str(it.get("prompt") or "").strip()):
                    it["prompt"] = better_p

    if stats is not None:
        unresolved_missing_url = len({w for w in missing_url_wids if w not in resolved_ids})
        skipped_reasons: dict[str, int] = {}
        if unresolved_missing_url > 0:
            skipped_reasons["geen media-URL"] = unresolved_missing_url
        if promo_blocked_count > 0:
            skipped_reasons["promo/UI-asset"] = promo_blocked_count
        stats.clear()
        stats.update(
            {
                "json_items_intercepted": json_work_nodes_seen,
                "dom_items_seen": dom_seen_count,
                "extracted_total": len(out),
                "extracted_videos": sum(1 for it in out if it.get("media_type") == "video"),
                "extracted_images": sum(1 for it in out if it.get("media_type") == "image"),
                "public_rejected": public_rejected_count,
                "skipped_reasons": skipped_reasons,
            }
        )

    return out


def summarize_intercepted_kling_endpoints(captured_payloads: list[Any], max_endpoints: int = 8) -> str:
    """Summarize intercepted Kling API endpoint paths and top-level JSON keys for 0-item debugging."""
    by_ep: dict[str, set[str]] = {}
    for entry in captured_payloads or []:
        if not isinstance(entry, dict):
            continue
        src_u = str(entry.get("_source_url") or "").strip()
        payload = entry.get("payload")
        if src_u:
            sp = urllib.parse.urlsplit(src_u)
            ep_label = f"{(sp.hostname or '').lower()}{sp.path or '/'}"
        else:
            ep_label = "<direct>"
        keys_set = by_ep.setdefault(ep_label, set())
        if isinstance(payload, dict):
            for k, v in list(payload.items())[:12]:
                if k == "data" and isinstance(v, dict):
                    sub_ks = ",".join(sorted(str(sk) for sk in list(v.keys())[:8]))
                    keys_set.add(f"data({sub_ks})" if sub_ks else "data{}")
                else:
                    keys_set.add(str(k))
        elif isinstance(payload, list):
            keys_set.add(f"list[{len(payload)}]")
    if not by_ep:
        return "Endpoints: geen persoonlijke JSON-endpoints onderschept"
    parts: list[str] = []
    for ep, ks in list(by_ep.items())[:max_endpoints]:
        k_str = ", ".join(sorted(ks)[:10]) or "-"
        parts.append(f"{ep} [keys: {k_str}]")
    return "Endpoints: " + " | ".join(parts)


def format_kling_sync_debug_summary(rec: dict[str, Any]) -> str:
    """Format a concise, transparent Dutch debug summary for the Kling sync log."""
    json_n = int(rec.get("json_items_intercepted", rec.get("found_remote", 0)) or 0)
    dups = int(rec.get("duplicates", 0) or 0)
    imp_total = int(rec.get("imported", 0) or 0)
    imp_vid = int(rec.get("imported_videos", 0) or 0)
    imp_img = int(rec.get("imported_images", 0) or 0)
    reasons = rec.get("skipped_reasons") if isinstance(rec.get("skipped_reasons"), dict) else {}
    skipped = int(rec.get("skipped", sum(int(v) for v in reasons.values())) or 0)
    if reasons:
        reason_parts = [f"{k}: {int(v)}" for k, v in reasons.items() if int(v) > 0]
        skip_txt = f"{skipped} overgeslagen ({', '.join(reason_parts)})" if reason_parts else f"{skipped} overgeslagen"
    else:
        skip_txt = f"{skipped} overgeslagen"
    base = (
        f"Kling sync: {json_n} JSON-items onderschept | "
        f"{dups} al in Vault | "
        f"{imp_total} nieuw gedownload ({imp_vid} video's, {imp_img} foto's) | "
        f"{skip_txt}"
    )
    ep_diag = str(rec.get("intercepted_endpoints") or "").strip()
    if int(rec.get("found_remote", 0) or 0) == 0 and ep_diag:
        return f"{base} | {ep_diag}"
    return base


def _collect_kling_page_assets(
    page: Any,
    ctx: Any,
    captured_payloads: list[Any],
    dom_cards: list[dict[str, Any]],
    max_scrolls: int = 8,
    ensure_navigate: bool = False,
) -> bool:
    """Collect personal Kling user-assets/materials (Videos & Images) via intercepted API JSON only. Returns needs_login."""
    sync_common._set_browser_banner(page, "AI Video Vault — Kling AI creaties laden…", tone="info")
    if ensure_navigate or not is_kling_user_assets_page_url(page.url or ""):
        try:
            page.goto(KLING_USER_ASSETS_URL, wait_until="domcontentloaded", timeout=25000)
        except Exception:
            pass
        sync_common._settle_page_dom(page, wait_ms=2500)

    cur_url = page.url or ""
    try:
        body_txt = page.inner_text("body")
    except Exception:
        body_txt = ""
    if not is_kling_user_assets_page_url(cur_url) or sync_common._page_needs_user_auth(
        cur_url,
        body_txt,
        platform="kling",
        page_signals=sync_common.detect_page_login_signals(page, ctx, "kling"),
    ):
        return True

    def _count_kling_work_cards() -> int:
        try:
            return int(
                page.evaluate(
                    """() => document.querySelectorAll('[data-work-id], [data-material-id], a[href*="workId"]').length"""
                )
                or 0
            )
        except Exception:
            return 0

    def _scroll_inner_containers_and_window() -> dict[str, float] | None:
        try:
            return page.evaluate(
                """() => {
                    const scrollables = [];
                    const allEls = document.querySelectorAll('main, section, div, ul');
                    for (const el of allEls) {
                        if (!el || el.clientHeight < 120 || el.clientWidth < 180) continue;
                        if (el.scrollHeight <= el.clientHeight + 24) continue;
                        const st = window.getComputedStyle(el);
                        const oy = (st && st.overflowY) ? st.overflowY : '';
                        if (oy === 'auto' || oy === 'scroll' || oy === 'overlay' || el === document.scrollingElement) {
                            const r = el.getBoundingClientRect();
                            if (r.width >= 180 && r.height >= 120) {
                                scrollables.push({ el, area: r.width * r.height, rect: r });
                            }
                        }
                    }
                    scrollables.sort((a, b) => b.area - a.area);
                    for (const item of scrollables.slice(0, 3)) {
                        const step = Math.max(Math.floor(item.el.clientHeight * 0.85), 900);
                        item.el.scrollTop = Math.min(item.el.scrollHeight, item.el.scrollTop + step);
                        item.el.dispatchEvent(new Event('scroll', { bubbles: true }));
                    }
                    window.scrollBy(0, 1200);
                    if (scrollables.length > 0) {
                        const r = scrollables[0].rect;
                        return { x: r.left + r.width * 0.5, y: r.top + r.height * 0.5 };
                    }
                    return { x: window.innerWidth * 0.5, y: window.innerHeight * 0.5 };
                }"""
            )
        except Exception:
            return None

    def _reset_kling_scroll_top() -> None:
        try:
            page.evaluate(
                """() => {
                    window.scrollTo(0, 0);
                    document.querySelectorAll('main, section, div, ul').forEach(el => {
                        if (el.scrollHeight > el.clientHeight + 24 && el.scrollTop > 0) {
                            el.scrollTop = 0;
                            el.dispatchEvent(new Event('scroll', { bubbles: true }));
                        }
                    });
                }"""
            )
        except Exception:
            pass

    # If no personal payloads were captured yet (e.g. reused tab loaded before listener attached), reload once cleanly
    if not captured_payloads:
        try:
            page.reload(wait_until="domcontentloaded", timeout=20000)
            sync_common._settle_page_dom(page, wait_ms=2500)
        except Exception:
            pass

    tab_groups: list[tuple[str, tuple[str, ...], bool]] = [
        ("", ("All", "Alles", "All Assets", "All Materials"), True),
        ("video", ("Videos", "Video", "AI Video", "Video's"), False),
        ("image", ("Images", "Image", "AI Images", "Photos", "Afbeeldingen"), False),
    ]
    max_scroll_rounds = max(1, min(int(max_scrolls), sync_common.MAX_SCROLL_STEPS))
    for _media_hint, labels, run_even_if_unclicked in tab_groups:
        clicked_tab = False
        if labels:
            for lbl in labels:
                for finder in (
                    lambda l=lbl: page.get_by_role("tab", name=l).first,
                    lambda l=lbl: page.get_by_role("button", name=l).first,
                    lambda l=lbl: page.get_by_text(l, exact=True).first,
                ):
                    try:
                        loc = finder()
                        if loc and loc.is_visible(timeout=400):
                            loc.click(timeout=1500)
                            clicked_tab = True
                            break
                    except Exception:
                        continue
                if clicked_tab:
                    break
            if clicked_tab:
                sync_common._settle_page_dom(page, wait_ms=1800)
                cur_after_tab = page.url or ""
                if not is_kling_user_assets_page_url(cur_after_tab):
                    try:
                        page.goto(KLING_USER_ASSETS_URL, wait_until="domcontentloaded", timeout=20000)
                        sync_common._settle_page_dom(page, wait_ms=2000)
                    except Exception:
                        pass
                    continue
                if sync_common._page_needs_user_auth(
                    cur_after_tab,
                    "",
                    platform="kling",
                    page_signals=sync_common.detect_page_login_signals(page, ctx, "kling"),
                ):
                    return True
            elif not run_even_if_unclicked:
                continue

        _reset_kling_scroll_top()
        prev_json_n = len(extract_kling_assets_from_payloads(captured_payloads))
        prev_dom_n = _count_kling_work_cards()
        stale_rounds = 0

        for step_idx in range(1, max_scroll_rounds + 1):
            sync_common._set_browser_banner(
                page,
                f"AI Video Vault — Kling AI scannen (stap {step_idx}/{max_scroll_rounds}, {prev_json_n} eigen items)…",
                tone="info",
            )
            center = _scroll_inner_containers_and_window()
            try:
                if isinstance(center, dict) and center.get("x") and center.get("y"):
                    page.mouse.move(float(center["x"]), float(center["y"]))
                page.mouse.wheel(0, 1400)
            except Exception:
                pass
            try:
                page.keyboard.press("PageDown")
            except Exception:
                pass
            sync_common._settle_page_dom(page, wait_ms=900)
            cur_json_n = len(extract_kling_assets_from_payloads(captured_payloads))
            cur_dom_n = _count_kling_work_cards()
            if cur_json_n >= sync_common.MAX_RECENT_CREATIONS_PER_PLATFORM * 2:
                break
            if cur_json_n <= prev_json_n and cur_dom_n <= prev_dom_n:
                stale_rounds += 1
                if stale_rounds >= sync_common.MAX_STALE_SCROLL_ROUNDS:
                    break
            else:
                stale_rounds = 0
                prev_json_n = cur_json_n
                prev_dom_n = cur_dom_n

    # Best-effort prompt detail hydration ONLY for the newest capped personal API items missing a prompt
    prelim_items = sync_common._limit_newest_platform_items(
        extract_kling_assets_from_payloads(captured_payloads),
        "kling",
        max_items=sync_common.MAX_RECENT_CREATIONS_PER_PLATFORM,
    )
    missing_prompt_wids: list[str] = []
    for it in prelim_items:
        wid = str(it.get("work_id") or "").strip()
        if wid and wid != "0" and not str(it.get("prompt") or "").strip() and wid not in missing_prompt_wids:
            missing_prompt_wids.append(wid)
    for wid in missing_prompt_wids[:20]:
        detail_url = f"{KLING_USER_ASSETS_BASE_URL}?ac=1&workId={urllib.parse.quote(wid)}"
        try:
            page.goto(detail_url, wait_until="domcontentloaded", timeout=15000)
            sync_common._settle_page_dom(page, wait_ms=1000)
            if not is_kling_user_assets_page_url(page.url or ""):
                continue
            detail_prompt = page.evaluate(
                """() => {
                    const sels = [
                        '[class*="prompt" i]',
                        '[data-testid*="prompt" i]',
                        'textarea[readonly]',
                        '[class*="detail" i] p',
                    ];
                    for (const sel of sels) {
                        const el = document.querySelector(sel);
                        if (el) {
                            const t = String(el.value || el.innerText || el.textContent || '').trim();
                            if (t.length >= 4 && t.length <= 2000) return t;
                        }
                    }
                    return '';
                }"""
            )
            if isinstance(detail_prompt, str) and detail_prompt.strip():
                dom_cards.append(
                    {
                        "work_id": wid,
                        "page_url": detail_url,
                        "prompt": detail_prompt.strip(),
                    }
                )
        except Exception:
            continue

    return False


sync_common.register_platform_adapter(
    "kling",
    {
        "user_assets_url": KLING_USER_ASSETS_URL,
        "is_user_assets_page_url": is_kling_user_assets_page_url,
        "is_personal_api_url": is_kling_personal_api_url,
        "is_cdn_media_url": is_kling_cdn_media_url,
        "is_official_preset_url": _is_kling_official_preset_url,
        "extract_work_id_from_url": extract_kling_work_id_from_url,
        "extract_assets": extract_kling_assets_from_payloads,
        "collect_page_assets": _collect_kling_page_assets,
        "summarize_endpoints": summarize_intercepted_kling_endpoints,
        "format_debug_summary": format_kling_sync_debug_summary,
    },
)
