"""Scene Studio NLE tab UI (drag-and-drop scene/clip studio, preview queue, MP4 preview, and HyperFrames controls)."""
from __future__ import annotations

import hashlib
from html import escape
from pathlib import Path
from typing import Any

import streamlit as st

import config
import db
from drag_sorter import render_hyperframes_nle_studio
from hyperframes_bridge import (
    detect_hyperframes_runtime,
    export_hyperframes_project,
    launch_hyperframes_studio,
    render_with_hyperframes_cli,
)
from media_server import get_media_url
from preview_renderer import (
    render_storyboard_preview,
    select_assets_for_preview,
)
from still_motion import STILL_MOTION_PROFILES
from ui.state import (
    PREVIEW_RESOLUTIONS,
    cleanup_old_previews,
    safe_slug,
)
from video_analyzer import get_or_create_thumbnail_b64


def _render_hyperframes_export_warnings(res_hf: dict[str, Any]) -> None:
    """Display source-validation warnings/missing files returned by `export_hyperframes_project()`."""
    warnings = list(res_hf.get("warnings") or [])
    missing_files = list(res_hf.get("missing_files") or [])
    err_msg = str(res_hf.get("error") or "").strip()
    if not warnings and not missing_files and not err_msg:
        return
    header = err_msg or f"{len(missing_files)} ontbrekend(e) bronbestand(en) bij HyperFrames-export."
    detail_lines = warnings[:5] or [
        f"Clip #{int(m.get('index', 0)) + 1} ({m.get('filename') or m.get('file_id')}): "
        f"{m.get('expected_path') or m.get('rel_path') or ''}"
        for m in missing_files[:5]
    ]
    extra = max(len(warnings), len(missing_files)) - len(detail_lines)
    body = "\n".join(f"- {line}" for line in detail_lines)
    if extra > 0:
        body += f"\n- … en nog {extra} extra waarschuwing(en)"
    st.warning(f"⚠️ {header}\n{body}" if body else f"⚠️ {header}")


def build_board_payload(
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Build lightweight thumbnail + order + mute + AI description payloads for the drag-and-drop board."""
    scene_names = {s["name"] for s in scenes}
    buckets: dict[str, list[dict[str, Any]]] = {s["name"]: [] for s in scenes}
    buckets[""] = []

    sorted_all = db.order_assets_by_scene_sorter(
        all_assets,
        scenes,
        include_unassigned=True,
        exclude_muted=False,
    )

    for a in sorted_all:
        lbl = (a.get("scene_label") or "").strip()
        target = lbl if lbl in scene_names else ""
        full_p = config.VAULT_DIR / a["rel_path"]
        thumb = get_or_create_thumbnail_b64(full_p, a.get("media_type") or "video", a["file_id"])
        m_url = get_media_url(a["rel_path"], vault_dir=config.VAULT_DIR) if full_p.exists() else ""
        tile = {
            "file_id": a["file_id"],
            "filename": a.get("filename") or a["file_id"],
            "media_type": a.get("media_type") or "video",
            "duration_sec": float(a.get("duration_sec") or 0.0),
            "dominant_color": a.get("dominant_color") or "",
            "prompt": str(a.get("prompt") or ""),
            "platform": str(a.get("platform") or "vault"),
            "resolution": str(a.get("resolution") or ""),
            "auto_motion_energy": int(a.get("auto_motion_energy") or 0),
            "scene_label": target,
            "media_url": m_url,
            "preview_muted": bool(a.get("preview_muted")),
            "thumb": thumb,
        }
        buckets[target].append(tile)

    scenes_payload: list[dict[str, Any]] = []
    for sc in scenes:
        sc_clips = buckets.get(sc["name"], [])
        active_clips = [c for c in sc_clips if not c.get("preview_muted")]
        sc_dur = sum(float(c.get("duration_sec") or 0.0) for c in active_clips if c.get("media_type") == "video")
        scenes_payload.append(
            {
                "scene_id": sc["scene_id"],
                "name": sc["name"],
                "color": sc.get("color") or "#8b5cf6",
                "notes": sc.get("notes") or "",
                "mood_tags": sc.get("mood_tags") or "",
                "target_energy": int(sc.get("target_energy") or 5),
                "clip_count": len(sc_clips),
                "active_count": len(active_clips),
                "muted_count": len(sc_clips) - len(active_clips),
                "duration_sec": round(sc_dur, 1),
            }
        )
    return scenes_payload, buckets


def render_preview_queue_html(
    preview_pool: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    max_show: int = 16,
) -> str:
    """Render compact playback order strip showing the exact 1 -> 2 -> 3 clip sequence."""
    if not preview_pool:
        return (
            "<div class='preview-queue-strip'>"
            "<span style='color:#fde68a;font-size:0.80rem;'>Geen actieve clips voor deze selectie (alle clips gemute of stills op 0%).</span>"
            "</div>"
        )
    color_by_name = {s["name"]: (s.get("color") or "#8b5cf6") for s in scenes}
    parts: list[str] = ["<div class='preview-queue-strip'>"]
    shown = preview_pool[:max_show]
    for idx, a in enumerate(shown, start=1):
        is_still = a.get("media_type") == "image"
        cls = "pq-chip pq-chip-still" if is_still else "pq-chip"
        ico = "📷" if is_still else "🎬"
        lbl = (a.get("scene_label") or "").strip()
        sc_col = color_by_name.get(lbl, "#64748b")
        short_nm = escape((a.get("filename") or a["file_id"])[:22])
        parts.append(
            f"<span class='{cls}' title='{escape((lbl or 'Geen scène') + ' • ' + (a.get('filename') or ''))}'>"
            f"<span class='pq-scene-dot' style='background:{sc_col};'></span>"
            f"<span>{idx}. {ico} {short_nm}</span>"
            f"</span>"
        )
        if idx < len(shown):
            parts.append("<span class='pq-arrow'>→</span>")
    if len(preview_pool) > max_show:
        parts.append(f"<span class='pq-arrow'>… +{len(preview_pool) - max_show} meer</span>")
    parts.append("</div>")
    return "".join(parts)


def render_tab_scene_studio(
    conn,
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    cols_per_row: int = 3,
) -> None:
    _ = cols_per_row
    scene_names = [sc["name"] for sc in scenes]
    active_sc = st.session_state.get("active_scene_name") or ""
    if scene_names and active_sc not in scene_names:
        active_sc = scene_names[0]
        st.session_state["active_scene_name"] = active_sc

    def _build_scope_options(act_name: str) -> tuple[list[str], dict[str, tuple[str, str | None]], int]:
        opt_all_scenes = "🎬 Alle Scènes op Volgorde (1 → 2 → 3...)"
        opt_all_media = "📦 Alle Media incl. Niet ingedeeld"
        s_map: dict[str, tuple[str, str | None]] = {}
        s_opts: list[str] = []
        act_rank = scene_names.index(act_name) + 1 if act_name in scene_names else 0
        if act_rank:
            opt_active = f"✨ {act_rank}. {act_name} (Actieve scène)"
            s_opts.append(opt_active)
            s_map[opt_active] = ("single_scene", act_name)
        s_opts.append(opt_all_scenes)
        s_map[opt_all_scenes] = ("scenes_only", None)
        for idx_sc, sc in enumerate(scenes, start=1):
            if sc["name"] == act_name:
                continue
            lbl = f"🎭 {idx_sc}. {sc['name']}"
            s_opts.append(lbl)
            s_map[lbl] = ("single_scene", sc["name"])
        s_opts.append(opt_all_media)
        s_map[opt_all_media] = ("all_media", None)
        return s_opts, s_map, act_rank

    bak_info = db.inspect_backup_scenes(conn)
    if bak_info.get("has_recoverable"):
        bc1, bc2 = st.columns([3.0, 1.3])
        bc1.info(
            f"♻️ Eerdere scène-indeling gevonden in backup ({bak_info['recoverable_scenes']} scènes, "
            f"{bak_info['recoverable_assignments']} clip-koppelingen)."
        )
        if bc2.button("♻️ Herstel scènes uit backup", key="main_restore_scenes_btn", type="primary", use_container_width=True):
            r_res = db.restore_scenes_from_backups(conn)
            st.toast(
                f"Hersteld: {r_res['restored_scenes']} scènes, "
                f"{r_res['restored_assignments']} clip-koppelingen."
            )
            st.rerun()

    h_left, h_right = st.columns([2.2, 1.8])
    h_left.markdown("### 🎭 Scène-Studio")
    with h_right.expander("➕ Nieuwe Scène Aanmaken", expanded=(len(scenes) == 0)):
        with st.form("create_scene_form"):
            ns1, ns2, ns3, ns4 = st.columns([2.2, 0.7, 1.5, 1.4])
            ns_name = ns1.text_input("Naam nieuwe scène", placeholder="bijv. Scène 2 - Neon Regenwoud")
            ns_col = ns2.color_picker("Kleur", value=db.SCENE_COLORS[len(scenes) % len(db.SCENE_COLORS)])
            ns_mood = ns3.text_input("Sfeer-tags", placeholder="mistig, 70s, elektrisch")
            ns_eng = ns4.slider("Doel-energie", 1, 10, 5)
            ns_notes = st.text_area(
                "AI-beschrijving (optioneel)",
                height=68,
                placeholder="Beschrijf wat de AI in deze scène moet herkennen en wat de emotionele functie in je video is...",
            )
            if st.form_submit_button("➕ Nieuwe Scène Toevoegen", type="primary", use_container_width=True):
                clean_new = ns_name.strip()
                if clean_new:
                    db.create_scene(
                        conn,
                        clean_new,
                        color=ns_col,
                        notes=ns_notes.strip(),
                        mood_tags=ns_mood.strip(),
                        target_energy=int(ns_eng),
                    )
                    st.session_state["active_scene_name"] = clean_new
                    st.session_state["_force_preview_active_scene"] = True
                    st.session_state["scene_preview_path"] = None
                    st.session_state["scene_preview_sig"] = ""
                    st.toast(f"➕ Scène '{clean_new}' toegevoegd!")
                    st.rerun()

    asset_by_id: dict[str, dict[str, Any]] = {a["file_id"]: a for a in all_assets}
    scenes_payload, clips_by_scene = build_board_payload(all_assets, scenes)

    scoped_ids = [
        c["file_id"]
        for c in (clips_by_scene.get(active_sc) or [])
    ] or [a["file_id"] for a in all_assets]
    active_fid = str(st.session_state.get("active_clip_id") or "").strip()
    if active_fid not in asset_by_id and scoped_ids:
        active_fid = scoped_ids[0]
        st.session_state["active_clip_id"] = active_fid

    cur_clip_sec = float(st.session_state.get("sc_preview_clip_sec", st.session_state.get("preview_clip_sec", 1.8)))
    cur_still_sec = float(st.session_state.get("sc_preview_still_sec", st.session_state.get("preview_still_sec", 1.8)))
    cur_max_stills = int(st.session_state.get("preview_max_stills", 0))
    hf_rt = detect_hyperframes_runtime()

    nle_ev = render_hyperframes_nle_studio(
        scenes_payload,
        clips_by_scene,
        tile_size=st.session_state.get("board_tile_size", "large"),
        active_scene_name=active_sc,
        active_file_id=active_fid,
        clip_sec=cur_clip_sec,
        still_sec=cur_still_sec,
        max_stills=cur_max_stills,
        hyperframes_ready=bool(hf_rt.get("ready")),
        key="scene_nle_studio",
    )
    if nle_ev and nle_ev.get("event_id") and nle_ev.get("event_id") != st.session_state.get("_last_drag_event_id"):
        st.session_state["_last_drag_event_id"] = nle_ev["event_id"]
        act = nle_ev.get("action")
        ev_scene = (nle_ev.get("active_scene_name") or "").strip()
        ev_clip_id = (nle_ev.get("active_file_id") or nle_ev.get("file_id") or "").strip()
        if act == "board_reorder":
            db.apply_board_layout(
                conn,
                list(nle_ev.get("scene_order") or []),
                dict(nle_ev.get("clips_by_scene") or {}),
                muted_ids=nle_ev.get("muted_ids"),
            )
            if ev_scene and ev_scene in scene_names:
                st.session_state["active_scene_name"] = ev_scene
            if ev_clip_id and ev_clip_id in asset_by_id:
                st.session_state["active_clip_id"] = ev_clip_id
            st.session_state["_force_preview_active_scene"] = True
            st.session_state["scene_preview_path"] = None
            st.session_state["scene_preview_sig"] = ""
            st.toast("✅ Volgorde & mute-status opgeslagen.")
            st.rerun()
        elif act == "toggle_clip_mute":
            fid = (nle_ev.get("file_id") or "").strip()
            muted_flag = bool(nle_ev.get("muted"))
            if fid:
                db.set_asset_preview_muted(conn, fid, muted_flag)
                st.session_state["active_clip_id"] = fid
            if ev_scene and ev_scene in scene_names:
                st.session_state["active_scene_name"] = ev_scene
            st.session_state["scene_preview_path"] = None
            st.session_state["scene_preview_sig"] = ""
            st.toast("🔇 Clip gemute" if muted_flag else "🔊 Clip weer actief")
            st.rerun()
        elif act == "preview_solo_clip":
            fid = (nle_ev.get("file_id") or "").strip()
            sc_for_solo = ev_scene if ev_scene in scene_names else active_sc
            scope_assets = db.order_assets_by_scene_sorter(
                all_assets,
                scenes,
                scope_scene=sc_for_solo or None,
                include_unassigned=(not sc_for_solo),
                exclude_muted=False,
            )
            scope_ids = [a["file_id"] for a in scope_assets]
            active_now = [a["file_id"] for a in scope_assets if not a.get("preview_muted")]
            if fid and fid in scope_ids:
                if active_now == [fid]:
                    db.set_assets_preview_muted_batch(conn, scope_ids, False)
                    st.toast("🔊 Solo opgeheven — alle clips in scène actief")
                else:
                    others = [x for x in scope_ids if x != fid]
                    if others:
                        db.set_assets_preview_muted_batch(conn, others, True)
                    db.set_asset_preview_muted(conn, fid, False)
                    st.toast("🎧 Solo actief op 1 clip")
                st.session_state["active_clip_id"] = fid
                st.session_state["scene_preview_path"] = None
                st.session_state["scene_preview_sig"] = ""
                st.rerun()
        elif act == "save_clip_prompt":
            fid = (nle_ev.get("file_id") or "").strip()
            new_p = str(nle_ev.get("prompt") or "").strip()
            if fid and fid in asset_by_id:
                conn.execute("UPDATE media_assets SET prompt = ? WHERE file_id = ?", (new_p, fid))
                conn.commit()
                db.sync_json_and_sidecar(conn, fid, new_p, str(asset_by_id[fid].get("rel_path") or ""))
                st.session_state["active_clip_id"] = fid
                st.toast("💾 Prompt opgeslagen in DB & .txt sidecar!")
                st.rerun()
        elif act == "select_scene":
            if ev_scene and ev_scene in scene_names:
                st.session_state["active_scene_name"] = ev_scene
                st.session_state["_force_preview_active_scene"] = True
                st.session_state["scene_preview_path"] = None
                st.session_state["scene_preview_sig"] = ""
                st.rerun()
        elif act == "save_scene_meta" and nle_ev.get("scene_id"):
            final_name = (nle_ev.get("name") or "").strip()
            db.update_scene_details(
                conn,
                nle_ev["scene_id"],
                name=final_name or None,
                color=nle_ev.get("color"),
                notes=nle_ev.get("notes") or "",
                mood_tags=nle_ev.get("mood_tags") or "",
                target_energy=int(nle_ev.get("target_energy") or 5),
            )
            if final_name:
                st.session_state["active_scene_name"] = final_name
                st.session_state["_force_preview_active_scene"] = True
            st.toast(f"✅ Scène '{final_name}' opgeslagen!")
            st.rerun()

    # --- COMPACT RENDER, STILLS & HYPERFRAMES BAR ---
    with st.container(border=True):
        active_sc = st.session_state.get("active_scene_name") or ""
        scope_opts, scope_map, _ = _build_scope_options(active_sc)
        force_active = bool(st.session_state.pop("_force_preview_active_scene", False))
        if force_active or st.session_state.get("sc_preview_scope") not in scope_opts:
            st.session_state["sc_preview_scope"] = scope_opts[0]

        st.caption("⚙️ **Render, Stills & HyperFrames Project**")
        pr1, pr2, pr3, pr4 = st.columns([1.8, 1.3, 1.0, 1.0])
        chosen_scope = pr1.selectbox(
            "Preview Bereik (✨ = actieve scène)",
            scope_opts,
            key="sc_preview_scope",
        )
        if chosen_scope not in scope_map:
            chosen_scope = scope_opts[0]
        picked_mode, picked_sc = scope_map[chosen_scope]
        if picked_mode == "single_scene" and picked_sc and picked_sc != active_sc:
            st.session_state["active_scene_name"] = picked_sc
            st.session_state["_force_preview_active_scene"] = True
            st.session_state["scene_preview_path"] = None
            st.session_state["scene_preview_sig"] = ""
            st.rerun()

        mode_k, scope_sc_name = scope_map[chosen_scope]

        def _ordered_for_scope(assets_src: list[dict[str, Any]], scenes_src: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return db.order_assets_by_scene_sorter(
                assets_src,
                scenes_src,
                scope_scene=scope_sc_name if mode_k == "single_scene" else None,
                include_unassigned=(mode_k == "all_media"),
                exclude_muted=False,
            )

        raw_ordered = _ordered_for_scope(all_assets, scenes)
        non_muted_stills = [
            a for a in raw_ordered if a.get("media_type") == "image" and not a.get("preview_muted")
        ]
        avail_stills = len(non_muted_stills)

        if avail_stills >= 1:
            cur_max_s = max(0, min(avail_stills, int(st.session_state.get("preview_max_stills", 0))))
            if "sc_preview_max_stills_slider" in st.session_state:
                st.session_state["sc_preview_max_stills_slider"] = max(
                    0, min(avail_stills, int(st.session_state["sc_preview_max_stills_slider"]))
                )
                chosen_max_stills = int(
                    pr2.slider(
                        f"📷 Aantal stills in render (max {avail_stills})",
                        min_value=0,
                        max_value=avail_stills,
                        step=1,
                        key="sc_preview_max_stills_slider",
                    )
                )
            else:
                chosen_max_stills = int(
                    pr2.slider(
                        f"📷 Aantal stills in render (max {avail_stills})",
                        min_value=0,
                        max_value=avail_stills,
                        value=cur_max_s,
                        step=1,
                        key="sc_preview_max_stills_slider",
                    )
                )
            st.session_state["preview_max_stills"] = chosen_max_stills
            st.session_state["preview_stills_pct"] = int(round(100 * chosen_max_stills / avail_stills))
        else:
            chosen_max_stills = 0
            st.session_state["preview_max_stills"] = 0
            st.session_state["preview_stills_pct"] = 0
            pr2.caption("📷 Alleen video's actief (0 stills)")

        has_active_stills = avail_stills >= 1 and chosen_max_stills > 0

        clip_sec = float(
            pr3.slider(
                "🎬 Video-duur (sec)",
                0.6,
                5.0,
                float(st.session_state.get("sc_preview_clip_sec", st.session_state.get("preview_clip_sec", 1.8))),
                0.2,
                key="sc_preview_clip_sec",
            )
        )
        st.session_state["preview_clip_sec"] = clip_sec

        res_opts = list(PREVIEW_RESOLUTIONS.keys())
        cur_res = st.session_state.get("preview_res_key", "640x360")
        if cur_res not in res_opts:
            cur_res = "640x360"
        if st.session_state.get("sc_preview_res_sel") not in res_opts:
            st.session_state["sc_preview_res_sel"] = cur_res

        if has_active_stills:
            still_sec = float(
                pr4.slider(
                    "📷 Still-duur (sec)",
                    0.6,
                    5.0,
                    float(st.session_state.get("sc_preview_still_sec", st.session_state.get("preview_still_sec", 1.8))),
                    0.2,
                    key="sc_preview_still_sec",
                )
            )
            st.session_state["preview_still_sec"] = still_sec

            ps1, ps2 = st.columns([1.5, 1.3])
            motion_opts = ["auto"] + list(STILL_MOTION_PROFILES.keys())
            cur_motion = st.session_state.get("preview_still_motion", "auto")
            if cur_motion not in motion_opts:
                cur_motion = "auto"
            if st.session_state.get("sc_preview_still_motion_sel") not in motion_opts:
                st.session_state["sc_preview_still_motion_sel"] = cur_motion
            still_motion = ps1.selectbox(
                "🎞️ Still-beweging (Ken Burns / Dolly — alleen stills)",
                motion_opts,
                index=motion_opts.index(str(st.session_state["sc_preview_still_motion_sel"])),
                format_func=lambda k: "Auto (per clip / 35mm Push-In)" if k == "auto" else STILL_MOTION_PROFILES[k]["label"],
                key="sc_preview_still_motion_sel",
            )
            st.session_state["preview_still_motion"] = still_motion

            res_key = ps2.selectbox(
                "🖥️ Preview Resolutie",
                res_opts,
                index=res_opts.index(str(st.session_state["sc_preview_res_sel"])),
                format_func=lambda k: PREVIEW_RESOLUTIONS[k][0],
                key="sc_preview_res_sel",
            )
        else:
            still_sec = float(st.session_state.get("preview_still_sec", 1.8))
            still_motion = str(st.session_state.get("preview_still_motion", "auto"))
            res_key = pr4.selectbox(
                "🖥️ Preview Resolutie",
                res_opts,
                index=res_opts.index(str(st.session_state["sc_preview_res_sel"])),
                format_func=lambda k: PREVIEW_RESOLUTIONS[k][0],
                key="sc_preview_res_sel",
            )

        st.session_state["preview_res_key"] = res_key
        res_wh = PREVIEW_RESOLUTIONS[res_key][1]

        preview_pool = select_assets_for_preview(
            raw_ordered,
            exclude_muted=True,
            max_stills=chosen_max_stills,
        )
        sc_pv_v = sum(1 for a in preview_pool[:48] if a.get("media_type") != "image")
        sc_pv_i = sum(1 for a in preview_pool[:48] if a.get("media_type") == "image")

        def _eff_dur(a: dict[str, Any]) -> float:
            if a.get("media_type") == "image":
                return still_sec
            tot = float(a.get("duration_sec") or 0.0)
            return min(clip_sec, max(0.5, tot)) if tot > 0.0 else clip_sec

        est_sec = round(sum(_eff_dur(a) for a in preview_pool[:48]), 1)
        sig_str = (
            f"{chosen_scope}|{clip_sec:.2f}|{still_sec:.2f}|{chosen_max_stills}|{still_motion}|{res_key}|"
            + ",".join(f"{a['file_id']}:{a.get('duration_sec') or 0}" for a in preview_pool[:48])
        )
        preview_sig = hashlib.sha1(sig_str.encode("utf-8")).hexdigest()[:12]

        ab1, ab2, ab3 = st.columns(3)
        if ab1.button(
            f"▶ Render MP4 Preview ({len(preview_pool[:48])} clips · ~{est_sec:.1f}s)",
            key="btn_preview_this_scene",
            type="primary",
            disabled=(len(preview_pool) == 0),
            use_container_width=True,
        ):
            fresh_assets = db.fetch_assets(conn)
            fresh_scenes = db.list_scenes(conn)
            fresh_raw = _ordered_for_scope(fresh_assets, fresh_scenes)
            fresh_avail_stills = sum(
                1 for a in fresh_raw if a.get("media_type") == "image" and not a.get("preview_muted")
            )
            fresh_max_s = min(chosen_max_stills, fresh_avail_stills)
            fresh_pool = select_assets_for_preview(
                fresh_raw,
                exclude_muted=True,
                max_stills=fresh_max_s,
            )
            if not fresh_pool:
                st.warning("Geen actieve clips in dit bereik (unmute clips of verhoog 'Aantal stills').")
            else:
                fresh_sig_str = (
                    f"{chosen_scope}|{clip_sec:.2f}|{still_sec:.2f}|{fresh_max_s}|{still_motion}|{res_key}|"
                    + ",".join(f"{a['file_id']}:{a.get('duration_sec') or 0}" for a in fresh_pool[:48])
                )
                fresh_sig = hashlib.sha1(fresh_sig_str.encode("utf-8")).hexdigest()[:12]
                out_p = config.CACHE_DIR / f"scene_preview_{fresh_sig}.mp4"
                cleanup_old_previews("scene_preview", out_p.name)
                pbar = st.progress(0.0, text="MP4 Preview renderen...")
                render_storyboard_preview(
                    fresh_pool[:48],
                    out_p,
                    clip_sec=clip_sec,
                    still_sec=still_sec,
                    resolution=res_wh,
                    still_motion_override=(None if still_motion == "auto" else still_motion),
                    exclude_muted=True,
                    progress_cb=lambda f, msg: pbar.progress(min(1.0, max(0.0, f)), text=msg),
                )
                st.session_state["scene_preview_path"] = str(out_p)
                st.session_state["scene_preview_sig"] = fresh_sig
                st.rerun()

        safe_sc_slug = safe_slug(scope_sc_name or active_sc or "vault")
        sc_hf_dir = config.HYPERFRAMES_STUDIO_DIR

        if ab2.button(
            "⚡ Open in HyperFrames Studio",
            key="btn_open_hf_studio",
            disabled=(len(preview_pool) == 0),
            use_container_width=True,
        ):
            res_hf = export_hyperframes_project(
                preview_pool[:48],
                sc_hf_dir,
                vault_dir=config.VAULT_DIR,
                scenes=scenes,
                project_name=f"{safe_sc_slug}_studio",
                width=res_wh[0],
                height=res_wh[1],
                fps=24,
                clip_sec=clip_sec,
                still_sec=still_sec,
                still_motion_override=(None if still_motion == "auto" else still_motion),
            )
            st.session_state["last_hyperframes_dir"] = res_hf["out_dir"]
            _render_hyperframes_export_warnings(res_hf)
            launch_res = launch_hyperframes_studio(Path(res_hf["out_dir"]), return_dict=True)
            if launch_res.get("ok"):
                url_hf = str(launch_res.get("url") or launch_res.get("message") or "").strip()
                port_hf = launch_res.get("port")
                st.session_state["last_hyperframes_url"] = url_hf
                st.session_state["last_hyperframes_port"] = port_hf
                port_suffix = f" (poort {port_hf})" if port_hf else ""
                st.success(f"HyperFrames Studio draait op: {url_hf}{port_suffix}")
            else:
                st.info(str(launch_res.get("message") or "Kon HyperFrames Studio niet starten."))

        if ab3.button(
            "🎬 Render via HyperFrames CLI",
            key="btn_render_hf_cli",
            disabled=(len(preview_pool) == 0),
            use_container_width=True,
        ):
            res_hf = export_hyperframes_project(
                preview_pool[:48],
                sc_hf_dir,
                vault_dir=config.VAULT_DIR,
                scenes=scenes,
                project_name=f"{safe_sc_slug}_studio",
                width=res_wh[0],
                height=res_wh[1],
                fps=24,
                clip_sec=clip_sec,
                still_sec=still_sec,
                still_motion_override=(None if still_motion == "auto" else still_motion),
            )
            st.session_state["last_hyperframes_dir"] = res_hf["out_dir"]
            _render_hyperframes_export_warnings(res_hf)
            out_hf_mp4 = config.EXPORTS_DIR / f"scene_{safe_sc_slug}_hf.mp4"
            with st.spinner("Deterministische HyperFrames render draaien..."):
                ok_r, msg_r = render_with_hyperframes_cli(Path(res_hf["out_dir"]), out_hf_mp4)
            if ok_r:
                st.session_state["scene_preview_path"] = msg_r
                st.session_state["scene_preview_sig"] = preview_sig
                st.success(f"HyperFrames render klaar: `{msg_r}`")
            else:
                st.info(msg_r)

        if not hf_rt.get("ready"):
            st.caption(
                "ℹ️ HyperFrames Studio/CLI gebruikt Node.js 22+ — draai eenmalig 'brew install node' "
                "(of ./install_to_mac_vault.sh). '▶ Render MP4 Preview' werkt altijd direct zonder Node."
            )

        hf_url = str(st.session_state.get("last_hyperframes_url") or "").strip()
        hf_port = st.session_state.get("last_hyperframes_port")
        if hf_url:
            port_lbl = f" (poort {hf_port})" if hf_port else ""
            st.caption(f"⚡ Actieve HyperFrames Studio URL{port_lbl}: {hf_url}")

        prev_path = st.session_state.get("scene_preview_path")
        if prev_path and Path(prev_path).exists() and st.session_state.get("scene_preview_sig") == preview_sig:
            st.caption(f"🟢 MP4 Preview ({res_wh[0]}×{res_wh[1]} · {len(preview_pool[:48])} clips: 🎬 {sc_pv_v} / 📷 {sc_pv_i} · ~{est_sec:.1f}s)")
            st.video(Path(prev_path).read_bytes(), format="video/mp4")
