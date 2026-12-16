"""Media Vault & Storyboard overview tab UI (chapter-grouped grid, card editor, and quick sort reel/preview)."""
from __future__ import annotations

import hashlib
from html import escape
from pathlib import Path
from typing import Any, Callable

import streamlit as st
try:
    from PIL import (
        Image as _PILImage,
        ImageOps as _PILImageOps,
        UnidentifiedImageError as _PILUnidentifiedImageError,
    )
except ImportError:
    _PILImage = None  # type: ignore[assignment]
    _PILImageOps = None  # type: ignore[assignment]
    _PILUnidentifiedImageError = OSError  # type: ignore[assignment,misc]

import config
import db
from ingest import ingest_uploaded_media
from media_utils import get_media_thumbnail_b64, is_image_file, resolve_media_path
from preview_renderer import render_storyboard_preview, select_assets_for_preview
from still_motion import STILL_MOTION_PROFILES
from ui.state import cleanup_old_previews, hex_badge, resolve_tile_size_metrics
from ui_theme import render_category_header, render_chapter_header, render_chapter_strip

_SENTINEL_NONE = "— Geen scène —"
_SENTINEL_NEW = "➕ Nieuwe scène..."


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
def _get_cached_thumb_b64(resolved_path_str: str, mtime_ns: int, media_type: str) -> str:
    """Cache 160x90 JPEG data-URI thumbnails in Streamlit cache keyed by (path, mtime_ns)."""
    _ = mtime_ns
    return get_media_thumbnail_b64(resolved_path_str, media_type=media_type)


def _cached_thumb_for_item(item: dict[str, Any]) -> str:
    full_p = resolve_media_path(item.get("rel_path") or "")
    try:
        if not full_p.is_file():
            return ""
        mtime_ns = int(full_p.stat().st_mtime_ns)
    except OSError:
        return ""
    return _get_cached_thumb_b64(str(full_p), mtime_ns, str(item.get("media_type") or ""))


def _on_scene_select_change(fid: str, sel_key: str) -> None:
    """Atomic Streamlit on_change callback: persist scene assignment before any subsequent click."""
    choice = str(st.session_state.get(sel_key) or "")
    if choice == _SENTINEL_NEW:
        st.session_state[f"_sb_new_scene_open_{fid}"] = True
        return
    st.session_state.pop(f"_sb_new_scene_open_{fid}", None)
    target = "" if choice == _SENTINEL_NONE else choice.strip()
    overrides = st.session_state.setdefault("_sb_scene_overrides", {})
    overrides[fid] = target
    cb_conn = db.get_conn()
    try:
        db.assign_asset_scene(cb_conn, fid, target)
    finally:
        cb_conn.close()


def _on_add_new_scene_click(fid: str, new_key: str, sel_key: str) -> None:
    """Atomic Streamlit on_click callback: create new scene, assign asset, and sync local state."""
    new_name = str(st.session_state.get(new_key) or "").strip()
    if not new_name:
        return
    cb_conn = db.get_conn()
    try:
        db.assign_asset_scene(cb_conn, fid, new_name)
    finally:
        cb_conn.close()
    overrides = st.session_state.setdefault("_sb_scene_overrides", {})
    overrides[fid] = new_name
    st.session_state[sel_key] = new_name
    st.session_state[new_key] = ""
    st.session_state.pop(f"_sb_new_scene_open_{fid}", None)
    st.session_state["_sb_needs_app_rerun"] = True


def _on_mute_toggle_change(fid: str, mute_key: str) -> None:
    """Atomic Streamlit on_change callback for preview mute toggle."""
    val = bool(st.session_state.get(mute_key))
    st.session_state.setdefault("_sb_mute_overrides", {})[fid] = val
    cb_conn = db.get_conn()
    try:
        db.set_asset_preview_muted(cb_conn, fid, val)
    finally:
        cb_conn.close()


def _on_plot_toggle_change(fid: str, plot_key: str) -> None:
    """Atomic Streamlit on_change callback for Plot-clip checkbox."""
    val = bool(st.session_state.get(plot_key))
    st.session_state.setdefault("_sb_plot_overrides", {})[fid] = val
    cb_conn = db.get_conn()
    try:
        db.set_asset_plot_clip(cb_conn, fid, val)
    finally:
        cb_conn.close()


def _effective_scene_label(item: dict[str, Any]) -> str:
    fid = str(item["file_id"])
    overrides = st.session_state.get("_sb_scene_overrides")
    if isinstance(overrides, dict) and fid in overrides:
        return str(overrides[fid] or "").strip()
    return str(item.get("scene_label") or "").strip()


def _effective_muted(item: dict[str, Any]) -> bool:
    fid = str(item["file_id"])
    overrides = st.session_state.get("_sb_mute_overrides")
    if isinstance(overrides, dict) and fid in overrides:
        return bool(overrides[fid])
    return bool(item.get("preview_muted"))


def _effective_plot(item: dict[str, Any]) -> bool:
    fid = str(item["file_id"])
    overrides = st.session_state.get("_sb_plot_overrides")
    if isinstance(overrides, dict) and fid in overrides:
        return bool(overrides[fid])
    return bool(item.get("is_plot_clip"))


def render_scene_toggle_widget(
    conn,
    item: dict[str, Any],
    scenes: list[dict[str, Any]],
    key_prefix: str,
) -> None:
    """Atomic callback-driven scene dropdown selector (never loses clicks during rapid tagging)."""
    _ = conn
    fid = str(item["file_id"])
    cur_scene = _effective_scene_label(item)
    scene_names = [str(s["name"]) for s in scenes if str(s.get("name") or "").strip()]
    if cur_scene and cur_scene not in scene_names:
        scene_names.append(cur_scene)
    options = [_SENTINEL_NONE] + scene_names + [_SENTINEL_NEW]

    sel_key = f"{key_prefix}_sel_{fid}"
    desired_val = cur_scene if cur_scene in scene_names else _SENTINEL_NONE
    is_new_open = bool(st.session_state.get(f"_sb_new_scene_open_{fid}"))
    if sel_key not in st.session_state or st.session_state.get(sel_key) not in options:
        st.session_state[sel_key] = _SENTINEL_NEW if is_new_open else desired_val
    elif not is_new_open and st.session_state.get(sel_key) != _SENTINEL_NEW:
        st.session_state[sel_key] = desired_val

    choice = st.selectbox(
        "Scène",
        options,
        key=sel_key,
        on_change=_on_scene_select_change,
        args=(fid, sel_key),
        label_visibility="collapsed",
    )
    if choice == _SENTINEL_NEW or is_new_open:
        n_col1, n_col2 = st.columns([2.2, 1.0])
        new_key = f"{key_prefix}_new_{fid}"
        n_col1.text_input(
            "Naam nieuwe scène",
            placeholder="Scènenaam...",
            key=new_key,
            label_visibility="collapsed",
        )
        n_col2.button(
            "Toevoegen",
            key=f"{key_prefix}_add_{fid}",
            type="primary",
            use_container_width=True,
            on_click=_on_add_new_scene_click,
            args=(fid, new_key, sel_key),
        )


def render_scene_manager(conn, all_assets: list[dict[str, Any]], scenes: list[dict[str, Any]]) -> None:
    """High-level scene chapter overview strip + one-click link to visual NLE workspace."""
    _ = conn
    counts_by_name: dict[str, int] = {}
    for a in all_assets:
        lbl = _effective_scene_label(a)
        counts_by_name[lbl] = counts_by_name.get(lbl, 0) + 1

    c_strip, c_btn = st.columns([4.2, 1.4])
    c_strip.markdown(render_chapter_strip(scenes, counts_by_name), unsafe_allow_html=True)
    if c_btn.button("🎭 Open Scène-Studio →", key="goto_scene_studio_btn", use_container_width=True):
        st.session_state["active_page"] = "scene_studio"
        st.rerun()


def render_media_card_preview(full_path: Path | str, media_type: str) -> bool:
    """Resolve relative paths against Vault root and render full-width stills or video safely."""
    resolved = resolve_media_path(full_path)
    if not resolved.exists() or not resolved.is_file():
        st.warning(f"⚠️ Bronbestand ontbreekt op schijf: `{Path(str(full_path)).name}`")
        return False
    try:
        if resolved.stat().st_size <= 0:
            st.warning(f"⚠️ Leeg of beschadigd bestand (0 bytes): `{resolved.name}`")
            return False
    except OSError:
        st.warning(f"⚠️ Kan bestand niet lezen: `{resolved.name}`")
        return False

    if not is_image_file(resolved, media_type=media_type):
        try:
            st.video(str(resolved))
            return True
        except Exception:
            st.warning(f"⚠️ Video onleesbaar: `{resolved.name}`")
            return False

    # Still image: validate header & render original resolved file at full card width (never a mini-icon)
    try:
        if _PILImage is not None:
            with _PILImage.open(resolved) as im:
                mode = im.mode
                if mode not in ("RGB", "RGBA"):
                    rgb_img = (_PILImageOps.exif_transpose(im) if _PILImageOps is not None else im).convert("RGB")
                    st.image(rgb_img, use_container_width=True)
                    return True
        st.image(str(resolved), use_container_width=True)
        return True
    except (_PILUnidentifiedImageError, OSError, Exception):
        st.warning(f"⚠️ Onleesbare afbeelding (`{resolved.name}`) — mogelijk corrupt of geen geldige foto.")
        return False


def _card_container(card_key: str):
    """Create a bordered Streamlit card container with a scoped CSS key (fallback if older/mock Streamlit)."""
    try:
        return st.container(border=True, key=card_key)
    except TypeError:
        return st.container(border=True)


@_st_fragment
def _render_grid_card_fragment(
    item: dict[str, Any],
    scenes: list[dict[str, Any]],
    key_prefix: str = "grid",
) -> None:
    if st.session_state.pop("_sb_needs_app_rerun", False):
        _rerun_app()
        return

    fid = str(item["file_id"])
    with _card_container(f"sb_card_{key_prefix}_{fid}"):
        full_path = resolve_media_path(item.get("rel_path") or "")
        raw_nr = int(item.get("scene_order") if item.get("scene_order") is not None else 999)
        scene_nr = max(1, min(999, raw_nr))
        badge_num = f"#{scene_nr} " if scene_nr < 999 else ""
        dot = hex_badge(item.get("dominant_color") or "")
        is_still = is_image_file(full_path, media_type=str(item.get("media_type") or ""))
        is_muted = _effective_muted(item)
        is_plot = _effective_plot(item)
        dur_lbl = "STILL" if is_still else f"{round(item.get('duration_sec') or 0, 1)}s"
        marker_cls = "media-marker-still is-still" if is_still else "media-marker-video is-vid"
        muted_badge = "<span class='vault-card-badge is-muted'>🔇</span>" if is_muted else ""
        plot_badge = "<span class='vault-card-badge' style='background:#f59e0b;color:#111;'>PLOT</span>" if is_plot else ""

        st.markdown(
            f"<span class='vault-card-marker'></span>"
            f"<div class='vault-card-head'>"
            f"<div class='vault-card-name' title='{escape(item['filename'])}'>{dot} {badge_num}{escape(item['filename'])}</div>"
            f"{plot_badge}{muted_badge}"
            f"<span class='vault-card-badge {marker_cls}'>{dur_lbl}</span>"
            f"</div>",
            unsafe_allow_html=True,
        )

        render_media_card_preview(full_path, "image" if is_still else "video")

        q1, q2 = st.columns([2.2, 0.9])
        with q1:
            render_scene_toggle_widget(None, item, scenes, key_prefix=key_prefix)
        with q2:
            mute_key = f"{key_prefix}_mute_{fid}"
            if mute_key not in st.session_state:
                st.session_state[mute_key] = is_muted
            st.toggle(
                "🔇",
                key=mute_key,
                on_change=_on_mute_toggle_change,
                args=(fid, mute_key),
                help="Mute clip in preview",
            )

        plot_key = f"{key_prefix}_plot_{fid}"
        if plot_key not in st.session_state:
            st.session_state[plot_key] = is_plot
        st.checkbox(
            "🎬 Plot-clip",
            key=plot_key,
            on_change=_on_plot_toggle_change,
            args=(fid, plot_key),
            help="Beschermt deze clip tegen korte beat-snedes zodat belangrijke plotontwikkeling behouden blijft.",
        )

        prompt_txt = (item.get("prompt") or "").strip()
        flat_prompt = " ".join(prompt_txt.split())
        if flat_prompt:
            short_prompt = (flat_prompt[:52].rstrip() + "...") if len(flat_prompt) > 55 else flat_prompt
            st.markdown(
                f"<div class='vault-prompt-snippet' title='{escape(short_prompt, quote=True)}'>{escape(short_prompt)}</div>",
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                "<div class='vault-prompt-snippet' style='opacity:0.55;'>— Geen prompt —</div>",
                unsafe_allow_html=True,
            )

        with st.expander("Prompt", expanded=False):
            if prompt_txt:
                st.write(prompt_txt)
            else:
                st.caption("Geen prompt ingevuld.")

        with st.expander("✏️ Bewerken", expanded=False):
            with st.form(key=f"form_{key_prefix}_{fid}"):
                prompt = st.text_area(
                    "Prompt / Beschrijving",
                    value=prompt_txt,
                    height=78,
                    placeholder="Plak hier je Gemini-prompt of scènebeschrijving...",
                )
                r1c1, r1c2 = st.columns([1, 2])
                scene_order = r1c1.number_input("Volgorde #", min_value=1, max_value=999, value=scene_nr, step=1)
                shot_options = ["unknown", "establishing", "wide", "medium", "close_up", "extreme_close_up", "insert", "pov", "over_shoulder"]
                cur_shot = item.get("shot_type") if item.get("shot_type") in shot_options else "unknown"
                shot_type = r1c2.selectbox("Shot-type", shot_options, index=shot_options.index(cur_shot))

                cam_options = ["unknown", "tracking_shot", "tracking", "push_in", "pull_out", "pan_left", "pan_right", "tilt", "zoom_in", "zoom_out", "handheld", "static", "closeup", "fpv", "drone"]
                cur_cam = item.get("camera_move") if item.get("camera_move") in cam_options else "unknown"
                cam_move = st.selectbox("Camerabeweging", cam_options, index=cam_options.index(cur_cam))

                still_preset_val = item.get("still_motion_preset") or "auto"
                if is_still:
                    still_keys = ["auto"] + list(STILL_MOTION_PROFILES.keys())
                    cur_sp = still_preset_val if still_preset_val in still_keys else "auto"
                    still_preset_val = st.selectbox(
                        "📷 Foto-beweging (alleen deze still)",
                        still_keys,
                        index=still_keys.index(cur_sp),
                        format_func=lambda k: "✨ Auto" if k == "auto" else STILL_MOTION_PROFILES[k]["label"],
                    )

                e1, e2 = st.columns(2)
                cur_rat = max(1, min(5, int(item.get("rating") or 3)))
                cur_eng = max(1, min(10, int(item.get("motion_energy") or 5)))
                rating = e1.slider("Sterren", 1, 5, cur_rat)
                energy = e2.slider("Energie (1-10)", 1, 10, cur_eng)
                mood = st.text_input("Sfeer / Licht", value=item.get("mood") or "", placeholder="bijv. mistig_regen_70s")
                tags = st.text_input("Tags / Personages", value=item.get("tags") or "")
                form_plot_clip = st.checkbox(
                    "🎬 Plot-clip (beschermen tegen korte beat-snedes)",
                    value=is_plot,
                )

                b1, b2 = st.columns([3, 1])
                save_clicked = b1.form_submit_button("Opslaan", type="primary", use_container_width=True)
                delete_clicked = b2.form_submit_button("Wis", use_container_width=True)

                if save_clicked:
                    edit_conn = db.get_conn()
                    try:
                        db.update_asset_fields(
                            edit_conn,
                            fid,
                            {
                                "prompt": prompt,
                                "scene_order": int(scene_order),
                                "shot_type": shot_type,
                                "camera_move": cam_move,
                                "rating": int(rating),
                                "motion_energy": int(energy),
                                "mood": mood,
                                "tags": tags,
                                "still_motion_preset": still_preset_val,
                                "is_plot_clip": 1 if form_plot_clip else 0,
                            },
                            sync_json=True,
                            new_prompt=prompt,
                            rel_path=str(item.get("rel_path") or ""),
                        )
                    finally:
                        edit_conn.close()
                    st.session_state.setdefault("_sb_plot_overrides", {})[fid] = bool(form_plot_clip)
                    _rerun_app()

                if delete_clicked:
                    if full_path.exists():
                        try:
                            full_path.unlink()
                        except OSError:
                            pass
                    sidecar = full_path.with_suffix(".txt")
                    if sidecar.exists():
                        try:
                            sidecar.unlink()
                        except OSError:
                            pass
                    del_conn = db.get_conn()
                    try:
                        db.delete_media_asset(del_conn, fid)
                        db.sync_json_and_sidecar(del_conn)
                    finally:
                        del_conn.close()
                    _rerun_app()


def render_grid_card(conn, item: dict[str, Any], scenes: list[dict[str, Any]], key_prefix: str = "grid") -> None:
    """Render a single Storyboard asset tile isolated inside an @st.fragment."""
    _ = conn
    _render_grid_card_fragment(item, scenes, key_prefix=key_prefix)


def render_tab_storyboard(
    conn,
    filtered: list[dict[str, Any]],
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    sort_option: str,
    cols_per_row: int,
) -> None:
    _, cols_per_row, _ = resolve_tile_size_metrics(st.session_state.get("tile_size", cols_per_row))
    total_dur = sum((c.get("duration_sec") or 0.0) for c in filtered if c.get("media_type") == "video")
    st.markdown(
        f"**{len(filtered)}** van **{len(all_assets)}** items getoond  •  "
        f"Totale videoduur selectie: **{round(total_dur, 1)}s**  •  "
        f"Sortering: *{sort_option}*"
    )

    render_scene_manager(conn, all_assets, scenes)

    with st.expander("📤 Video of afbeelding uploaden vanaf macOS", expanded=False):
        up_gen = int(st.session_state.get("vault_upload_gen", 0))
        up_files = st.file_uploader(
            "Kies één of meer video's of afbeeldingen vanaf je Mac",
            type=["mp4", "mov", "webm", "mkv", "png", "jpg", "jpeg", "webp"],
            accept_multiple_files=True,
            key=f"vault_media_uploader_{up_gen}",
        )
        uc1, uc2 = st.columns([1.4, 2.0])
        target_scene_opts = [""] + [s["name"] for s in scenes]
        chosen_up_scene = uc1.selectbox(
            "Optionele scène-koppeling",
            target_scene_opts,
            format_func=lambda s: "— Geen scène —" if not s else s,
            key="vault_upload_scene_sel",
        )
        up_prompt = uc2.text_input(
            "Optionele prompt / notitie",
            value="",
            placeholder="Wordt opgeslagen als prompt & .txt sidecar...",
            key="vault_upload_prompt_inp",
        )
        if st.button(
            "📥 Uploaden & Toevoegen aan Vault",
            key="vault_upload_submit_btn",
            type="primary",
            disabled=(not up_files),
        ):
            payload = [(f.name, bytes(f.getbuffer())) for f in (up_files or [])]
            with st.spinner("Bestanden verwerken en analyseren..."):
                up_res = ingest_uploaded_media(
                    conn,
                    payload,
                    scene_label=chosen_up_scene,
                    prompt_text=up_prompt,
                )
            st.session_state["vault_upload_gen"] = up_gen + 1
            errs = list(up_res.get("errors") or [])
            msg = f"Upload verwerkt: {up_res['ingested']} toegevoegd, {up_res['duplicates']} duplicaten overgeslagen."
            st.session_state["_scan_feedback"] = {
                "level": "warning" if errs else "success",
                "message": msg,
                "errors": errs,
            }
            st.rerun()

    view_mode = st.radio(
        "Weergavemodus",
        ["🎞️ Storyboard Raster", "⚡ Snelle Sorteer-Reel & Preview"],
        horizontal=True,
        label_visibility="collapsed",
    )

    if view_mode == "⚡ Snelle Sorteer-Reel & Preview":
        with st.container(border=True):
            st.markdown(
                render_category_header(
                    "preview",
                    "🎬",
                    "Snelle Preview & Stills-Mix",
                    "Uitgangspunt = alléén videoclips (0%). Schuif om foto-stills in te mengen (100% = gelijkwaardig aan films).",
                ),
                unsafe_allow_html=True,
            )
            p_c1, p_c2 = st.columns([1.4, 2.6])
            clip_preview_sec = p_c1.slider("Preview-duur per clip (sec)", 0.8, 4.0, 1.8, 0.2)
            stills_pct = p_c2.slider(
                "📷 Stills / Foto's inmengen in Preview (0% = Alleen video's → 100% = Gelijkwaardig aan video's)",
                0,
                100,
                int(st.session_state.get("preview_stills_pct", 0)),
                key="sb_preview_stills_pct",
            )
            st.session_state["preview_stills_pct"] = stills_pct

            preview_src = (
                db.order_assets_by_scene_sorter(filtered, scenes, include_unassigned=True, exclude_muted=False)
                if sort_option == db.SORT_OPTIONS[0]
                else filtered
            )
            muted_cnt = sum(1 for a in preview_src if a.get("preview_muted"))
            preview_pool = select_assets_for_preview(preview_src, stills_pct, exclude_muted=True)
            n_pv = sum(1 for a in preview_pool if a.get("media_type") != "image")
            n_pi = sum(1 for a in preview_pool if a.get("media_type") == "image")
            b_r1, b_r2, b_r3 = st.columns([1.6, 1.8, 2.2])
            m_info = f" • 🔇 {muted_cnt} gemute" if muted_cnt else ""
            b_r1.caption(f"Preview-pool: **🎬 {n_pv} video's + 📷 {n_pi} stills{m_info}**")
            if b_r2.button("🔢 Her-nummer Selectie (1, 2, 3...)", use_container_width=True):
                db.update_asset_order_batch(conn, [a["file_id"] for a in filtered])
                st.toast("Volgorde netjes genummerd: 1, 2, 3...")
                st.rerun()
            if b_r3.button("▶ Preview Storyboard Volgorde", type="primary", use_container_width=True):
                if not preview_pool:
                    st.warning("Geen actieve video's in selectie (unmute clips of zet 'Stills inmengen' > 0%).")
                else:
                    sb_sig = hashlib.sha1(
                        (f"{clip_preview_sec:.2f}|{stills_pct}|" + ",".join(a["file_id"] for a in preview_pool[:36])).encode("utf-8")
                    ).hexdigest()[:12]
                    out_p = config.CACHE_DIR / f"storyboard_preview_{sb_sig}.mp4"
                    cleanup_old_previews("storyboard_preview", out_p.name)
                    pbar = st.progress(0.0, text="Storyboard preview renderen...")
                    render_storyboard_preview(
                        preview_pool[:36],
                        out_p,
                        clip_sec=clip_preview_sec,
                        exclude_muted=True,
                        progress_cb=lambda f, msg: pbar.progress(min(1.0, max(0.0, f)), text=msg),
                    )
                    st.session_state["storyboard_preview_path"] = str(out_p)
                    st.rerun()

        if st.session_state.get("storyboard_preview_path") and Path(st.session_state["storyboard_preview_path"]).exists():
            st.video(st.session_state["storyboard_preview_path"])

        st.caption("Gebruik ↑ / ↓ om direct de clip-volgorde te schuiven, pas het nummer (1, 2, 3...) aan of sleep alles overzichtelijk in Scène-Studio.")
        for idx, item in enumerate(filtered):
            with st.container(border=True):
                r_th, r1, r2, r3, r4, r5, r6 = st.columns([0.9, 0.7, 2.2, 1.1, 1.6, 0.5, 0.5])
                thumb_uri = _cached_thumb_for_item(item)
                if thumb_uri:
                    r_th.image(thumb_uri, use_container_width=True)
                else:
                    r_th.caption("📷" if item["media_type"] == "image" else "🎞️")
                raw_nr = int(item.get("scene_order") if item.get("scene_order") is not None else 999)
                scene_nr = max(1, min(999, raw_nr))
                r1.markdown(f"**#{scene_nr}**  \n{'📷 Still' if item['media_type']=='image' else '🎞️ Video'}")
                dot = hex_badge(item.get("dominant_color") or "")
                auto_e = item.get("auto_motion_energy")
                e_txt = f"Auto E:{auto_e:.1f}" if auto_e is not None else f"E:{item.get('motion_energy',5)}"
                r2.markdown(
                    f"{dot} **{item['filename']}**  \n"
                    f"<span style='font-size:0.78rem;color:#d4cef2;'>{e_txt} • ★{item.get('rating',3)}</span>",
                    unsafe_allow_html=True,
                )
                new_ord = r3.number_input("Nr.", 1, 999, scene_nr, step=1, key=f"reel_ord_{item['file_id']}", label_visibility="collapsed")
                if new_ord != scene_nr:
                    db.update_asset_fields(conn, item["file_id"], {"scene_order": int(new_ord)}, sync_json=True)
                    st.rerun()

                if item["media_type"] == "image":
                    keys = ["auto"] + list(STILL_MOTION_PROFILES.keys())
                    cur_p = item.get("still_motion_preset") or "auto"
                    if cur_p not in keys:
                        cur_p = "auto"
                    sel_p = r4.selectbox(
                        "Still Beweging",
                        keys,
                        index=keys.index(cur_p),
                        format_func=lambda k: "✨ Auto" if k == "auto" else STILL_MOTION_PROFILES[k]["label"],
                        key=f"reel_still_{item['file_id']}",
                        label_visibility="collapsed",
                    )
                    if sel_p != cur_p:
                        db.update_asset_fields(conn, item["file_id"], {"still_motion_preset": sel_p}, sync_json=False)
                else:
                    r4.caption(f"{item.get('camera_move','unknown')} • {round(item.get('duration_sec') or 0, 1)}s")

                if r5.button("↑", key=f"up_{item['file_id']}", disabled=(idx == 0)):
                    ordered = [x["file_id"] for x in filtered]
                    ordered[idx - 1], ordered[idx] = ordered[idx], ordered[idx - 1]
                    db.update_asset_order_batch(conn, ordered)
                    st.rerun()
                if r6.button("↓", key=f"dn_{item['file_id']}", disabled=(idx == len(filtered) - 1)):
                    ordered = [x["file_id"] for x in filtered]
                    ordered[idx + 1], ordered[idx] = ordered[idx], ordered[idx + 1]
                    db.update_asset_order_batch(conn, ordered)
                    st.rerun()

                rc_scene, rc_plot = st.columns([2.4, 1.0])
                with rc_scene:
                    render_scene_toggle_widget(conn, item, scenes, key_prefix="reel")
                with rc_plot:
                    reel_plot_key = f"reel_plot_{item['file_id']}"
                    if reel_plot_key not in st.session_state:
                        st.session_state[reel_plot_key] = _effective_plot(item)
                    st.checkbox(
                        "🎬 Plot-clip",
                        key=reel_plot_key,
                        on_change=_on_plot_toggle_change,
                        args=(str(item["file_id"]), reel_plot_key),
                        help="Reserveert een langere minimale weergaveduur bij beat-matching.",
                    )
        return

    # --- STORYBOARD GRID: Chapter-grouped when sorted by Scène-volgorde (default), flat otherwise ---
    if sort_option == db.SORT_OPTIONS[0] and scenes:
        grouped: dict[str, list[dict[str, Any]]] = {s["name"]: [] for s in scenes}
        unassigned: list[dict[str, Any]] = []
        for item in filtered:
            lbl = (item.get("scene_label") or "").strip()
            if lbl in grouped:
                grouped[lbl].append(item)
            else:
                unassigned.append(item)

        for ch_idx, sc in enumerate(scenes, start=1):
            items_in_sc = grouped.get(sc["name"], [])
            if not items_in_sc:
                continue
            ch_dur = sum(float(x.get("duration_sec") or 0.0) for x in items_in_sc if x.get("media_type") == "video")
            st.markdown(
                render_chapter_header(ch_idx, sc["name"], sc.get("color") or "#8b5cf6", len(items_in_sc), ch_dur),
                unsafe_allow_html=True,
            )
            cols = st.columns(cols_per_row)
            for idx, item in enumerate(items_in_sc):
                with cols[idx % cols_per_row]:
                    render_grid_card(conn, item, scenes)

        if unassigned:
            u_dur = sum(float(x.get("duration_sec") or 0.0) for x in unassigned if x.get("media_type") == "video")
            st.markdown(
                render_chapter_header(None, "Overig / Nog niet ingedeeld", "#64748b", len(unassigned), u_dur),
                unsafe_allow_html=True,
            )
            cols = st.columns(cols_per_row)
            for idx, item in enumerate(unassigned):
                with cols[idx % cols_per_row]:
                    render_grid_card(conn, item, scenes)
    else:
        cols = st.columns(cols_per_row)
        for idx, item in enumerate(filtered):
            with cols[idx % cols_per_row]:
                render_grid_card(conn, item, scenes)
