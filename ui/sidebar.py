"""Sidebar UI (contextual filters, Scan/Ingest controls, Kling & Flow Cloud Sync, and status banners)."""
from __future__ import annotations

from typing import Any

import streamlit as st

import cloud_sync
import config
import db
from edit_engine import PRESETS
from exporters import EXPORT_FORMATS
from ingest import run_full_scan, run_ingest
from ui.state import (
    TILE_SIZE_LABELS,
    TILE_SIZE_OPTIONS,
    has_unsaved_settings,
    persist_now,
    resolve_tile_size_metrics,
)
from video_analyzer import analyze_media_asset


def render_scan_feedback_banner(key_prefix: str = "sb") -> None:
    fb = st.session_state.get("_scan_feedback")
    if not isinstance(fb, dict) or not fb.get("message"):
        return
    level = fb.get("level", "success")
    msg = str(fb["message"])
    if level == "warning":
        st.warning(msg)
    elif level == "info":
        st.info(msg)
    else:
        st.success(msg)
    errs = fb.get("errors") or []
    if errs:
        with st.expander(f"Details ({len(errs)} meldingen)", expanded=False):
            for err in errs[:12]:
                st.caption(f"• {err}")
    if st.button("Verberg melding", key=f"{key_prefix}_clear_fb", use_container_width=True):
        st.session_state["_scan_feedback"] = None
        st.rerun()


def render_cloud_sync_feedback(key_prefix: str = "cs") -> None:
    fb = st.session_state.get("_cloud_sync_feedback")
    if not isinstance(fb, dict) or not fb.get("message"):
        return
    level = fb.get("level", "info")
    msg = str(fb["message"])
    if level == "warning":
        st.warning(msg)
    elif level == "error":
        st.error(msg)
    elif level == "success":
        st.success(msg)
    else:
        st.info(msg)
    details = fb.get("details") or []
    for line in details[:8]:
        st.caption(f"• {line}")
    if st.button("Sluit sync-melding", key=f"{key_prefix}_clear_cs_fb", use_container_width=True):
        st.session_state["_cloud_sync_feedback"] = None
        st.rerun()


def render_ingest_btn(key_prefix: str = "sb") -> None:
    if st.button(
        "📥 Ingest Downloads & 00_inbox",
        key=f"{key_prefix}_ingest_btn",
        use_container_width=True,
        help="Verwerk nieuwe AI-video's/stills uit Downloads + 00_inbox en werk catalog.db direct bij.",
    ):
        with st.spinner("Downloads & 00_inbox verwerken..."):
            res = run_ingest(notify_mac=False)
        errs = list(res.get("errors") or [])
        msg = (
            f"Ingest klaar: {res['ingested']} nieuw, {res['duplicates']} duplicaten, "
            f"{res['audio_moved']} audio naar 04_audio_stems."
        )
        st.session_state["_scan_feedback"] = {
            "level": "warning" if errs else "success",
            "message": msg,
            "errors": errs,
        }
        st.rerun()


def _execute_clip_scan(conn, *, reanalyze_all: bool) -> None:
    """Scan Downloads, 00_inbox, and Vault folders, analyze motion/color, and store scan feedback."""
    with st.spinner("Nieuwe files & Vault-mappen scannen..."):
        scan_res = run_full_scan(
            notify_mac=False,
            include_local_mcp=True,
        )
    fresh_assets = db.fetch_assets(conn)
    targets = fresh_assets if reanalyze_all else [a for a in fresh_assets if not a.get("analyzed_at")]
    prog = st.progress(0.0, text="Clips analyseren...")
    done = 0
    scan_errors: list[str] = list(scan_res.get("errors") or [])
    for idx, item in enumerate(targets):
        full_p = config.VAULT_DIR / item["rel_path"]
        if not full_p.exists():
            scan_errors.append(f"Bestand ontbreekt: {item['filename']}")
        else:
            res = analyze_media_asset(full_p, item.get("media_type") or "video")
            if "error" not in res:
                db.update_asset_analysis(conn, item["file_id"], res)
                done += 1
            else:
                scan_errors.append(f"{item['filename']}: {res['error']}")
        prog.progress(
            (idx + 1) / max(1, len(targets)),
            text=f"{idx + 1}/{max(1, len(targets))}: {item['filename']}",
        )
    db.sync_json_and_sidecar(conn)
    total_new = (
        int(scan_res.get("ingested", 0))
        + int(scan_res.get("discovered", 0))
        + int(scan_res.get("mcp_imported", 0))
    )
    dups = int(scan_res.get("duplicates", 0))
    enriched = int(scan_res.get("prompts_enriched", 0))
    msg = (
        f"Scan klaar: {total_new} nieuw ({scan_res.get('ingested', 0)} ingest, "
        f"{scan_res.get('discovered', 0)} vault, {scan_res.get('mcp_imported', 0)} MCP), "
        f"{dups} duplicaten, {done}/{len(targets)} geanalyseerd"
    )
    if enriched:
        msg += f", {enriched} prompts verrijkt"
    msg += "."
    st.session_state["_scan_feedback"] = {
        "level": "warning" if scan_errors else "success",
        "message": msg,
        "errors": scan_errors,
    }


def render_scanner_controls(conn, all_assets: list[dict[str, Any]], key_prefix: str = "sb") -> None:
    _ = all_assets
    reanalyze_all = bool(st.session_state.get(f"{key_prefix}_reanalyze_all", False))
    if st.button(
        "🎨 Scan clips (Motion & Kleur)",
        key=f"{key_prefix}_scan_btn",
        use_container_width=True,
        help="Zoek nieuwe clips in Downloads, 00_inbox & Vault en analyseer beweging, kleur en in-points.",
    ):
        _execute_clip_scan(conn, reanalyze_all=reanalyze_all)
        st.rerun()

    render_scan_feedback_banner(key_prefix=key_prefix)

    with st.expander("📥 Scan & Ingest opties", expanded=False):
        st.checkbox(
            "Her-analyseer ook al gescande clips",
            value=False,
            key=f"{key_prefix}_reanalyze_all",
        )
        render_ingest_btn(key_prefix=key_prefix)
        st.caption(
            "Scant automatisch Downloads, 00_inbox en je Vault-mappen op nieuwe bestanden, "
            "voorkomt duplicaten en berekent beweging (Auto E), beste in-point en kleur."
        )


def _finalize_cloud_sync_result(conn, res: dict[str, Any]) -> None:
    """Analyze newly imported cloud assets and store structured feedback in session_state."""
    fresh_after = db.fetch_assets(conn)
    for item in fresh_after:
        if not item.get("analyzed_at"):
            fp = config.VAULT_DIR / item["rel_path"]
            if fp.exists():
                ares = analyze_media_asset(fp, item.get("media_type") or "video")
                if "error" not in ares:
                    db.update_asset_analysis(conn, item["file_id"], ares)
    db.sync_json_and_sidecar(conn)

    plats_res = res.get("platforms") or {}
    found_n = int(res.get("found_remote", 0))
    cloud_new = int(res.get("cloud_imported", 0))
    plat_dups = sum(int((p or {}).get("duplicates", 0)) for p in plats_res.values() if isinstance(p, dict))
    in_vault_n = plat_dups if plats_res else int(res.get("duplicates", 0))
    local_new = int(res.get("local_ingested", 0)) + int(res.get("local_discovered", 0))
    total_added = cloud_new + local_new

    details: list[str] = []
    for p_key, p_lbl in (("kling", "Kling"), ("google_flow", "Google Flow")):
        p_res = plats_res.get(p_key) or {}
        st_code = p_res.get("status", "")
        if st_code == "needs_login":
            details.append(f"{p_lbl}: nog niet ingelogd — klik op 🔑 Inloggen & Direct Syncen (Kling & Flow)")
        elif st_code == "missing_playwright":
            details.append(f"{p_lbl}: Playwright ontbreekt in .venv")
        elif st_code == "ok":
            details.append(
                f"{p_lbl}: {p_res.get('found_remote', 0)} eigen creaties • "
                f"{p_res.get('duplicates', 0)} al in Vault • "
                f"{p_res.get('imported', 0)} nieuw gedownload • "
                f"{p_res.get('prompts_enriched', 0)} prompts verrijkt"
            )
        elif p_res.get("errors"):
            details.append(f"{p_lbl}: {'; '.join(str(x) for x in p_res['errors'][:2])}")
    for note in (res.get("status_notes") or []):
        note_s = str(note)
        if note_s and note_s not in details:
            details.append(note_s)
    for err in (res.get("errors") or [])[:4]:
        err_s = str(err)
        if err_s and err_s not in details:
            details.append(err_s)

    needs_login = res.get("needs_login") or []
    msg = (
        f"Gevonden: {found_n} eigen creaties • {in_vault_n} al in Vault • {cloud_new} nieuw gedownload"
    )
    extra_parts: list[str] = []
    if local_new > 0:
        extra_parts.append(f"{local_new} lokaal nieuw")
    if int(res.get("prompts_enriched", 0)) > 0:
        extra_parts.append(f"{int(res.get('prompts_enriched', 0))} prompts verrijkt")
    if extra_parts:
        msg += f" ({', '.join(extra_parts)})"
    if needs_login:
        msg += f" • Login nog nodig: {', '.join(needs_login)}"

    has_issues = bool(res.get("errors") or needs_login)
    st.session_state["_cloud_sync_feedback"] = {
        "level": "warning" if has_issues else ("success" if total_added > 0 or res.get("prompts_enriched", 0) > 0 else "info"),
        "message": msg,
        "details": details,
    }


def render_cloud_sync_panel(
    conn,
    key_prefix: str = "sb",
    *,
    use_border: bool = True,
    show_nested_options_expander: bool = True,
    show_feedback: bool = True,
) -> None:
    kling_ok = cloud_sync.is_platform_connected("kling")
    flow_ok = cloud_sync.is_platform_connected("google_flow")
    sync_state = cloud_sync.load_sync_state()
    plats = sync_state.get("platforms") or {}

    def _render_sync_auto_footer() -> None:
        cur_auto = bool(st.session_state.get("auto_sync_on_startup", False))
        new_auto = st.checkbox(
            "⚡ Auto-sync bij opstarten",
            value=cur_auto,
            key=f"{key_prefix}_auto_sync_chk",
            help="Synchroniseert automatisch op de achtergrond bij openen van de studio.",
        )
        if new_auto != cur_auto:
            st.session_state["auto_sync_on_startup"] = new_auto
            persist_now(conn)
            st.rerun()

        last_k = ((plats.get("kling") or {}).get("last_sync_at") or "")[:16].replace("T", " ")
        last_f = ((plats.get("google_flow") or {}).get("last_sync_at") or "")[:16].replace("T", " ")
        st.caption(f"Laatste sync — Kling: {last_k or '—'} • Flow: {last_f or '—'}")

    def _render_body() -> None:
        k_dot = "<span class='sync-dot-on'>● Kling</span>" if kling_ok else "<span class='sync-dot-off'>○ Kling</span>"
        f_dot = "<span class='sync-dot-on'>● Flow</span>" if flow_ok else "<span class='sync-dot-off'>○ Flow</span>"
        st.markdown(
            f"<div class='sync-status-row'><span>☁️ Cloud Sync</span><span>{k_dot} &nbsp; {f_dot}</span></div>",
            unsafe_allow_html=True,
        )
        live_status_slot = st.empty() if hasattr(st, "empty") else st

        def _on_live_progress(ev: dict[str, Any]) -> None:
            phase = str(ev.get("phase") or "")
            txt = str(ev.get("message") or "").strip()
            if not txt:
                return
            if phase == "done":
                live_status_slot.success(f"✅ {txt}")
            else:
                live_status_slot.info(f"⏳ {txt}")

        if st.button(
            "🔄 Sync Kling & Flow → Vault",
            key=f"{key_prefix}_cloud_sync_btn",
            type="primary",
            use_container_width=True,
            help="Vergelijkt uitsluitend jouw eigen creaties + prompts uit Kling & Google Flow met catalog.db en haalt alleen ontbrekende bestanden binnen. Opent automatisch Chrome als inloggen nodig is.",
        ):
            live_status_slot.info("⏳ Kling, Google Flow & Vault controleren…")
            with st.spinner("Kling, Google Flow & Vault vergelijken (uitsluitend eigen creaties)..."):
                res = cloud_sync.sync_all_sources(
                    conn,
                    include_local_scan=True,
                    allow_interactive_login=True,
                    progress_cb=_on_live_progress,
                )
                _finalize_cloud_sync_result(conn, res)
            st.rerun()

        if st.button(
            "🔑 Inloggen & Direct Syncen (Kling & Flow)",
            key=f"{key_prefix}_login_and_sync_btn",
            use_container_width=True,
            help="Opent Google Chrome met Kling (user-assets/materials) & Google Flow, detecteert automatisch zodra je bent ingelogd en vergelijkt + synchroniseert direct je nieuwe eigen creaties naar de Vault.",
        ):
            live_status_slot.info(
                "⏳ Wachten op login in Chrome… zodra je bent ingelogd start de vergelijking en sync automatisch"
            )
            with st.spinner("Wachten op login in Chrome & direct synchroniseren..."):
                res = cloud_sync.login_and_sync_all(
                    conn,
                    sources=("kling", "google_flow"),
                    include_local_scan=True,
                    timeout_sec=300,
                    poll_interval_sec=2.0,
                    progress_cb=_on_live_progress,
                )
                _finalize_cloud_sync_result(conn, res)
            st.rerun()

        for p_key, p_lbl in (("kling", "Kling"), ("google_flow", "Google Flow")):
            if cloud_sync.get_pending_chrome_login(p_key):
                st.info(
                    f"🌐 Echte Google Chrome is open voor **{p_lbl}**. "
                    f"Log daar rustig in of klik hieronder op **Afronden**."
                )
                fc1, fc2 = st.columns([3, 1])
                if fc1.button(
                    f"✅ {p_lbl}-login afronden",
                    key=f"{key_prefix}_finish_{p_key}",
                    type="primary",
                    use_container_width=True,
                ):
                    fres = cloud_sync.finish_chrome_login(p_key)
                    if fres.get("connected"):
                        st.session_state["_cloud_sync_feedback"] = {
                            "level": "success",
                            "message": f"{p_lbl} verbonden via Chrome! Klik op 'Sync Kling & Flow → Vault' om op te halen.",
                            "details": [],
                        }
                    else:
                        st.session_state["_cloud_sync_feedback"] = {
                            "level": "warning",
                            "message": str(fres.get("error") or f"{p_lbl} Chrome-login nog niet afgerond."),
                            "details": [],
                        }
                    st.rerun()
                if fc2.button(
                    "✖️",
                    key=f"{key_prefix}_cancel_{p_key}",
                    use_container_width=True,
                    help="Annuleer lopende Chrome-login",
                ):
                    cloud_sync.cancel_chrome_login(p_key)
                    st.rerun()

        if show_feedback:
            render_cloud_sync_feedback(key_prefix=key_prefix)

        if show_nested_options_expander:
            with st.expander("⚙️ Sync-opties", expanded=False):
                _render_sync_auto_footer()
        else:
            _render_sync_auto_footer()

    if use_border:
        with st.container(border=True):
            _render_body()
    else:
        _render_body()


def render_sidebar(
    conn,
    active_page: str,
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    tracks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str, int]:
    _ = tracks
    default_sort = st.session_state.get("_flt_sort") or st.session_state.get("sort_option") or db.SORT_OPTIONS[0]
    if default_sort not in db.SORT_OPTIONS:
        default_sort = db.SORT_OPTIONS[0]

    scene_filter_opts = ["Alle", "Niet ingedeeld"] + [s["name"] for s in scenes]
    media_opts = ["Alles", "video", "image"]
    shot_opts = [
        "Alle",
        "establishing",
        "wide",
        "medium",
        "close_up",
        "extreme_close_up",
        "insert",
        "pov",
        "over_shoulder",
        "unknown",
    ]

    # Maintain non-widget shadow filter keys so filters survive switching to scene_studio
    search_query = str(st.session_state.get("_flt_search_q", st.session_state.get("sb_search_q", "")) or "")
    scene_filter = str(st.session_state.get("_flt_scene", st.session_state.get("sb_scene_flt", "Alle")) or "Alle")
    if scene_filter not in scene_filter_opts:
        scene_filter = "Alle"
    media_filter = str(st.session_state.get("_flt_media", st.session_state.get("sb_media_flt", "Alles")) or "Alles")
    if media_filter not in media_opts:
        media_filter = "Alles"
    sort_option = default_sort
    try:
        min_rating = max(1, min(5, int(st.session_state.get("_flt_min_rating", st.session_state.get("sb_min_rating", 1)) or 1)))
    except (TypeError, ValueError):
        min_rating = 1
    shot_filter = str(st.session_state.get("_flt_shot", st.session_state.get("sb_shot_flt", "Alle")) or "Alle")
    if shot_filter not in shot_opts:
        shot_filter = "Alle"
    only_incomplete = bool(st.session_state.get("_flt_only_inc", st.session_state.get("sb_only_inc", False)))
    only_storyboarded = bool(st.session_state.get("_flt_only_sb", st.session_state.get("sb_only_sb", False)))

    st.session_state["_flt_search_q"] = search_query
    st.session_state["_flt_scene"] = scene_filter
    st.session_state["_flt_media"] = media_filter
    st.session_state["_flt_sort"] = sort_option
    st.session_state["_flt_min_rating"] = min_rating
    st.session_state["_flt_shot"] = shot_filter
    st.session_state["_flt_only_inc"] = only_incomplete
    st.session_state["_flt_only_sb"] = only_storyboarded

    tile_sz, cols_per_row, board_tile_sz = resolve_tile_size_metrics(
        st.session_state.get("tile_size")
        or st.session_state.get("board_tile_size")
        or st.session_state.get("cols_per_row", 3)
    )
    st.session_state["tile_size"] = tile_sz
    st.session_state["cols_per_row"] = cols_per_row
    st.session_state["board_tile_size"] = board_tile_sz

    with st.sidebar:
        n_vids = sum(1 for a in all_assets if a.get("media_type") == "video")
        n_imgs = sum(1 for a in all_assets if a.get("media_type") == "image")
        n_ana = sum(1 for a in all_assets if a.get("analyzed_at"))
        st.markdown(
            "<div class='studio-brand'>"
            "<div class='studio-brand-title'>AI Video Vault</div>"
            "<div class='studio-brand-sub'>HyperFrames Montage Studio</div>"
            "</div>"
            f"<div class='sidebar-stat-strip'><span>🎬 {n_vids}</span><span>·</span>"
            f"<span>📷 {n_imgs}</span><span>·</span><span>✓ {n_ana}/{len(all_assets)}</span></div>",
            unsafe_allow_html=True,
        )

        render_scan_feedback_banner(key_prefix="sb")
        render_cloud_sync_feedback(key_prefix="sb")

        # 1. Opslaan
        with st.expander("💾 Wijzigingen opslaan", expanded=False):
            dirty = has_unsaved_settings()
            saved_at = st.session_state.get("last_saved_at") or ""
            if dirty:
                st.caption("● Niet-opgeslagen studio-instellingen.")
            elif saved_at:
                st.caption(f"✓ Instellingen bewaard ({saved_at})")
            else:
                st.caption("Alle instellingen actueel.")
            if st.button(
                "💾 Wijzigingen opslaan",
                key="sidebar_save_settings_btn",
                type="primary" if dirty else "secondary",
                use_container_width=True,
            ):
                stamp = persist_now(conn)
                st.success(f"Instellingen bewaard om {stamp}!")
                st.rerun()
            if st.button("Exporteer AI Agent Selectie", key="sb_export_agent_btn", use_container_width=True):
                cur_sort = str(st.session_state.get("_flt_sort") or st.session_state.get("sb_sort_sel") or sort_option)
                if cur_sort not in db.SORT_OPTIONS:
                    cur_sort = db.SORT_OPTIONS[0]
                cur_filtered = db.filter_assets(
                    all_assets,
                    media_filter=str(st.session_state.get("_flt_media") or st.session_state.get("sb_media_flt") or "Alles"),
                    min_rating=int(st.session_state.get("_flt_min_rating") or st.session_state.get("sb_min_rating") or 1),
                    shot_filter=str(st.session_state.get("_flt_shot") or st.session_state.get("sb_shot_flt") or "Alle"),
                    scene_filter=str(st.session_state.get("_flt_scene") or st.session_state.get("sb_scene_flt") or "Alle"),
                    only_incomplete=bool(st.session_state.get("_flt_only_inc", st.session_state.get("sb_only_inc", False))),
                    only_storyboarded=bool(st.session_state.get("_flt_only_sb", st.session_state.get("sb_only_sb", False))),
                    search_query=str(st.session_state.get("_flt_search_q") or st.session_state.get("sb_search_q") or ""),
                )
                cur_filtered = db.sort_assets(cur_filtered, cur_sort)
                db.export_agent_manifest(cur_filtered, cur_sort, scenes=scenes)
                st.success(f"{len(cur_filtered)} clips geëxporteerd naar _catalog/agent_selection.json")

        # 2. Sync opties
        with st.expander("🔄 Sync opties", expanded=False):
            render_cloud_sync_panel(
                conn,
                key_prefix="sb_mcp",
                use_border=False,
                show_nested_options_expander=False,
                show_feedback=False,
            )

        # 3. Scan clips (Motion & Kleur)
        with st.expander("🎨 Scan clips (Motion & Kleur)", expanded=False):
            reanalyze_all = st.checkbox(
                "Her-analyseer ook al gescande clips",
                value=bool(st.session_state.get("sb_reanalyze_all", False)),
                key="sb_reanalyze_all",
            )
            if st.button(
                "🎨 Scan clips (Motion & Kleur)",
                key="sb_scan_clips_btn",
                use_container_width=True,
                help="Zoek nieuwe clips in Downloads, 00_inbox & Vault en analyseer beweging, kleur en in-points.",
            ):
                _execute_clip_scan(conn, reanalyze_all=bool(reanalyze_all))
                st.rerun()
            st.caption("Analyseert beweging (Auto E), beste in-point en dominante kleur.")

        # 4. Scan & Ingest opties
        with st.expander("📥 Scan & Ingest opties", expanded=False):
            render_ingest_btn(key_prefix="sb")
            st.caption("Verwerkt nieuwe media uit Downloads en 00_inbox zonder duplicaten.")

        # 5. Zoeken / Filters (hidden on Scène-Studio)
        if active_page != "scene_studio":
            if "sb_search_q" not in st.session_state:
                st.session_state["sb_search_q"] = search_query
            if st.session_state.get("sb_scene_flt") not in scene_filter_opts:
                st.session_state["sb_scene_flt"] = scene_filter
            if st.session_state.get("sb_media_flt") not in media_opts:
                st.session_state["sb_media_flt"] = media_filter
            if st.session_state.get("sb_sort_sel") not in db.SORT_OPTIONS:
                st.session_state["sb_sort_sel"] = sort_option
            if "sb_min_rating" not in st.session_state:
                st.session_state["sb_min_rating"] = min_rating
            if st.session_state.get("sb_shot_flt") not in shot_opts:
                st.session_state["sb_shot_flt"] = shot_filter
            if "sb_only_inc" not in st.session_state:
                st.session_state["sb_only_inc"] = only_incomplete
            if "sb_only_sb" not in st.session_state:
                st.session_state["sb_only_sb"] = only_storyboarded

            with st.expander("🔍 Zoeken / Filters", expanded=False):
                search_query = st.text_input("Zoek clip, prompt of @tag", key="sb_search_q")
                scene_filter = st.selectbox("Scène", scene_filter_opts, key="sb_scene_flt")
                media_filter = st.selectbox("Mediatype", media_opts, key="sb_media_flt")
                sort_option = st.selectbox("Sorteer op", db.SORT_OPTIONS, key="sb_sort_sel")
                min_rating = st.slider("Minimale sterren", 1, 5, key="sb_min_rating")
                shot_filter = st.selectbox("Shot-type", shot_opts, key="sb_shot_flt")
                only_incomplete = st.checkbox("Alleen zonder volledige beschrijving", key="sb_only_inc")
                only_storyboarded = st.checkbox("Alleen ingedeelde clips (< 999)", key="sb_only_sb")

            st.session_state["sort_option"] = sort_option
            st.session_state["_flt_search_q"] = search_query
            st.session_state["_flt_scene"] = scene_filter
            st.session_state["_flt_media"] = media_filter
            st.session_state["_flt_sort"] = sort_option
            st.session_state["_flt_min_rating"] = min_rating
            st.session_state["_flt_shot"] = shot_filter
            st.session_state["_flt_only_inc"] = only_incomplete
            st.session_state["_flt_only_sb"] = only_storyboarded

        filtered = db.filter_assets(
            all_assets,
            media_filter=media_filter,
            min_rating=min_rating,
            shot_filter=shot_filter,
            scene_filter=scene_filter,
            only_incomplete=only_incomplete,
            only_storyboarded=only_storyboarded,
            search_query=search_query,
        )
        filtered = db.sort_assets(filtered, sort_option)

        # 6. Tegelgrootte
        with st.expander("📐 Tegelgrootte", expanded=False):
            sel_tile = st.radio(
                "Grootte in Media Vault & Scène-Studio",
                list(TILE_SIZE_OPTIONS),
                index=list(TILE_SIZE_OPTIONS).index(tile_sz),
                format_func=lambda k: TILE_SIZE_LABELS.get(k, k),
                horizontal=True,
                key="sb_tile_size_radio",
            )
            next_sz, next_cols, next_board_sz = resolve_tile_size_metrics(sel_tile)
            st.session_state["tile_size"] = next_sz
            st.session_state["cols_per_row"] = next_cols
            st.session_state["board_tile_size"] = next_board_sz
            cols_per_row = next_cols
            st.caption(f"Media Vault & Scène-Studio: {next_cols} kolommen ({TILE_SIZE_LABELS[next_sz]})")

    return filtered, sort_option, cols_per_row
