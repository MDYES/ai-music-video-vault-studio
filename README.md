# 🌀 AI Video Vault — Alchemist Montage Studio

Een modulaire Streamlit-studio bovenop jouw `ai_music_video_vault` (`catalog.db`) die AI-video's en AI-foto's/stills overzichtelijk ordent, met 1 klik voorbeschouwt op exacte scène-volgorde, creatief stuurbaar monteert op de dynamiek van muziek — en frame-nauwkeurig exporteert naar **DaVinci Resolve (4K YouTube Master)**.

---

## Kernfuncties

1. **🎭 Overzichtelijke Scène-Studio & Pointer-Events Sorter**:
   - **Vloeiend slepen zonder vastlopen**: sleep scènes (`1, 2, 3...`) én individuele clips tussen/binnen scènes met 60fps Pointer Events en sla atomisch op met **💾 Volgorde Opslaan**.
   - **Duidelijk Video vs. Still onderscheid**: filmclips (`🎬 VIDEO`, cyaan) staan standaard vóór stills (`📷 STILL / FOTO`, goud gestippeld).
   - **Inline Beschrijving (`📝 Tekst`-icoon)**: klik direct rechts naast de clips van een scène om scène-naam, kleur, mood-tags en AI-beschrijving bij te werken.
   - **Per-clip Mute (`🔇` / `🔊`)**: sluit losse clips uit van previews zonder ze uit je Vault te verwijderen.
   - **Separaat Preview Module Blok**: speelt precies in de volgorde van je Scène-Sorteerder (`1 → 2 → 3...`), met live wachtrij en `0%–100%` Stills-Mix.
2. **🎞️ Alle Media (Vault), Auto-Ingest & 4-Traps Video Thumbnails**:
   - Behoudt 100% van jouw bestaande `catalog.db`, `catalog.json`, `.txt`-sidecars en `agent_selection.json` export.
   - **Foutloze `ingest.py`**: pakt nieuwe AI-video's/stills + `.txt`-sidecars uit `Downloads` (via je macOS Shortcut of vanuit de zijbalk) en `00_inbox`, en routet audio naar `04_audio_stems/`.
   - **4-Traps Thumbnail Extractor** (`ffmpeg` → `cv2` → `PyAV` → macOS `qlmanage`) + **Motion & Kleur Scanner** (`Auto E`, `best_in_sec`, dominante `#hex` kleur).
3. **📷 Cinematische Foto-Stills (Non-Cheesy)**:
   - 10 filmische camerabewegingen (`35mm Slow Push-In`, `Dolly Slider L→R / R→L`, `Anamorphic Breathe`, `Steadicam Float`, `Subtle Beat Punch + Drift`, etc.) met wiskundige nul-zwarte-randen garantie.
4. **🎵 Muziek & Dynamiek Analyzer (`04_audio_stems/`)**:
   - Analyseert zowel **strak beat-gedreven tracks** (BPM, beats, downbeats, percussieve drops) als **lange cinematische projecties** (harmonische swells & phrases) met interactieve Plotly-grafieken.
5. **🌀 Alchemist Montage-Regisseur & DaVinci Resolve 4K Export (`05_exports/`)**:
   - **Automate Everything** + **A/B/C Takes** met **Muziek-Adherentie (%)**, **Strobe & BPM Exploratie (%)**, **Verhaalvolgorde Vasthouden (%)**, **0%–100% Stills-Mix**, `V1`/`V2`/`V3` tracks & **FCPXML 1.10 (YouTube 4K UHD 3840×2160 @ 24 fps)**.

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
