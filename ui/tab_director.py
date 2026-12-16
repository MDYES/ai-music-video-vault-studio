"""Auto-Director / beat-sync montage tab UI (NLE timeline chart, presets, A/B/C takes, and shot-list inspector)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import wave
from pathlib import Path
from typing import Any, Callable

try:
    import plotly.graph_objects as go
except ImportError:
    go = None  # type: ignore[assignment]
import streamlit as st
try:
    import streamlit.components.v1 as components
except ImportError:
    components = None  # type: ignore[assignment]

import config
import db
import story_analyzer
from edit_engine import (
    PRESETS,
    EditSettings,
    generate_abc_takes,
    generate_timeline,
    is_asset_muted,
    override_slot_clip,
    resolve_audio_range,
    select_director_pools,
    settings_from_preset,
    summarize_mute_state,
    swap_slot_with_v2,
    validate_timeline_scene_membership,
)
from hyperframes_bridge import (
    EFFECT_STUDIO_CATALOG,
    STROBE_STYLES,
    count_active_effects,
    default_effect_studio_config,
    export_hyperframes_project,
    get_active_effect_studio_keys,
    launch_hyperframes_studio,
    normalize_effect_studio,
)
from media_utils import get_media_thumbnail_b64, is_image_file, resolve_media_path
from preview_renderer import render_timeline_preview
from still_motion import STILL_MOTION_PROFILES
from timeline_state import (
    DIRECTOR_EFFECT_PRESETS,
    ClipEffect,
    TimelineState,
    normalize_clip_effects,
)
from ui.state import (
    has_unsaved_settings,
    persist_now,
    safe_slug,
)
from ui_theme import (
    render_banner,
    render_category_header,
    style_psychedelic_figure,
)
from video_analyzer import analyze_media_asset

SHOTLIST_PAGE_SIZE = 25


def _st_fragment(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Use @st.fragment when available (Streamlit >=1.37), falling back cleanly on older versions/mocks."""
    frag = getattr(st, "fragment", None) or getattr(st, "experimental_fragment", None)
    return frag(fn) if callable(frag) else fn


def _st_cache_data(**cache_kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Use @st.cache_data when available, falling back to an identity decorator in mock/older runtimes."""
    cache_dec = getattr(st, "cache_data", None)
    if callable(cache_dec):
        return cache_dec(**cache_kwargs)
    return lambda fn: fn


def _rerun_app() -> None:
    """Trigger a full-app rerun from inside a fragment (with fallback for older Streamlit/mocks)."""
    try:
        st.rerun(scope="app")
    except TypeError:
        st.rerun()


@_st_cache_data(show_spinner=False, max_entries=512)
def _get_cached_dir_thumb_b64(resolved_path_str: str, mtime_ns: int, media_type: str) -> str:
    """Cache 160x90 JPEG data-URI thumbnails for Director mute details & clip pickers."""
    _ = mtime_ns
    return get_media_thumbnail_b64(resolved_path_str, media_type=media_type)


def _thumb_b64_for_asset(asset: dict[str, Any] | None) -> str:
    if not isinstance(asset, dict):
        return ""
    raw_p = str(asset.get("source_path") or asset.get("abs_path") or asset.get("rel_path") or "").strip()
    if not raw_p:
        return ""
    resolved = resolve_media_path(raw_p)
    try:
        if not resolved.is_file():
            return ""
        mtime_ns = int(resolved.stat().st_mtime_ns)
    except OSError:
        return ""
    mtype = "image" if is_image_file(resolved, media_type=str(asset.get("media_type") or "")) else "video"
    return _get_cached_dir_thumb_b64(str(resolved), mtime_ns, mtype)


def _format_asset_dur_label(asset: dict[str, Any] | None) -> str:
    if not isinstance(asset, dict):
        return "—"
    raw_p = str(asset.get("source_path") or asset.get("rel_path") or asset.get("filename") or "")
    if is_image_file(raw_p, media_type=str(asset.get("media_type") or "")):
        return "📷 STILL"
    dur = float(asset.get("duration_sec") or 0.0)
    return f"🎬 {dur:.1f}s" if dur > 0 else "🎬 Video"


def _render_muted_items_table(
    title: str,
    items: list[dict[str, Any]],
    assets_by_id: dict[str, dict[str, Any]] | None = None,
    *,
    show_reason: bool = False,
) -> None:
    """Render muted clips with 160x90 visual thumbnails alongside filename, duration, and optional reason."""
    if not items:
        return
    st.markdown(f"**{title} ({len(items)})**")
    rows: list[dict[str, Any]] = []
    for x in items:
        fid = str(x.get("file_id") or "")
        enriched = dict((assets_by_id or {}).get(fid) or {})
        enriched.update({k: v for k, v in x.items() if v not in (None, "")})
        thumb_uri = _thumb_b64_for_asset(enriched)
        row: dict[str, Any] = {
            "Beeld": thumb_uri or None,
            "Bestandsnaam": str(enriched.get("filename") or fid),
            "Type / Duur": _format_asset_dur_label(enriched),
        }
        if show_reason:
            row["Reden"] = str(x.get("reason") or "")
        rows.append(row)

    col_cfg_mod = getattr(st, "column_config", None)
    img_col_cls = getattr(col_cfg_mod, "ImageColumn", None) if col_cfg_mod is not None else None
    if callable(img_col_cls) and hasattr(st, "dataframe"):
        col_cfg: dict[str, Any] = {
            "Beeld": img_col_cls("Beeld", width="small"),
        }
        st.dataframe(
            rows,
            column_config=col_cfg,
            hide_index=True,
            use_container_width=True,
        )
    else:
        for r in rows:
            c_img, c_txt = st.columns([1.0, 3.6])
            if r["Beeld"]:
                c_img.image(r["Beeld"], width=120)
            else:
                c_img.caption("—")
            reason_s = f" — {r['Reden']}" if (show_reason and r.get("Reden")) else ""
            c_txt.caption(f"**{r['Bestandsnaam']}** · {r['Type / Duur']}{reason_s}")


def render_mute_summary_box(
    mute_summary: dict[str, Any],
    *,
    key_prefix: str = "dir",
    assets_by_id: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Render compact transparent breakdown of Scene-Studio hard mutes, story mutes & active clips with thumbnails."""
    _ = key_prefix
    if not isinstance(mute_summary, dict):
        return
    sc_cnt = int(mute_summary.get("scene_studio_muted_count") or 0)
    ai_cnt = int(mute_summary.get("story_ai_muted_count") or 0)
    restored_cnt = int(mute_summary.get("story_restored_count") or 0)
    manual_cnt = int(mute_summary.get("story_manual_muted_count") or 0)
    eff_story_cnt = int(mute_summary.get("story_effective_muted_count") or 0)
    active_cnt = int(mute_summary.get("active_count") or 0)

    story_part = f"Gemute door Verhaallijn-analyse: **{ai_cnt} clips** (waarvan **{restored_cnt}** handmatig hersteld)"
    if manual_cnt > 0:
        story_part += f" + **{manual_cnt}** extra handmatig gemute"

    st.info(
        f"🔇 **Mute-samenvatting:**  \n"
        f"• Uitgesloten vanuit Scène-Studio (hard gemute): **{sc_cnt} clips**  \n"
        f"• {story_part}  \n"
        f"• Totaal actief voor montage & render: **{active_cnt} clips**"
    )

    if sc_cnt > 0 or eff_story_cnt > 0 or restored_cnt > 0:
        with st.expander("🔇 Details gemute clips bekijken", expanded=False):
            sc_items = mute_summary.get("scene_studio_muted") or []
            _render_muted_items_table("Scène-Studio (hard gemute)", sc_items, assets_by_id=assets_by_id)
            eff_items = mute_summary.get("story_effective_muted") or []
            _render_muted_items_table(
                "Verhaallijn-analyse actief gemute",
                eff_items,
                assets_by_id=assets_by_id,
                show_reason=True,
            )
            res_items = mute_summary.get("story_restored") or []
            _render_muted_items_table(
                "Handmatig hersteld uit verhaallijn-mute",
                res_items,
                assets_by_id=assets_by_id,
                show_reason=True,
            )


def paginate_slots(
    slots: list[dict[str, Any]],
    page_idx: int = 0,
    page_size: int = SHOTLIST_PAGE_SIZE,
) -> tuple[list[dict[str, Any]], int, int, int]:
    """Return (page_slots, clamped_page_idx, total_pages, start_offset) for paginated Shot-List display."""
    ps = max(1, int(page_size))
    total = len(slots)
    total_pages = max(1, int(math.ceil(total / float(ps))))
    clamped = max(0, min(total_pages - 1, int(page_idx)))
    start = clamped * ps
    return slots[start : start + ps], clamped, total_pages, start


def sync_director_scene_state(
    session_state: Any,
    pool_choice: str,
    scope_mode: str,
    target_scene_name: str,
) -> bool:
    """Track ``director_last_scene`` in session_state and immediately wipe stale takes/preview on scene switch.

    Also ensures ``@st.fragment`` always sees the freshest active scene/pool choice in session_state.
    Returns ``True`` when the active scene/source changed and stale state was cleared.
    """
    prev_scene = session_state.get("director_last_scene")
    session_state["director_last_scene"] = pool_choice
    session_state["director_active_pool_choice"] = pool_choice
    session_state["director_active_scope_mode"] = scope_mode
    session_state["director_active_scene_name"] = target_scene_name

    # Also catch stale takes loaded from another scene even on first init
    takes_existing = session_state.get("takes") or {}
    stale_take_scene = False
    if takes_existing and isinstance(takes_existing, dict):
        for tl_item in takes_existing.values():
            if isinstance(tl_item, dict):
                tl_choice = tl_item.get("pool_choice")
                if tl_choice and tl_choice != pool_choice:
                    stale_take_scene = True
                    break

    changed = (prev_scene is not None and prev_scene != pool_choice) or stale_take_scene
    if changed:
        session_state["takes"] = {}
        session_state["active_take_key"] = "A"
        session_state["locked_slots"] = {}
        session_state["preview_video_path"] = None
        session_state["preview_video_sig"] = ""
        session_state["_dir_current_preview_sig"] = ""
        session_state["dir_cached_pool"] = None
        session_state["dir_shotlist_page"] = 0
        session_state["director_hf_last_result"] = None
        session_state["last_hyperframes_url"] = ""
        session_state["_dir_chart_ver"] = int(session_state.get("_dir_chart_ver") or 0) + 1
        for k in list(session_state.keys()) if hasattr(session_state, "keys") else []:
            if isinstance(k, str) and (k.startswith("slot_pick_") or k.startswith("slot_still_")):
                try:
                    del session_state[k]
                except Exception:
                    pass
    return changed


def build_preview_video_filename(
    track_id: str,
    scene_label_or_scope: str,
    timeline_hash: str,
    take_key: str = "A",
) -> str:
    """Return a unique cache filename containing scene slug + timeline hash so browsers never serve stale MP4s."""
    t_slug = safe_slug(str(track_id or "track"))
    s_slug = safe_slug(str(scene_label_or_scope or "vault").lower())
    k_slug = safe_slug(str(take_key or "A"))
    h_slug = safe_slug(str(timeline_hash or "empty"))
    return f"preview_{t_slug}_{s_slug}_{k_slug}_{h_slug}.mp4"


def resolve_director_scope(
    assets_src: list[dict[str, Any]],
    scene_list: list[dict[str, Any]],
    choice: str,
    filtered_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], str, str]:
    """Resolve the active asset slice, scope_mode ('scene'|'filtered'|'vault'), and target scene name."""
    if choice.startswith("Vault-selectie") and filtered_ids is not None:
        scoped = [a for a in assets_src if a["file_id"] in filtered_ids]
        return scoped, "filtered", ""
    if choice.startswith("Scène: "):
        tgt = choice.split("Scène: ", 1)[1].strip()
        return db.order_assets_by_scene_sorter(assets_src, scene_list, scope_scene=tgt), "scene", tgt
    return db.order_assets_by_scene_sorter(assets_src, scene_list, include_unassigned=True), "vault", ""


def _get_active_story_state(
    conn,
    session_state: Any,
    pool_choice: str,
    target_scene_name: str,
    scene_list: list[dict[str, Any]],
) -> tuple[str, str, str, dict[str, Any] | None, set[str], set[str], bool, bool]:
    """Resolve active scene_key, scene/storyboard texts, cached story analysis, and manual overrides."""
    clean_scene = str(target_scene_name or "").strip()
    scene_key = clean_scene if clean_scene else (str(pool_choice or "").strip() or "__vault__")

    if clean_scene:
        matched_sc = next((sc for sc in (scene_list or []) if str(sc.get("name") or "").strip() == clean_scene), None)
        scene_text = str((matched_sc or {}).get("notes") or "")
    else:
        scene_text = "\n".join(
            f"{sc.get('name', '')}: {sc.get('notes', '')}".strip()
            for sc in (scene_list or [])
            if str(sc.get("notes") or "").strip()
        )

    storyboard_text = str(session_state.get("storyboard_arc") or "").strip()
    if not storyboard_text and conn is not None:
        try:
            loaded_cfg = db.load_studio_settings(conn)
            storyboard_text = str(loaded_cfg.get("storyboard_arc") or "").strip()
            if storyboard_text:
                session_state["storyboard_arc"] = storyboard_text
        except Exception:
            pass

    analyses_cache = session_state.get("director_story_analyses")
    if not isinstance(analyses_cache, dict):
        analyses_cache = {}
        session_state["director_story_analyses"] = analyses_cache
    analysis = analyses_cache.get(scene_key)
    if analysis is None and conn is not None:
        try:
            stored = db.get_scene_story_analysis(conn, scene_key)
            if stored:
                analysis = {
                    "scene_key": scene_key,
                    "content_hash": stored.get("content_hash", ""),
                    "beats": stored.get("beats", []),
                    "assignments": stored.get("assignments", []),
                    "muted": stored.get("muted", []),
                    "gaps": stored.get("gaps", []),
                    "cached": True,
                    "engine": "cache",
                    "updated_at": stored.get("updated_at", ""),
                }
                analyses_cache[scene_key] = analysis
        except Exception:
            pass

    unmuted_map = session_state.get("story_manual_unmuted_by_scene")
    if not isinstance(unmuted_map, dict):
        unmuted_map = {}
        session_state["story_manual_unmuted_by_scene"] = unmuted_map
    manual_unmuted_ids = {
        str(x).strip()
        for x in (unmuted_map.get(scene_key) or [])
        if str(x or "").strip()
    }

    muted_map = session_state.get("story_manual_muted_by_scene")
    if not isinstance(muted_map, dict):
        muted_map = {}
        session_state["story_manual_muted_by_scene"] = muted_map
    manual_muted_ids = {
        str(x).strip()
        for x in (muted_map.get(scene_key) or [])
        if str(x or "").strip()
    }

    s_dict = session_state.get("settings_dict") if isinstance(session_state.get("settings_dict"), dict) else {}
    allow_muted_as_flashes = bool(s_dict.get("allow_muted_as_flashes", True))
    include_story_gaps = bool(s_dict.get("include_story_gaps", False))

    return (
        scene_key,
        scene_text,
        storyboard_text,
        analysis if isinstance(analysis, dict) else None,
        manual_unmuted_ids,
        manual_muted_ids,
        allow_muted_as_flashes,
        include_story_gaps,
    )


def build_fresh_director_timeline(
    conn,
    pool_choice: str,
    track: dict[str, Any],
    settings: EditSettings,
    *,
    exclude_muted: bool,
    allow_cross_scene_stills: bool,
    audio_start_sec: float,
    audio_end_sec: float,
    filtered_ids: set[str] | None = None,
    locked_slots: dict[int, Any] | None = None,
    analyze_missing: bool = True,
    story_analysis: dict[str, Any] | None = None,
    manual_unmuted_ids: set[str] | None = None,
    manual_muted_ids: set[str] | None = None,
    allow_muted_as_flashes: bool | None = None,
    include_story_gaps: bool | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, Any], str, str]:
    """Always query fresh assets/scenes from SQLite for ``pool_choice``, build a fresh timeline, and validate scene membership."""
    eff_allow_muted_flashes = (
        bool(getattr(settings, "allow_muted_as_flashes", True))
        if allow_muted_as_flashes is None
        else bool(allow_muted_as_flashes)
    )
    eff_include_gaps = (
        bool(getattr(settings, "include_story_gaps", False))
        if include_story_gaps is None
        else bool(include_story_gaps)
    )
    fresh_all = db.fetch_assets(conn)
    fresh_scenes = db.list_scenes(conn)
    fresh_scoped, fresh_mode, fresh_scene_name = resolve_director_scope(
        fresh_all, fresh_scenes, pool_choice, filtered_ids=filtered_ids
    )
    fresh_pools = select_director_pools(
        scoped_assets=fresh_scoped,
        all_assets=fresh_all,
        scope_mode=fresh_mode,
        exclude_muted=exclude_muted,
        allow_cross_scene_stills=allow_cross_scene_stills,
        target_scene_name=fresh_scene_name,
        story_analysis=story_analysis,
        manual_unmuted_ids=manual_unmuted_ids,
        manual_muted_ids=manual_muted_ids,
        allow_muted_as_flashes=eff_allow_muted_flashes,
    )
    if analyze_missing and fresh_pools["active_pool"]:
        missing = [a for a in fresh_pools["active_pool"] if not a.get("analyzed_at")]
        if missing:
            ensure_pool_analyzed(conn, fresh_pools["active_pool"])
            fresh_all = db.fetch_assets(conn)
            fresh_scoped, fresh_mode, fresh_scene_name = resolve_director_scope(
                fresh_all, fresh_scenes, pool_choice, filtered_ids=filtered_ids
            )
            fresh_pools = select_director_pools(
                scoped_assets=fresh_scoped,
                all_assets=fresh_all,
                scope_mode=fresh_mode,
                exclude_muted=exclude_muted,
                allow_cross_scene_stills=allow_cross_scene_stills,
                target_scene_name=fresh_scene_name,
                story_analysis=story_analysis,
                manual_unmuted_ids=manual_unmuted_ids,
                manual_muted_ids=manual_muted_ids,
                allow_muted_as_flashes=eff_allow_muted_flashes,
            )

    if not fresh_pools["active_pool"]:
        raise ValueError(
            f"Geen actieve clips of stills gevonden voor '{pool_choice}'. "
            "Kies een andere scène of unmute clips in Scène-Studio."
        )

    allowed_pool_ids = {
        str(a.get("file_id") or "").strip()
        for a in (
            *fresh_pools["active_pool"],
            *fresh_pools["strobe_stills"],
            *fresh_pools.get("muted_flash_candidates", []),
        )
        if str(a.get("file_id") or "").strip()
    }
    filtered_locked: dict[int, Any] | None = None
    if isinstance(locked_slots, dict) and locked_slots:
        clean_locked: dict[int, Any] = {}
        for k, v in locked_slots.items():
            if not isinstance(v, dict):
                continue
            lk_fid = str(v.get("v1_file_id") or v.get("file_id") or "").strip()
            if lk_fid and lk_fid in allowed_pool_ids:
                try:
                    clean_locked[int(k)] = dict(v)
                except (TypeError, ValueError):
                    pass
        filtered_locked = clean_locked or None

    timeline_input_pool = [
        *fresh_pools["active_pool"],
        *fresh_pools.get("muted_flash_candidates", []),
    ]
    tl = generate_timeline(
        timeline_input_pool,
        track,
        settings,
        locked_slots=filtered_locked,
        project_stills=fresh_pools["strobe_stills"],
        exclude_muted=exclude_muted,
        audio_start_sec=audio_start_sec,
        audio_end_sec=audio_end_sec,
        story_analysis=story_analysis,
        manual_unmuted_ids=manual_unmuted_ids,
        manual_muted_ids=manual_muted_ids,
        allow_muted_as_flashes=eff_allow_muted_flashes,
        include_story_gaps=eff_include_gaps,
    )
    tl["scene_name"] = fresh_scene_name
    tl["pool_choice"] = pool_choice
    tl["exclude_muted"] = bool(exclude_muted)
    tl["allow_cross_scene_stills"] = bool(allow_cross_scene_stills)
    tl["director_config_sig"] = compute_director_config_signature(
        track_id=str(track.get("track_id") or ""),
        audio_start_sec=audio_start_sec,
        audio_end_sec=audio_end_sec,
        settings=settings,
        pool_choice=pool_choice,
        exclude_muted=exclude_muted,
        allow_cross_scene_stills=allow_cross_scene_stills,
        filtered_ids=filtered_ids if fresh_mode == "filtered" else None,
        story_hash=str((story_analysis or {}).get("content_hash") or ""),
        manual_unmuted_ids=manual_unmuted_ids,
        manual_muted_ids=manual_muted_ids,
        allow_muted_as_flashes=eff_allow_muted_flashes,
        include_story_gaps=eff_include_gaps,
    )
    fresh_assets_by_id = {a["file_id"]: a for a in fresh_all}
    if fresh_mode == "scene" and fresh_scene_name:
        validate_timeline_scene_membership(
            tl,
            fresh_assets_by_id,
            fresh_scene_name,
            allow_cross_scene_stills=allow_cross_scene_stills,
        )
    return tl, fresh_assets_by_id, fresh_pools, fresh_mode, fresh_scene_name


def _compute_timeline_chart_hash(timeline: dict[str, Any] | None) -> str:
    """Fast deterministic hash of timeline slots & V3 flashes for @st.cache_data Plotly caching."""
    if not timeline:
        return "empty"
    slots = timeline.get("slots") or []
    flashes = timeline.get("v3_flashes") or []
    parts = [
        str(timeline.get("track_id") or ""),
        str(len(slots)),
        str(len(flashes)),
    ]
    for s in slots:
        parts.append(
            f"{s.get('slot_idx')}:{round(float(s.get('start_sec') or 0.0), 3)}:"
            f"{round(float(s.get('end_sec') or 0.0), 3)}:{s.get('v1_file_id')}:"
            f"{s.get('v2_file_id')}:{int(bool(s.get('locked')))}:{int(bool(s.get('is_strobe_burst')))}"
        )
    for vf in flashes:
        parts.append(f"f:{round(float(vf.get('start_sec') or 0.0), 3)}:{vf.get('file_id')}")
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


@_st_cache_data(show_spinner=False, max_entries=12)
def _load_cached_audio_payload(
    track_id: str,
    abs_path_str: str,
    file_mtime: float,
    audio_start: int,
    audio_end: int | None,
) -> tuple[bytes, str, bool]:
    """Read and optionally trim PCM WAV audio bytes once per (track_id, mtime, [start, end]) in cache."""
    p = Path(abs_path_str)
    ext = p.suffix.lower().lstrip(".")
    mime = {
        "mp3": "audio/mpeg",
        "wav": "audio/wav",
        "ogg": "audio/ogg",
        "m4a": "audio/mp4",
        "flac": "audio/flac",
    }.get(ext, "audio/mpeg")
    if not p.exists():
        return b"", mime, False

    if ext == "wav" and (audio_start > 0 or audio_end is not None):
        try:
            with wave.open(str(p), "rb") as wf:
                params = wf.getparams()
                fr = max(1, int(wf.getframerate()))
                total_frames = int(wf.getnframes())
                start_f = max(0, min(total_frames, int(round(audio_start * fr))))
                end_f = (
                    max(start_f, min(total_frames, int(round(audio_end * fr))))
                    if audio_end is not None
                    else total_frames
                )
                if end_f > start_f:
                    wf.setpos(start_f)
                    pcm = wf.readframes(end_f - start_f)
                    buf = io.BytesIO()
                    with wave.open(buf, "wb") as out_wf:
                        out_wf.setparams(params)
                        out_wf.writeframes(pcm)
                    return buf.getvalue(), "audio/wav", True
        except Exception:
            pass

    return p.read_bytes(), mime, False


def compute_director_config_signature(
    *,
    track_id: str,
    audio_start_sec: float,
    audio_end_sec: float,
    settings: EditSettings,
    pool_choice: str,
    exclude_muted: bool,
    allow_cross_scene_stills: bool,
    filtered_ids: set[str] | None = None,
    story_hash: str = "",
    manual_unmuted_ids: set[str] | None = None,
    manual_muted_ids: set[str] | None = None,
    allow_muted_as_flashes: bool = True,
    include_story_gaps: bool = False,
) -> str:
    """Return a deterministic SHA-1 fingerprint of live Director settings, scene filters, story state, and audio range."""
    payload: dict[str, Any] = {
        "track_id": str(track_id or ""),
        "audio_start_sec": round(float(audio_start_sec), 2),
        "audio_end_sec": round(float(audio_end_sec), 2),
        "pool_choice": str(pool_choice or ""),
        "exclude_muted": bool(exclude_muted),
        "allow_cross_scene_stills": bool(allow_cross_scene_stills),
        "settings": settings.to_dict(),
        "story_hash": str(story_hash or ""),
        "story_unmuted": sorted(str(x) for x in (manual_unmuted_ids or set()) if str(x or "").strip()),
        "story_muted": sorted(str(x) for x in (manual_muted_ids or set()) if str(x or "").strip()),
        "allow_muted_as_flashes": bool(allow_muted_as_flashes),
        "include_story_gaps": bool(include_story_gaps),
    }
    if filtered_ids is not None:
        payload["filtered_ids"] = sorted(str(fid) for fid in filtered_ids if str(fid or "").strip())
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


def compute_director_preview_signature(
    timeline: dict[str, Any] | None,
    audio_start_sec: float,
    audio_end_sec: float,
    settings: EditSettings,
    pool_choice: str,
    exclude_muted: bool,
    allow_cross_scene_stills: bool,
    active_take_key: str,
) -> str:
    """Return a deterministic SHA-1 fingerprint for the active timeline, settings, and golden audio range."""
    tl = timeline or {}
    slots_fp = [
        (
            int(s.get("slot_idx", 0)),
            round(float(s.get("start_sec", 0.0)), 3),
            round(float(s.get("end_sec", 0.0)), 3),
            str(s.get("v1_file_id") or ""),
            str(s.get("v1_still_motion") or ""),
            bool(s.get("locked", False)),
        )
        for s in (tl.get("slots") or [])
    ]
    v3_fp = [
        (round(float(vf.get("start_sec", 0.0)), 3), str(vf.get("file_id") or ""))
        for vf in (tl.get("v3_flashes") or [])
    ]
    payload = {
        "track_id": str(tl.get("track_id") or ""),
        "active_take_key": str(active_take_key or "A"),
        "audio_start_sec": round(float(audio_start_sec), 2),
        "audio_end_sec": round(float(audio_end_sec), 2),
        "pool_choice": str(pool_choice or ""),
        "exclude_muted": bool(exclude_muted),
        "allow_cross_scene_stills": bool(allow_cross_scene_stills),
        "settings": settings.to_dict(),
        "slots": slots_fp,
        "v3_flashes": v3_fp,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


def format_shotlist_diversity_line(
    timeline: dict[str, Any],
    pool_videos: int,
    pool_stills: int,
    muted_skipped: int = 0,
) -> str:
    """Format a compact scene-pool & V1 main-timeline diversity line for the top of the Shot-List Inspector."""
    slots = timeline.get("slots") or []
    still_types = ("image", "still", "photo")
    used_v1_videos = {
        s["v1_file_id"] for s in slots
        if not s.get("is_gap_placeholder")
        and str(s.get("v1_media_type") or "").strip().lower() not in still_types
    }
    used_v1_stills = {
        s["v1_file_id"] for s in slots
        if not s.get("is_gap_placeholder")
        and str(s.get("v1_media_type") or "").strip().lower() in still_types
    }
    return (
        f"Scène-pool: {int(pool_videos)} video's + {int(pool_stills)} stills actief "
        f"({int(muted_skipped)} gemute overgeslagen) • "
        f"In hoofdlijn: {len(used_v1_videos)} video's + {len(used_v1_stills)} stills "
        f"(van {len(slots)} slots)"
    )


def extract_chart_selection_range(chart_event: Any, total_dur: float) -> tuple[float, float] | None:
    """Extract a horizontal [start_sec, end_sec] range from a Streamlit Plotly box-select event."""
    if chart_event is None:
        return None
    sel = chart_event.get("selection") if isinstance(chart_event, dict) else getattr(chart_event, "selection", None)
    if not sel:
        return None

    boxes = sel.get("box") if isinstance(sel, dict) else getattr(sel, "box", None)
    x_vals: list[float] = []
    if boxes and isinstance(boxes, (list, tuple)):
        first_box = boxes[0]
        bx = first_box.get("x") if isinstance(first_box, dict) else getattr(first_box, "x", None)
        if bx and isinstance(bx, (list, tuple)) and len(bx) >= 2:
            try:
                x_vals = [float(bx[0]), float(bx[1])]
            except (TypeError, ValueError):
                x_vals = []

    if not x_vals:
        pts = sel.get("points") if isinstance(sel, dict) else getattr(sel, "points", None)
        if pts and isinstance(pts, (list, tuple)):
            xs: list[float] = []
            for p in pts:
                px = p.get("x") if isinstance(p, dict) else getattr(p, "x", None)
                if px is not None:
                    try:
                        xs.append(float(px))
                    except (TypeError, ValueError):
                        pass
            if len(xs) >= 2:
                x_vals = [min(xs), max(xs)]

    if len(x_vals) < 2:
        return None
    x0 = max(0.0, min(total_dur, min(x_vals)))
    x1 = max(0.0, min(total_dur, max(x_vals)))
    if x1 - x0 < 0.5:
        return None
    return round(x0, 2), round(x1, 2)


def _render_synced_audio_player(
    audio_abs: Path,
    audio_start: int,
    audio_end: int | None,
    autoplay: bool = False,
    track_id: str = "",
) -> None:
    """Render st.audio with @st.cache_data audio bytes, autoplay support, and HTML5 fallback for older Streamlit."""
    mtime = audio_abs.stat().st_mtime if audio_abs.exists() else 0.0
    audio_bytes, mime, is_trimmed = _load_cached_audio_payload(
        track_id=str(track_id or audio_abs.name),
        abs_path_str=str(audio_abs),
        file_mtime=round(float(mtime), 3),
        audio_start=int(audio_start),
        audio_end=int(audio_end) if audio_end is not None else None,
    )
    eff_start = 0 if is_trimmed else int(audio_start)
    eff_end = None if is_trimmed else audio_end
    try:
        if audio_bytes:
            st.audio(audio_bytes, format=mime, start_time=eff_start, end_time=eff_end, autoplay=autoplay)
        else:
            st.audio(str(audio_abs), start_time=audio_start, end_time=audio_end, autoplay=autoplay)
    except TypeError:
        if autoplay and components is not None and audio_bytes:
            b64 = base64.b64encode(audio_bytes).decode("ascii")
            end_js = f"const endT = {float(eff_end):.2f};" if eff_end is not None else "const endT = null;"
            html = (
                f"<audio id='dir_ap' controls autoplay style='width:100%;height:42px;'>"
                f"<source src='data:{mime};base64,{b64}' type='{mime}'></audio>"
                f"<script>(function(){{"
                f"const a=document.getElementById('dir_ap'); if(!a) return;"
                f"const startT={float(eff_start):.2f}; {end_js}"
                f"a.addEventListener('loadedmetadata', function(){{ a.currentTime = startT; a.play().catch(function(){{}}); }});"
                f"a.addEventListener('timeupdate', function(){{ if(endT !== null && a.currentTime >= endT){{ a.pause(); }} }});"
                f"}})();</script>"
            )
            components.html(html, height=52)
        elif audio_bytes:
            st.audio(audio_bytes, format=mime, start_time=eff_start, end_time=eff_end)
        else:
            st.audio(str(audio_abs), start_time=audio_start, end_time=audio_end)


@_st_cache_data(show_spinner=False, max_entries=24)
def _get_cached_nle_timeline(
    track_id: str,
    work_s: float,
    work_e: float,
    timeline_hash: str,
    highlight_label: str,
    _timeline: dict[str, Any] | None,
    _track: dict[str, Any],
) -> Any:
    """Cache Plotly NLE timeline figure by (track_id, [work_s, work_e], timeline_hash, highlight_label)."""
    _ = (track_id, timeline_hash)
    return plot_nle_timeline(
        _timeline,
        _track,
        highlight_range=(work_s, work_e),
        highlight_label=highlight_label,
    )


def plot_nle_timeline(
    timeline: dict[str, Any] | None,
    track: dict[str, Any],
    highlight_range: tuple[float, float] | None = None,
    highlight_label: str = "",
) -> Any:
    if go is None:
        return None
    fig = go.Figure()

    tl = timeline or {}
    slots = tl.get("slots") or []
    flashes = tl.get("v3_flashes") or []
    e_curve = track.get("energy_curve") or []
    total_dur = max(
        float(track.get("duration_sec") or 0.0),
        float(tl.get("track_duration_sec") or 0.0),
        float(tl.get("duration_sec") or 0.0),
        max((float(s["end_sec"]) for s in slots), default=1.0),
        1.0,
    )

    # Subtle track lanes & dividers so Muziek / V3 Flashes / V1 Montage / V2 Runner-Up are cleanly separated
    lane_bands = [
        (0.42, 1.38, "rgba(109, 40, 217, 0.06)"),   # V2 Runner-Up
        (1.88, 3.06, "rgba(255, 255, 255, 0.03)"),  # V1 Montage
        (3.52, 4.38, "rgba(236, 72, 153, 0.06)"),   # V3 Flashes
        (4.84, 6.96, "rgba(34, 211, 238, 0.05)"),   # Muziek
    ]
    for y0, y1, bg in lane_bands:
        fig.add_shape(
            type="rect",
            x0=0.0,
            x1=total_dur,
            y0=y0,
            y1=y1,
            fillcolor=bg,
            line=dict(color="rgba(255, 255, 255, 0.08)", width=0.6),
            layer="below",
        )

    # Golden active audio working selection across all tracks (dim excluded intro/outro when trimmed)
    if highlight_range is not None:
        hr_s = max(0.0, float(highlight_range[0]))
        hr_e = min(total_dur, float(highlight_range[1]))
        if hr_e > hr_s:
            if hr_s > 0.05:
                fig.add_vrect(
                    x0=0.0,
                    x1=hr_s,
                    fillcolor="rgba(8, 8, 16, 0.50)",
                    line_width=0,
                    layer="below",
                )
            if hr_e < total_dur - 0.05:
                fig.add_vrect(
                    x0=hr_e,
                    x1=total_dur,
                    fillcolor="rgba(8, 8, 16, 0.50)",
                    line_width=0,
                    layer="below",
                )
            fig.add_vrect(
                x0=hr_s,
                x1=hr_e,
                fillcolor="rgba(245, 158, 11, 0.20)",
                line_width=1.8,
                line_dash="solid",
                line_color="rgba(251, 191, 36, 0.95)",
                annotation_text=highlight_label or f"🟡 Actief Bereik {hr_s:.1f}–{hr_e:.1f}s",
                annotation_position="top left",
                annotation_font=dict(size=10, color="#fde68a"),
            )

    # Invisible horizontal selection anchor points so box-drag selection always works across the entire timeline
    n_anchors = min(300, max(20, int(round(total_dur * 2.0)) + 1))
    anchor_xs = [round((total_dur * i) / max(1, n_anchors - 1), 3) for i in range(n_anchors)]
    fig.add_trace(
        go.Scatter(
            x=anchor_xs,
            y=[5.90] * len(anchor_xs),
            mode="markers",
            marker=dict(size=4, opacity=0.0),
            hoverinfo="skip",
            showlegend=False,
        )
    )

    # Audio energy curve on the dedicated Muziek lane (baseline at y=4.90 so fill stays inside Muziek track)
    if e_curve:
        ex = [float(p["t"]) for p in e_curve]
        ey = [4.95 + (max(0.0, min(10.0, float(p["v"]))) / 10.0) * 1.90 for p in e_curve]
        fig.add_trace(
            go.Scatter(
                x=ex,
                y=[4.90] * len(ex),
                mode="lines",
                line=dict(width=0),
                hoverinfo="skip",
                showlegend=False,
            )
        )
        fig.add_trace(
            go.Scatter(
                x=ex,
                y=ey,
                name="Muziek Energie",
                mode="lines",
                line=dict(color="#22d3ee", width=2.6),
                fill="tonexty",
                fillcolor="rgba(34, 211, 238, 0.22)",
                hovertemplate="Tijd: %{x:.1f}s<br>Energie: %{customdata:.1f}/10<extra>Muziek</extra>",
                customdata=[float(p["v"]) for p in e_curve],
            )
        )

    for s in slots:
        s_t = float(s["start_sec"])
        e_t = float(s["end_sec"])
        col = s.get("v1_color") or "#7c3aed"
        is_still = s.get("v1_media_type") == "image"
        border_col = "#f472b6" if s.get("is_strobe_burst") else ("#22d3ee" if is_still else "#e9d5ff")
        label = f"#{s['slot_idx']+1} {s.get('v1_filename','')}<br>{s['duration_sec']:.2f}s | E:{s['energy']}/10 | {s.get('section_name','')}"
        if is_still:
            label += f"<br>Still: {s.get('v1_still_motion')}"

        fig.add_shape(
            type="rect",
            x0=s_t,
            x1=e_t,
            y0=1.96,
            y1=2.98,
            fillcolor=col,
            opacity=0.90,
            line=dict(color=border_col, width=1.6 if s.get("is_strobe_burst") or s.get("locked") else 0.8),
        )
        fig.add_trace(
            go.Scatter(
                x=[(s_t + e_t) * 0.5],
                y=[2.47],
                mode="text",
                text=[f"{'📷' if is_still else '🎞️'}{s['slot_idx']+1}" if (e_t - s_t) >= 0.75 else ""],
                textfont=dict(color="#ffffff", size=10),
                hovertext=label,
                hoverinfo="text",
                showlegend=False,
            )
        )

        if s.get("v2_filename"):
            fig.add_shape(
                type="rect",
                x0=s_t,
                x1=e_t,
                y0=0.50,
                y1=1.30,
                fillcolor="rgba(109, 40, 217, 0.40)",
                line=dict(color="rgba(167, 139, 250, 0.50)", width=0.7, dash="dot"),
            )
            fig.add_trace(
                go.Scatter(
                    x=[(s_t + e_t) * 0.5],
                    y=[0.90],
                    mode="markers",
                    marker=dict(size=6, opacity=0.01),
                    hovertext=f"V2 Runner-Up: {s['v2_filename']}",
                    hoverinfo="text",
                    showlegend=False,
                )
            )

    if flashes:
        fig.add_trace(
            go.Scatter(
                x=[float(vf["start_sec"]) for vf in flashes],
                y=[3.95] * len(flashes),
                mode="markers",
                name="V3 Beat Flashes",
                marker=dict(
                    symbol="diamond",
                    size=10,
                    color="#ec4899",
                    line=dict(color="#fdf2f8", width=1.0),
                ),
                hovertext=[
                    f"V3 Strobe Flash ({'📷 Still' if vf.get('media_type') == 'image' else '🎬 Clip'}): "
                    f"{vf.get('filename', '')}<br>{float(vf.get('start_sec', 0.0)):.2f}s • "
                    f"{float(vf.get('duration_sec', 0.0)) * 1000:.0f}ms"
                    + (f" • E:{vf['energy']}/10" if vf.get("energy") is not None else "")
                    for vf in flashes
                ],
                hoverinfo="text",
            )
        )

    fig = style_psychedelic_figure(fig, title="Regisseur Multi-Track Tijdlijn (Sleep horizontaal om audio-bereik te kiezen)", height=430)
    fig.update_yaxes(
        tickvals=[0.90, 2.47, 3.95, 5.90],
        ticktext=["V2 Runner-Up", "V1 Montage", "V3 Flashes", "Muziek"],
        range=[0.18, 7.25],
        automargin=True,
    )
    fig.update_xaxes(title_text="Tijdlijn (sec)", range=[0.0, total_dur])
    fig.update_layout(
        dragmode="select",
        selectdirection="h",
        margin=dict(l=98, r=24, t=48, b=78),
        legend=dict(
            orientation="h",
            yanchor="top",
            y=-0.18,
            xanchor="left",
            x=0.0,
            bgcolor="rgba(0,0,0,0)",
            font=dict(color="#f5f5f5", size=11),
        ),
    )
    return fig


def ensure_pool_analyzed(conn, pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Analyze any unanalyzed clips in active_pool automatically before Automate Everything runs."""
    missing = [a for a in pool if not a.get("analyzed_at")]
    if not missing:
        return pool
    pbar = st.progress(0.0, text="Auto-analyse van nieuwe clips...")
    for idx, item in enumerate(missing):
        full_p = config.VAULT_DIR / item["rel_path"]
        res = analyze_media_asset(full_p, item.get("media_type") or "video")
        if "error" not in res:
            db.update_asset_analysis(conn, item["file_id"], res)
        pbar.progress((idx + 1) / max(1, len(missing)), text=f"Scannen {idx + 1}/{len(missing)}: {item['filename']}")
    pbar.empty()
    fresh = {a["file_id"]: a for a in db.fetch_assets(conn)}
    return [fresh.get(a["file_id"], a) for a in pool]


def resolve_active_director_take_from_state(
    session_state: Any,
    *,
    fallback_take_key: str = "A",
    fallback_pool_choice: str = "",
    fallback_scene_name: str = "",
    assets_by_id: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, str, str, str]:
    """Read the live visible/edited slots and active scene of the current Take directly from `st.session_state`."""
    live_takes = session_state.get("takes") or {}
    if not isinstance(live_takes, dict) or not live_takes:
        return (
            None,
            str(fallback_take_key or "A"),
            str(fallback_pool_choice or ""),
            str(fallback_scene_name or ""),
        )

    take_keys = list(live_takes.keys())
    live_key = str(session_state.get("active_take_key") or fallback_take_key or take_keys[0])
    if live_key not in live_takes:
        live_key = take_keys[0]

    raw_tl = live_takes.get(live_key)
    if not isinstance(raw_tl, dict):
        return (
            None,
            live_key,
            str(fallback_pool_choice or ""),
            str(fallback_scene_name or ""),
        )

    live_pool_choice = str(
        session_state.get("director_active_pool_choice")
        or session_state.get("dir_pool_src")
        or fallback_pool_choice
        or raw_tl.get("pool_choice")
        or ""
    ).strip()
    live_scene_name = str(
        session_state.get("director_active_scene_name")
        or fallback_scene_name
        or ""
    ).strip()
    if not live_scene_name and live_pool_choice.startswith("Scène: "):
        live_scene_name = live_pool_choice.split("Scène: ", 1)[1].strip()

    live_slots: list[dict[str, Any]] = []
    for raw_slot in raw_tl.get("slots") or []:
        if not isinstance(raw_slot, dict):
            continue
        slot = dict(raw_slot)
        fid = str(slot.get("v1_file_id") or slot.get("file_id") or "").strip()
        if assets_by_id and fid and fid in assets_by_id:
            asset = assets_by_id[fid]
            if "v1_file_id" in slot:
                if asset.get("rel_path"):
                    slot["v1_rel_path"] = str(asset["rel_path"])
                if asset.get("media_type"):
                    slot["v1_media_type"] = str(asset["media_type"])
                if asset.get("filename"):
                    slot["v1_filename"] = str(asset["filename"])
            else:
                if asset.get("rel_path"):
                    slot["rel_path"] = str(asset["rel_path"])
                if asset.get("media_type"):
                    slot["media_type"] = str(asset["media_type"])
                if asset.get("filename"):
                    slot["filename"] = str(asset["filename"])
        if live_scene_name and not str(slot.get("scene_label") or "").strip():
            slot["scene_label"] = live_scene_name
        live_slots.append(slot)

    live_tl = dict(raw_tl)
    live_tl["slots"] = live_slots
    if raw_tl.get("v3_flashes") is not None:
        live_tl["v3_flashes"] = [dict(vf) for vf in (raw_tl.get("v3_flashes") or []) if isinstance(vf, dict)]
    if live_pool_choice:
        live_tl["pool_choice"] = live_pool_choice
    if live_scene_name:
        live_tl["scene_name"] = live_scene_name

    return live_tl, live_key, live_pool_choice, live_scene_name


def _settings_from_session_state(session_state: Any) -> EditSettings:
    """Build an `EditSettings` instance safely from the live `session_state['settings_dict']`."""
    defaults = settings_from_preset("alchemist_auto").to_dict()
    raw = session_state.get("settings_dict")
    if isinstance(raw, dict):
        merged = dict(defaults)
        for k, v in raw.items():
            if k in defaults:
                merged[k] = v
        return EditSettings(**merged)
    return EditSettings(**defaults)


def _prune_locked_slots_for_pool(
    session_state: Any,
    allowed_file_ids: set[str],
) -> dict[int, dict[str, Any]]:
    """Remove any `session_state['locked_slots']` referencing `file_id`s outside `allowed_file_ids`."""
    raw_locked = session_state.get("locked_slots") or {}
    clean: dict[int, dict[str, Any]] = {}
    if isinstance(raw_locked, dict):
        for k, v in raw_locked.items():
            if not isinstance(v, dict):
                continue
            lk_fid = str(v.get("v1_file_id") or v.get("file_id") or "").strip()
            if not lk_fid or lk_fid not in allowed_file_ids:
                continue
            try:
                idx = int(k)
            except (TypeError, ValueError):
                continue
            slot_copy = dict(v)
            slot_copy["locked"] = True
            clean[idx] = slot_copy
    session_state["locked_slots"] = clean
    return clean


def _clear_stale_slot_widget_keys(
    session_state: Any,
    allowed_file_ids: set[str] | None = None,
    *,
    clear_all: bool = False,
) -> None:
    """Clear Shot-List Inspector widget keys (`slot_pick_*` / `slot_still_*`) that belong to another scene."""
    if not hasattr(session_state, "keys"):
        return
    for key in list(session_state.keys()):
        if not isinstance(key, str):
            continue
        if clear_all and (key.startswith("slot_pick_") or key.startswith("slot_still_")):
            try:
                del session_state[key]
            except Exception:
                pass
            continue
        if key.startswith("slot_pick_") and allowed_file_ids is not None:
            val = str(session_state.get(key) or "").strip()
            if val and val not in allowed_file_ids:
                try:
                    del session_state[key]
                except Exception:
                    pass


def _collect_manual_locked_slots(
    session_state: Any,
    existing_tl: dict[str, Any] | None = None,
    *,
    allowed_file_ids: set[str] | None = None,
    include_existing_tl_locks: bool = True,
) -> dict[int, dict[str, Any]]:
    """Merge manually locked/edited slots within `allowed_file_ids` from the existing Take and `session_state['locked_slots']`."""
    merged: dict[int, dict[str, Any]] = {}
    if include_existing_tl_locks and isinstance(existing_tl, dict):
        for raw_slot in existing_tl.get("slots") or []:
            if isinstance(raw_slot, dict) and raw_slot.get("locked") and raw_slot.get("slot_idx") is not None:
                fid = str(raw_slot.get("v1_file_id") or raw_slot.get("file_id") or "").strip()
                if allowed_file_ids is not None and (not fid or fid not in allowed_file_ids):
                    continue
                try:
                    merged[int(raw_slot["slot_idx"])] = dict(raw_slot)
                except (TypeError, ValueError):
                    pass
    raw_locked = session_state.get("locked_slots") or {}
    if isinstance(raw_locked, dict):
        for k, v in raw_locked.items():
            if not isinstance(v, dict):
                continue
            fid = str(v.get("v1_file_id") or v.get("file_id") or "").strip()
            if allowed_file_ids is not None and (not fid or fid not in allowed_file_ids):
                continue
            try:
                idx = int(k)
            except (TypeError, ValueError):
                continue
            slot_copy = dict(v)
            slot_copy["locked"] = True
            merged[idx] = slot_copy
    return merged


def _apply_preserved_locked_slot_overrides(
    timeline: dict[str, Any],
    locked_slots: dict[int, dict[str, Any]],
    assets_by_id: dict[str, dict[str, Any]],
    *,
    allowed_file_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Apply manual slot overrides strictly within `allowed_file_ids` so stale locks from other scenes never stick."""
    if not locked_slots:
        return timeline
    tl_out = timeline
    slots = tl_out.get("slots") or []
    for idx, lk in sorted(locked_slots.items()):
        if idx < 0 or idx >= len(slots):
            continue
        lk_fid = str(lk.get("v1_file_id") or "").strip()
        if not lk_fid or lk_fid not in assets_by_id:
            continue
        if allowed_file_ids is not None and lk_fid not in allowed_file_ids:
            continue
        cur_slot = tl_out["slots"][idx]
        if str(cur_slot.get("v1_file_id") or "").strip() != lk_fid:
            tl_out = override_slot_clip(tl_out, idx, assets_by_id[lk_fid])
            cur_slot = tl_out["slots"][idx]
        if lk.get("v1_still_motion"):
            cur_slot["v1_still_motion"] = lk["v1_still_motion"]
        if lk.get("v1_still_subtlety") is not None:
            cur_slot["v1_still_subtlety"] = lk["v1_still_subtlety"]
        if lk.get("v1_in_sec") is not None and str(cur_slot.get("v1_media_type") or "").lower() not in ("image", "still", "photo"):
            cur_slot["v1_in_sec"] = lk["v1_in_sec"]
        if lk.get("v1_speed") is not None and str(cur_slot.get("v1_media_type") or "").lower() not in ("image", "still", "photo"):
            cur_slot["v1_speed"] = lk["v1_speed"]
        if lk.get("effects"):
            cur_slot["effects"] = [fx.to_dict() for fx in normalize_clip_effects(lk.get("effects"))]
        cur_slot["locked"] = True
    return tl_out


def sync_manual_slot_edits_into_take(
    session_state: Any,
    timeline: dict[str, Any],
    take_key: str,
    assets_by_id: dict[str, dict[str, Any]],
    *,
    allowed_file_ids: set[str] | None = None,
    apply_widget_keys: bool = True,
) -> dict[str, Any]:
    """Sync manual slot choices from `session_state` (`locked_slots`, `slot_pick_*`, `slot_still_*`) into `takes[take_key]['slots']`."""
    tl_out = timeline
    slots = tl_out.get("slots") or []
    if not slots:
        return tl_out

    valid_locked = (
        _prune_locked_slots_for_pool(session_state, allowed_file_ids)
        if allowed_file_ids is not None
        else _collect_manual_locked_slots(session_state, existing_tl=None, include_existing_tl_locks=False)
    )
    if valid_locked:
        tl_out = _apply_preserved_locked_slot_overrides(
            tl_out,
            valid_locked,
            assets_by_id,
            allowed_file_ids=allowed_file_ids,
        )

    if apply_widget_keys:
        if allowed_file_ids is not None:
            _clear_stale_slot_widget_keys(session_state, allowed_file_ids=allowed_file_ids, clear_all=False)
        locked_map = dict(session_state.get("locked_slots") or {})
        for idx in range(len(tl_out.get("slots") or [])):
            cur_slot = tl_out["slots"][idx]
            if cur_slot.get("is_gap_placeholder"):
                continue
            cur_fid = str(cur_slot.get("v1_file_id") or "").strip()
            pick_key = f"slot_pick_{take_key}_{idx}"
            if pick_key in session_state:
                picked_fid = str(session_state.get(pick_key) or "").strip()
                if (
                    picked_fid
                    and picked_fid != cur_fid
                    and picked_fid in assets_by_id
                    and (allowed_file_ids is None or picked_fid in allowed_file_ids)
                ):
                    tl_out = override_slot_clip(tl_out, idx, assets_by_id[picked_fid])
                    cur_slot = tl_out["slots"][idx]
                    locked_map[idx] = dict(cur_slot)

            still_key = f"slot_still_{take_key}_{idx}"
            is_still = str(cur_slot.get("v1_media_type") or "").strip().lower() in ("image", "still", "photo")
            if is_still and still_key in session_state:
                picked_mp = str(session_state.get(still_key) or "").strip()
                if picked_mp in STILL_MOTION_PROFILES and picked_mp != str(cur_slot.get("v1_still_motion") or ""):
                    cur_slot["v1_still_motion"] = picked_mp
                    cur_slot["locked"] = True
                    locked_map[idx] = dict(cur_slot)
        session_state["locked_slots"] = locked_map

    takes_map = dict(session_state.get("takes") or {})
    takes_map[take_key] = tl_out
    session_state["takes"] = takes_map
    return tl_out


def _count_unique_timeline_clips(timeline: dict[str, Any] | None) -> int:
    """Count unique `file_id`s across V1 slots and V3 flashes in a Director timeline."""
    if not isinstance(timeline, dict):
        return 0
    ids: set[str] = set()
    for s in timeline.get("slots") or []:
        if isinstance(s, dict):
            fid = str(s.get("v1_file_id") or s.get("file_id") or "").strip()
            if fid:
                ids.add(fid)
    for vf in timeline.get("v3_flashes") or []:
        if isinstance(vf, dict):
            fid = str(vf.get("file_id") or "").strip()
            if fid:
                ids.add(fid)
    return len(ids)


def sync_active_director_take_for_export(
    conn,
    session_state: Any,
    track: dict[str, Any],
    *,
    fallback_take_key: str = "A",
    fallback_pool_choice: str = "",
    fallback_scene_name: str = "",
    exclude_muted: bool = True,
    allow_cross_scene_stills: bool = False,
    audio_start_sec: float | None = None,
    audio_end_sec: float | None = None,
    filtered_ids: set[str] | None = None,
    assets_by_id: dict[str, dict[str, Any]] | None = None,
    analyze_missing: bool = True,
) -> tuple[dict[str, Any] | None, str, str, str, bool]:
    """Ensure the active Director Take reflects the active scene/filter pool, live `settings_dict`, and manual slot edits.

    - Discards `locked_slots` referencing `file_id`s outside the active scene/filter pool.
    - Regenerates the active Take from strictly the active scene's filtered pool when the scene, pool membership,
      audio range, or `settings_dict` changed (or when no Take exists yet for the selected scene).
    - Syncs valid manual slot edits from `session_state` into `takes[active_take_key]['slots']` right before export.
    Returns `(live_timeline, live_take_key, live_pool_choice, live_scene_name, regenerated)`.
    """
    settings = _settings_from_session_state(session_state)
    track_id = str(track.get("track_id") or "")
    track_dur = max(1.0, float(track.get("duration_sec") or 10.0))

    raw_start = audio_start_sec if audio_start_sec is not None else float(session_state.get("dir_audio_start_sec") or 0.0)
    raw_end = audio_end_sec if audio_end_sec is not None else float(session_state.get("dir_audio_end_sec") or track_dur)
    live_start, live_end = resolve_audio_range(track, float(raw_start), float(raw_end))

    live_pool_choice = str(
        session_state.get("director_active_pool_choice")
        or session_state.get("dir_pool_src")
        or fallback_pool_choice
        or "Volledige Vault"
    ).strip()
    # Hard invariant: clips muted in Scene-Studio are ALWAYS excluded from montage & render.
    _ = exclude_muted
    live_exclude_muted = True
    session_state["director_exclude_muted"] = True

    if "director_allow_cross_scene_stills" in session_state:
        live_allow_cross = bool(session_state.get("director_allow_cross_scene_stills"))
    elif "dir_allow_cross_scene_stills" in session_state:
        live_allow_cross = bool(session_state.get("dir_allow_cross_scene_stills"))
    else:
        live_allow_cross = bool(allow_cross_scene_stills)

    # Resolve the exact live filtered asset pool for the currently selected scene/source
    fresh_all = db.fetch_assets(conn)
    fresh_scenes = db.list_scenes(conn)
    fresh_assets_by_id = {a["file_id"]: a for a in fresh_all}
    if assets_by_id:
        for fid, a in assets_by_id.items():
            fresh_assets_by_id.setdefault(fid, a)

    live_scoped, live_scope_mode, live_scene_name = resolve_director_scope(
        fresh_all, fresh_scenes, live_pool_choice, filtered_ids=filtered_ids
    )
    if not live_scene_name and fallback_scene_name and live_scope_mode == "scene":
        live_scene_name = str(fallback_scene_name).strip()
    (
        _,
        _,
        _,
        live_story_analysis,
        live_story_unmuted,
        live_story_muted,
        live_allow_muted_flashes,
        live_include_gaps,
    ) = _get_active_story_state(conn, session_state, live_pool_choice, live_scene_name, fresh_scenes)
    live_pools = select_director_pools(
        scoped_assets=live_scoped,
        all_assets=fresh_all,
        scope_mode=live_scope_mode,
        exclude_muted=live_exclude_muted,
        allow_cross_scene_stills=live_allow_cross,
        target_scene_name=live_scene_name,
        story_analysis=live_story_analysis,
        manual_unmuted_ids=live_story_unmuted,
        manual_muted_ids=live_story_muted,
        allow_muted_as_flashes=live_allow_muted_flashes,
    )
    allowed_pool_ids = {
        str(a.get("file_id") or "").strip()
        for a in (
            *live_pools["active_pool"],
            *live_pools["strobe_stills"],
            *live_pools.get("muted_flash_candidates", []),
        )
        if str(a.get("file_id") or "").strip()
    }
    session_state["director_active_pool_choice"] = live_pool_choice
    session_state["director_active_scope_mode"] = live_scope_mode
    session_state["director_active_scene_name"] = live_scene_name

    # Immediately purge stale locks referencing clips outside the active scene/filter pool
    _prune_locked_slots_for_pool(session_state, allowed_pool_ids)

    is_filtered_mode = live_scope_mode == "filtered" and filtered_ids is not None
    current_cfg_sig = compute_director_config_signature(
        track_id=track_id,
        audio_start_sec=live_start,
        audio_end_sec=live_end,
        settings=settings,
        pool_choice=live_pool_choice,
        exclude_muted=live_exclude_muted,
        allow_cross_scene_stills=live_allow_cross,
        filtered_ids=filtered_ids if is_filtered_mode else None,
        story_hash=str((live_story_analysis or {}).get("content_hash") or ""),
        manual_unmuted_ids=live_story_unmuted,
        manual_muted_ids=live_story_muted,
        allow_muted_as_flashes=live_allow_muted_flashes,
        include_story_gaps=live_include_gaps,
    )

    existing_tl, live_take_key, _, _ = resolve_active_director_take_from_state(
        session_state,
        fallback_take_key=fallback_take_key,
        fallback_pool_choice=live_pool_choice,
        fallback_scene_name=live_scene_name,
        assets_by_id=fresh_assets_by_id,
    )

    # Check if the existing Take matches the currently selected scene/pool, clip membership, and settings
    scene_changed = True
    needs_regen = True
    if existing_tl and (existing_tl.get("slots") or []):
        tl_pool = str(existing_tl.get("pool_choice") or "").strip()
        tl_scene = str(existing_tl.get("scene_name") or "").strip()
        pool_matches = (tl_pool == live_pool_choice) if tl_pool else (live_scope_mode == "vault")
        scene_matches = (tl_scene == live_scene_name) if live_scope_mode == "scene" else (not tl_scene or tl_scene == live_scene_name)

        tl_slot_ids = {
            str(s.get("v1_file_id") or s.get("file_id") or "").strip()
            for s in (existing_tl.get("slots") or [])
            if isinstance(s, dict) and not s.get("is_gap_placeholder")
        }
        tl_flash_ids = {
            str(vf.get("file_id") or "").strip()
            for vf in (existing_tl.get("v3_flashes") or [])
            if isinstance(vf, dict)
        }
        clips_in_pool = bool(tl_slot_ids) and tl_slot_ids.issubset(allowed_pool_ids) and tl_flash_ids.issubset(allowed_pool_ids)
        scene_changed = not (pool_matches and scene_matches and clips_in_pool)

        if not scene_changed:
            stored_sig = str(existing_tl.get("director_config_sig") or "").strip()
            if stored_sig:
                needs_regen = stored_sig != current_cfg_sig
            else:
                tl_track_id = str(existing_tl.get("track_id") or "")
                tl_settings = existing_tl.get("settings")
                tl_start = float(existing_tl.get("audio_start_sec") or 0.0)
                tl_end = float(
                    existing_tl.get("audio_end_sec")
                    if existing_tl.get("audio_end_sec") is not None
                    else track_dur
                )
                excl_ok = ("exclude_muted" not in existing_tl) or (bool(existing_tl.get("exclude_muted")) == live_exclude_muted)
                cross_ok = (
                    ("allow_cross_scene_stills" not in existing_tl)
                    or (bool(existing_tl.get("allow_cross_scene_stills")) == live_allow_cross)
                )
                settings_ok = isinstance(tl_settings, dict) and tl_settings == settings.to_dict()
                range_ok = abs(tl_start - live_start) <= 0.35 and abs(tl_end - live_end) <= 0.35
                if tl_track_id == track_id and settings_ok and range_ok and excl_ok and cross_ok and not is_filtered_mode:
                    needs_regen = False

    if not needs_regen and existing_tl is not None:
        synced_existing = sync_manual_slot_edits_into_take(
            session_state,
            existing_tl,
            live_take_key,
            fresh_assets_by_id,
            allowed_file_ids=allowed_pool_ids,
            apply_widget_keys=True,
        )
        synced_tl, synced_key, synced_pool, synced_scene = resolve_active_director_take_from_state(
            session_state,
            fallback_take_key=live_take_key,
            fallback_pool_choice=live_pool_choice,
            fallback_scene_name=live_scene_name,
            assets_by_id=fresh_assets_by_id,
        )
        return synced_tl or synced_existing, synced_key, synced_pool or live_pool_choice, synced_scene or live_scene_name, False

    if scene_changed:
        _clear_stale_slot_widget_keys(session_state, clear_all=True)

    merged_locked = _collect_manual_locked_slots(
        session_state,
        existing_tl=existing_tl,
        allowed_file_ids=allowed_pool_ids,
        include_existing_tl_locks=not scene_changed,
    )
    session_state["locked_slots"] = dict(merged_locked)

    fresh_tl, regen_assets_by_id, regen_pools, _, fresh_scene_name = build_fresh_director_timeline(
        conn,
        live_pool_choice,
        track,
        settings,
        exclude_muted=live_exclude_muted,
        allow_cross_scene_stills=live_allow_cross,
        audio_start_sec=live_start,
        audio_end_sec=live_end,
        filtered_ids=filtered_ids,
        locked_slots=merged_locked or None,
        analyze_missing=analyze_missing,
        story_analysis=live_story_analysis,
        manual_unmuted_ids=live_story_unmuted,
        manual_muted_ids=live_story_muted,
        allow_muted_as_flashes=live_allow_muted_flashes,
        include_story_gaps=live_include_gaps,
    )
    regen_allowed_ids = {
        str(a.get("file_id") or "").strip()
        for a in (*regen_pools["active_pool"], *regen_pools["strobe_stills"])
        if str(a.get("file_id") or "").strip()
    }
    fresh_tl["director_config_sig"] = current_cfg_sig

    existing_takes = session_state.get("takes") or {}
    clean_takes = {
        k: v
        for k, v in existing_takes.items()
        if isinstance(v, dict) and v.get("pool_choice") == live_pool_choice
    }
    clean_takes[live_take_key] = fresh_tl
    session_state["takes"] = clean_takes
    session_state["active_take_key"] = live_take_key
    if fresh_scene_name:
        session_state["director_active_scene_name"] = fresh_scene_name

    # Sync any valid manual slot locks into the freshly generated Take right before export
    sync_manual_slot_edits_into_take(
        session_state,
        fresh_tl,
        live_take_key,
        regen_assets_by_id,
        allowed_file_ids=regen_allowed_ids,
        apply_widget_keys=False,
    )

    synced_tl, synced_key, synced_pool, synced_scene = resolve_active_director_take_from_state(
        session_state,
        fallback_take_key=live_take_key,
        fallback_pool_choice=live_pool_choice,
        fallback_scene_name=fresh_scene_name or live_scene_name,
        assets_by_id=regen_assets_by_id,
    )
    return synced_tl, synced_key, synced_pool, synced_scene, True


def export_director_take_to_hyperframes(
    timeline: dict[str, Any],
    track: dict[str, Any] | None,
    *,
    project_name: str,
    take_key: str = "A",
    scenes: list[dict[str, Any]] | None = None,
    conn: Any = None,
    out_dir: Path | None = None,
    width: int = 1920,
    height: int = 1080,
    strobe_style: str = "none",
    strobe_intensity: float = 0.75,
    beat_zoom: float = 1.06,
    effect_studio: dict[str, Any] | None = None,
    render_full_res: bool = False,
    launch: bool = True,
) -> dict[str, Any]:
    """Export the active Director Take to a fresh timestamped HyperFrames studio folder (or explicit `out_dir`) and optionally launch Studio."""
    clean_proj = (project_name or "AI_Music_Video_01").strip() or "AI_Music_Video_01"
    export_name = f"{clean_proj}_Take_{take_key}"
    audio_p = str(track.get("abs_path") or "").strip() if isinstance(track, dict) else ""
    tl_bpm = track.get("bpm") if isinstance(track, dict) else None
    tl_fps = int(round(float(timeline.get("fps") or 24)))
    tl_start = timeline.get("audio_start_sec")
    tl_end = timeline.get("audio_end_sec")

    export_res = export_hyperframes_project(
        timeline,
        out_dir=Path(out_dir) if out_dir is not None else None,
        vault_dir=config.VAULT_DIR,
        scenes=scenes,
        project_name=export_name,
        width=int(width),
        height=int(height),
        fps=tl_fps,
        audio_path=audio_p or None,
        audio_start_sec=float(tl_start) if tl_start is not None else None,
        audio_end_sec=float(tl_end) if tl_end is not None else None,
        bpm=float(tl_bpm) if tl_bpm else None,
        conn=conn,
        strobe_style=strobe_style,
        strobe_intensity=strobe_intensity,
        beat_zoom=beat_zoom,
        effect_studio=effect_studio,
        render_full_res=bool(render_full_res),
    )
    exported_dir = Path(export_res["out_dir"])
    launch_ok = False
    launch_msg = ""
    if launch and (export_res.get("valid_clip_count", 0) > 0 or export_res.get("clip_count", 0) == 0):
        launch_ok, launch_msg = launch_hyperframes_studio(
            exported_dir,
            cache_bust=export_res.get("export_version") or None,
        )
    return {
        "export": export_res,
        "launch_ok": launch_ok,
        "launch_msg": launch_msg,
        "take_key": take_key,
        "project_name": export_name,
        "strobe_style": export_res.get("strobe_style", strobe_style),
        "effect_studio": export_res.get("effect_studio"),
        "active_effects": list(export_res.get("active_effects") or []),
        "export_version": export_res.get("export_version", ""),
    }


def render_tab_director(
    conn,
    filtered: list[dict[str, Any]],
    all_assets: list[dict[str, Any]],
    track: dict[str, Any] | None,
    scenes: list[dict[str, Any]] | None = None,
) -> None:
    st.markdown(
        render_banner(
            "Montage-Regisseur",
            "Stel brongroep, verhaallijn en montagestijl in; bekijk de tijdlijn, Effect Studio en export in 🎬 Render / Export.",
        ),
        unsafe_allow_html=True,
    )

    if not track:
        st.warning("Analyseer eerst een muziektrack op de pagina **🎵 Muziek & Dynamiek**.")
        return

    # --- Initialiseer / synchroniseer het actieve gouden audio-bereik voor deze track ---
    track_id = str(track.get("track_id") or "")
    track_dur = max(1.0, float(track.get("duration_sec") or 10.0))
    sec_list = track.get("sections") or []
    custom_scope_label = "Aangepaste Selectie (Grafiek / Handmatig)"
    sec_names = ["Volledige Tijdlijn"] + [
        f"{i+1}. {s['name']} ({float(s['start']):.1f}–{float(s['end']):.1f}s)"
        for i, s in enumerate(sec_list)
    ] + [custom_scope_label]
    scope_bounds: dict[str, tuple[float, float]] = {
        "Volledige Tijdlijn": (0.0, round(track_dur, 2))
    }
    for i, s in enumerate(sec_list):
        lbl = sec_names[i + 1]
        scope_bounds[lbl] = (round(float(s["start"]), 2), round(float(s["end"]), 2))

    # --- TOP PRESET-BALK: REGIEPROJECTNAAM & PRESETS ---
    scene_list = scenes or []
    pool_opts = ["Volledige Vault"]
    if len(filtered) != len(all_assets):
        pool_opts.insert(0, f"Vault-selectie ({len(filtered)} clips)")
    for sc in scene_list:
        pool_opts.append(f"Scène: {sc['name']}")

    filtered_ids = {a["file_id"] for a in filtered}
    st.session_state["director_filtered_ids"] = sorted(filtered_ids)

    def _match_valid_pool_opt(cand: Any) -> str:
        c_str = str(cand or "").strip()
        if c_str in pool_opts:
            return c_str
        if c_str.startswith("Vault-selectie"):
            for opt in pool_opts:
                if opt.startswith("Vault-selectie"):
                    return opt
        return "Volledige Vault" if "Volledige Vault" in pool_opts else pool_opts[0]

    def _clear_director_param_widgets() -> None:
        for k in list(st.session_state.keys()):
            if isinstance(k, str) and (
                k.startswith("cfg_")
                or k.startswith("chk_unmute_")
                or k.startswith("ms_manual_mute_")
                or k.startswith("tgl_story_gaps_")
                or k.startswith("chk_story_muted_flashes_")
            ):
                try:
                    del st.session_state[k]
                except Exception:
                    pass

    saved_projects = db.list_edit_projects(conn)
    proj_by_id = {str(p["project_id"]): p for p in saved_projects if p.get("project_id")}
    preset_proj_opts = ["__new__"] + list(proj_by_id.keys())

    pending_pid = st.session_state.pop("_pending_dir_preset_pid", None)
    if pending_pid and pending_pid in preset_proj_opts:
        st.session_state["dir_preset_project_sel"] = pending_pid
        st.session_state["_dir_last_preset_pid"] = pending_pid

    if "dir_project_name_inp" not in st.session_state:
        st.session_state["dir_project_name_inp"] = str(st.session_state.get("project_name") or "AI_Music_Video_01")
    cur_proj_id_guess = str(safe_slug(st.session_state.get("dir_project_name_inp") or ""))
    if st.session_state.get("dir_preset_project_sel") not in preset_proj_opts:
        default_pid = cur_proj_id_guess if cur_proj_id_guess in proj_by_id else "__new__"
        st.session_state["dir_preset_project_sel"] = default_pid
    if "_dir_last_preset_pid" not in st.session_state:
        st.session_state["_dir_last_preset_pid"] = st.session_state["dir_preset_project_sel"]

    with st.container(border=True):
        st.markdown("**🎛️ Regieprojectnaam & Presets**")
        pr_c1, pr_c2, pr_c3 = st.columns([1.8, 1.8, 1.2])
        sel_preset_pid = pr_c1.selectbox(
            "Opgeslagen regieproject / preset",
            preset_proj_opts,
            key="dir_preset_project_sel",
            format_func=lambda pid: (
                "➕ Nieuw regieproject..."
                if pid == "__new__"
                else f"{proj_by_id[pid]['name']} ({str(proj_by_id[pid].get('updated_at') or '')[:10]})"
            ),
            help="Laad direct alle instellingen, bronkeuze, mute-overrides en takes van een opgeslagen regieproject.",
        )

        if sel_preset_pid != st.session_state.get("_dir_last_preset_pid"):
            st.session_state["_dir_last_preset_pid"] = sel_preset_pid
            if sel_preset_pid != "__new__" and sel_preset_pid in proj_by_id:
                loaded = proj_by_id[sel_preset_pid]
                raw_cfg = dict(loaded.get("settings") or {})
                meta = dict(raw_cfg.pop("_director_meta", {}) or {}) if isinstance(raw_cfg.get("_director_meta"), dict) else {}
                loaded_preset_key = str(meta.get("active_preset") or raw_cfg.get("mode") or "alchemist_auto")
                if loaded_preset_key not in PRESETS:
                    loaded_preset_key = "alchemist_auto"
                merged_cfg = settings_from_preset(loaded_preset_key).to_dict()
                valid_fields = set(EditSettings.__dataclass_fields__.keys())
                for k_cfg, v_cfg in raw_cfg.items():
                    if k_cfg in valid_fields:
                        merged_cfg[k_cfg] = v_cfg

                _clear_director_param_widgets()
                st.session_state["project_name"] = str(loaded.get("name") or "AI_Music_Video_01")
                st.session_state["dir_project_name_inp"] = st.session_state["project_name"]
                st.session_state["active_preset"] = loaded_preset_key
                st.session_state["dir_preset_sel"] = loaded_preset_key
                st.session_state["settings_dict"] = merged_cfg

                loaded_takes = loaded.get("takes") or ({"A": loaded["timeline"]} if loaded.get("timeline") else {})
                first_tl_pool = ""
                if isinstance(loaded_takes, dict):
                    for tl_v in loaded_takes.values():
                        if isinstance(tl_v, dict) and tl_v.get("pool_choice"):
                            first_tl_pool = str(tl_v["pool_choice"])
                            break
                restored_pool = _match_valid_pool_opt(meta.get("pool_choice") or first_tl_pool or "Volledige Vault")
                restored_scoped, restored_mode, restored_scene = resolve_director_scope(
                    all_assets, scene_list, restored_pool, filtered_ids=filtered_ids
                )
                _ = restored_scoped
                st.session_state["dir_pool_src"] = restored_pool
                st.session_state["director_active_pool_choice"] = restored_pool
                st.session_state["director_last_scene"] = restored_pool
                st.session_state["director_active_scope_mode"] = restored_mode
                st.session_state["director_active_scene_name"] = restored_scene

                restored_cross = bool(meta.get("allow_cross_scene_stills", False))
                st.session_state["director_allow_cross_scene_stills"] = restored_cross
                st.session_state["dir_allow_cross_scene_stills"] = restored_cross
                if isinstance(meta.get("story_manual_unmuted_by_scene"), dict):
                    st.session_state["story_manual_unmuted_by_scene"] = dict(meta["story_manual_unmuted_by_scene"])
                if isinstance(meta.get("story_manual_muted_by_scene"), dict):
                    st.session_state["story_manual_muted_by_scene"] = dict(meta["story_manual_muted_by_scene"])

                st.session_state["takes"] = loaded_takes
                tk_keys_loaded = list(loaded_takes.keys()) if isinstance(loaded_takes, dict) else []
                loaded_ak = tk_keys_loaded[0] if tk_keys_loaded else "A"
                st.session_state["active_take_key"] = loaded_ak
                st.session_state["dir_active_take_radio"] = loaded_ak
                if loaded.get("track_id"):
                    st.session_state["active_track_id"] = loaded["track_id"]
                if meta.get("audio_start_sec") is not None and meta.get("audio_end_sec") is not None:
                    st.session_state["_pending_dir_audio_range"] = (
                        float(meta["audio_start_sec"]),
                        float(meta["audio_end_sec"]),
                        custom_scope_label,
                        False,
                    )
                st.toast(f"📂 Regieproject '{st.session_state['project_name']}' geladen!")
                _rerun_app()
            else:
                st.session_state["project_name"] = "Nieuw_Regieproject"
                st.session_state["dir_project_name_inp"] = ""
                _rerun_app()

        proj_name_top = pr_c2.text_input(
            "Regieprojectnaam",
            key="dir_project_name_inp",
            placeholder="bijv. Neon_Nacht_v1",
            help="Naam waaronder je huidige regie-instellingen, bronkeuze, mute-overrides en takes worden opgeslagen.",
        )
        if proj_name_top.strip():
            st.session_state["project_name"] = proj_name_top.strip()
        save_top_clicked = pr_c3.button(
            "💾 Regieproject opslaan",
            key="dir_save_project_top_btn",
            type="primary",
            use_container_width=True,
        )

    # --- BLOK 1: BRON- & SCÈNESELECTIE ---
    with st.container(border=True):
        st.markdown(
            render_category_header(
                "sort",
                "🎞️",
                "1. Bron- & Scèneselectie",
                "Bepaal uit welke scènes of clips de Regisseur mag kiezen en bekijk de actieve mute-samenvatting.",
            ),
            unsafe_allow_html=True,
        )

        def _resolve_scoped(assets_src: list[dict[str, Any]], choice: str) -> tuple[list[dict[str, Any]], str, str]:
            return resolve_director_scope(assets_src, scene_list, choice, filtered_ids=filtered_ids)

        if st.session_state.get("dir_pool_src") not in pool_opts:
            st.session_state["dir_pool_src"] = _match_valid_pool_opt(
                st.session_state.get("director_active_pool_choice") or st.session_state.get("dir_pool_src")
            )

        bf1, bf2 = st.columns([2.2, 1.8])
        pool_choice = bf1.selectbox(
            "Clipbron / Scène voor Regisseur",
            pool_opts,
            key="dir_pool_src",
            help=(
                "Kies of de regisseur uit de volledige Vault monteert, uit je huidige Vault-filterselectie "
                "of strikt uit één specifieke scène. Bij één specifieke scène worden standaard ook uitsluitend "
                "stills uit diezelfde scène gebruikt voor zowel de montage als Strobe-flashes."
            ),
        )
        excl_muted = True
        st.session_state["director_exclude_muted"] = True
        bf2.caption(
            "🔒 **Scène-Studio mutes:** alles wat in Scène-Studio gemute is, "
            "wordt altijd hard uitgesloten van V1, V2 en V3."
        )

        scoped_raw, scope_mode, target_scene_name = _resolve_scoped(all_assets, pool_choice)
        scene_switched = sync_director_scene_state(st.session_state, pool_choice, scope_mode, target_scene_name)

        allow_cross_scene_stills = False
        if scope_mode != "vault":
            if "dir_allow_cross_scene_stills" not in st.session_state:
                st.session_state["dir_allow_cross_scene_stills"] = bool(
                    st.session_state.get("director_allow_cross_scene_stills", False)
                )
            allow_cross_scene_stills = st.checkbox(
                "📷 Ook stills uit andere scènes gebruiken (voor Strobe)",
                key="dir_allow_cross_scene_stills",
                help=(
                    "Standaard UIT: wanneer je één scène kiest, gebruikt de Regisseur uitsluitend stills uit diezelfde "
                    "scène. Zet deze optie alleen aan als je bewust ook niet-gemute stills uit andere scènes in je "
                    "Vault wilt toelaten als Strobe-flashes."
                ),
            )
        st.session_state["director_allow_cross_scene_stills"] = bool(allow_cross_scene_stills)

        (
            story_scene_key,
            story_scene_text,
            story_board_text,
            active_story_analysis,
            story_manual_unmuted,
            story_manual_muted,
            story_allow_muted_flashes,
            story_include_gaps,
        ) = _get_active_story_state(conn, st.session_state, pool_choice, target_scene_name, scene_list)

        pools = select_director_pools(
            scoped_assets=scoped_raw,
            all_assets=all_assets,
            scope_mode=scope_mode,
            exclude_muted=True,
            allow_cross_scene_stills=allow_cross_scene_stills,
            target_scene_name=target_scene_name,
            story_analysis=active_story_analysis,
            manual_unmuted_ids=story_manual_unmuted,
            manual_muted_ids=story_manual_muted,
            allow_muted_as_flashes=story_allow_muted_flashes,
        )
        active_pool = pools["active_pool"]
        scene_own_stills = pools["scene_own_stills"]
        strobe_stills = pools["strobe_stills"]
        muted_skipped = pools["muted_skipped"]
        story_muted_skipped = pools.get("story_muted_skipped", 0)
        muted_stills_skipped = pools["muted_stills_skipped"]
        mute_summary = pools.get("mute_summary") or summarize_mute_state(
            scoped_raw,
            story_analysis=active_story_analysis,
            manual_unmuted_ids=story_manual_unmuted,
            manual_muted_ids=story_manual_muted,
        )
        if scene_switched:
            st.info(
                f"🔄 Scène gewisseld naar **{pool_choice}** — vorige tijdlijn en takes zijn gewist "
                "zodat er altijd vers uit de nieuwe scène wordt gemonteerd."
            )

        n_v = sum(1 for a in active_pool if a.get("media_type") != "image")
        n_i = len(scene_own_stills)
        stills_scope_txt = (
            f"Stills voor Strobe (Vault-breed): **⚡ {len(strobe_stills)}**"
            if (scope_mode == "vault" or allow_cross_scene_stills)
            else f"Eigen stills voor Strobe: **⚡ {len(strobe_stills)}**"
        )
        st.caption(
            f"Beschikbaar in gekozen bron: **🎬 {n_v} videoclips • 📷 {n_i} foto-stills** · {stills_scope_txt}"
        )
        render_mute_summary_box(mute_summary, key_prefix="dir", assets_by_id={a["file_id"]: a for a in all_assets})

        if scope_mode == "scene" and len(scene_own_stills) == 0 and not allow_cross_scene_stills:
            extra_muted = (
                f" ({muted_stills_skipped} gemute still(s) zijn uitgesloten door het mute-filter)"
                if muted_stills_skipped > 0
                else ""
            )
            st.info(
                f"ℹ️ De geselecteerde scène **'{target_scene_name}'** bevat **0 eigen actieve stills**{extra_muted}. "
                "Er worden geen willekeurige stills uit andere scènes gebruikt — voeg stills toe aan deze scène, "
                "unmute ze in Scène-Studio of vink hierboven *'Ook stills uit andere scènes gebruiken'* aan."
            )

    # --- BLOK 2: VERHAALLIJN & STORYBOARD-ANALYSE ---
    with st.container(border=True):
        st.markdown(
            render_category_header(
                "text",
                "📖",
                "2. Verhaallijn & Storyboard-analyse",
                "Schrijf of bewerk direct de verhaallijn en laat clips chronologisch op beats matchen, conflicten muten en hiaten opsporen.",
            ),
            unsafe_allow_html=True,
        )
        sb_c1, sb_c2 = st.columns(2) if (scope_mode == "scene" and target_scene_name) else (st.container(), None)
        if "dir_storyboard_arc_inp" not in st.session_state:
            st.session_state["dir_storyboard_arc_inp"] = story_board_text
        edited_arc = sb_c1.text_area(
            "Algemene verhaallijn (Storyboard)",
            height=90,
            key="dir_storyboard_arc_inp",
            placeholder="Overkoepelende verhaalboog, personages, tijdslijn en visuele stijl...",
        )
        edited_scene_notes = story_scene_text
        active_sc_row = (
            next((sc for sc in scene_list if str(sc.get("name") or "").strip() == target_scene_name), None)
            if (scope_mode == "scene" and target_scene_name)
            else None
        )
        if sb_c2 is not None and active_sc_row is not None:
            sc_note_key = f"dir_scene_notes_inp_{active_sc_row['scene_id']}"
            if sc_note_key not in st.session_state:
                st.session_state[sc_note_key] = str(active_sc_row.get("notes") or "")
            edited_scene_notes = sb_c2.text_area(
                f"Verhaallijn scène '{target_scene_name}'",
                height=90,
                key=sc_note_key,
                placeholder="Wat gebeurt er concreet in deze scène?",
            )
        elif story_scene_text:
            st.caption(f"**Scène-notities:** {story_scene_text[:240]}{'…' if len(story_scene_text) > 240 else ''}")

        st_c1, st_c2, st_c3, st_c4 = st.columns([1.4, 0.9, 1.0, 1.7])
        run_story_btn = st_c1.button(
            "🔍 Analyseer Verhaallijn",
            key=f"btn_analyze_story_{story_scene_key}",
            type="primary",
            use_container_width=True,
        )
        save_story_txt_btn = st_c2.button(
            "💾 Tekst opslaan",
            key=f"btn_save_story_txt_{story_scene_key}",
            use_container_width=True,
        )
        force_key = f"chk_force_story_{story_scene_key}"
        if force_key not in st.session_state:
            st.session_state[force_key] = False
        force_reanalyze = st_c3.checkbox(
            "Forceer heranalyse",
            key=force_key,
        )
        gaps_key = f"tgl_story_gaps_{story_scene_key}"
        if gaps_key not in st.session_state:
            st.session_state[gaps_key] = bool(st.session_state.get("settings_dict", {}).get("include_story_gaps", False))
        new_include_gaps = st_c4.toggle(
            "Zet hiaten als storyboard-kaarten op de tijdlijn",
            key=gaps_key,
        )
        flashes_key = f"chk_story_muted_flashes_{story_scene_key}"
        if flashes_key not in st.session_state:
            st.session_state[flashes_key] = bool(st.session_state.get("settings_dict", {}).get("allow_muted_as_flashes", True))
        new_allow_muted_flashes = st.checkbox(
            "⚡ Door verhaallijn gemute high-energy clips wel toestaan als abstracte V3 flashes",
            key=flashes_key,
        )
        if isinstance(st.session_state.get("settings_dict"), dict):
            st.session_state["settings_dict"]["include_story_gaps"] = bool(new_include_gaps)
            st.session_state["settings_dict"]["allow_muted_as_flashes"] = bool(new_allow_muted_flashes)

        def _persist_story_inputs() -> tuple[str, str]:
            clean_arc = edited_arc.strip()
            clean_sc = edited_scene_notes.strip()
            if clean_arc != story_board_text.strip():
                latest_cfg = db.load_studio_settings(conn)
                latest_cfg["storyboard_arc"] = clean_arc
                db.save_studio_settings(conn, latest_cfg)
            st.session_state["storyboard_arc"] = clean_arc
            if active_sc_row is not None and clean_sc != str(active_sc_row.get("notes") or "").strip():
                db.update_scene_details(conn, str(active_sc_row["scene_id"]), notes=clean_sc)
            return clean_arc, clean_sc

        if save_story_txt_btn:
            _persist_story_inputs()
            st.toast("💾 Verhaallijn opgeslagen!")
            st.rerun()

        if run_story_btn:
            clean_arc, clean_sc = _persist_story_inputs()
            with st.spinner("📖 Verhaallijn en clips analyseren..."):
                ana_conn = db.get_conn()
                try:
                    fresh_story_res = story_analyzer.analyze_scene_story(
                        ana_conn,
                        story_scene_key,
                        clean_sc if active_sc_row is not None else story_scene_text,
                        clean_arc,
                        scoped_raw,
                        force=bool(force_reanalyze),
                    )
                finally:
                    ana_conn.close()
            st.session_state.setdefault("director_story_analyses", {})[story_scene_key] = fresh_story_res
            active_story_analysis = fresh_story_res
            st.toast(
                f"✅ Verhaallijn geanalyseerd ({len(fresh_story_res.get('beats') or [])} beats, "
                f"{len(fresh_story_res.get('gaps') or [])} hiaten)."
            )
            st.rerun()

        if active_story_analysis:
            with st.expander("📋 Verhaalstappen (Beats), Mutes & Ontdekte Hiaten", expanded=True):
                beats_list = active_story_analysis.get("beats") or []
                if beats_list:
                    st.markdown("**Verhaalstappen (Beats)**")
                    for b in beats_list:
                        st.caption(
                            f"**{b.get('beat_idx')}. {b.get('title', '')}** "
                            f"(`{b.get('expected_camera', 'medium')}`) — {b.get('summary', '')}"
                        )

                scoped_by_id = {str(a.get("file_id") or ""): a for a in scoped_raw}
                hard_muted_sc_ids = {
                    str(a.get("file_id") or "")
                    for a in scoped_raw
                    if is_asset_muted(a)
                }
                ai_muted_list = [
                    m
                    for m in (active_story_analysis.get("muted") or [])
                    if str(m.get("file_id") or "") and str(m.get("file_id") or "") not in hard_muted_sc_ids
                ]
                ai_muted_ids_set = {str(m.get("file_id") or "") for m in ai_muted_list}
                if ai_muted_list:
                    st.markdown("**Gemute fragmenten (inhoud botst met scènetekst)**")
                    cur_unmuted = {x for x in story_manual_unmuted if x not in hard_muted_sc_ids}
                    for m in ai_muted_list:
                        m_fid = str(m.get("file_id") or "")
                        m_asset = scoped_by_id.get(m_fid) or {}
                        m_name = str(m_asset.get("filename") or m_fid)
                        m_dur = _format_asset_dur_label(m_asset)
                        m_reason = str(m.get("reason") or "")
                        unm_key = f"chk_unmute_{story_scene_key}_{m_fid}"
                        if unm_key not in st.session_state:
                            st.session_state[unm_key] = m_fid in cur_unmuted
                        mc_th, mc_chk = st.columns([0.9, 4.1])
                        m_thumb = _thumb_b64_for_asset(m_asset)
                        if m_thumb:
                            mc_th.image(m_thumb, use_container_width=True)
                        else:
                            mc_th.caption(m_dur)
                        unmute_on = mc_chk.checkbox(
                            f"Mute opheffen: {m_name} ({m_dur}) — {m_reason}",
                            key=unm_key,
                        )
                        if unmute_on:
                            cur_unmuted.add(m_fid)
                        else:
                            cur_unmuted.discard(m_fid)
                    st.session_state.setdefault("story_manual_unmuted_by_scene", {})[story_scene_key] = sorted(cur_unmuted)

                active_override_opts = [
                    str(a.get("file_id") or "")
                    for a in scoped_raw
                    if str(a.get("file_id") or "") not in ai_muted_ids_set
                    and str(a.get("file_id") or "") not in hard_muted_sc_ids
                ]
                if active_override_opts:
                    ms_key = f"ms_manual_mute_{story_scene_key}"
                    if ms_key not in st.session_state:
                        st.session_state[ms_key] = [fid for fid in story_manual_muted if fid in active_override_opts]
                    else:
                        st.session_state[ms_key] = [fid for fid in (st.session_state.get(ms_key) or []) if fid in active_override_opts]
                    picked_manual_muted = st.multiselect(
                        "Extra clips handmatig muten voor deze scène",
                        active_override_opts,
                        format_func=lambda fid: str((scoped_by_id.get(fid) or {}).get("filename") or fid),
                        key=ms_key,
                    )
                    st.session_state.setdefault("story_manual_muted_by_scene", {})[story_scene_key] = list(picked_manual_muted)

                gaps_list = active_story_analysis.get("gaps") or []
                if gaps_list:
                    st.markdown("**Ontdekte Hiaten (Ontbrekende shots)**")
                    for g_i, g in enumerate(gaps_list, start=1):
                        st.caption(
                            f"**Hiaat #{g_i}** (na beat {g.get('after_beat_idx', 0)} · "
                            f"~{g.get('suggested_duration_sec', 5)}s): {g.get('missing_action', '')}"
                        )
                        st.code(str(g.get("suggested_kling_prompt") or ""), language=None)
        else:
            st.caption(
                "Klik op **🔍 Analyseer Verhaallijn** om beats, mismatch-mutes en ontbrekende Kling/Flow-prompts te berekenen."
            )

    if not active_pool:
        st.warning("Geen clips beschikbaar in deze bron. Kies een andere bron of unmute clips in Scène-Studio.")
        return

    assets_by_id = {a["file_id"]: a for a in all_assets}

    def _sync_audio_range_state() -> tuple[float, float]:
        pending_range = st.session_state.pop("_pending_dir_audio_range", None)
        if pending_range is not None:
            p_s, p_e, p_scope, _ = pending_range
            p_s, p_e = resolve_audio_range(track, float(p_s), float(p_e))
            st.session_state["dir_audio_track_id"] = track_id
            st.session_state["dir_audio_start_sec"] = round(p_s, 2)
            st.session_state["dir_audio_end_sec"] = round(p_e, 2)
            st.session_state["dir_audio_start_input"] = round(p_s, 2)
            st.session_state["dir_audio_end_input"] = round(p_e, 2)
            st.session_state["dir_preview_scope"] = p_scope if p_scope in sec_names else custom_scope_label
            st.session_state["_last_dir_preview_scope"] = st.session_state["dir_preview_scope"]
            st.session_state["_dir_autoplay_audio"] = False
            st.session_state["_dir_chart_ver"] = int(st.session_state.get("_dir_chart_ver") or 0) + 1

        if (
            st.session_state.get("dir_audio_track_id") != track_id
            or float(st.session_state.get("dir_audio_end_sec") or 0.0) <= 0.0
            or float(st.session_state.get("dir_audio_end_sec") or 0.0) > track_dur + 0.05
        ):
            st.session_state["dir_audio_track_id"] = track_id
            st.session_state["dir_audio_start_sec"] = 0.0
            st.session_state["dir_audio_end_sec"] = round(track_dur, 2)
            st.session_state["dir_audio_start_input"] = 0.0
            st.session_state["dir_audio_end_input"] = round(track_dur, 2)
            st.session_state["dir_preview_scope"] = sec_names[0]
            st.session_state["_last_dir_preview_scope"] = sec_names[0]
            st.session_state["_last_chart_sel_sig"] = ""
            st.session_state["_dir_autoplay_audio"] = False
            st.session_state["_dir_chart_ver"] = int(st.session_state.get("_dir_chart_ver") or 0) + 1

        return resolve_audio_range(
            track,
            float(st.session_state.get("dir_audio_start_sec") or 0.0),
            float(st.session_state.get("dir_audio_end_sec") or track_dur),
        )

    # --- FRAGMENT 1: REGISSEUR-PARAMETERS, AUDIO-BEREIK & PRE-RENDER OVERZICHT ---
    # Isoleert sliders/toggles/audio-selectie zodat de grafiek, video en shot-list niet herladen bij elke klik.
    @_st_fragment
    def _render_director_controls_fragment() -> None:
        work_s, work_e = _sync_audio_range_state()
        work_dur = max(0.0, work_e - work_s)
        is_partial_work = (work_s > 0.05) or (work_e < track_dur - 0.05)

        # --- BLOK 3: MONTAGE-STIJL, AUDIO-BEREIK & GENEREREN ---
        with st.container(border=True):
            st.markdown(
                render_category_header(
                    "music",
                    "🌀",
                    "3. Montage-Stijl, Audio-Bereik & Genereren",
                    "Kies de montagestijl, stel Strobe/tempo en het audio-bereik in en genereer je montage voor 🎬 Render / Export.",
                ),
                unsafe_allow_html=True,
            )
            preset_keys = list(PRESETS.keys())
            cur_preset_k = str(st.session_state.get("active_preset") or "alchemist_auto")
            if cur_preset_k not in preset_keys:
                cur_preset_k = preset_keys[0]
            if st.session_state.get("dir_preset_sel") not in preset_keys:
                st.session_state["dir_preset_sel"] = cur_preset_k

            col_p, col_auto, col_abc = st.columns([2.2, 1.5, 1.3])
            sel_preset = col_p.selectbox(
                "Montage-Preset (Regisseur-Stijl)",
                preset_keys,
                key="dir_preset_sel",
                format_func=lambda k: PRESETS[k]["label"],
                help=(
                    "Kiest een compleet startprofiel voor snijtempo, beat-adherentie, kleurflow en overgangen. "
                    "Je kunt daarna elke slider hieronder vrij aanpassen zonder je bronselectie kwijt te raken."
                ),
            )
            if sel_preset != st.session_state.get("active_preset"):
                st.session_state["active_preset"] = sel_preset
                st.session_state["settings_dict"] = settings_from_preset(sel_preset).to_dict()
                _clear_director_param_widgets()

            range_badge = (
                f"🟡 **Actief werk-bereik:** `{work_s:.1f}s – {work_e:.1f}s` (duur `{work_dur:.1f}s` van `{track_dur:.1f}s` track — "
                "stille intro/outro blijft buiten de montage)"
                if is_partial_work
                else f"🟡 **Actief werk-bereik:** Volledige track (`0.0s – {track_dur:.1f}s`) — kies hieronder een sectie of sleep over de grafiek."
            )
            st.caption(f"{PRESETS[sel_preset]['description']}  \n{range_badge}")

            s_dict = dict(st.session_state["settings_dict"])
            kp = f"cfg_{sel_preset}"

            def _seed_w(w_key: str, default_val: Any, *, valid_opts: list[Any] | None = None) -> str:
                if w_key not in st.session_state or (valid_opts is not None and st.session_state.get(w_key) not in valid_opts):
                    st.session_state[w_key] = default_val
                return w_key

            # Prominent Hard Story-Lock & Strobe toggles
            hl_col1, hl_col2 = st.columns([2.3, 2.7])
            cur_hard_lock = bool(
                s_dict.get("strict_story_lock", False)
                or int(s_dict.get("story_order_lock", 55) or 0) >= 100
            )
            hard_story_on = hl_col1.toggle(
                "🔒 Hou je aan de verhaallijn 100%",
                key=_seed_w(f"{kp}_hard_story_lock", cur_hard_lock),
                help=(
                    "Vergrendelt de clipvolgorde hard op story_order (1 → 2 → 3). "
                    "De beat-sync-engine lijnt dan uitsluitend snijpunten en clipduur uit op de muziekmaat "
                    "en voegt nooit extra sfeer- of strobe-clips vóór of tussen plotscènes in."
                ),
            )
            s_dict["strict_story_lock"] = bool(hard_story_on)
            if hard_story_on:
                s_dict["story_order_lock"] = 100
                hl_col2.caption(
                    "🔒 **Harde verhaallijn-lock actief:** clipvolgorde is vergrendeld op `story_order` — "
                    "geen herordening en geen extra sfeer-/strobe-clips tussen plotscènes."
                )
            else:
                plot_cnt_pool = sum(1 for a in active_pool if a.get("is_plot_clip"))
                hl_col2.caption(
                    f"🎬 **{plot_cnt_pool} Plot-clip(s)** in actieve bron (automatisch beschermd tegen korte beat-snedes)."
                )

            # Prominent Strobe toggle (ON by default): respects selected scene AND mute filter
            st_col1, st_col2 = st.columns([2.3, 2.7])
            s_dict["enable_v3_flashes"] = st_col1.toggle(
                "⚡ Strobe-Flashes (Stills op BPM & Sfeer)",
                key=_seed_w(f"{kp}_strobe_toggle", bool(s_dict.get("enable_v3_flashes", True))),
                help=(
                    "Standaard AAN: voegt korte, BPM- en sfeer/energie-gestuurde still-cuts (0.15–0.35s) direct toe in de "
                    "hoofdtijdlijn (V1) met Ken Burns-beweging. Respecteert strikt je gekozen scène (geen stills uit andere "
                    "scènes, tenzij je die optie in Blok 1 aanzet) én sluit Scène-Studio mutes altijd uit."
                ),
            )
            if s_dict["enable_v3_flashes"]:
                if strobe_stills:
                    scope_lbl = (
                        f"scène '{target_scene_name}'"
                        if (scope_mode == "scene" and not allow_cross_scene_stills)
                        else ("Vault-selectie" if (scope_mode == "filtered" and not allow_cross_scene_stills) else "hele Vault")
                    )
                    st_col2.caption(
                        f"⚡ Strobe actief — **{len(strobe_stills)} stills** uit {scope_lbl} gekoppeld aan "
                        f"**{float(track.get('bpm') or 120.0):.1f} BPM** & energie/sfeer-curve."
                    )
                else:
                    st_col2.caption(
                        "⚠️ Strobe staat aan, maar er zijn **0 actieve stills** beschikbaar binnen deze bron — er worden geen still-flashes geplaatst."
                    )
            else:
                st_col2.caption("Strobe uitgeschakeld — er worden geen Strobe-stills toegevoegd.")

            with st.expander("🎛️ Fijnafstelling: Ritme, Stills & Restricties", expanded=True):
                st.caption("**🎵 Ritme, Tempo & Verhaalboog**")
                c1, c2, c3 = st.columns(3)
                s_dict["music_adherence"] = c1.slider(
                    "Muziek-Adherentie (%)",
                    0, 100,
                    key=_seed_w(f"{kp}_adherence", int(s_dict.get("music_adherence", 80))),
                    help=(
                        "Bepaalt hoe strak snijpunten vastklikken op beats, maten, drops en energie-omslagen. "
                        "Hoger (80–100%) = strak op de beat; lager (0–40%) = vrijer, vloeiender filmritme."
                    ),
                )
                s_dict["strobe_bpm_exploration"] = c2.slider(
                    "Strobe & BPM Exploratie (%)",
                    0, 100,
                    key=_seed_w(f"{kp}_strobe", int(s_dict.get("strobe_bpm_exploration", 35))),
                    help=(
                        "Regelt hoe intens ritmische 1/2- en 1/4-beat versnellingen en flash-dichtheid op "
                        "energiepieken worden ingezet. 0% = rustige opbouw zonder snelle bursts; 70–100% = maximale piek-dynamiek."
                    ),
                )
                if hard_story_on:
                    c3.slider(
                        "Verhaalvolgorde Vasthouden (%)",
                        0, 100,
                        value=100,
                        disabled=True,
                        key=f"{kp}_story_locked_disp",
                        help="Vergrendeld op 100% omdat 'Hou je aan de verhaallijn 100%' actief is.",
                    )
                    s_dict["story_order_lock"] = 100
                else:
                    s_dict["story_order_lock"] = c3.slider(
                        "Verhaalvolgorde Vasthouden (%)",
                        0, 100,
                        key=_seed_w(f"{kp}_story", int(s_dict.get("story_order_lock", 55))),
                        help=(
                            "100% = volgt strikt jouw scène- en clipvolgorde 1 → 2 → 3 uit de Snelle Sorteerder; "
                            "lager = laat Regisseur vrijer springen om de beste energie- en kleurmatch bij de muziek te vinden."
                        ),
                    )
                    if int(s_dict["story_order_lock"]) >= 100:
                        s_dict["strict_story_lock"] = True

                c4, c5, c6 = st.columns(3)
                s_dict["pacing_min_sec"] = c4.slider(
                    "Min. Clipduur (sec)",
                    0.15, 6.0, step=0.05,
                    key=_seed_w(f"{kp}_pmin", float(s_dict.get("pacing_min_sec", 0.25))),
                    help=(
                        "De kortst toegestane duur van een reguliere V1-clip in seconden. "
                        "Lager (0.15–0.4s) laat snelle beat-cuts toe; hoger (1.5–4.0s) houdt de montage rustig en filmisch."
                    ),
                )
                s_dict["pacing_max_sec"] = c5.slider(
                    "Max. Clipduur (sec)",
                    1.5, 18.0, step=0.5,
                    key=_seed_w(f"{kp}_pmax", float(s_dict.get("pacing_max_sec", 9.5))),
                    help=(
                        "De langst toegestane duur dat één enkele clip mag blijven staan op rustige muziekdelen. "
                        "Verlaag dit (3–6s) als je vaker wilt wisselen tijdens coupletten of intro's."
                    ),
                )
                if n_i > 0:
                    s_dict["stills_ratio_target"] = c6.slider(
                        "📷 Stills toestaan in hoofdspoor (%)",
                        0, 100,
                        key=_seed_w(f"{kp}_stills", int(s_dict.get("stills_ratio_target", 0))),
                        help=(
                            "Bepaalt het aandeel foto-stills uit de gekozen bron in reguliere (langere) V1-slots. "
                            "0% = reguliere slots gebruiken alleen video's (bij Strobe AAN komen alle stills wel als korte "
                            "0.15–0.35s Strobe-cuts in V1); 100% = stills wegen ook in lange slots even zwaar mee als video's."
                        ),
                    )
                else:
                    s_dict["stills_ratio_target"] = 0
                    c6.caption("📷 Alleen video's in deze bron (0 eigen stills voor V1)")

                st.caption("**🎨 Stills-Beweging, Overgangen & Kleurregie**")
                c7, c8, c9 = st.columns(3)
                if n_i > 0 and (int(s_dict.get("stills_ratio_target", 0)) > 0 or bool(s_dict.get("enable_v3_flashes", True))):
                    s_dict["still_subtlety"] = c7.slider(
                        "📷 Still-Beweging Kracht (alleen stills)",
                        0.5, 1.5, step=0.05,
                        key=_seed_w(f"{kp}_subtle", float(s_dict.get("still_subtlety", 1.0))),
                        help=(
                            "Schaalt de intensiteit van de Ken Burns / camera-beweging op foto-stills in V1. "
                            "0.5 = heel subtiele ademende beweging; 1.0 = standaard cinematisch; 1.5 = sterkere zoom/pan. "
                            "Videoclips blijven altijd origineel."
                        ),
                    )
                else:
                    s_dict["still_subtlety"] = float(s_dict.get("still_subtlety", 1.0))
                    c7.caption("🎞️ Video's blijven origineel (Ken Burns geldt alleen voor stills op V1).")
                s_dict["cross_dissolve_calm"] = c8.slider(
                    "Cross-Dissolves op Rustige Delen (%)",
                    0, 100,
                    key=_seed_w(f"{kp}_dissolve", int(s_dict.get("cross_dissolve_calm", 40))),
                    help=(
                        "Kans en duur van zachte overvloeiers (cross-dissolves) tussen langere clips op rustige passages. "
                        "0% = uitsluitend harde cuts; ≥50% = vloeiende overgangen in intro's, bridges en rustige delen."
                    ),
                )
                color_modes = ["smooth", "drop_contrast", "psychedelic_contrast", "neutral"]
                cur_cm = str(s_dict.get("color_flow_mode") or "smooth")
                s_dict["color_flow_mode"] = c9.selectbox(
                    "Kleur- & Lichtregie",
                    color_modes,
                    key=_seed_w(f"{kp}_cflow", cur_cm if cur_cm in color_modes else "smooth", valid_opts=color_modes),
                    format_func=lambda m: {
                        "smooth": "Vloeiende Kleurboog",
                        "drop_contrast": "Donker Couplet → Knallende Drop",
                        "psychedelic_contrast": "Psychedelisch Kleurcontrast",
                        "neutral": "Neutraal",
                    }[m],
                    help=(
                        "Stuurt hoe opeenvolgende clips op kleur en helderheid worden gekozen: vloeiende overgangen "
                        "(Vloeiende Kleurboog), contrast-explosies op drops, maximaal psychedelisch kleurcontrast of neutraal."
                    ),
                )

                st.caption("**🎬 Filmregie & Technische Bewaking**")
                t1, t2, t3, t4, t5 = st.columns(5)
                s_dict["build_up_riser"] = t1.checkbox(
                    "Build-Up Riser",
                    key=_seed_w(f"{kp}_riser", bool(s_dict.get("build_up_riser", True))),
                    help="Versnelt het kniptempo geleidelijk tijdens build-up secties zodat de spanning oploopt richting de drop.",
                )
                s_dict["camera_grammar"] = t2.checkbox(
                    "Camera-Flow",
                    key=_seed_w(f"{kp}_cam", bool(s_dict.get("camera_grammar", True))),
                    help="Voorkomt schokkende tegenovergestelde camerabewegingen (bijv. pan-links direct gevolgd door pan-rechts) en kiest close-ups op pieken.",
                )
                s_dict["allow_subtle_retime"] = t3.checkbox(
                    "Subtle Retime",
                    key=_seed_w(f"{kp}_retime", bool(s_dict.get("allow_subtle_retime", True))),
                    help="Laat een clip heel licht vertragen (tot ~0.72x) als hij net iets korter is dan het muzikale slot, voor vloeiende dekking zonder gaten.",
                )
                s_dict["enable_v2_runner_ups"] = t4.checkbox(
                    "V2 Runner-Ups",
                    key=_seed_w(f"{kp}_v2", bool(s_dict.get("enable_v2_runner_ups", True))),
                    help="Plaatst voor elk slot het op-één-na beste alternatief op spoor V2 (in DaVinci Resolve en in de Shot-List Inspector om met 1 klik te wisselen).",
                )
                s_dict["unique_clips_only"] = t5.checkbox(
                    "Unieke Clips",
                    key=_seed_w(f"{kp}_uniq", bool(s_dict.get("unique_clips_only", False))),
                    help="Probeert elke clip maximaal één keer te gebruiken in de hele montage. Ook uitgeschakeld worden nu eerst alle beschikbare clips en stills eerlijk 1× ingezet.",
                )

                a1, a2, a3, a4 = st.columns(4)
                s_dict["artifact_guard_sec"] = a1.slider(
                    "AI Artifact Guard (s)",
                    0.0, 1.0, step=0.05,
                    key=_seed_w(f"{kp}_guard", float(s_dict.get("artifact_guard_sec", 0.35))),
                    help="Snijdt de eerste en laatste fractie van AI-videoclips weg om morphing- of start/eind-artefacten buiten beeld te houden.",
                )
                s_dict["beat_anticipation_ms"] = a2.slider(
                    "Beat Anticipation (ms)",
                    -80, 0, step=5,
                    key=_seed_w(f"{kp}_anti", int(s_dict.get("beat_anticipation_ms", -33))),
                    help="Verschuift snijpunten enkele milliseconden vóór de exacte beat (meestal -33 ms / ~1 frame), zodat cuts voor het oog strakker op de kick landen.",
                )
                s_dict["repetition_cooldown"] = a3.slider(
                    "Anti-Herhaling (clips)",
                    1, 15,
                    key=_seed_w(f"{kp}_cool", int(s_dict.get("repetition_cooldown", 4))),
                    help="Minimum aantal andere clips dat ertussen moet zitten voordat dezelfde videoclip of still opnieuw gekozen mag worden.",
                )
                s_dict["seed"] = a4.number_input(
                    "Creatieve Seed",
                    1, 99999,
                    key=_seed_w(f"{kp}_seed", int(s_dict.get("seed", 42))),
                    help="Vaste willekeurs-seed voor reproduceerbare montages. Verander dit getal om met exact dezelfde instellingen een frisse nieuwe variatie te genereren.",
                )
                s_dict["plot_clip_min_sec"] = st.slider(
                    "🎬 Minimale duur voor Plot-clips (sec)",
                    2.0,
                    12.0,
                    step=0.5,
                    key=_seed_w(f"{kp}_plot_min_sec", float(s_dict.get("plot_clip_min_sec", 4.0))),
                    help=(
                        "Clips die in Storyboard of Scène-Studio als 'Plot-clip' zijn aangevinkt worden door de beat-matcher "
                        "nooit korter geknipt dan deze minimale duur (uitgelijnd op de muziekmaat, max. de eigen clipduur)."
                    ),
                )

            st.session_state["settings_dict"] = s_dict
            settings = EditSettings.from_dict(s_dict)

            d_stat, d_btn = st.columns([3.0, 1.3])
            if has_unsaved_settings():
                d_stat.caption("● Niet-opgeslagen regisseur-instellingen — druk rechts of in de zijbalk op 💾 Opslaan.")
            else:
                saved_at = st.session_state.get("last_saved_at") or "—"
                d_stat.caption(f"✅ Regisseur-instellingen veilig opgeslagen ({saved_at})")
            if d_btn.button(
                "💾 Regisseur-Instellingen Opslaan",
                key="btn_save_director_cfg",
                use_container_width=True,
                help="Bewaart je huidige preset, Strobe-keuze en alle fijnafstellingen blijvend in studio_settings.json zodat ze bij herstart bewaard blijven.",
            ):
                save_conn = db.get_conn()
                try:
                    ts = persist_now(save_conn)
                finally:
                    save_conn.close()
                st.toast(f"Instellingen opgeslagen ({ts})!")
                st.rerun()

            run_auto = col_auto.button(
                "✨ Automate Everything (Bereken Montage)",
                key="dir_run_auto_btn",
                type="primary",
                use_container_width=True,
                help=(
                    "Analyseert eventuele nieuwe clips en berekent direct Take A voor het actieve gouden audio-bereik. "
                    "De montage staat daarna klaar in 🎬 Render / Export."
                ),
            )
            run_abc = col_abc.button(
                "🎲 Genereer A / B / C Takes",
                key="dir_run_abc_btn",
                use_container_width=True,
                help=(
                    "Berekent drie verschillende regisseur-varianten voor het actieve gouden audio-bereik: Take A (jouw huidige instellingen), "
                    "Take B (alternatief ritme & hogere beat-exploratie) en Take C (sterker kleur- en verhaalcontrast)."
                ),
            )

        frag_pool_choice = str(st.session_state.get("director_active_pool_choice") or pool_choice)
        frag_scene_name = str(st.session_state.get("director_active_scene_name") or target_scene_name)
        frag_excl_muted = bool(st.session_state.get("director_exclude_muted", excl_muted))
        frag_allow_cross = bool(st.session_state.get("director_allow_cross_scene_stills", allow_cross_scene_stills))

        if run_auto:
            with st.status(f"🌀 Tijdlijn opnieuw berekenen voor {frag_pool_choice}...", expanded=True) as calc_status:
                calc_conn = db.get_conn()
                try:
                    (
                        _,
                        _,
                        _,
                        run_story_analysis,
                        run_story_unmuted,
                        run_story_muted,
                        run_allow_muted_flashes,
                        run_include_gaps,
                    ) = _get_active_story_state(calc_conn, st.session_state, frag_pool_choice, frag_scene_name, scene_list)
                    tl_a, _, _, _, _ = build_fresh_director_timeline(
                        calc_conn,
                        frag_pool_choice,
                        track,
                        settings,
                        exclude_muted=frag_excl_muted,
                        allow_cross_scene_stills=frag_allow_cross,
                        audio_start_sec=work_s,
                        audio_end_sec=work_e,
                        filtered_ids=filtered_ids,
                        locked_slots=st.session_state["locked_slots"],
                        analyze_missing=True,
                        story_analysis=run_story_analysis,
                        manual_unmuted_ids=run_story_unmuted,
                        manual_muted_ids=run_story_muted,
                        allow_muted_as_flashes=run_allow_muted_flashes,
                        include_story_gaps=run_include_gaps,
                    )
                finally:
                    calc_conn.close()
                st.session_state["takes"] = {"A": tl_a}
                st.session_state["active_take_key"] = "A"
                st.session_state["timeline_state"] = tl_a.get("timeline_state")
                st.session_state["dir_shotlist_page"] = 0
                calc_status.update(
                    label=f"✅ Take A berekend ({tl_a['summary']['total_cuts']} cuts • {tl_a['summary']['unique_assets_used']} unieke clips/stills)!",
                    state="complete",
                )
            _rerun_app()
        elif run_abc:
            with st.status(f"🎲 A / B / C Takes berekenen voor {frag_pool_choice}...", expanded=True) as abc_status:
                abc_conn = db.get_conn()
                try:
                    fresh_all = db.fetch_assets(abc_conn)
                    fresh_scenes = db.list_scenes(abc_conn)
                    fresh_scoped, fresh_mode, fresh_scene_name = resolve_director_scope(
                        fresh_all, fresh_scenes, frag_pool_choice, filtered_ids=filtered_ids
                    )
                    (
                        _,
                        _,
                        _,
                        abc_story_analysis,
                        abc_story_unmuted,
                        abc_story_muted,
                        abc_allow_muted_flashes,
                        abc_include_gaps,
                    ) = _get_active_story_state(abc_conn, st.session_state, frag_pool_choice, fresh_scene_name, fresh_scenes)
                    fresh_pools = select_director_pools(
                        scoped_assets=fresh_scoped,
                        all_assets=fresh_all,
                        scope_mode=fresh_mode,
                        exclude_muted=frag_excl_muted,
                        allow_cross_scene_stills=frag_allow_cross,
                        target_scene_name=fresh_scene_name,
                        story_analysis=abc_story_analysis,
                        manual_unmuted_ids=abc_story_unmuted,
                        manual_muted_ids=abc_story_muted,
                        allow_muted_as_flashes=abc_allow_muted_flashes,
                    )
                    if any(not a.get("analyzed_at") for a in fresh_pools["active_pool"]):
                        ensure_pool_analyzed(abc_conn, fresh_pools["active_pool"])
                        fresh_all = db.fetch_assets(abc_conn)
                        fresh_scoped, fresh_mode, fresh_scene_name = resolve_director_scope(
                            fresh_all, fresh_scenes, frag_pool_choice, filtered_ids=filtered_ids
                        )
                        fresh_pools = select_director_pools(
                            scoped_assets=fresh_scoped,
                            all_assets=fresh_all,
                            scope_mode=fresh_mode,
                            exclude_muted=frag_excl_muted,
                            allow_cross_scene_stills=frag_allow_cross,
                            target_scene_name=fresh_scene_name,
                            story_analysis=abc_story_analysis,
                            manual_unmuted_ids=abc_story_unmuted,
                            manual_muted_ids=abc_story_muted,
                            allow_muted_as_flashes=abc_allow_muted_flashes,
                        )
                finally:
                    abc_conn.close()
                takes_new = generate_abc_takes(
                    [*fresh_pools["active_pool"], *fresh_pools.get("muted_flash_candidates", [])],
                    track,
                    settings,
                    locked_slots=st.session_state["locked_slots"],
                    project_stills=fresh_pools["strobe_stills"],
                    exclude_muted=frag_excl_muted,
                    audio_start_sec=work_s,
                    audio_end_sec=work_e,
                    story_analysis=abc_story_analysis,
                    manual_unmuted_ids=abc_story_unmuted,
                    manual_muted_ids=abc_story_muted,
                    allow_muted_as_flashes=abc_allow_muted_flashes,
                    include_story_gaps=abc_include_gaps,
                )
                fresh_assets_by_id = {a["file_id"]: a for a in fresh_all}
                abc_cfg_sig = compute_director_config_signature(
                    track_id=str(track.get("track_id") or ""),
                    audio_start_sec=work_s,
                    audio_end_sec=work_e,
                    settings=settings,
                    pool_choice=frag_pool_choice,
                    exclude_muted=frag_excl_muted,
                    allow_cross_scene_stills=frag_allow_cross,
                    filtered_ids=filtered_ids if fresh_mode == "filtered" else None,
                    story_hash=str((abc_story_analysis or {}).get("content_hash") or ""),
                    manual_unmuted_ids=abc_story_unmuted,
                    manual_muted_ids=abc_story_muted,
                    allow_muted_as_flashes=abc_allow_muted_flashes,
                    include_story_gaps=abc_include_gaps,
                )
                for tk_tl in takes_new.values():
                    tk_tl["scene_name"] = fresh_scene_name
                    tk_tl["pool_choice"] = frag_pool_choice
                    tk_tl["exclude_muted"] = bool(frag_excl_muted)
                    tk_tl["allow_cross_scene_stills"] = bool(frag_allow_cross)
                    tk_tl["director_config_sig"] = abc_cfg_sig
                    if fresh_mode == "scene" and fresh_scene_name:
                        validate_timeline_scene_membership(
                            tk_tl,
                            fresh_assets_by_id,
                            fresh_scene_name,
                            allow_cross_scene_stills=frag_allow_cross,
                        )
                st.session_state["takes"] = takes_new
                st.session_state["active_take_key"] = "A"
                st.session_state["timeline_state"] = takes_new["A"].get("timeline_state")
                st.session_state["dir_shotlist_page"] = 0
                abc_status.update(label="✅ Take A, B en C berekend!", state="complete")
            _rerun_app()

        # --- AUDIO-BEREIKSELECTIE (handmatig afspelen, geen spontane autoplay) ---
        with st.container(border=True):
            st.markdown("**🎧 Audio-Bereik Selectie**")
            if st.session_state.get("dir_preview_scope") not in sec_names:
                st.session_state["dir_preview_scope"] = sec_names[0]

            ar1, ar2, ar3, ar4 = st.columns([2.2, 1.0, 1.0, 0.9])
            chosen_scope = ar1.selectbox(
                "Audio-Bereik (Actief Fragment)",
                sec_names,
                key="dir_preview_scope",
                help="Kies de volledige track of een muzieksectie. Dit bereik wordt gebruikt voor de montage.",
            )

            last_scope = str(st.session_state.get("_last_dir_preview_scope") or "")
            if chosen_scope != last_scope:
                st.session_state["_last_dir_preview_scope"] = chosen_scope
                if chosen_scope in scope_bounds:
                    ns, ne = scope_bounds[chosen_scope]
                    st.session_state["_last_chart_sel_sig"] = ""
                    st.session_state["_pending_dir_audio_range"] = (ns, ne, chosen_scope, False)
                    st.rerun()

            max_start_val = round(max(0.0, track_dur - 0.5), 2)
            cur_start_in = round(max(0.0, min(max_start_val, float(st.session_state.get("dir_audio_start_input", work_s)))), 2)
            st.session_state["dir_audio_start_input"] = cur_start_in
            in_start = ar2.number_input(
                "Start (sec)",
                min_value=0.0,
                max_value=round(max(0.5, track_dur - 0.5), 2),
                step=0.5,
                key="dir_audio_start_input",
                help="Exact begintijdstip (in seconden) van het actieve audio-bereik.",
            )
            min_end_val = round(min(track_dur, float(in_start) + 0.5), 2)
            cur_end_in = round(max(min_end_val, min(track_dur, float(st.session_state.get("dir_audio_end_input", work_e)))), 2)
            st.session_state["dir_audio_end_input"] = cur_end_in
            in_end = ar3.number_input(
                "Eind (sec)",
                min_value=min_end_val,
                max_value=round(track_dur, 2),
                step=0.5,
                key="dir_audio_end_input",
                help="Exact eindtijdstip (in seconden) van het actieve audio-bereik.",
            )
            if abs(float(in_start) - work_s) > 0.02 or abs(float(in_end) - work_e) > 0.02:
                st.session_state["_pending_dir_audio_range"] = (float(in_start), float(in_end), custom_scope_label, False)
                st.rerun()

            if ar4.button(
                "↺ Volledig",
                key="btn_reset_audio_range",
                use_container_width=True,
                help="Herstelt het audio-bereik terug naar de volledige lengte van de muziektrack (0.0s tot einde).",
            ):
                st.session_state["_last_chart_sel_sig"] = ""
                st.session_state["_pending_dir_audio_range"] = (0.0, round(track_dur, 2), sec_names[0], False)
                st.rerun()

            audio_abs = Path(track["abs_path"]) if track.get("abs_path") else None
            st.session_state["_dir_autoplay_audio"] = False
            if audio_abs and audio_abs.exists():
                audio_start = max(0, int(round(work_s)))
                audio_end = max(audio_start + 1, int(math.ceil(work_e))) if is_partial_work else None
                st.caption(
                    f"🎧 Actief audio-fragment: **{chosen_scope}** · `{work_s:.1f}s – {work_e:.1f}s` "
                    f"(duur `{work_dur:.1f}s` · `{float(track.get('bpm') or 120.0):.1f} BPM`)"
                )
                _render_synced_audio_player(
                    audio_abs,
                    audio_start=audio_start,
                    audio_end=audio_end,
                    autoplay=False,
                    track_id=track_id,
                )

    _render_director_controls_fragment()

    # Sync latest audio range & settings after controls fragment
    work_s, work_e = resolve_audio_range(
        track,
        float(st.session_state.get("dir_audio_start_sec") or 0.0),
        float(st.session_state.get("dir_audio_end_sec") or track_dur),
    )
    s_dict = dict(st.session_state.get("settings_dict") or settings_from_preset("alchemist_auto").to_dict())
    settings = EditSettings.from_dict(s_dict)

    (
        _,
        _,
        _,
        live_story_analysis,
        live_story_unmuted,
        live_story_muted,
        live_allow_muted_flashes,
        live_include_gaps,
    ) = _get_active_story_state(conn, st.session_state, pool_choice, target_scene_name, scene_list)
    live_cfg_sig = compute_director_config_signature(
        track_id=track_id,
        audio_start_sec=work_s,
        audio_end_sec=work_e,
        settings=settings,
        pool_choice=pool_choice,
        exclude_muted=excl_muted,
        allow_cross_scene_stills=allow_cross_scene_stills,
        filtered_ids=filtered_ids if scope_mode == "filtered" else None,
        story_hash=str((live_story_analysis or {}).get("content_hash") or ""),
        manual_unmuted_ids=live_story_unmuted,
        manual_muted_ids=live_story_muted,
        allow_muted_as_flashes=live_allow_muted_flashes,
        include_story_gaps=live_include_gaps,
    )
    st.session_state["director_live_config_sig"] = live_cfg_sig

    takes = st.session_state.get("takes") or {}

    def _save_current_edit_project(
        project_name_val: str,
        tl_val: dict[str, Any] | None,
        takes_val: dict[str, Any],
        settings_val: EditSettings,
        settings_dict_val: dict[str, Any],
    ) -> tuple[str, str]:
        clean_name = str(project_name_val or "AI_Music_Video_01").strip() or "AI_Music_Video_01"
        pid = str(safe_slug(clean_name) or "ai_music_video_01")
        track_id_val = str((track or {}).get("track_id") or "") if isinstance(track, dict) else ""
        fps_val = float(getattr(settings_val, "fps", 24.0) or 24.0)
        safe_settings = dict(settings_dict_val) if isinstance(settings_dict_val, dict) else {}
        safe_settings["_director_meta"] = {
            "active_preset": str(st.session_state.get("active_preset") or "alchemist_auto"),
            "pool_choice": str(pool_choice or "Volledige Vault"),
            "allow_cross_scene_stills": bool(allow_cross_scene_stills),
            "audio_start_sec": float(work_s),
            "audio_end_sec": float(work_e),
            "story_manual_unmuted_by_scene": dict(st.session_state.get("story_manual_unmuted_by_scene") or {}),
            "story_manual_muted_by_scene": dict(st.session_state.get("story_manual_muted_by_scene") or {}),
        }
        safe_tl = dict(tl_val) if isinstance(tl_val, dict) else {}
        safe_takes = dict(takes_val) if isinstance(takes_val, dict) else {}
        db.save_edit_project(
            conn,
            {
                "project_id": pid,
                "name": clean_name,
                "track_id": track_id_val,
                "fps": fps_val,
                "settings": safe_settings,
                "timeline": safe_tl,
                "takes": safe_takes,
            },
        )
        persist_now(conn)
        return pid, clean_name

    if save_top_clicked:
        active_tk_for_save = st.session_state.get("active_take_key", "A")
        tl_for_save = takes.get(active_tk_for_save) if isinstance(takes, dict) else None
        if tl_for_save is None and isinstance(takes, dict) and takes:
            tl_for_save = next(iter(takes.values()))
        saved_pid, saved_name = _save_current_edit_project(
            proj_name_top or st.session_state.get("project_name", "AI_Music_Video_01"),
            tl_for_save,
            takes,
            settings,
            s_dict,
        )
        st.session_state["project_name"] = saved_name
        st.session_state["_pending_dir_preset_pid"] = saved_pid
        st.toast(f"💾 Regieproject '{saved_name}' opgeslagen!")
        _rerun_app()

    # --- COMPACTE MONTAGE-STATUS & VERWIJZING NAAR RENDER / EXPORT ---
    timeline: dict[str, Any] | None = None
    active_key = "A"
    with st.container(border=True):
        if takes:
            take_keys = list(takes.keys())
            if len(take_keys) > 1:
                if st.session_state.get("dir_active_take_radio") not in take_keys:
                    cur_ak_seed = st.session_state.get("active_take_key", take_keys[0])
                    st.session_state["dir_active_take_radio"] = cur_ak_seed if cur_ak_seed in take_keys else take_keys[0]
                chosen_take = st.radio(
                    "Kies Regisseur-Take",
                    take_keys,
                    key="dir_active_take_radio",
                    horizontal=True,
                    format_func=lambda k: f"Take {k} ({takes[k]['summary']['total_cuts']} cuts • gem. {takes[k]['summary']['avg_cut_sec']}s)",
                    help="Schakel tussen Take A, Take B en Take C.",
                )
                if chosen_take != st.session_state.get("active_take_key"):
                    st.session_state["active_take_key"] = chosen_take
                    st.session_state["dir_shotlist_page"] = 0
                    _rerun_app()
            active_key = st.session_state.get("active_take_key", take_keys[0])
            if active_key not in takes:
                active_key = take_keys[0]
            timeline = takes[active_key]

            n_clips_slots = len(timeline.get("slots") or [])
            unique_cnt = _count_unique_timeline_clips(timeline)
            tl_dur_sec = float(
                timeline.get("duration_sec")
                or sum(float(s.get("duration_sec") or 0.0) for s in (timeline.get("slots") or []))
            )
            st_c_ok, st_c_go = st.columns([3.0, 1.3])
            st_c_ok.success(
                f"✅ Montage (**Take {active_key}**) staat klaar in **🎬 Render / Export** — "
                f"**{n_clips_slots} clips** ({unique_cnt} uniek) • Totale duur: **{tl_dur_sec:.1f}s**."
            )
            if st_c_go.button("🎬 Open Render / Export →", key="dir_goto_export_btn", type="primary", use_container_width=True):
                st.session_state["active_page"] = "export"
                _rerun_app()

            stored_sig = str(timeline.get("director_config_sig") or "").strip()
            if stored_sig and stored_sig != live_cfg_sig:
                st.warning(
                    "⚠️ Bronselectie, verhaallijn, montage-instellingen of audio-bereik zijn aangepast na de laatste Take. "
                    "Klik op **✨ Automate Everything (Bereken Montage)** om de montage te verversen."
                )
        else:
            st.info(
                "Kies je bron, verhaallijn en stijl en klik op **✨ Automate Everything (Bereken Montage)** "
                "om de montage klaar te zetten in **🎬 Render / Export**."
            )

    # --- FRAGMENT 2: GEPAGINEERDE SHOT-LIST INSPECTOR (25 slots/pagina) ---
    @_st_fragment
    def _render_shotlist_inspector_fragment() -> None:
        cur_takes = st.session_state.get("takes") or {}
        cur_ak = st.session_state.get("active_take_key", active_key)
        cur_tl = cur_takes.get(cur_ak) or timeline
        if not cur_tl:
            return
        all_slots = cur_tl.get("slots") or []
        with st.expander("🎞️ Shot-List Inspector — Wissel Clips, Pas Still-Beweging aan of Lock Slots", expanded=False):
            st.caption(
                "📊 "
                + format_shotlist_diversity_line(
                    cur_tl,
                    pool_videos=n_v,
                    pool_stills=max(n_i, len(strobe_stills)),
                    muted_skipped=muted_skipped,
                )
            )
            cur_page = int(st.session_state.get("dir_shotlist_page") or 0)
            page_slots, cur_page, total_pages, start_offset = paginate_slots(
                all_slots, page_idx=cur_page, page_size=SHOTLIST_PAGE_SIZE
            )
            st.session_state["dir_shotlist_page"] = cur_page

            if total_pages > 1:
                pg1, pg2, pg3 = st.columns([1.0, 2.4, 1.0])
                if pg1.button(
                    "◀ Vorige",
                    key=f"sl_prev_{cur_ak}",
                    disabled=(cur_page <= 0),
                    use_container_width=True,
                    help="Ga naar de vorige pagina van 25 slots in de Shot-List Inspector.",
                ):
                    st.session_state["dir_shotlist_page"] = max(0, cur_page - 1)
                    st.rerun()

                page_labels = [
                    f"Pagina {p + 1} / {total_pages} (slots #{p * SHOTLIST_PAGE_SIZE + 1}–#{min(len(all_slots), (p + 1) * SHOTLIST_PAGE_SIZE)})"
                    for p in range(total_pages)
                ]
                page_opts = list(range(total_pages))
                page_sel_key = f"sl_page_sel_{cur_ak}"
                if st.session_state.get(page_sel_key) not in page_opts:
                    st.session_state[page_sel_key] = cur_page
                chosen_page = pg2.selectbox(
                    "Shot-List Pagina",
                    page_opts,
                    format_func=lambda p: page_labels[p],
                    key=page_sel_key,
                    label_visibility="collapsed",
                    help="Blader in compacte pagina's van 25 slots door de tijdlijn zodat de browser altijd vlot blijft.",
                )
                if int(chosen_page) != cur_page:
                    st.session_state["dir_shotlist_page"] = int(chosen_page)
                    st.rerun()

                if pg3.button(
                    "Volgende ▶",
                    key=f"sl_next_{cur_ak}",
                    disabled=(cur_page >= total_pages - 1),
                    use_container_width=True,
                    help="Ga naar de volgende pagina van 25 slots in de Shot-List Inspector.",
                ):
                    st.session_state["dir_shotlist_page"] = min(total_pages - 1, cur_page + 1)
                    st.rerun()

            asset_id_list = [a["file_id"] for a in all_assets]
            asset_label_map = {a["file_id"]: f"{a['filename']} ({'Still' if a['media_type']=='image' else 'Video'})" for a in all_assets}
            for s in page_slots:
                idx = s["slot_idx"]
                if s.get("is_gap_placeholder"):
                    with st.container(border=True):
                        gc1, gc2 = st.columns([1.2, 5.2])
                        gc1.markdown(
                            f"**#{idx+1}** `{s['start_sec']:.2f}–{s['end_sec']:.2f}s`  \n"
                            "<span style='font-size:0.76rem;color:#fbbf24;font-weight:700;'>🎞️ ONTBREKEND SHOT</span>",
                            unsafe_allow_html=True,
                        )
                        gc2.markdown(f"**{s.get('gap_action') or 'Ontbrekend shot'}**")
                        if s.get("gap_prompt"):
                            gc2.caption(f"Kling/Flow prompt: {s.get('gap_prompt')}")
                    continue
                is_still_slot = str(s.get("v1_media_type") or "").strip().lower() in ("image", "still", "photo")
                is_strobe_still = is_still_slot and bool(s.get("is_strobe_still") or s.get("is_strobe_burst"))
                is_plot_slot = bool(s.get("is_plot_clip") or s.get("v1_is_plot_clip"))
                strobe_tag = (
                    " <span style='color:#f472b6;font-weight:600;'>(Still • Strobe)</span>"
                    if is_strobe_still
                    else (" <span style='color:#22d3ee;font-weight:600;'>(Still)</span>" if is_still_slot else "")
                )
                plot_tag = " <span style='color:#fbbf24;font-weight:700;'>🎬 PLOT</span>" if is_plot_slot else ""
                with st.container(border=True):
                    sc_th, sc1, sc2, sc3, sc4, sc5 = st.columns([0.9, 1.15, 2.05, 1.65, 1.1, 0.9])
                    cur_fid = s["v1_file_id"]
                    cur_asset = assets_by_id.get(cur_fid)
                    cur_thumb = _thumb_b64_for_asset(cur_asset)
                    if cur_thumb:
                        sc_th.image(cur_thumb, use_container_width=True)
                    else:
                        sc_th.caption("📷 Still" if is_still_slot else "🎬 Video")

                    sc1.markdown(
                        f"**#{idx+1}** `{s['start_sec']:.2f}–{s['end_sec']:.2f}s`{strobe_tag}{plot_tag}  \n"
                        f"<span style='font-size:0.76rem;color:#d4cef2;'>{s['section_name']} • E:{s['energy']}</span>",
                        unsafe_allow_html=True,
                    )

                    pick_key = f"slot_pick_{cur_ak}_{idx}"
                    if asset_id_list and st.session_state.get(pick_key) not in asset_id_list:
                        st.session_state[pick_key] = cur_fid if cur_fid in asset_id_list else asset_id_list[0]

                    cur_fname = str((cur_asset or {}).get("filename") or s.get("v1_filename") or cur_fid)
                    cur_dur_lbl = _format_asset_dur_label(cur_asset)
                    sc2.markdown(
                        f"**{cur_fname}**  \n"
                        f"<span style='font-size:0.75rem;color:#a5f3fc;'>{cur_dur_lbl}</span>",
                        unsafe_allow_html=True,
                    )

                    # Visual thumbnail picker in st.popover (fallback to st.expander on older Streamlit)
                    popover_fn = getattr(sc2, "popover", None)
                    picker_ctx = (
                        popover_fn("🖼️ Vervang clip (op beeld)...", use_container_width=True)
                        if callable(popover_fn)
                        else sc2.expander("🖼️ Vervang clip (op beeld)...", expanded=False)
                    )
                    with picker_ctx:
                        pf1, pf2 = st.columns([1.8, 1.2])
                        pick_q = pf1.text_input(
                            "Zoek clip",
                            value="",
                            placeholder="Filter op naam, scène of tag...",
                            key=f"pick_q_{cur_ak}_{idx}",
                            label_visibility="collapsed",
                        ).strip().lower()
                        only_sc_default = bool(target_scene_name)
                        only_cur_sc = pf2.checkbox(
                            f"Alleen '{target_scene_name}'" if target_scene_name else "Alleen actieve bron",
                            value=only_sc_default,
                            key=f"pick_sc_only_{cur_ak}_{idx}",
                            disabled=not bool(target_scene_name),
                        )
                        cand_assets = [
                            a for a in all_assets
                            if (not only_cur_sc or not target_scene_name or str(a.get("scene_label") or "").strip() == target_scene_name)
                            and (
                                not pick_q
                                or pick_q in f"{a.get('filename', '')} {a.get('scene_label', '')} {a.get('tags', '')} {a.get('prompt', '')}".lower()
                            )
                        ]
                        if not cand_assets:
                            st.caption("Geen clips gevonden voor deze filter.")
                        else:
                            max_show_cards = 36
                            if len(cand_assets) > max_show_cards:
                                st.caption(f"Toont eerste {max_show_cards} van {len(cand_assets)} clips — typ hierboven om te filteren.")
                            grid_cols = st.columns(3)
                            for c_i, cand in enumerate(cand_assets[:max_show_cards]):
                                c_fid = str(cand["file_id"])
                                is_selected_cand = (c_fid == cur_fid)
                                with grid_cols[c_i % 3]:
                                    with st.container(border=True):
                                        c_thumb = _thumb_b64_for_asset(cand)
                                        if c_thumb:
                                            st.image(c_thumb, use_container_width=True)
                                        else:
                                            st.caption(_format_asset_dur_label(cand))
                                        c_nm = str(cand.get("filename") or c_fid)
                                        short_nm = (c_nm[:22] + "…") if len(c_nm) > 23 else c_nm
                                        st.caption(f"**{short_nm}**  \n{_format_asset_dur_label(cand)}")
                                        if st.button(
                                            "✓ Gekozen" if is_selected_cand else "Kies",
                                            key=f"pick_btn_{cur_ak}_{idx}_{c_fid}",
                                            type="primary" if is_selected_cand else "secondary",
                                            disabled=is_selected_cand,
                                            use_container_width=True,
                                        ):
                                            updated = override_slot_clip(cur_tl, idx, cand)
                                            st.session_state["takes"][cur_ak] = updated
                                            st.session_state["locked_slots"][idx] = updated["slots"][idx]
                                            st.session_state[pick_key] = c_fid
                                            _rerun_app()

                    if is_still_slot:
                        pkeys = list(STILL_MOTION_PROFILES.keys())
                        cur_mp = s.get("v1_still_motion") if s.get("v1_still_motion") in pkeys else "drift_push_in"
                        still_mot_key = f"slot_still_{cur_ak}_{idx}"
                        if st.session_state.get(still_mot_key) not in pkeys:
                            st.session_state[still_mot_key] = cur_mp
                        new_mp = sc3.selectbox(
                            "Still Motion",
                            pkeys,
                            format_func=lambda k: STILL_MOTION_PROFILES[k]["label"],
                            key=still_mot_key,
                            label_visibility="collapsed",
                            help="Kies het specifieke Ken Burns / camerabewegingsprofiel voor deze still.",
                        )
                        if new_mp != cur_mp:
                            cur_tl["slots"][idx]["v1_still_motion"] = new_mp
                            cur_tl["slots"][idx]["locked"] = True
                            st.session_state["locked_slots"][idx] = cur_tl["slots"][idx]
                            _rerun_app()
                    else:
                        v1_in_val = float(s.get("v1_in_sec") or 0.0)
                        v1_out_val = float(s.get("v1_out_sec") or (v1_in_val + float(s.get("duration_sec") or 0.0)))
                        src_dur_val = float(s.get("v1_source_duration") or s.get("source_duration") or 0.0)
                        dur_info = f" / {src_dur_val:.1f}s bron" if src_dur_val > 0 else ""
                        sc3.caption(f"In–Out: {v1_in_val:.2f}–{v1_out_val:.2f}s{dur_info} • {s.get('v1_speed',1.0):.2f}x")

                    if s.get("v2_filename"):
                        if sc4.button(
                            f"⇄ Swap V2 ({s['v2_filename'][:14]})",
                            key=f"swap_{cur_ak}_{idx}",
                            use_container_width=True,
                            help="Wisselt de V1-clip om met het V2 runner-up alternatief en lockt dit slot.",
                        ):
                            updated = swap_slot_with_v2(cur_tl, idx)
                            st.session_state["takes"][cur_ak] = updated
                            st.session_state["locked_slots"][idx] = updated["slots"][idx]
                            _rerun_app()
                    else:
                        sc4.caption("Geen V2")

                    is_lk = bool(s.get("locked"))
                    if sc5.button(
                        "🔓 Unlock" if is_lk else "🔒 Lock",
                        key=f"lk_{cur_ak}_{idx}",
                        use_container_width=True,
                        help="Zet dit slot vast zodat het bij een volgende generatie exact behouden blijft, of ontgrendel het weer.",
                    ):
                        if is_lk:
                            cur_tl["slots"][idx]["locked"] = False
                            st.session_state["locked_slots"].pop(idx, None)
                        else:
                            cur_tl["slots"][idx]["locked"] = True
                            st.session_state["locked_slots"][idx] = cur_tl["slots"][idx]
                        _rerun_app()

                    # Per-clip localized regie-effects (ClipEffect)
                    cur_slot_fx = normalize_clip_effects(s.get("effects"))
                    fx_lbl = f"✨ Clip-effecten ({len(cur_slot_fx)} actief)" if cur_slot_fx else "✨ Clip-effecten toevoegen"
                    with st.expander(fx_lbl, expanded=False):
                        seg_dur_lim = max(0.1, float(s.get("duration_sec") or 1.0))
                        fx_preset_keys = list(DIRECTOR_EFFECT_PRESETS.keys())
                        if cur_slot_fx:
                            for fx_i, fx_obj in enumerate(cur_slot_fx):
                                fx_meta = DIRECTOR_EFFECT_PRESETS.get(fx_obj.effect_type)
                                fx_title = fx_meta["label"] if fx_meta else fx_obj.effect_type
                                end_lbl = f"{fx_obj.end_offset:.2f}s" if fx_obj.end_offset is not None else f"{seg_dur_lim:.2f}s"
                                sync_lbl = " · 🎵 Beat-sync" if fx_obj.beat_sync else ""
                                fc_txt, fc_del = st.columns([4.2, 0.8])
                                fc_txt.caption(
                                    f"**{fx_title}** · Intensiteit: `{int(round(fx_obj.intensity * 100))}%` · "
                                    f"Bereik: `{fx_obj.start_offset:.2f}s – {end_lbl}`{sync_lbl}"
                                )
                                if fc_del.button("✕", key=f"del_fx_{cur_ak}_{idx}_{fx_i}", help="Verwijder dit clip-effect"):
                                    new_fx_list = [f.to_dict() for j, f in enumerate(cur_slot_fx) if j != fx_i]
                                    cur_tl["slots"][idx]["effects"] = new_fx_list
                                    cur_tl["timeline_state"] = TimelineState.from_director_timeline(
                                        cur_tl, track=track, assets_by_id=assets_by_id, take_key=cur_ak
                                    ).to_dict()
                                    st.session_state["takes"][cur_ak] = cur_tl
                                    st.session_state["timeline_state"] = cur_tl["timeline_state"]
                                    st.rerun()

                        ae1, ae2, ae3, ae4, ae5 = st.columns([1.8, 1.0, 0.9, 0.9, 1.0])
                        picked_fx_type = ae1.selectbox(
                            "Effect",
                            fx_preset_keys,
                            format_func=lambda k: DIRECTOR_EFFECT_PRESETS[k]["label"],
                            key=f"add_fx_type_{cur_ak}_{idx}",
                            label_visibility="collapsed",
                        )
                        picked_fx_int = ae2.slider(
                            "Intensiteit %",
                            10,
                            100,
                            int(round(DIRECTOR_EFFECT_PRESETS[picked_fx_type]["default_intensity"] * 100)),
                            step=5,
                            key=f"add_fx_int_{cur_ak}_{idx}",
                            label_visibility="collapsed",
                        )
                        picked_fx_s = ae3.number_input(
                            "Start offset (s)",
                            min_value=0.0,
                            max_value=round(max(0.0, seg_dur_lim - 0.05), 2),
                            value=0.0,
                            step=0.1,
                            key=f"add_fx_start_{cur_ak}_{idx}",
                        )
                        picked_fx_e = ae4.number_input(
                            "Eind offset (s)",
                            min_value=round(min(seg_dur_lim, float(picked_fx_s) + 0.05), 2),
                            max_value=round(seg_dur_lim, 2),
                            value=round(seg_dur_lim, 2),
                            step=0.1,
                            key=f"add_fx_end_{cur_ak}_{idx}",
                        )
                        picked_fx_beat = ae5.checkbox(
                            "Beat-sync",
                            value=bool(DIRECTOR_EFFECT_PRESETS[picked_fx_type]["default_beat_sync"]),
                            key=f"add_fx_beat_{cur_ak}_{idx}",
                        )
                        if st.button("➕ Effect toepassen op deze clip", key=f"btn_add_fx_{cur_ak}_{idx}"):
                            new_fx = ClipEffect(
                                effect_type=picked_fx_type,
                                intensity=float(picked_fx_int) / 100.0,
                                start_offset=float(picked_fx_s),
                                end_offset=float(picked_fx_e) if float(picked_fx_e) < seg_dur_lim - 0.01 else None,
                                beat_sync=bool(picked_fx_beat),
                            )
                            updated_fx = [f.to_dict() for f in cur_slot_fx] + [new_fx.to_dict()]
                            cur_tl["slots"][idx]["effects"] = updated_fx
                            cur_tl["timeline_state"] = TimelineState.from_director_timeline(
                                cur_tl, track=track, assets_by_id=assets_by_id, take_key=cur_ak
                            ).to_dict()
                            st.session_state["takes"][cur_ak] = cur_tl
                            st.session_state["timeline_state"] = cur_tl["timeline_state"]
                            st.toast(f"✨ {DIRECTOR_EFFECT_PRESETS[picked_fx_type]['label']} toegevoegd aan slot #{idx + 1}")
                            st.rerun()

    _render_shotlist_inspector_fragment()
