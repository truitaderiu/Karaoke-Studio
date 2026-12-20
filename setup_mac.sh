#!/usr/bin/env bash
set -euo pipefail

# Karaoke Studio — Instal·lador automàtic per a Mac (sense Homebrew, sense Xcode, sense sudo)
REPO_TARBALL="https://github.com/truitaderiu/Karaoke-Studio/archive/refs/heads/main.tar.gz"
INSTALL_DIR="$HOME/KaraokeStudio"
TMP_DIR="$(mktemp -d)"

cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

echo ""
echo "=================================================="
echo "  Instal·lant Karaoke Studio al teu Mac..."
echo "  (No cal que facis res, trigarà uns 2 minuts)"
echo "=================================================="
echo ""

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "ERROR: Aquest instal·lador és per a macOS. En Linux o altres sistemes, fes servir ./install.sh."
  exit 1
fi

ARCH="$(uname -m)"
MACOS_VER="$(sw_vers -productVersion 2>/dev/null || echo '?')"
echo "Sistema detectat: macOS ${MACOS_VER} (${ARCH})"
if [[ "$ARCH" != "arm64" ]]; then
  echo "AVÍS: Karaoke Studio està optimitzada per a Mac amb Apple Silicon (M1–M4). En Mac Intel poden faltar rodes precompilades de PyTorch."
fi
echo ""

# 1. Descarregar l'app sense necessitar git ni Xcode
echo "[1/5] Descarregant Karaoke Studio..."
curl -fsSL "$REPO_TARBALL" -o "$TMP_DIR/app.tar.gz"
mkdir -p "$TMP_DIR/extracted"
tar -xzf "$TMP_DIR/app.tar.gz" -C "$TMP_DIR/extracted"
SRC_DIR="$(find "$TMP_DIR/extracted" -mindepth 1 -maxdepth 1 -type d | head -n 1)"

if [[ -z "$SRC_DIR" ]]; then
  echo "ERROR: No s'ha pogut descomprimir el paquet descarregat."
  exit 1
fi

mkdir -p "$INSTALL_DIR"
# Copia els fitxers nous sense tocar mai data/ (cançons guardades) ni .venv/
for item in backend frontend scripts desktop_app.py start.sh install.sh setup_mac.sh requirements.txt VERSION README.md PRODUCT.md DESIGN.md .gitignore; do
  if [[ -e "$SRC_DIR/$item" ]]; then
    rm -rf "$INSTALL_DIR/$item"
    cp -R "$SRC_DIR/$item" "$INSTALL_DIR/$item"
  fi
done
chmod +x "$INSTALL_DIR/start.sh" "$INSTALL_DIR/install.sh" "$INSTALL_DIR/setup_mac.sh"

# 2. Instal·lar uv (gestor de Python lleuger i ràpid, sense permisos d'administrador)
echo "[2/5] Preparant el motor Python..."
if ! command -v uv >/dev/null 2>&1 && [[ ! -x "$HOME/.local/bin/uv" ]]; then
  curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null
fi
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
UV_BIN="$(command -v uv)"

cd "$INSTALL_DIR"

# 3. Crear l'entorn aïllat amb Python 3.11 automàtic (inclou pip amb --seed)
echo "[3/5] Configurant l'entorn intern..."
if [[ ! -d ".venv" ]]; then
  "$UV_BIN" venv --seed --python 3.11 .venv
elif ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
  "$UV_BIN" pip install --python .venv/bin/python pip
fi

# 4. Instal·lar totes les dependències (inclou IA, app nativa, yt-dlp i ffmpeg integrat; sense compilar diffq)
echo "[4/5] Instal·lant la IA de separació de veus i ffmpeg (triga una mica)..."
"$UV_BIN" pip install --python .venv/bin/python -r requirements.txt
"$UV_BIN" pip install --python .venv/bin/python --no-deps "audio-separator>=0.45"
"$UV_BIN" pip install --python .venv/bin/python --upgrade "yt-dlp[default,deno]" imageio-ffmpeg

# Si el Mac no té ffmpeg instal·lat al sistema, enllacem el que porta imageio-ffmpeg
if ! command -v ffmpeg >/dev/null 2>&1; then
  FFMPEG_EXE="$(.venv/bin/python -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')"
  if [[ -n "$FFMPEG_EXE" && -f "$FFMPEG_EXE" ]]; then
    ln -sf "$FFMPEG_EXE" ".venv/bin/ffmpeg"
    chmod +x ".venv/bin/ffmpeg"
  fi
fi

# 5. Crear l'aplicació nativa i posar-la a Aplicacions
echo "[5/5] Creant Karaoke Studio.app i obrint-la..."
.venv/bin/python scripts/build_mac_app.py --install-applications

echo ""
echo "=================================================="
echo "  Ja ho tens! Karaoke Studio està instal·lada."
echo "  La trobaràs sempre a la carpeta Aplicacions."
echo "=================================================="
echo ""

if [[ -d "/Applications/Karaoke Studio.app" ]]; then
  open "/Applications/Karaoke Studio.app"
elif [[ -d "$HOME/Applications/Karaoke Studio.app" ]]; then
  open "$HOME/Applications/Karaoke Studio.app"
else
  open "$INSTALL_DIR/Karaoke Studio.app"
fi
