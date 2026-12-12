"""Media Vault & Storyboard overview tab UI (chapter-grouped grid, card editor, and quick sort reel/preview)."""
from __future__ import annotations

import hashlib
from html import escape
from pathlib import Path
from typing import Any

import streamlit as st
try:
    from PIL import Image as _PILImage, UnidentifiedImageError as _PILUnidentifiedImageError
except ImportError:
    _PILImage = None  # type: ignore[assignment]
    _PILUnidentifiedImageError = OSError  # type: ignore[assignment,misc]

import config
import db
from preview_renderer import render_storyboard_preview, select_assets_for_preview
from still_motion import STILL_MOTION_PROFILES
from ui.state import cleanup_old_previews, hex_badge
from ui_theme import render_category_header, render_chapter_header, render_chapter_strip


def render_scene_toggle_widget(
    conn,
    item: dict[str, Any],
    scenes: list[dict[str, Any]],
    key_prefix: str,
) -> None:
    """Clean direct scene dropdown selector (assign existing scene or create a new one)."""
    fid = item["file_id"]
    cur_scene = (item.get("scene_label") or "").strip()
    scene_names = [s["name"] for s in scenes]
    sentinel_none = "— Geen scène —"
    sentinel_new = "➕ Nieuwe scène..."
    options = [sentinel_none] + scene_names + [sentinel_new]
    cur_idx = options.index(cur_scene) if cur_scene in scene_names else 0

    choice = st.selectbox(
        "Scène",
        options,
        index=cur_idx,
        key=f"{key_prefix}_sel_{fid}",
        label_visibility="collapsed",
    )
    if choice == sentinel_new:
        n_col1, n_col2 = st.columns([2.2, 1.0])
        new_name = n_col1.text_input(
            "Naam nieuwe scène",
            placeholder="Scènenaam...",
            key=f"{key_prefix}_new_{fid}",
            label_visibility="collapsed",
        )
        if n_col2.button("Toevoegen", key=f"{key_prefix}_add_{fid}", type="primary", use_container_width=True):
            if new_name.strip():
                db.assign_asset_scene(conn, fid, new_name.strip())
                st.rerun()
    else:
        target = "" if choice == sentinel_none else choice
        if target != cur_scene:
            db.assign_asset_scene(conn, fid, target)
            st.rerun()


def render_scene_manager(conn, all_assets: list[dict[str, Any]], scenes: list[dict[str, Any]]) -> None:
    """High-level scene chapter overview strip + one-click link to visual NLE workspace."""
    _ = conn
    counts_by_name: dict[str, int] = {}
    for a in all_assets:
        lbl = (a.get("scene_label") or "").strip()
        counts_by_name[lbl] = counts_by_name.get(lbl, 0) + 1

    c_strip, c_btn = st.columns([4.2, 1.4])
    c_strip.markdown(render_chapter_strip(scenes, counts_by_name), unsafe_allow_html=True)
    if c_btn.button("🎭 Open Scène-Studio →", key="goto_scene_studio_btn", use_container_width=True):
        st.session_state["active_page"] = "scene_studio"
        st.rerun()


def render_media_card_preview(full_path: Path, media_type: str) -> bool:
    """Safely render a video or still preview in a Vault card without crashing on corrupt/0-byte/HTML files."""
    if not full_path.exists():
        st.warning("⚠️ Bestand niet gevonden op schijf.")
        return False
    try:
        if full_path.stat().st_size <= 0:
            st.warning(f"⚠️ Leeg of beschadigd bestand (0 bytes): `{full_path.name}`")
            return False
    except OSError:
        st.warning(f"⚠️ Kan bestand niet lezen: `{full_path.name}`")
        return False

    if media_type == "video":
        try:
            st.video(str(full_path))
            return True
        except Exception:
            st.warning(f"⚠️ Video onleesbaar: `{full_path.name}`")
            return False

    # Image: verify header/format with Pillow first and catch UnidentifiedImageError / OSError cleanly
    try:
        if _PILImage is not None:
            with _PILImage.open(full_path) as im:
                im.verify()
        st.image(str(full_path))
        return True
    except (_PILUnidentifiedImageError, OSError, Exception):
        st.warning(f"⚠️ Onleesbare afbeelding (`{full_path.name}`) — mogelijk corrupt of geen geldige foto.")
        return False


def render_grid_card(conn, item: dict[str, Any], scenes: list[dict[str, Any]], key_prefix: str = "grid") -> None:
    with st.container(border=True):
        full_path = config.VAULT_DIR / item["rel_path"]
        raw_nr = int(item.get("scene_order") if item.get("scene_order") is not None else 999)
        scene_nr = max(1, min(999, raw_nr))
        badge_num = f"#{scene_nr} " if scene_nr < 999 else ""
        dot = hex_badge(item.get("dominant_color") or "")
        is_still = item.get("media_type") == "image"
        is_muted = bool(item.get("preview_muted"))
        dur_lbl = "STILL" if is_still else f"{round(item.get('duration_sec') or 0, 1)}s"
        marker_cls = "media-marker-still is-still" if is_still else "media-marker-video is-vid"
        muted_badge = "<span class='vault-card-badge is-muted'>🔇</span>" if is_muted else ""

        st.markdown(
            f"<div class='vault-card-head'>"
            f"<div class='vault-card-name' title='{escape(item['filename'])}'>{dot} {badge_num}{escape(item['filename'])}</div>"
            f"{muted_badge}"
            f"<span class='vault-card-badge {marker_cls}'>{dur_lbl}</span>"
            f"</div>",
            unsafe_allow_html=True,
        )

        render_media_card_preview(full_path, str(item.get("media_type") or "image"))

        q1, q2 = st.columns([2.2, 0.9])
        with q1:
            render_scene_toggle_widget(conn, item, scenes, key_prefix=key_prefix)
        with q2:
            new_mute = st.toggle(
                "🔇",
                value=is_muted,
                key=f"{key_prefix}_mute_{item['file_id']}",
                help="Mute clip in preview",
            )
            if new_mute != is_muted:
                db.set_asset_preview_muted(conn, item["file_id"], bool(new_mute))
                st.rerun()

        prompt_txt = (item.get("prompt") or "").strip()
        if prompt_txt:
            st.markdown(
                f"<div class='vault-prompt-snippet' title='{escape(prompt_txt)}'>{escape(prompt_txt)}</div>",
                unsafe_allow_html=True,
            )

        with st.expander("✏️ Bewerken (Prompt & Details)", expanded=False):
            with st.form(key=f"form_{key_prefix}_{item['file_id']}"):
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
                if item["media_type"] == "image":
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

                b1, b2 = st.columns([3, 1])
                save_clicked = b1.form_submit_button("Opslaan", type="primary", use_container_width=True)
                delete_clicked = b2.form_submit_button("Wis", use_container_width=True)

                if save_clicked:
                    conn.execute(
                        """
                        UPDATE media_assets
                        SET prompt = ?, scene_order = ?, shot_type = ?, camera_move = ?,
                            rating = ?, motion_energy = ?, mood = ?, tags = ?, still_motion_preset = ?
                        WHERE file_id = ?
                        """,
                        (prompt, scene_order, shot_type, cam_move, rating, energy, mood, tags, still_preset_val, item["file_id"]),
                    )
                    conn.commit()
                    db.sync_json_and_sidecar(conn, item["file_id"], prompt, item["rel_path"])
                    st.rerun()

                if delete_clicked:
                    if full_path.exists():
                        full_path.unlink()
                    sidecar = full_path.with_suffix(".txt")
                    if sidecar.exists():
                        sidecar.unlink()
                    conn.execute("DELETE FROM media_assets WHERE file_id = ?", (item["file_id"],))
                    conn.commit()
                    db.sync_json_and_sidecar(conn)
                    st.rerun()


def render_tab_storyboard(
    conn,
    filtered: list[dict[str, Any]],
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    sort_option: str,
    cols_per_row: int,
) -> None:
    total_dur = sum((c.get("duration_sec") or 0.0) for c in filtered if c.get("media_type") == "video")
    st.markdown(
        f"**{len(filtered)}** van **{len(all_assets)}** items getoond  •  "
        f"Totale videoduur selectie: **{round(total_dur, 1)}s**  •  "
        f"Sortering: *{sort_option}*"
    )

    render_scene_manager(conn, all_assets, scenes)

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
                r1, r2, r3, r4, r5, r6 = st.columns([0.8, 2.4, 1.3, 1.7, 0.55, 0.55])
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
                    conn.execute("UPDATE media_assets SET scene_order = ? WHERE file_id = ?", (int(new_ord), item["file_id"]))
                    conn.commit()
                    db.sync_json_and_sidecar(conn)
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
                        conn.execute("UPDATE media_assets SET still_motion_preset = ? WHERE file_id = ?", (sel_p, item["file_id"]))
                        conn.commit()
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

                render_scene_toggle_widget(conn, item, scenes, key_prefix="reel")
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
