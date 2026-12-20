"""Native macOS desktop window wrapper for Karaoke Studio (pywebview WKWebView + embedded FastAPI)."""

from __future__ import annotations

import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

# Ensure project root is on sys.path even when launched from Finder / Applications
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

LOG_FILE = Path.home() / "Library" / "Logs" / "KaraokeStudio.log"
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)


def _ensure_safe_stdio() -> None:
    """Redirect detached/broken stdout/stderr to the log file so PTY teardown never triggers Errno 5."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        broken = stream is None
        if not broken:
            try:
                stream.write("")
                stream.flush()
            except OSError:
                broken = True
        if broken:
            try:
                setattr(sys, name, open(LOG_FILE, "a", encoding="utf-8", buffering=1))
            except OSError:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


_ensure_safe_stdio()
_log_handlers: list[logging.Handler] = [logging.FileHandler(LOG_FILE, encoding="utf-8")]
if getattr(sys.stderr, "isatty", lambda: False)():
    _log_handlers.append(logging.StreamHandler())
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=_log_handlers,
)
logger = logging.getLogger("karaoke-desktop")

MEDIA_EXTS = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus", ".aac", ".webm", ".mp4", ".mov", ".mkv"}
DEFAULT_PORT = 8765


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.6):
            return True
    except OSError:
        return False


def _is_karaoke_server(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.2) as resp:
            if resp.status == 200:
                body = resp.read().decode("utf-8", errors="ignore")
                return "Karaoke Studio" in body
    except Exception:
        return False
    return False


def _find_free_port(preferred: int = DEFAULT_PORT) -> int:
    if not _port_open("127.0.0.1", preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class DesktopBridge:
    """JavaScript-to-macOS bridge providing native NSOpenPanel / NSSavePanel dialogs."""

    def __init__(self, port: int) -> None:
        self.port = port
        self._window: Any = None

    def set_window(self, window: Any) -> None:
        self._window = window

    def pick_files(self) -> list[str]:
        import webview

        if not self._window:
            return []
        file_types = ("Àudio i vídeo (*.mp3;*.m4a;*.flac;*.wav;*.ogg;*.opus;*.aac;*.mp4;*.mov;*.mkv)",)
        result = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=file_types,
        )
        if not result:
            return []
        return [str(p) for p in result if Path(p).suffix.lower() in MEDIA_EXTS]

    def pick_folder(self) -> list[str]:
        import webview

        if not self._window:
            return []
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return []
        folder = Path(result[0])
        if not folder.exists() or not folder.is_dir():
            return []
        found: list[str] = []
        for path in sorted(folder.rglob("*")):
            if path.is_file() and path.suffix.lower() in MEDIA_EXTS:
                found.append(str(path))
        return found

    def pick_output_folder(self) -> Optional[str]:
        import webview

        if not self._window:
            return None
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return None
        return str(result[0])

    def export_mp3(
        self,
        song_id: str,
        title: str,
        vocal_volume: float = 0.0,
        inst_volume: float = 1.0,
        semitones: int = 0,
    ) -> dict[str, Any]:
        import httpx
        import webview

        safe = re.sub(r"[^A-Za-z0-9À-ÿ._ -]+", "_", title or "karaoke").strip(" ._") or "karaoke"
        suffix = "karaoke" if float(vocal_volume) <= 0.01 else f"veu-{int(float(vocal_volume)*100)}"
        default_name = f"{safe} ({suffix}).mp3"

        if not self._window:
            return {"saved": False}

        save_target = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=str(Path.home() / "Downloads"),
            save_filename=default_name,
            file_types=("Àudio MP3 (*.mp3)",),
        )
        if not save_target:
            return {"saved": False}

        dest = Path(save_target[0] if isinstance(save_target, (list, tuple)) else save_target)
        if dest.suffix.lower() != ".mp3":
            dest = dest.with_suffix(".mp3")

        params = {
            "vocal_volume": f"{float(vocal_volume):.2f}",
            "inst_volume": f"{float(inst_volume):.2f}",
            "semitones": str(int(semitones)),
        }
        url = f"http://127.0.0.1:{self.port}/api/songs/{song_id}/export"
        with httpx.Client(timeout=180.0) as client:
            with client.stream("GET", url, params=params) as resp:
                resp.raise_for_status()
                with dest.open("wb") as f:
                    for chunk in resp.iter_bytes():
                        f.write(chunk)
        return {"saved": True, "filename": dest.name, "path": str(dest)}

    def restart_app(self) -> dict[str, bool]:
        """Spawn a fresh instance of Karaoke Studio and close the current window."""
        log_fh = open(LOG_FILE, "ab")
        try:
            subprocess.Popen(
                [sys.executable, str(BASE_DIR / "desktop_app.py")],
                cwd=str(BASE_DIR),
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            log_fh.close()
        if self._window:
            threading.Timer(0.25, self._window.destroy).start()
        return {"restarting": True}


def main() -> None:
    import uvicorn
    import webview

    # Ensure venv binaries (ffmpeg / yt-dlp) and Homebrew tools are visible when launched from Finder
    os.environ["PATH"] = f"{Path(sys.executable).parent}:/opt/homebrew/bin:/usr/local/bin:{os.environ.get('PATH', '')}"

    server: Optional[uvicorn.Server] = None
    server_thread: Optional[threading.Thread] = None

    port = _find_free_port(DEFAULT_PORT)
    config = uvicorn.Config("backend.main:app", host="0.0.0.0", port=port, log_level="warning")
    server = uvicorn.Server(config)

    def _run() -> None:
        server.run()

    server_thread = threading.Thread(target=_run, daemon=True)
    server_thread.start()

    for _ in range(60):
        if _is_karaoke_server(port):
            break
        time.sleep(0.25)
    else:
        logger.error("Embedded server did not start in time on port %s", port)

    bridge = DesktopBridge(port=port)
    url = f"http://127.0.0.1:{port}"
    window = webview.create_window(
        "Karaoke Studio",
        url,
        width=1260,
        height=820,
        min_size=(840, 580),
        background_color="#161618",
        js_api=bridge,
    )
    bridge.set_window(window)

    def _on_closed() -> None:
        if server is not None:
            server.should_exit = True

    window.events.closed += _on_closed
    webview.start()

    if server is not None:
        server.should_exit = True
    if server_thread is not None:
        server_thread.join(timeout=2.0)


if __name__ == "__main__":
    main()
