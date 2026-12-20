#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo ""
echo "=============================================="
echo "  Instal·lació de Karaoke Studio"
echo "=============================================="

# 1. Pick Python 3.11+ (preferred for audio-separator & pywebview on Apple Silicon)
PY_BIN=""
for candidate in /usr/local/bin/python3.11 /opt/homebrew/bin/python3.11 python3.11 python3.12 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    PY_BIN="$(command -v "$candidate")"
    break
  fi
done

if [[ -z "$PY_BIN" ]]; then
  echo "ERROR: Cal Python 3.11 o superior (o fes servir setup_mac.sh que el descarrega sol)."
  exit 1
fi

echo "Utilitzant Python: $PY_BIN ($("$PY_BIN" --version))"

# 2. Create .venv & install dependencies + yt-dlp + bundled ffmpeg
if [[ ! -d ".venv" ]]; then
  "$PY_BIN" -m venv .venv
fi

.venv/bin/python -m pip install --upgrade pip wheel setuptools
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install --no-deps "audio-separator>=0.45"
.venv/bin/pip install --upgrade "yt-dlp[default,deno]" imageio-ffmpeg

# Provide .venv/bin/ffmpeg automatically if system ffmpeg isn't installed
if ! command -v ffmpeg >/dev/null 2>&1; then
  FFMPEG_EXE="$(.venv/bin/python -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')"
  if [[ -n "$FFMPEG_EXE" && -f "$FFMPEG_EXE" ]]; then
    ln -sf "$FFMPEG_EXE" ".venv/bin/ffmpeg"
    chmod +x ".venv/bin/ffmpeg"
  fi
fi

# 3. Build native macOS Karaoke Studio.app and copy to Applications
if [[ "$(uname)" == "Darwin" ]]; then
  .venv/bin/python scripts/build_mac_app.py --install-applications
  echo ""
  echo "Llest! Obre 'Karaoke Studio.app' des d'Aplicacions."
else
  echo ""
  echo "Llest! Executa ./start.sh per obrir Karaoke Studio al navegador."
fi
