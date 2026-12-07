# 🧭 Antigravity Handoff Guide — AI Video Vault (Alchemist Montage Studio)

Dit document is bedoeld voor **toekomstige Antigravity-sessies** die openen in de dev-workspace **`/Users/marc/Documents/vibe code projects/ai video vault/`**. Hier vind je in één oogopslag de architectuur, het onderscheid tussen code & mediabestanden, en alle technische regels die al getest zijn.

---

## 1. Mappenstructuur & Scheiding Dev vs. Live Vault

| Rol | Pad | Let op |
|---|---|---|
| **Dev & Git Workspace (hier werk je)** | `/Users/marc/Documents/vibe code projects/ai video vault/` | Veilige ontwikkelmap met volledige source code, tests & deploy-script |
| **GitHub Remote** | `https://github.com/MDYES/ai-music-video-vault-studio` | Branch `main` |
| **Live Media Vault (NOOIT committen!)** | `/Users/marc/Documents/ai_music_video_vault/` | Bevat echte video's, stills, audio (`00_inbox`, `01_references/*`, `02_stills_keyframes`, `03_video_clips/uncategorized_broll`, `04_audio_stems`, `05_exports`) |
| **Live Runtime & Database** | `/Users/marc/Documents/ai_music_video_vault/_catalog/` | Draaiende studio-kopie + `catalog.db`, `catalog.json`, `scenes.json`, `studio_settings.json`, `agent_selection.json`, `.venv/` |
| **Opstart-commando (macOS)** | `/Users/marc/Documents/ai_music_video_vault/Open_Video-Vault.command` | Ook gesynct naar `~/Desktop/Open_Video-Vault.command` als die bestaat |

---

## 2. Architectuur-Overzicht (Modules)

- [config.py](config.py): Pad-resolutie (`VAULT_DIR`, `CATALOG_DIR`, `DB_PATH`, `JSON_PATH`, `SCENES_JSON_PATH`, `SETTINGS_JSON_PATH`, `MANIFEST_PATH`, `THUMBS_CACHE_DIR`).
- [db.py](db.py): Zero-data-loss SQLite laag, migraties (`media_assets`, `scenes`, `music_tracks`, `edit_projects`, `studio_settings`), iCloud/macOS PRAGMAs, `apply_board_layout`, `set_asset_preview_muted`, `set_assets_preview_muted_batch`, **`order_assets_by_scene_sorter`**, en JSON/sidecar synchronisatie.
- [ingest.py](ingest.py): Verplaatst AI-video's/stills + `.txt`-sidecars uit `Downloads` / `00_inbox` naar de Vault, routet audio naar `04_audio_stems/`, voorkomt bestandsnaam-botsingen bij gelijke mtime, en schrijft fouten naar `_catalog/ingest_error.log`.
- [still_motion.py](still_motion.py): 10 non-cheesy cinematische foto-stills profielen + `zoompan` filter-builder met wiskundige nul-zwarte-randen garantie.
- [audio_analyzer.py](audio_analyzer.py): Dual-backend (`librosa` + pure-Python DSP fallback) voor BPM, beats, downbeats, phrases, energiecurves en beat-driven vs. ambient detectie.
- [video_analyzer.py](video_analyzer.py): Clip-scanner (`Auto E`, `best_in_sec`, `dominant_color`) en 4-traps `get_or_create_thumbnail_b64` (`ffmpeg` CLI → sequentiële `cv2` → `PyAV` → macOS `qlmanage`).
- [edit_engine.py](edit_engine.py): Alchemist Auto-Director met 5 presets, `stills_ratio_target` (`0%` = alleen video's standaard), Muziek-Adherentie, Strobe/BPM Exploratie, Verhaalvolgorde Vasthouden en A/B/C Takes.
- [preview_renderer.py](preview_renderer.py): Dual-backend MP4 preview renderer (`ffmpeg` met segment-cache + `PyAV` fallback), `select_assets_for_preview(..., exclude_muted=True)` en `render_storyboard_preview(..., exclude_muted=True)`.
- [drag_sorter.py](drag_sorter.py) & [components/drag_sorter/index.html](components/drag_sorter/index.html): Zero-dependency natieve Streamlit custom component op basis van **Pointer Events**.
- [ui_theme.py](ui_theme.py) & [.streamlit/config.toml](.streamlit/config.toml): Hoog-contrast **Obsidian Aurora** dark theme, gekleurde categorieblokken (`sort`, `text`, `preview`, `music`, `export`) en Video-vs-Still onderscheid.
- [studio_ui.py](studio_ui.py): Hoofdinterface met 5 pagina's (`vault`, `scene_studio`, `music`, `director`, `export`).
- [exporters/fcpxml_exporter.py](exporters/fcpxml_exporter.py) & [exporters/resolve_bridge.py](exporters/resolve_bridge.py): FCPXML 1.10 YouTube 4K exporter (`V1`/`V2`/`V3` + `A1`) en optionele DaVinci Resolve Studio Scripting Bridge.
- [tests/generate_synthetic_vault.py](tests/generate_synthetic_vault.py) & [tests/test_pipeline.py](tests/test_pipeline.py): Geïsoleerde 14-delige test-suite met synthetische video's/audio/stills (raakt nooit de echte Vault).

---

## 3. Belangrijke Technische Regels & Geleerde Lessen

1. **Python 3.9 compatibiliteit (verplicht!):** Marc's macOS `.venv` draait Python 3.9. Gebruik **altijd** `from __future__ import annotations`, géén `match`/`case`, en géén runtime `X | Y` unions buiten type-annotaties.
2. **iCloud / macOS `disk I/O error` bescherming:** `db.py` gebruikt `PRAGMA journal_mode = MEMORY`, `PRAGMA temp_store = MEMORY`, `PRAGMA busy_timeout = 15000` en `_run_with_io_retry`. Draai geen `PRAGMA wal_checkpoint` en schakel `WAL` niet in op Documents/iCloud.
3. **Zero-data-loss database-migraties:** Nieuwe kolommen alleen toevoegen via `MEDIA_EXTRA_COLUMNS` / `SCENE_EXTRA_COLUMNS` (`ALTER TABLE`). Overschrijf of verwijder **nooit** `catalog.db`, `scenes.json`, `studio_settings.json` of `agent_selection.json`.
4. **Pointer Events in [components/drag_sorter/index.html](components/drag_sorter/index.html):** Gebruik **nooit** HTML5 `draggable="true"` (veroorzaakte freezes/reloads in Streamlit iframes). Het bord gebruikt Pointer Events (`pointerdown`/`pointermove`/`pointerup`), heeft een inline **`📝 Tekst`** paneel rechts naast elke scènes clip-verzameling (`save_scene_meta`) en per clip een **`🔊`/`🔇`** mute-knop (`muted_ids`). Let ook op `user-select: text` op inputs/textareas.
5. **4-traps Video Thumbnail Extractor & `.venv` check:** `video_analyzer.py` heeft een cache + fallbacks (`ffmpeg`, sequentiële `cv2`, `av`, `qlmanage`) en weigert lege/corrupte JPEGs (`<= 100` bytes). [Open_Video-Vault.command](Open_Video-Vault.command) en [install_to_mac_vault.sh](install_to_mac_vault.sh) checken expliciet `"$CATALOG_DIR/.venv/bin/python3" -c "import streamlit, plotly, librosa, cv2, av"`.
6. **Video-eerst standaard &Preview Module op exacte Scène-Volgorde:**
   - Standaard sortering (`SORT_OPTIONS[0]`) en Scène-Studio plaatsen binnen elke scène altijd **alle videoclips (`🎬 VIDEO`, cyaan)** vóór **alle stills (`📷 STILL / FOTO`, goud gestippeld)**.
   - De aparte **Preview Module** onder de sorter in `🎭 Scène-Studio` haalt zijn lijst altijd via `db.order_assets_by_scene_sorter(...)` (Scène `1 → 2 → 3...`), slaat `preview_muted` clips over en schrijft naar hash-gestempelde `scene_preview_<sig>.mp4` bestanden zodat de browser nooit verouderde cache afspeelt.

---

## 4. Dagelijkse Werkwijze (Test → Deploy → Push)

Let op de spaties in het pad (`"/Users/marc/Documents/vibe code projects/ai video vault"`): citeer paden altijd met dubbele aanhalingstekens!

1. **Testen op synthetische test-vault (veilig, raakt echte media niet):**
   ```bash
   cd "/Users/marc/Documents/vibe code projects/ai video vault"
   python3 -m unittest discover -s tests -v
   ```
2. **Uitrollen naar de live Vault (`/Users/marc/Documents/ai_music_video_vault/_catalog/`):**
   *(Maakt automatisch eerst een backup in `_catalog/_backups/` en werkt `Open_Video-Vault.command` bij.)*
   ```bash
   ./install_to_mac_vault.sh
   ```
3. **Opslaan op GitHub (`MDYES/ai-music-video-vault-studio`):**
   ```bash
   git add -A && git commit -m "Beschrijving van wijziging" && git push
   ```
