#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if [[ ! -d ".venv" ]]; then
  echo "ERROR: No s'ha trobat l'entorn .venv. Executa la instal·lació primer."
  exit 1
fi

PORT="${PORT:-8765}"
LAN_IP="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)"

echo ""
echo "=============================================="
echo "  Karaoke Studio — Generador Local amb IA"
echo "=============================================="
echo "  Al teu Mac:   http://localhost:${PORT}"
if [[ -n "$LAN_IP" ]]; then
  echo "  iPad / TV:    http://${LAN_IP}:${PORT}"
fi
echo "  Prem Ctrl+C per aturar el servidor."
echo "=============================================="
echo ""

exec "$DIR/.venv/bin/uvicorn" backend.main:app --host 0.0.0.0 --port "$PORT"
