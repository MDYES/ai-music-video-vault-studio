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
from ui.state import has_unsaved_settings, persist_now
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


def render_scanner_controls(conn, all_assets: list[dict[str, Any]], key_prefix: str = "sb") -> None:
    _ = all_assets
    reanalyze_all = bool(st.session_state.get(f"{key_prefix}_reanalyze_all", False))
    if st.button(
        "✨ Scan Clips (Nieuwe files + Motion & Kleur)",
        key=f"{key_prefix}_scan_btn",
        use_container_width=True,
        help="Zoek nieuwe clips in Downloads, 00_inbox & Vault en analyseer beweging, kleur en in-points.",
    ):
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
            prog.progress((idx + 1) / max(1, len(targets)), text=f"{idx + 1}/{max(1, len(targets))}: {item['filename']}")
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
        st.rerun()

    render_scan_feedback_banner(key_prefix=key_prefix)

    with st.expander("⚙️ Scan & Ingest opties", expanded=False):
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


def render_cloud_sync_panel(conn, key_prefix: str = "sb") -> None:
    kling_ok = cloud_sync.is_platform_connected("kling")
    flow_ok = cloud_sync.is_platform_connected("google_flow")
    sync_state = cloud_sync.load_sync_state()
    plats = sync_state.get("platforms") or {}

    with st.container(border=True):
        k_dot = "<span class='sync-dot-on'>● Kling</span>" if kling_ok else "<span class='sync-dot-off'>○ Kling</span>"
        f_dot = "<span class='sync-dot-on'>● Flow</span>" if flow_ok else "<span class='sync-dot-off'>○ Flow</span>"
        st.markdown(
            f"<div class='sync-status-row'><span>☁️ Cloud Sync</span><span>{k_dot} &nbsp; {f_dot}</span></div>",
            unsafe_allow_html=True,
        )

        if st.button(
            "🔄 Sync Kling & Flow → Vault",
            key=f"{key_prefix}_cloud_sync_btn",
            type="primary",
            use_container_width=True,
            help="Vergelijkt alle creaties + prompts uit Kling & Google Flow met catalog.db en haalt alleen ontbrekende bestanden binnen.",
        ):
            with st.spinner("Kling, Google Flow & Vault vergelijken (zonder duplicaten)..."):
                res = cloud_sync.sync_all_sources(conn, include_local_scan=True)
                fresh_after = db.fetch_assets(conn)
                for item in fresh_after:
                    if not item.get("analyzed_at"):
                        fp = config.VAULT_DIR / item["rel_path"]
                        if fp.exists():
                            ares = analyze_media_asset(fp, item.get("media_type") or "video")
                            if "error" not in ares:
                                db.update_asset_analysis(conn, item["file_id"], ares)
                db.sync_json_and_sidecar(conn)

            total_added = int(res.get("cloud_imported", 0)) + int(res.get("local_ingested", 0)) + int(res.get("local_discovered", 0))
            details: list[str] = []
            for p_key, p_lbl in (("kling", "Kling"), ("google_flow", "Google Flow")):
                p_res = (res.get("platforms") or {}).get(p_key) or {}
                st_code = p_res.get("status", "")
                if st_code == "needs_login":
                    details.append(f"{p_lbl}: niet verbonden — klik op 🔐 Koppel {p_lbl}")
                elif st_code == "missing_playwright":
                    details.append(f"{p_lbl}: Playwright ontbreekt in .venv")
                elif st_code == "ok":
                    details.append(
                        f"{p_lbl}: {p_res.get('found_remote', 0)} gevonden • "
                        f"{p_res.get('imported', 0)} nieuw • {p_res.get('duplicates', 0)} al in Vault • "
                        f"{p_res.get('prompts_enriched', 0)} prompts verrijkt"
                    )
                elif p_res.get("errors"):
                    details.append(f"{p_lbl}: {'; '.join(str(x) for x in p_res['errors'][:2])}")
            for note in (res.get("status_notes") or []):
                details.append(str(note))
            for err in (res.get("errors") or [])[:4]:
                if err not in details:
                    details.append(str(err))

            needs_login = res.get("needs_login") or []
            msg = (
                f"Sync klaar: {total_added} nieuw ({res.get('cloud_imported', 0)} cloud, "
                f"{res.get('local_ingested', 0) + res.get('local_discovered', 0)} lokaal), "
                f"{res.get('duplicates', 0)} al in Vault, {res.get('prompts_enriched', 0)} prompts verrijkt."
            )
            if needs_login:
                msg += f" • Koppel 1x: {', '.join(needs_login)}"
            has_issues = bool(res.get("errors") or needs_login)
            st.session_state["_cloud_sync_feedback"] = {
                "level": "warning" if has_issues else ("success" if total_added > 0 or res.get("prompts_enriched", 0) > 0 else "info"),
                "message": msg,
                "details": details,
            }
            st.rerun()

        c_k, c_f = st.columns(2)
        k_lbl = "↻ Kling" if kling_ok else "🔐 Koppel Kling"
        f_lbl = "↻ Flow" if flow_ok else "🔐 Koppel Flow"
        has_chrome = bool(cloud_sync.find_system_chrome())

        if c_k.button(k_lbl, key=f"{key_prefix}_conn_kling", use_container_width=True):
            if has_chrome:
                sres = cloud_sync.start_chrome_login("kling")
                if sres.get("started"):
                    st.session_state["_cloud_sync_feedback"] = {
                        "level": "info",
                        "message": (
                            "Echte Google Chrome geopend voor Kling — log in (Google-login of e-mail werkt hier normaal) "
                            "en klik daarna op '✅ Kling-login afronden'."
                        ),
                        "details": [],
                    }
                else:
                    st.session_state["_cloud_sync_feedback"] = {
                        "level": "warning",
                        "message": str(sres.get("error") or "Kon Google Chrome niet openen voor Kling."),
                        "details": [],
                    }
            else:
                with st.spinner("Kling browservenster geopend — log in en sluit dat venster zodra je je creaties ziet..."):
                    cres = cloud_sync.connect_platform_interactive("kling")
                if cres.get("connected"):
                    st.session_state["_cloud_sync_feedback"] = {
                        "level": "success",
                        "message": "Kling AI verbonden! Klik op 'Sync Kling & Flow → Vault' om je creaties op te halen.",
                        "details": [],
                    }
                else:
                    st.session_state["_cloud_sync_feedback"] = {
                        "level": "warning",
                        "message": str(cres.get("error") or "Kling login niet afgerond."),
                        "details": [
                            "Blokkeert Google het inloggen ('browser may not be secure')? "
                            "Installeer Google Chrome of log bij Kling in met e-mail + wachtwoord/code."
                        ],
                    }
            st.rerun()

        if c_f.button(f_lbl, key=f"{key_prefix}_conn_flow", use_container_width=True):
            if has_chrome:
                sres = cloud_sync.start_chrome_login("google_flow")
                if sres.get("started"):
                    st.session_state["_cloud_sync_feedback"] = {
                        "level": "info",
                        "message": (
                            "Echte Google Chrome geopend voor Google Flow — log in (Google-login of e-mail werkt hier normaal) "
                            "en klik daarna op '✅ Google Flow-login afronden'."
                        ),
                        "details": [],
                    }
                else:
                    st.session_state["_cloud_sync_feedback"] = {
                        "level": "warning",
                        "message": str(sres.get("error") or "Kon Google Chrome niet openen voor Google Flow."),
                        "details": [],
                    }
            else:
                with st.spinner("Google Flow browservenster geopend — log in en sluit dat venster zodra je je creaties ziet..."):
                    fres = cloud_sync.connect_platform_interactive("google_flow")
                if fres.get("connected"):
                    st.session_state["_cloud_sync_feedback"] = {
                        "level": "success",
                        "message": "Google Flow verbonden! Klik op 'Sync Kling & Flow → Vault' om je creaties op te halen.",
                        "details": [],
                    }
                else:
                    st.session_state["_cloud_sync_feedback"] = {
                        "level": "warning",
                        "message": str(fres.get("error") or "Google Flow login niet afgerond."),
                        "details": [
                            "Blokkeert Google het inloggen ('browser may not be secure')? "
                            "Installeer Google Chrome of log in via Chrome."
                        ],
                    }
            st.rerun()

        for p_key, p_lbl in (("kling", "Kling"), ("google_flow", "Google Flow")):
            if cloud_sync.get_pending_chrome_login(p_key):
                st.info(
                    f"🌐 Echte Google Chrome is open voor **{p_lbl}**. "
                    f"Log daar rustig in en klik daarna hieronder op **Afronden**."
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

        render_cloud_sync_feedback(key_prefix=key_prefix)

        with st.expander("⚙️ Sync-opties", expanded=False):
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


def render_sidebar(
    conn,
    active_page: str,
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    tracks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str, int]:
    sort_option = st.session_state.get("sort_option", db.SORT_OPTIONS[0])
    if sort_option not in db.SORT_OPTIONS:
        sort_option = db.SORT_OPTIONS[0]
    cols_per_row = int(st.session_state.get("cols_per_row", 3))
    filtered = db.sort_assets(all_assets, sort_option)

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

        dirty = has_unsaved_settings()
        saved_at = st.session_state.get("last_saved_at") or ""
        if dirty:
            if st.button("💾 Wijzigingen Opslaan", key="sidebar_save_settings_btn", type="primary", use_container_width=True):
                stamp = persist_now(conn)
                st.success(f"Instellingen bewaard om {stamp}!")
                st.rerun()
        elif saved_at:
            st.caption(f"✓ Instellingen bewaard ({saved_at})")

        if active_page == "vault":
            render_cloud_sync_panel(conn, key_prefix="vault_mcp")
            render_scanner_controls(conn, all_assets, key_prefix="vault_sb")

            with st.container(border=True):
                search_query = st.text_input("🔍 Zoek clip, prompt of @tag", "", key="vault_search_q")
                scene_filter_opts = ["Alle", "Niet ingedeeld"] + [s["name"] for s in scenes]
                scene_filter = st.selectbox("Scène", scene_filter_opts, key="vault_scene_flt")
                media_filter = st.selectbox("Mediatype", ["Alles", "video", "image"], key="vault_media_flt")

                with st.expander("🎛️ Meer filters & weergave", expanded=False):
                    sort_option = st.selectbox("Sorteer op", db.SORT_OPTIONS, index=db.SORT_OPTIONS.index(sort_option), key="vault_sort_sel")
                    st.session_state["sort_option"] = sort_option
                    min_rating = st.slider("Minimale sterren", 1, 5, 1, key="vault_min_rating")
                    shot_filter = st.selectbox(
                        "Shot-type",
                        ["Alle", "establishing", "wide", "medium", "close_up", "extreme_close_up", "insert", "pov", "over_shoulder", "unknown"],
                        key="vault_shot_flt",
                    )
                    only_incomplete = st.checkbox("Alleen zonder volledige beschrijving", value=False, key="vault_only_inc")
                    only_storyboarded = st.checkbox("Alleen ingedeelde clips (< 999)", value=False, key="vault_only_sb")
                    col_choices = [2, 3, 4]
                    if cols_per_row not in col_choices:
                        cols_per_row = 3
                    cols_per_row = st.radio("Kolommen", col_choices, index=col_choices.index(cols_per_row), horizontal=True, key="vault_cols_radio")
                    st.session_state["cols_per_row"] = cols_per_row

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

            if st.button("Exporteer AI Agent Selectie", use_container_width=True):
                db.export_agent_manifest(filtered, sort_option, scenes=scenes)
                st.success(f"{len(filtered)} clips geëxporteerd naar _catalog/agent_selection.json")

        elif active_page == "scene_studio":
            bak_info = db.inspect_backup_scenes(conn)
            if bak_info.get("has_recoverable"):
                st.info(
                    f"Backup gevonden: {bak_info['recoverable_scenes']} scènes / "
                    f"{bak_info['recoverable_assignments']} clip-koppelingen herstelbaar."
                )
                if st.button("♻️ Herstel scènes uit backup", key="sb_restore_scenes_btn", type="primary", use_container_width=True):
                    r_res = db.restore_scenes_from_backups(conn)
                    st.toast(
                        f"Hersteld: {r_res['restored_scenes']} scènes, "
                        f"{r_res['restored_assignments']} clip-koppelingen."
                    )
                    st.rerun()

            render_cloud_sync_panel(conn, key_prefix="sc_mcp")
            render_scanner_controls(conn, all_assets, key_prefix="sc_sb")

            tile_opts = ["compact", "normal", "large"]
            cur_ts = st.session_state.get("board_tile_size", "large")
            if cur_ts not in tile_opts:
                cur_ts = "large"
            sel_ts = st.radio(
                "Tegelgrootte",
                tile_opts,
                index=tile_opts.index(cur_ts),
                format_func=lambda k: {"compact": "Klein", "normal": "Normaal", "large": "Groot"}[k],
                horizontal=True,
                key="sc_tile_size_radio",
            )
            st.session_state["board_tile_size"] = sel_ts

            if scenes:
                with st.expander(f"Scènes ({len(scenes)})", expanded=False):
                    act_cnts: dict[str, int] = {}
                    for a in all_assets:
                        lbl = (a.get("scene_label") or "").strip()
                        if not a.get("preview_muted"):
                            act_cnts[lbl] = act_cnts.get(lbl, 0) + 1
                    for idx, sc in enumerate(scenes, start=1):
                        st.caption(f"**{idx}.** {sc['name']} ({act_cnts.get(sc['name'], 0)})")

        elif active_page == "music":
            if tracks:
                active_id = st.session_state.get("active_track_id") or tracks[0]["track_id"]
                cur_trk = next((t for t in tracks if t["track_id"] == active_id), tracks[0])
                st.caption(f"🎵 **{cur_trk['filename']}**  \n{cur_trk['bpm']:.1f} BPM • {cur_trk['duration_sec']:.1f}s")
            else:
                st.caption("Nog geen muziektrack geselecteerd.")
            render_scanner_controls(conn, all_assets, key_prefix="mus_sb")

        elif active_page == "director":
            pr_key = st.session_state.get("active_preset", "alchemist_auto")
            st.caption(f"**Preset:** {PRESETS.get(pr_key, PRESETS['alchemist_auto'])['label']}")
            s_pct = int((st.session_state.get("settings_dict") or {}).get("stills_ratio_target", 0))
            st.caption(f"**Stills:** {'Alleen video clips (0%)' if s_pct <= 0 else f'{s_pct}% gemixt'}")
            if tracks:
                active_id = st.session_state.get("active_track_id") or tracks[0]["track_id"]
                cur_trk = next((t for t in tracks if t["track_id"] == active_id), tracks[0])
                st.caption(f"🎵 {cur_trk['filename']} ({cur_trk['bpm']:.1f} BPM)")
            render_scanner_controls(conn, all_assets, key_prefix="dir_sb")

        elif active_page == "export":
            st.caption(f"**Project:** `{st.session_state.get('project_name', 'AI_Music_Video_01')}`")
            fmt_k = st.session_state.get("export_format_key", "yt_4k_24")
            st.caption(f"**Formaat:** {EXPORT_FORMATS.get(fmt_k, EXPORT_FORMATS['yt_4k_24'])['label']}")
            takes = st.session_state.get("takes") or {}
            st.caption(f"**Take:** {st.session_state.get('active_take_key', 'A')}" if takes else "Nog geen take gegenereerd")

    return filtered, sort_option, cols_per_row
