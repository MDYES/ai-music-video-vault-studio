# 🌀 AI Video Vault — Alchemist Montage Studio

Een modulaire Streamlit-studio bovenop jouw `ai_music_video_vault` (`catalog.db`) die AI-video's en AI-foto's/stills automatisch én creatief stuurbaar monteert op de dynamiek van muziek — en frame-nauwkeurig exporteert naar **DaVinci Resolve (4K YouTube Master)**.

## Kernfuncties

1. **🎞️ Storyboard Vault, Auto-Ingest & Snelle Sorteer-Reel**:
   - Behoudt 100% van jouw bestaande `catalog.db`, `catalog.json`, `.txt`-sidecars en `agent_selection.json` export.
   - **Foutloze `ingest.py`**: pakt nieuwe AI-video's/stills + `.txt`-sidecars uit `Downloads` (via je macOS Shortcut of vanuit de zijbalk!) en `00_inbox`, vermijdt `file_id`/bestandsnaam-botsingen en verplaatst audio automatisch naar `04_audio_stems/`.
   - **Snelle Sorteer-Reel**: verplaats clips met `↑` / `↓`, nummer in stappen van `10`, en speel direct een **Storyboard Volgorde Preview** af.
   - **Motion & Kleur Scanner**: berekent automatisch bewegingsenergie, beste in-point (`best_in_sec`), helderheid en dominante kleur (`#hex`).
2. **📷 Cinematische Foto-Stills (Non-Cheesy)**:
   - 10 filmische camerabewegingen (`35mm Slow Push-In`, `Dolly Slider L→R / R→L`, `Anamorphic Breathe` voor lange projecties, `Steadicam Float`, `Subtle Beat Punch + Drift`, etc.).
   - Wiskundige randbewaking garandeert nul zwarte randen en zijdezachte subpixel-beweging.
3. **🎵 Muziek & Dynamiek Analyzer (`04_audio_stems/`)**:
   - Analyseert zowel **strak beat-gedreven tracks** (BPM, beats, downbeats, percussieve drops) als **lange cinematische/ambient projecties** (harmonische swells & 4–14s phrases).
   - Interactieve Plotly dynamiek-grafiek + bewerkbare secties (`Intro`, `Build-up`, `Drop`, `Outro`) die je kunt koppelen aan `scene_label` of `mood`.
4. **🌀 Alchemist Montage-Regisseur**:
   - **Automate Everything**: één klik genereert de montage + directe preview.
   - Volledige controle over **Muziek-Adherentie (%)**, **Strobe & BPM Exploratie (%)**, **Verhaalvolgorde Vasthouden (%)**, **Build-Up Riser**, **Cross-Dissolves**, **Kleurregie**, **Camera-Flow**, **AI Artifact Guard** en **A/B/C Regisseur-Takes**.
   - Multi-track **Shot-List Inspector**: wissel per slot direct naar de **V2 Runner-Up**, lock slots of wijzig een still-profiel.
5. **🎬 DaVinci Resolve Studio & YouTube 4K Export (`05_exports/`)**:
   - Exporteert frame-nauwkeige **FCPXML 1.10** naar `05_exports/` (standaard **YouTube 4K UHD 3840×2160 @ 24 fps**, ook 25/30/60 fps & 9:16 Shorts) met `V1` hoofdmontage, `V2` disabled runner-ups (druk op `D` in Resolve om te testen), `V3` beat-flashes, `A1` muziek, Ken Burns keyframes en timeline-markers.
   - Inclusief optionele **DaVinci Resolve Studio Scripting Bridge** (macOS) en directe MP4-render.

---

## Installatie & Opstarten op macOS (`Open_Video-Vault.command`)

```bash
git clone https://github.com/MDYES/ai-music-video-vault-studio.git
cd ai-music-video-vault-studio
chmod +x install_to_mac_vault.sh Open_Video-Vault.command
./install_to_mac_vault.sh
```

Daarna start je de studio altijd met één dubbelklik op **`/Users/marc/Documents/ai_music_video_vault/Open_Video-Vault.command`** (je kunt dit bestand ook naar je Bureaublad of de rechterkant van je macOS Dock slepen).

*(Eerste keer openen vanuit Finder op macOS: klik rechts → **Open** om Gatekeeper éénmalig goed te keuren.)*
