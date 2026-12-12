#!/bin/bash
set -e

# Ensure Homebrew (Apple Silicon & Intel, incl. Node 22+), Volta, nvm and standard paths are available when double-clicked from Finder
export PATH="/opt/homebrew/bin:/opt/homebrew/opt/node/bin:/opt/homebrew/opt/node@22/bin:/usr/local/bin:/usr/local/opt/node/bin:/usr/local/opt/node@22/bin:$HOME/.volta/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
if [ -d "$HOME/.nvm/versions/node" ]; then
    for _nvm_bin in "$HOME/.nvm/versions/node"/v*/bin; do
        [ -d "$_nvm_bin" ] && export PATH="$_nvm_bin:$PATH"
    done
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DEFAULT_VAULT="/Users/marc/Documents/ai_music_video_vault"

# Locate _catalog regardless of whether Open_Video-Vault.command sits on Desktop, in VAULT_DIR, or in _catalog
if [ -f "$SCRIPT_DIR/studio_ui.py" ]; then
    CATALOG_DIR="$SCRIPT_DIR"
    VAULT_DIR="$(dirname "$CATALOG_DIR")"
elif [ -f "$SCRIPT_DIR/_catalog/studio_ui.py" ]; then
    VAULT_DIR="$SCRIPT_DIR"
    CATALOG_DIR="$VAULT_DIR/_catalog"
elif [ -f "$DEFAULT_VAULT/_catalog/studio_ui.py" ]; then
    VAULT_DIR="$DEFAULT_VAULT"
    CATALOG_DIR="$VAULT_DIR/_catalog"
else
    echo "❌ Kan studio_ui.py niet vinden in $SCRIPT_DIR of $DEFAULT_VAULT/_catalog"
    read -r -p "Druk op Enter om af te sluiten..."
    exit 1
fi

export AI_VAULT_DIR="$VAULT_DIR"
cd "$CATALOG_DIR"

echo "🌀 AI Video Vault — Alchemist Montage Studio starten..."
echo "   Vault:   $VAULT_DIR"
echo "   Catalog: $CATALOG_DIR"

# Ensure isolated .venv exists and always run via .venv/bin/python (never system Python)
VENV_DIR="$CATALOG_DIR/.venv"
if [ ! -x "$VENV_DIR/bin/python" ] && [ ! -x "$VENV_DIR/bin/python3" ]; then
    if [ -x "$VAULT_DIR/.venv/bin/python" ] || [ -x "$VAULT_DIR/.venv/bin/python3" ]; then
        VENV_DIR="$VAULT_DIR/.venv"
    else
        echo "🐍 Python virtualenv aanmaken in $VENV_DIR..."
        python3 -m venv "$VENV_DIR"
    fi
fi
VENV_PY="$VENV_DIR/bin/python"
if [ ! -x "$VENV_PY" ]; then
    VENV_PY="$VENV_DIR/bin/python3"
fi

# shellcheck disable=SC1091
source "$VENV_DIR/bin/activate"

# Verify ALL core runtime modules inside .venv (incl. librosa & soundfile)
if ! "$VENV_PY" -c "import streamlit, plotly, librosa, soundfile, scipy, numpy, PIL, cv2, av, playwright" >/dev/null 2>&1; then
    echo "📦 Benodigde packages installeren uit requirements.txt in $VENV_DIR..."
    "$VENV_PY" -m pip install -r "$CATALOG_DIR/requirements.txt"
    "$VENV_PY" -m playwright install chromium >/dev/null 2>&1 || true
fi

if [ -d "$CATALOG_DIR/.sync_profile" ] && [ -f "$CATALOG_DIR/studio_settings.json" ]; then
    if "$VENV_PY" -c "import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get('auto_sync_on_startup') else 1)" "$CATALOG_DIR/studio_settings.json" 2>/dev/null; then
        "$VENV_PY" "$CATALOG_DIR/cloud_sync.py" --auto-on-start >/dev/null 2>&1 &
    fi
fi

PORT=8501
OLD_PIDS="$(lsof -ti "tcp:$PORT" 2>/dev/null || true)"
if [ -n "$OLD_PIDS" ] || pgrep -f "$CATALOG_DIR/studio_ui.py" >/dev/null 2>&1; then
    echo "🔄 Oude studio-sessie op poort $PORT stoppen zodat de nieuwste code + Playwright laden..."
    pkill -f "$CATALOG_DIR/studio_ui.py" >/dev/null 2>&1 || true
    if [ -n "$OLD_PIDS" ]; then
        kill $OLD_PIDS >/dev/null 2>&1 || true
    fi
    sleep 1
fi

echo "🚀 Studio draait op http://localhost:$PORT (Python: $VENV_PY)"
echo "   (Sluit dit venster om de studio te stoppen)"

# Open browser cleanly once Streamlit starts listening
(
    for _ in $(seq 1 30); do
        if curl -s "http://localhost:$PORT" >/dev/null 2>&1; then
            open "http://localhost:$PORT"
            break
        fi
        sleep 0.5
    done
) &

"$VENV_PY" -m streamlit run "$CATALOG_DIR/studio_ui.py" --server.port "$PORT" --server.headless true --theme.base dark || {
    echo ""
    echo "⚠️  Studio is gestopt met een foutmelding."
    read -r -p "Druk op Enter om af te sluiten..."
}
