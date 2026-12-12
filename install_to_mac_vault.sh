#!/bin/bash
set -euo pipefail

# Veilige installer voor Marc's macOS AI Video Vault
VAULT_DIR="${AI_VAULT_DIR:-/Users/marc/Documents/ai_music_video_vault}"
CATALOG_DIR="$VAULT_DIR/_catalog"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
STAMP="$(date +%Y%m%d_%H%M%S)"

echo "🌀 Installeren van AI Video Vault — Alchemist Studio"
echo "   Bron:  $SRC_DIR"
echo "   Doel:  $CATALOG_DIR"

mkdir -p \
    "$VAULT_DIR/00_inbox" \
    "$VAULT_DIR/01_references/characters" \
    "$VAULT_DIR/01_references/environments" \
    "$VAULT_DIR/01_references/style_looks" \
    "$VAULT_DIR/02_stills_keyframes" \
    "$VAULT_DIR/03_video_clips/uncategorized_broll" \
    "$VAULT_DIR/04_audio_stems" \
    "$VAULT_DIR/05_exports" \
    "$CATALOG_DIR/exporters" \
    "$CATALOG_DIR/ui" \
    "$CATALOG_DIR/.streamlit" \
    "$CATALOG_DIR/components/drag_sorter" \
    "$CATALOG_DIR/projects" \
    "$CATALOG_DIR/cache/segments" \
    "$CATALOG_DIR/cache/thumbs" \
    "$CATALOG_DIR/cache/mini_previews" \
    "$CATALOG_DIR/cache/mcp_tmp" \
    "$CATALOG_DIR/.sync_profile"

# Maak altijd eerst een veilige backup van bestaande studio_ui.py, ingest.py, catalog.db en gebruikersinstellingen
BACKUP_DIR="$CATALOG_DIR/_backups/$STAMP"
if [ -f "$CATALOG_DIR/studio_ui.py" ] || [ -f "$CATALOG_DIR/ingest.py" ] || [ -f "$CATALOG_DIR/catalog.db" ] || [ -f "$CATALOG_DIR/scenes.json" ] || [ -f "$CATALOG_DIR/studio_settings.json" ]; then
    mkdir -p "$BACKUP_DIR"
    [ -f "$CATALOG_DIR/studio_ui.py" ] && cp "$CATALOG_DIR/studio_ui.py" "$BACKUP_DIR/studio_ui.py.bak"
    [ -f "$CATALOG_DIR/ingest.py" ] && cp "$CATALOG_DIR/ingest.py" "$BACKUP_DIR/ingest.py.bak"
    [ -f "$CATALOG_DIR/catalog.db" ] && cp "$CATALOG_DIR/catalog.db" "$BACKUP_DIR/catalog.db.bak"
    [ -f "$CATALOG_DIR/scenes.json" ] && cp "$CATALOG_DIR/scenes.json" "$BACKUP_DIR/scenes.json.bak"
    [ -f "$CATALOG_DIR/studio_settings.json" ] && cp "$CATALOG_DIR/studio_settings.json" "$BACKUP_DIR/studio_settings.json.bak"
    echo "💾 Backup gemaakt in: $BACKUP_DIR"
fi

# Kopieer alle studio-modules naar _catalog
for f in config.py db.py still_motion.py audio_analyzer.py video_analyzer.py edit_engine.py preview_renderer.py ingest.py mcp_importer.py cloud_sync.py media_server.py hyperframes_bridge.py ui_theme.py drag_sorter.py studio_ui.py requirements.txt README.md; do
    cp "$SRC_DIR/$f" "$CATALOG_DIR/$f"
done

cp "$SRC_DIR/exporters/__init__.py" "$CATALOG_DIR/exporters/__init__.py"
cp "$SRC_DIR/exporters/fcpxml_exporter.py" "$CATALOG_DIR/exporters/fcpxml_exporter.py"
cp "$SRC_DIR/exporters/resolve_bridge.py" "$CATALOG_DIR/exporters/resolve_bridge.py"
cp "$SRC_DIR/ui/"*.py "$CATALOG_DIR/ui/"
cp "$SRC_DIR/.streamlit/config.toml" "$CATALOG_DIR/.streamlit/config.toml"
cp "$SRC_DIR/components/drag_sorter/index.html" "$CATALOG_DIR/components/drag_sorter/index.html"

# Installeer Open_Video-Vault.command in vault-hoofdmap, _catalog én ~/Desktop/Open_Video_Vault.command
cp "$SRC_DIR/Open_Video-Vault.command" "$VAULT_DIR/Open_Video-Vault.command"
cp "$SRC_DIR/Open_Video-Vault.command" "$CATALOG_DIR/Open_Video-Vault.command"
chmod +x "$VAULT_DIR/Open_Video-Vault.command" "$CATALOG_DIR/Open_Video-Vault.command"
if [ -d "$HOME/Desktop" ]; then
    cp "$SRC_DIR/Open_Video-Vault.command" "$HOME/Desktop/Open_Video_Vault.command"
    chmod +x "$HOME/Desktop/Open_Video_Vault.command"
fi
if [ -f "$HOME/Desktop/Open_Video-Vault.command" ]; then
    cp "$SRC_DIR/Open_Video-Vault.command" "$HOME/Desktop/Open_Video-Vault.command"
    chmod +x "$HOME/Desktop/Open_Video-Vault.command"
fi

SKIP_PIP=0
REINSTALL_PIP=0
for arg in "$@"; do
    if [ "$arg" = "--skip-pip" ]; then
        SKIP_PIP=1
    elif [ "$arg" = "--reinstall-pip" ]; then
        REINSTALL_PIP=1
    fi
done

# Maak Python virtualenv & installeer dependencies via expliciet VENV_PY
if [ "$SKIP_PIP" -eq 0 ]; then
    export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
    VENV_DIR="$CATALOG_DIR/.venv"
    if [ ! -x "$VENV_DIR/bin/python" ] && [ ! -x "$VENV_DIR/bin/python3" ]; then
        echo "🐍 Python virtualenv aanmaken in $VENV_DIR..."
        python3 -m venv "$VENV_DIR"
    fi
    VENV_PY="$VENV_DIR/bin/python"
    if [ ! -x "$VENV_PY" ]; then
        VENV_PY="$VENV_DIR/bin/python3"
    fi

    # shellcheck disable=SC1091
    source "$VENV_DIR/bin/activate"
    if [ "$REINSTALL_PIP" -eq 1 ] || ! "$VENV_PY" -c "import streamlit, plotly, librosa, soundfile, scipy, numpy, PIL, cv2, av, playwright" >/dev/null 2>&1; then
        echo "📦 Packages installeren in $VENV_DIR met exacte versies uit requirements.txt..."
        "$VENV_PY" -m pip install -r "$CATALOG_DIR/requirements.txt"
        "$VENV_PY" -m playwright install chromium || true
    else
        echo "⚡ Alle Python-packages al aanwezig in .venv — update in 2 seconden klaar!"
    fi

    export PATH="/opt/homebrew/bin:/opt/homebrew/opt/node/bin:/opt/homebrew/opt/node@22/bin:/usr/local/bin:/usr/local/opt/node/bin:/usr/local/opt/node@22/bin:$HOME/.volta/bin:$PATH"
    if [ -d "$HOME/.nvm/versions/node" ]; then
        for _nvm_bin in "$HOME/.nvm/versions/node"/v*/bin; do
            [ -d "$_nvm_bin" ] && export PATH="$_nvm_bin:$PATH"
        done
    fi
    if ! command -v ffmpeg >/dev/null 2>&1 && command -v brew >/dev/null 2>&1; then
        echo "🍺 FFmpeg ontbreekt — installeren via Homebrew..."
        brew install ffmpeg || true
    fi
    if ! command -v ffmpeg >/dev/null 2>&1; then
        echo "ℹ️  Let op: ffmpeg staat nog niet op PATH. Voor de snelste previews op Mac: brew install ffmpeg"
    else
        echo "✅ ffmpeg gevonden: $(command -v ffmpeg)"
    fi
    NODE_MAJOR=0
    if command -v node >/dev/null 2>&1; then
        NODE_MAJOR=$(node -p "parseInt(process.versions.node.split('.')[0], 10)" 2>/dev/null || echo 0)
    fi
    if [ "${NODE_MAJOR:-0}" -lt 22 ] && command -v brew >/dev/null 2>&1; then
        echo "🍺 Node.js 22+ ontbreekt (nodig voor HyperFrames Studio/CLI) — installeren via Homebrew..."
        brew install node || true
        hash -r 2>/dev/null || true
        if command -v node >/dev/null 2>&1; then
            NODE_MAJOR=$(node -p "parseInt(process.versions.node.split('.')[0], 10)" 2>/dev/null || echo 0)
        fi
    fi
    if [ "${NODE_MAJOR:-0}" -ge 22 ] && command -v npx >/dev/null 2>&1; then
        echo "🟢 Node ($(node -v 2>/dev/null || echo '22+')) + npx gevonden voor HyperFrames Studio/CLI."
    else
        echo "ℹ️  Optioneel voor HyperFrames Studio/CLI: installeer Node.js 22+ (bijv. via 'brew install node' of https://nodejs.org)"
    fi
fi

STALE_PIDS="$(lsof -ti "tcp:8501" 2>/dev/null || true)"
if [ -n "$STALE_PIDS" ] || pgrep -f "$CATALOG_DIR/studio_ui.py" >/dev/null 2>&1; then
    pkill -f "$CATALOG_DIR/studio_ui.py" >/dev/null 2>&1 || true
    if [ -n "$STALE_PIDS" ]; then
        kill $STALE_PIDS >/dev/null 2>&1 || true
    fi
    echo "🔄 Oude draaiende studio-sessie gestopt zodat je direct de nieuwe versie + Playwright krijgt."
fi

echo ""
echo "✅ Installatie voltooid!"
echo "👉 Dubbelklik nu in Finder op: $VAULT_DIR/Open_Video-Vault.command"
echo "   (Je kunt Open_Video-Vault.command ook naar je Dock of Bureaublad slepen.)"
