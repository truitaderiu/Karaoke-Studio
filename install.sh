#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo ""
echo "=============================================="
echo "  Instal·lació de Karaoke Studio"
echo "=============================================="

# 1. Check ffmpeg
if ! command -v ffmpeg >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    echo "Instal·lant ffmpeg amb Homebrew..."
    brew install ffmpeg
  else
    echo "AVÍS: No s'ha trobat ffmpeg. Instal·la Homebrew (https://brew.sh) i executa: brew install ffmpeg"
  fi
fi

# 2. Pick Python 3.11+ (preferred for audio-separator & pywebview on Apple Silicon)
PY_BIN=""
for candidate in /usr/local/bin/python3.11 /opt/homebrew/bin/python3.11 python3.11 python3.12 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    PY_BIN="$(command -v "$candidate")"
    break
  fi
done

if [[ -z "$PY_BIN" ]]; then
  echo "ERROR: Cal Python 3.11 o superior. Instal·la'l amb: brew install python@3.11"
  exit 1
fi

echo "Utilitzant Python: $PY_BIN ($("$PY_BIN" --version))"

# 3. Create .venv & install dependencies + yt-dlp
if [[ ! -d ".venv" ]]; then
  "$PY_BIN" -m venv .venv
fi

.venv/bin/python -m pip install --upgrade pip wheel setuptools
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install --upgrade yt-dlp

# 4. Build native macOS Karaoke Studio.app
if [[ "$(uname)" == "Darwin" ]]; then
  .venv/bin/python scripts/build_mac_app.py
  echo ""
  echo "Llest! Obre 'Karaoke Studio.app' (la pots arrossegar a /Aplicacions o al Dock)."
else
  echo ""
  echo "Llest! Executa ./start.sh per obrir Karaoke Studio al navegador."
fi
