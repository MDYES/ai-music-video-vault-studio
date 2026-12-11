# 🌀 AI Video Vault — Alchemist Montage Studio

Een modulaire Streamlit-studio bovenop jouw `ai_music_video_vault` (`catalog.db`) die AI-video's en AI-foto's/stills overzichtelijk ordent, met 1 klik voorbeschouwt op exacte scène-volgorde, creatief stuurbaar monteert op de dynamiek van muziek — en frame-nauwkeurig exporteert naar **DaVinci Resolve (4K YouTube Master)**.

---

## Kernfuncties

1. **🎭 Unified HyperFrames NLE Scène-Studio (`components/drag_sorter/index.html`, `media_server.py`)**:
   - **Kalme 3-pane NLE layout (`#0a0a0a` / `#141414`, `#22d3ee` cyaan focus)**: bovenste scène-bar met `⊞ Alle scènes` filter (standaard alléén actieve scène in zicht), links Scène & Clip Bin, rechts 16:9 Live Monitor via lokale HTTP Range streaming (`media_server.py`, geen herlaadtijd), en onderaan een proportionele horizontale tijdlijn met playhead.
   - **0ms Clip-selectie, Prompt-editor, Mute & Solo**: klik in Bin of Timeline om direct af te spelen, prompts aan te passen en clips te muten/solo'en zonder paginaverversingen.
   - **Vloeiend slepen zonder vastlopen**: sleep scènes en individuele clips met 60fps Pointer Events; video's (`🎬 VIDEO`) blijven standaard vóór stills (`📷 STILL`).
   - **Conditionele Still-beweging**: `Still-duur` en `Still-beweging (Ken Burns / Dolly)` verschijnen alléén wanneer er actief stills in de scène of mix aanwezig zijn.
2. **🎞️ Volledige Scan Clips & ☁️ Zero-Config Kling/Flow Auto-Sync (`cloud_sync.py`)**:
   - **✨ Scan Clips (Nieuwe files + Motion & Kleur)** voert eerst `run_full_scan()` uit over `Downloads`, `00_inbox` en ongeregistreerde Vault-mappen (`01_references`, `02_stills_keyframes`, `03_video_clips`), synchroniseert de database en analyseert daarna met `cv2` → `PyAV` fallback.
   - **☁️ 1-klik Kling & Google Flow Auto-Sync**: zonder JSON-gedoe of handmatige paden (`_catalog/.sync_profile/`, standaard Vault-paden). Na eenmalig interactief inloggen vergelijkt `cloud_sync.py` jouw Kling-creaties/Elements & Google Flow-creaties eerst met `catalog.db`, haalt ontbrekende video's, stills én prompts op zonder duplicaten (3-laags deduplicatie + `.txt` sidecars), met optionele automatische sync bij opstarten.
3. **📷 Cinematische Foto-Stills (Alleen op Stills)**:
   - 10 filmische camerabewegingen (`35mm Slow Push-In`, `Dolly Slider`, `Anamorphic Breathe`, etc.) met nul-zwarte-randen garantie — worden uitsluitend op foto-stills toegepast.
4. **🎵 Muziek & Dynamiek Analyzer (`04_audio_stems/`)**:
   - Analyseert zowel **strak beat-gedreven tracks** (BPM, beats, downbeats, percussieve drops) als **lange cinematische projecties** (harmonische swells & phrases) met interactieve Plotly-grafieken.
5. **🌀 Alchemist Regisseur, DaVinci Resolve 4K & ⚡ Echte `@heygen/hyperframes` Bridge (`05_exports/`)**:
   - **Automate Everything** + **A/B/C Takes** + **FCPXML 1.10 (YouTube 4K UHD)** én echte **HyperFrames Composities** (`index.html` + `hyperframes.json` + per-scène `compositions/*.html` `<template>` bestanden, relatieve `assets/` symlinks, `<audio id="master-audio">`, 1-klik **⚡ Open in HyperFrames Studio** en **🎬 Render via HyperFrames CLI**).

---

## Lokale Antigravity Dev-Workspace vs. Live Vault

- **Dev & Git Workspace (hier werk je met Antigravity):** `/Users/marc/Documents/vibe code projects/ai video vault/` (zie [ANTIGRAVITY_HANDOFF.md](ANTIGRAVITY_HANDOFF.md) voor alle details voor toekomstige Antigravity-sessies).
- **Live Media Vault & Runtime:** `/Users/marc/Documents/ai_music_video_vault/` (`_catalog/`).

### Testen, Uitrollen & Opstarten op macOS

```bash
cd "/Users/marc/Documents/vibe code projects/ai video vault"
python3 -m unittest discover -s tests -v
chmod +x install_to_mac_vault.sh Open_Video-Vault.command
./install_to_mac_vault.sh
```

Daarna start je de studio altijd met één dubbelklik op **`/Users/marc/Documents/ai_music_video_vault/Open_Video-Vault.command`** (ook op je Bureaublad als je daar een kopie had).
