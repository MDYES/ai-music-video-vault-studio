# 🌀 AI Video Vault — Alchemist Montage Studio

Een modulaire Streamlit-studio bovenop jouw `ai_music_video_vault` (`catalog.db`) die AI-video's en AI-foto's/stills overzichtelijk ordent, met 1 klik voorbeschouwt op exacte scène-volgorde, creatief stuurbaar monteert op de dynamiek van muziek — en frame-nauwkeurig exporteert naar **DaVinci Resolve (4K YouTube Master)**.

---

## Kernfuncties

1. **🎭 HyperFrames Scène-Studio, Active Clip Focus Deck & Click-to-Preview**:
   - **Strakke HyperFrames-look (`ui_theme.py`)**: donker studio-raster (`#0a0a0a` / `#141414`), directe cyaan-accent (`#22d3ee`) op de actieve clip en een **Active Clip Focus Deck** bovenaan voor video/still-weergave, mute/unmute en prompt-bewerking.
   - **Klik-voor-mini-preview in SORT & Mute Console**: klik op een cliptegel (of console-kaart) om direct een lichtgewicht MP4/still mini-preview te openen en door clips heen te bladeren (`◀ Vorige` / `Volgende ▶`).
   - **Vloeiend slepen zonder vastlopen**: sleep scènes (`1, 2, 3...`) én individuele clips met 60fps Pointer Events; video's (`🎬 VIDEO`) blijven standaard vóór stills (`📷 STILL`).
   - **Conditionele Still-beweging**: `Still-duur` en `Still-beweging (Ken Burns / Dolly)` verschijnen alléén wanneer je daadwerkelijk stills in je render/mix hebt — videoclips blijven ongemoeid.
2. **🎞️ Volledige Scan Clips, Auto-Ingest & 4-Traps Thumbnails**:
   - **✨ Scan Clips (Nieuwe files + Motion & Kleur)** voert eerst `run_full_scan()` uit over `Downloads`, `00_inbox`, ongeregistreerde Vault-mappen (`01_references`, `02_stills_keyframes`, `03_video_clips`) en lokale MCP-exports, synchroniseert de database en analyseert daarna met `cv2` → `PyAV` fallback.
   - **☁️ Kling & Google Flow MCP Sync (`mcp_importer.py`)**: importeert assets + prompts (`.txt`-sidecars + SQLite) uit Kling & Google Flow zonder duplicaten via 3-laags deduplicatie (`source_id`, SHA-256 `file_hash`, en prompt-verrijking op bestaande rijen).
3. **📷 Cinematische Foto-Stills (Alleen op Stills)**:
   - 10 filmische camerabewegingen (`35mm Slow Push-In`, `Dolly Slider`, `Anamorphic Breathe`, etc.) met nul-zwarte-randen garantie — worden uitsluitend op foto-stills toegepast.
4. **🎵 Muziek & Dynamiek Analyzer (`04_audio_stems/`)**:
   - Analyseert zowel **strak beat-gedreven tracks** (BPM, beats, downbeats, percussieve drops) als **lange cinematische projecties** (harmonische swells & phrases) met interactieve Plotly-grafieken.
5. **🌀 Alchemist Regisseur, DaVinci Resolve 4K & HyperFrames HTML Export (`05_exports/`)**:
   - **Automate Everything** + **A/B/C Takes** + **FCPXML 1.10 (YouTube 4K UHD)** én **⚡ HyperFrames Project (HTML)** (`hyperframes_bridge.py` met relatieve `media/`-symlinks en `npx hyperframes preview`).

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
