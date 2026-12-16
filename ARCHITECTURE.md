# ARCHITECTURE.md — AI Music Video Vault Studio

## 1. Overzicht & Tech Stack
Lokale media-vault en montagestudio voor het synchroniseren, indexeren, analyseren en monteren van AI-videoclips en stills (o.a. Kling AI & Google Flow) met export naar DaVinci Resolve 4K en HyperFrames.
- **Runtime & UI:** Python 3.9+ (`_catalog/.venv` op macOS), Streamlit `1.50.0` (`_catalog/studio_ui.py`), Plotly `7.1.0`, custom HTML/JS NLE component (`components/drag_sorter/index.html`)
- **Database & Media:** SQLite (`_catalog/catalog.db`), OpenCV (`cv2`), PyAV (`av`), Pillow, `librosa`/`soundfile`/`scipy`/`numpy`, `ffmpeg`/`ffprobe`
- **Cloud Sync & Export:** Playwright `1.60.0` + Chrome CDP (`127.0.0.1:9222`), lokale HTTP Range server (`media_server.py`), centrale `TimelineState` (`timeline_state.py`), Kdenlive MLT XML & `melt` (`mlt_bridge.py`), DaVinci Resolve Free FCPXML 1.10 (`fcpxml_exporter.py`), `@heygen/hyperframes` CLI (Node 22+)

---

## 2. Mappenstructuur & Modules
*Vault-root (`/Users/marc/Documents/ai_music_video_vault/`) bevat de media; `_catalog/` is de Git-repository (`MDYES/ai-music-video-vault-studio`). Lees uitsluitend de module die relevant is voor de huidige taak.*

### Vault-mappen (bovenliggende root)
`00_inbox/` (drop-zone + `kling/`, `google_flow/`) · `01_references/` (`characters/`, `environments/`, `style_looks/`) · `02_stills_keyframes/` (stills + `.txt` sidecars) · `03_video_clips/uncategorized_broll/` (clips + `.txt` sidecars) · `04_audio_stems/` (muziek) · `05_exports/` (FCPXML, MP4, verse `hf_studio_<timestamp>/`) · `Open_Video-Vault.command` (launcher -> `:8501`)

### Code & Data in `_catalog/`
| Pad (relatief aan `_catalog/`) | Verantwoordelijkheid | Belangrijkste functies / entrypoints |
| :--- | :--- | :--- |
| `config.py` | Dynamische Vault/Catalog-paden (`AI_VAULT_DIR`, `HYPERFRAMES_STUDIO_PREFIX`, legacy `HYPERFRAMES_STUDIO_DIR`) & mappeninit | `resolve_paths()`, `build_hyperframes_studio_dir()`, `ensure_dirs()` |
| `db.py` | SQLite-connectie, macOS/iCloud-safe PRAGMAs (`DELETE`, `busy_timeout=30000`, `RLock`, 5× retry, auto-migratie naar `~/.ai_music_video_vault/catalog.db`), migraties, CRUD, backups | `resolve_db_path()`, `get_conn()`, `get_db_version()`, `fetch_assets()`, `list_scenes()`, `assign_asset_scene()`, `update_asset_fields()`, `apply_board_layout()`, `delete_media_asset()`, `find_asset_by_source_or_hash()`, `enrich_asset_prompt_if_better()`, `save_music_track()`, `save_edit_project()`, `load_studio_settings()`, `save_studio_settings()`, `get_scene_story_analysis()`, `save_scene_story_analysis()`, `export_agent_manifest()`, `cleanup_uncategorized_cloud_sync_assets()` |
| `cloud_sync.py` | Dunne facade & CLI-entrypoint voor Kling/Flow sync (re-exporteert publieke API) | `sync_all_sources()`, `reconcile_cloud_items()`, `sync_platform()`, `login_and_sync_all()`, `main()` |
| `sync_common.py` | Gedeelde Chrome CDP/Playwright-helpers, media-validatie, DB-dedup & sync-runners | `PLATFORM_ADAPTERS`, `register_platform_adapter()`, `reconcile_cloud_items()`, `validate_downloaded_media_file()`, `start_chrome_login()`, `finish_chrome_login()`, `sync_all_sources()`, `run_cli_main()` |
| `sync_kling.py` | Kling.ai URL/preset-filters, MCP/payload-parsing, scraping & debug-logging | `extract_kling_assets_from_payloads()`, `is_kling_personal_api_url()`, `extract_kling_work_id_from_url()`, `summarize_intercepted_kling_endpoints()`, `_collect_kling_page_assets()` |
| `sync_flow.py` | Google Flow URL/showcase-filters, payload-extractie, landing-skip & scraping | `extract_flow_assets_from_payloads()`, `is_flow_personal_project_url()`, `is_flow_personal_api_url()`, `_advance_flow_past_landing_page()`, `_collect_flow_page_assets()` |
| `mcp_importer.py` | Normalisatie, download & import van MCP/cloud payloads en lokale MCP-mappen | `normalize_mcp_items()`, `import_mcp_assets()`, `scan_local_mcp_sources()`, `main()` |
| `ingest.py` | Lokale scan van `~/Downloads`, `00_inbox/`, UI-uploads vanaf macOS & ongeregistreerde Vault-mappen | `run_full_scan()`, `run_ingest()`, `ingest_uploaded_media()`, `scan_vault_untracked_files()`, `calculate_sha256()`, `get_video_metadata()`, `parse_prompt_insights()` |
| `studio_ui.py` | Streamlit entrypoint, Hardware Statusbalk & 6-tab navigatie (`vault`, `scene_studio`, `music`, `director` `🌀 Regisseur`, `export` `🎬 Render / Export`, `renders` `🎬 Opgeslagen Renders`) | `main()` |
| `ui/theme.py`, `.streamlit/config.toml` | Hardware / Teenage Engineering Dark Studio CSS-thema (`#111111`, `#1B1C20`, `#FF5500`), monospace readouts & LED-pills | `apply_studio_theme()`, `render_status_pill()`, `render_hardware_status_bar()` |
| `ui/state.py`, `ui/sidebar.py` | Session state (`selected_render_target=None`, `timeline_state`, `last_mlt_*`), centrale `tile_size`, `total_video_duration_mode`/`max_sec`, instellingen-persistentie (`studio_settings`) & uniforme 6-expander zijbalk | `init_session_state()`, `persist_now()`, `resolve_tile_size_metrics()`, `render_sidebar()`, `render_cloud_sync_panel()`, `render_scanner_controls()` |
| `ui/tab_*.py` | 6 pagina-modules (`storyboard` + `scene_studio` incl. `Plot-clip` vinkje, `music`, `director` incl. `Hou je aan de verhaallijn 100%`, Plot-clip duur & per-clip `ClipEffect` editor, `export` `🎬 Render / Export` met 5 standaard ingeklapte bestemmingsknoppen YouTube/HyperFrames/FilmCraft/DaVinci Free `.fcpxml`/Kdenlive MLT incl. visuele `160x90` thumbnail-kiezer & `EffectScope`-effectpaneel, `renders`) | `render_tab_storyboard()`, `render_tab_scene_studio()`, `render_tab_music()`, `render_tab_director()`, `render_mute_summary_box()`, `compute_director_config_signature()`, `resolve_active_director_take_from_state()`, `sync_active_director_take_for_export()`, `export_director_take_to_hyperframes()`, `render_tab_export()`, `collect_saved_renders()`, `delete_saved_render()`, `render_tab_renders()` |
| `ui_theme.py`, `drag_sorter.py` | CSS-thema & Python-bridge voor `components/drag_sorter/index.html` | `inject_theme()`, `render_hyperframes_nle_studio()`, `render_drag_board()`, `render_scene_clip_sorter()` |
| `media_server.py` | Lokale `ThreadingHTTPServer` met HTTP Range streaming voor NLE-monitor | `ensure_media_server()`, `get_media_url()`, `stop_media_server()` |
| `media_utils.py` | Gecachte `160x90` JPEG-thumbnails (PIL stills, `cv2`/FFmpeg helder videoframe in lokale `.thumb_cache`) & Vault-padresolutie | `resolve_media_path()`, `get_media_thumbnail_b64()`, `get_media_thumbnail_path()`, `get_local_thumb_cache_dir()`, `is_icloud_documents_path()`, `is_image_file()` |
| `video_analyzer.py` | Motion-energy, helderheid, kleur, thumbnails & mini-previews (`cv2` -> `PyAV`) | `analyze_media_asset()`, `get_or_create_thumbnail_b64()`, `get_or_create_mini_preview_b64()` |
| `story_analyzer.py` | Narratieve scène-/storyboard-analyse (Gemini JSON + lokale fallback), beat-ordening, mismatch-mute & Kling gap-prompts | `compute_story_content_hash()`, `build_asset_story_text()`, `analyze_scene_story()` |
| `audio_analyzer.py` | BPM, beats, downbeats, phrases, secties & curves (`librosa` -> pure Python) | `analyze_music_track()`, `sample_curve_at()`, `get_section_at()` |
| `edit_engine.py`, `still_motion.py` | Muziek- & verhaallijn-gedreven montage-engine (harde Scène-Studio mute-uitsluiting, `Plot-clip` duurbescherming, harde 100% `strict_story_lock`, niet-destructieve `source_path`/`in_point`/`out_point`, A/B/C takes & Ken Burns) | `EditSettings`, `summarize_mute_state()`, `select_director_pools()`, `generate_timeline()`, `generate_abc_takes()`, `choose_cinematic_still_motion()`, `build_ffmpeg_still_filter()` |
| `timeline_state.py` | Centrale niet-destructieve tijdlijn-representatie (`TimelineState` incl. `energy_curve` & `global_effects`, `TimelineSegment` incl. `scene_label`, `OverlaySegment`, `ClipEffect`, `EffectScope`) gedeeld door alle 5 exportbestemmingen | `DIRECTOR_EFFECT_PRESETS`, `EffectScope`, `EFFECT_SCOPE_LABELS`, `ClipEffect`, `TimelineSegment`, `OverlaySegment`, `TimelineState`, `ensure_timeline_state()`, `normalize_clip_effects()` |
| `mlt_bridge.py` | Bidirectionele Kdenlive / MLT XML export (`root="/"`, absolute paden, `main_bin`, `<multitrack>` met `black_track` op index 0 + `frei0r.cairoblend`, scoped Frei0r/FFmpeg-filters, audio-reactieve beat/RMS MLT-keyframes, overlay-track V2) & import + macOS `melt` 480p `.mp4` (`libx264`/`aac`) & 1080p CLI | `detect_kdenlive_melt()`, `compute_audio_reactive_keyframes()`, `apply_scoped_effect_to_timeline()`, `export_timeline_to_mlt()`, `import_mlt_to_timeline()`, `open_mlt_in_kdenlive()`, `render_mlt_proxy_preview()`, `render_mlt_full_hd()`, `build_melt_render_command()` |
| `test_mlt_bridge.py` | Unit- & verificatietest voor `TimelineState`, MLT XML (`main_bin`, absolute paden, `<multitrack>`), `EffectScope` round-trip, audio-reactieve MLT-keyframes + live `melt` 480p `.mp4` (H.264 + audio), macOS-spaties, Plot-clip & 100% verhaallijn-lock | `TestMltBridgeAndTimelineState` |
| `preview_renderer.py` | Tijdlijn- & storyboard-preview rendering (`ffmpeg` -> `PyAV` fallback) | `render_timeline_preview()`, `render_storyboard_preview()`, `select_assets_for_preview()` |
| `hyperframes_bridge.py` | Export van Director-timelines (`slots`, max 3 clips/subcompositie via `MAX_CLIPS_PER_SUBCOMPOSITION=3`, max `MAX_V3_FLASHES_PER_EXPORT=30` energieke `v3_flashes` overlay `z-index:20`, DB-verrijking via `db.py`, herhaalde `v1_file_id` + `v1_speed`, `#t=in,out` video/audio, lichte `<video muted playsinline preload="metadata">` + GPU `.clip` layers, `hf-gap-card` storyboard-titelkaarten, GPU-vriendelijke PNG/CSS Effect Studio overlays op `1280x720` preview tenzij `render_full_res=True`, unieke `05_exports/hf_studio_<timestamp>/` map), studio-launch & CLI-render naar `05_exports/` met Vault-registratie | `MAX_CLIPS_PER_SUBCOMPOSITION`, `MAX_V3_FLASHES_PER_EXPORT`, `PREVIEW_STAGE_WIDTH`, `PREVIEW_STAGE_HEIGHT`, `STROBE_STYLES`, `EFFECT_STUDIO_CATALOG`, `default_effect_studio_config()`, `normalize_effect_studio()`, `get_active_effect_studio_keys()`, `count_active_effects()`, `build_hyperframes_composition_html()`, `export_hyperframes_project()`, `resolve_hyperframes_project_dir()`, `build_hyperframes_preview_command()`, `detect_hyperframes_runtime()`, `launch_hyperframes_studio()`, `build_hyperframes_render_output_path()`, `register_hyperframes_render_in_vault()`, `render_with_hyperframes_cli()` |
| `exporters/` | DaVinci Resolve Free niet-destructieve FCPXML 1.10 (`fcpxml_exporter.py`; geen `DaVinciResolveScript` in UI) | `EXPORT_FORMATS`, `export_fcpxml()`, `path_to_file_uri()` |
| `filmcraft_bridge.py` | Directe lokale TCP JSON-lines bridge & auto-launcher naar FilmCraft Desktop (`1920x1080` standaard, cover-schaling via `effects.setParam`, verborgen V2 runner-ups via `timeline.setTrack`, aaneensluitende integer-frame V1-cuts & overgangen) | `FilmCraftBridge`, `assemble_timeline()` (`scale_to_frame`, `hide_v2`), `set_track_settings()`, `set_effect_param()`, `check_filmcraft_status()`, `ensure_filmcraft_running()`, `time_seconds()`, `time_frame()` |
| Runtime-data (gitignored) | `catalog.db`, `catalog.json`, `scenes.json`, `studio_settings.json`, `agent_selection.json`, `cloud_sync_state.json`, `cache/` (`thumbs/`, `segments/`, `mini_previews/`, `mcp_tmp/`), `.sync_profile/`, `chrome_sync_profile/`, `kling_browser_profile/`, `_backups/` | — |

---

## 3. Database Schema (`_catalog/catalog.db`)
*Beheerd via `db.get_conn()` (incl. `MEDIA_EXTRA_COLUMNS` & `SCENE_EXTRA_COLUMNS` auto-migraties). Werk wijzigingen direct hier bij.*

```sql
CREATE TABLE IF NOT EXISTS media_assets (
    file_id TEXT PRIMARY KEY,           file_hash TEXT,                       -- UNIQUE partial index: idx_media_assets_file_hash
    filename TEXT,                      rel_path TEXT,                        -- Relatief t.o.v. VAULT_DIR
    media_type TEXT,                    platform TEXT DEFAULT 'vault',        -- 'video' | 'image'; 'kling', 'google_flow', etc.
    prompt TEXT DEFAULT '',             parent_id TEXT,
    duration_sec REAL DEFAULT 0.0,      fps REAL DEFAULT 24.0,                resolution TEXT DEFAULT '',
    motion_energy INTEGER DEFAULT 5,    camera_move TEXT DEFAULT 'unknown',   tags TEXT DEFAULT '',
    rating INTEGER DEFAULT 3,           created_at TEXT DEFAULT '',
    scene_order INTEGER DEFAULT 999,    scene_label TEXT DEFAULT '',          shot_type TEXT DEFAULT 'unknown',
    mood TEXT DEFAULT '',               auto_motion_energy REAL,              motion_curve_json TEXT DEFAULT '[]',
    best_in_sec REAL DEFAULT 0.0,       usable_start_sec REAL DEFAULT 0.0,    usable_end_sec REAL,
    avg_brightness REAL,                dominant_color TEXT DEFAULT '',       still_motion_preset TEXT DEFAULT 'auto',
    analyzed_at TEXT DEFAULT '',        preview_muted INTEGER DEFAULT 0,
    source_id TEXT DEFAULT '',          source_url TEXT DEFAULT '',           -- Index: idx_media_assets_source_id
    asset_origin TEXT DEFAULT '',       actual_content_note TEXT DEFAULT '',  is_plot_clip INTEGER DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_media_assets_file_hash ON media_assets(file_hash) WHERE file_hash IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_media_assets_source_id ON media_assets(source_id) WHERE source_id IS NOT NULL AND source_id != '';

CREATE TABLE IF NOT EXISTS scenes (
    scene_id TEXT PRIMARY KEY,          name TEXT UNIQUE NOT NULL,            sort_order INTEGER DEFAULT 10,
    color TEXT DEFAULT '#8b5cf6',       notes TEXT DEFAULT '',                mood_tags TEXT DEFAULT '',
    target_energy INTEGER DEFAULT 5,    created_at TEXT DEFAULT '',           updated_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS music_tracks (
    track_id TEXT PRIMARY KEY,          filename TEXT,                        abs_path TEXT,
    duration_sec REAL,                  bpm REAL,                             is_beat_driven INTEGER DEFAULT 1,
    beat_clarity REAL DEFAULT 0.5,      beats_json TEXT DEFAULT '[]',         downbeats_json TEXT DEFAULT '[]',
    phrases_json TEXT DEFAULT '[]',     energy_curve_json TEXT DEFAULT '[]',  percussive_curve_json TEXT DEFAULT '[]',
    harmonic_curve_json TEXT DEFAULT '[]', sections_json TEXT DEFAULT '[]',   analyzed_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS edit_projects (
    project_id TEXT PRIMARY KEY,        name TEXT,                            track_id TEXT,
    fps REAL DEFAULT 24.0,              width INTEGER DEFAULT 3840,           height INTEGER DEFAULT 2160,
    settings_json TEXT DEFAULT '{}',    timeline_json TEXT DEFAULT '{}',      takes_json TEXT DEFAULT '{}',
    created_at TEXT DEFAULT '',         updated_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS studio_settings (
    key TEXT PRIMARY KEY,               value_json TEXT NOT NULL,             updated_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ignored_remote_assets (
    remote_key TEXT PRIMARY KEY,        source TEXT DEFAULT '',               created_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS scene_story_analysis (
    scene_key TEXT PRIMARY KEY,         content_hash TEXT DEFAULT '',         storyboard_text TEXT DEFAULT '',
    scene_text TEXT DEFAULT '',         beats_json TEXT DEFAULT '[]',         assignments_json TEXT DEFAULT '[]',
    muted_json TEXT DEFAULT '[]',       gaps_json TEXT DEFAULT '[]',          updated_at TEXT DEFAULT ''
);
```

---

## 4. Dataflow & Conventies
1. **Sync & Ingest-volgorde:** `cloud_sync.sync_all_sources()` (facade op `sync_common.py` + adapters uit `sync_kling.py` & `sync_flow.py`) draait optioneel eerst `ingest.run_full_scan()` (`mcp_importer.scan_local_mcp_sources()` -> `ingest.run_ingest()` voor `~/Downloads` & `00_inbox/` -> `ingest.scan_vault_untracked_files()`). Daarna halen `sync_kling.py`/`sync_flow.py` via Playwright/Chrome CDP (`127.0.0.1:9222`) persoonlijke payloads op -> `reconcile_cloud_items()` filtert bestaande/genegeerde items -> `mcp_importer.import_mcp_assets()` downloadt/valideert naar `02_stills_keyframes/` of `03_video_clips/uncategorized_broll/` (+ `.txt` sidecar), analyseert via `video_analyzer.analyze_media_asset()` en schrijft naar `catalog.db`.
2. **3-laags Deduplicatie & Idempotentie:** Controle op `ignored_remote_assets.remote_key`, `source_id`/`source_url` (`db.find_asset_by_source_or_hash()`) en SHA-256 `file_hash` (`idx_media_assets_file_hash`) + `rel_path`. Bestaande assets worden verrijkt met betere prompts via `db.enrich_asset_prompt_if_better()`.
3. **iCloud-safe SQLite & Thumbnails:** `db.get_conn()` gebruikt `timeout=30.0`, `busy_timeout=30000`, `journal_mode=DELETE`, `synchronous=NORMAL`, `temp_store=MEMORY`, `threading.RLock()` + 5× retry (`_run_with_io_retry()`) en migreert `catalog.db` eenmalig veilig naar `~/.ai_music_video_vault/catalog.db` (plus lokale `.thumb_cache`) zodra `Documents` via iCloud wordt gesynchroniseerd.
4. **Tests:** Unit tests leven buiten deze live Vault in de dev-workspace (`/Users/marc/Documents/vibe code projects/ai video vault/tests`).

---

## 5. Werkafspraken voor AI-agents (Token & Snelheid)
- **Minimale context & scope:** Start nieuwe taken in een schone chat met alleen `@ARCHITECTURE.md` + het relevante bestand. Doorzoek de rest van de repo niet tenzij een import of schema aantoonbaar ontbreekt.
- **Geen autonome live runs:** Voer geen Python-scripts, live MCP-calls, browser-automations of externe downloads (`kling.ai`, Google Flow) uit zonder expliciete toestemming in de prompt.
- **Compacte output:** Geef bij bestanden >150 regels alleen gewijzigde functies of een gerichte diff.
- **Blauwdruk actueel houden:** Werk `_catalog/ARCHITECTURE.md` (altijd <150 regels) in dezelfde iteratie bij zodra een SQLite-tabel/kolom, Python-module of entrypoint wijzigt.
