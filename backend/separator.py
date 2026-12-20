"""AI vocal separation queue supporting audio-separator (MDX-Net / BS-RoFormer) and Demucs fallback."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from backend.audio_utils import get_ffmpeg_bin, transcode_to_mp3
from backend.storage import MODELS_DIR, STEMS_DIR, UPLOADS_DIR, LibraryStore

logger = logging.getLogger(__name__)


def _detect_engine() -> dict[str, Any]:
    """Detect installed separation backend and Apple Silicon acceleration."""
    has_mps = False
    try:
        import torch

        has_mps = bool(torch.backends.mps.is_available())
    except Exception:
        has_mps = False

    try:
        import audio_separator.separator  # noqa: F401

        return {"engine": "audio-separator", "mps": has_mps}
    except Exception:
        pass

    try:
        import demucs  # noqa: F401

        return {"engine": "demucs", "mps": has_mps}
    except Exception:
        pass

    return {"engine": "none", "mps": has_mps}


ENGINE_INFO = _detect_engine()


def get_available_models() -> list[dict[str, Any]]:
    if ENGINE_INFO["engine"] == "audio-separator":
        return [
            {
                "id": "fast",
                "label": "Ràpid · MDX-Net HQ",
                "model_file": "UVR-MDX-NET-Inst_HQ_3.onnx",
                "description": "Molt bona neteja instrumental en ~15–35 s a l'Apple M2.",
                "recommended": True,
            },
            {
                "id": "studio",
                "label": "Estudi · BS-RoFormer",
                "model_file": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
                "description": "Qualitat màxima de karaoke (primera descàrrega ~340 MB, més lent).",
                "recommended": False,
            },
        ]
    if ENGINE_INFO["engine"] == "demucs":
        return [
            {
                "id": "fast",
                "label": "Ràpid · Demucs HT",
                "model_file": "htdemucs",
                "description": "Separació equilibrada i ràpida amb Meta Demucs.",
                "recommended": True,
            },
            {
                "id": "studio",
                "label": "Estudi · Demucs Fine-Tuned",
                "model_file": "htdemucs_ft",
                "description": "Model Demucs afinat per a màxima qualitat instrumental.",
                "recommended": False,
            },
        ]
    return []


class SeparationManager:
    """Serial background queue so only one heavy AI separation runs at a time."""

    def __init__(self, store: LibraryStore, serializer: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None) -> None:
        self.store = store
        self._serializer = serializer
        self._queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self._worker_task: Optional[asyncio.Task[None]] = None
        self._listeners: set[asyncio.Queue[dict[str, Any]]] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._active_song_id: Optional[str] = None
        self._cancel_lock = threading.Lock()
        self._cancelled_ids: set[str] = set()

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._worker_loop())

    async def stop(self) -> None:
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._listeners.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._listeners.discard(q)

    def _emit_sync(self, event: dict[str, Any]) -> None:
        if self._loop is None:
            return
        self._loop.call_soon_threadsafe(self._broadcast_nowait, event)

    def _broadcast_nowait(self, event: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in list(self._listeners):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:
                    dead.append(q)
        for q in dead:
            self._listeners.discard(q)

    def emit_song_update(self, song: dict[str, Any], event_type: str = "song_updated") -> None:
        payload = self._serializer(song) if self._serializer else song
        self._emit_sync({"type": event_type, "song": payload})

    def enqueue(self, song_id: str, model_key: str = "fast") -> Optional[dict[str, Any]]:
        with self._cancel_lock:
            self._cancelled_ids.discard(song_id)
        if model_key not in {"fast", "studio"}:
            model_key = "fast"
        updated = self.store.update_song(
            song_id,
            {
                "status": "queued",
                "progress": 5,
                "stage_label": "A la cua de separació",
                "model": model_key,
                "error": None,
            },
        )
        if updated:
            self.emit_song_update(updated)
            self._queue.put_nowait((song_id, model_key))
        return updated

    def mark_cancelled(self, song_id: str) -> None:
        with self._cancel_lock:
            self._cancelled_ids.add(song_id)

    def _is_cancelled(self, song_id: str) -> bool:
        with self._cancel_lock:
            return song_id in self._cancelled_ids

    async def _worker_loop(self) -> None:
        while True:
            song_id, model_key = await self._queue.get()
            try:
                if self._is_cancelled(song_id):
                    continue
                song = self.store.get_song(song_id)
                if not song or not song.get("original_file"):
                    continue
                self._active_song_id = song_id
                await asyncio.to_thread(self._run_separation, song_id, model_key)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Separation worker failed for %s: %s", song_id, exc)
                if not self._is_cancelled(song_id):
                    failed = self.store.update_song(
                        song_id,
                        {
                            "status": "error",
                            "progress": 0,
                            "stage_label": "Error en la separació",
                            "error": str(exc)[:400],
                        },
                    )
                    if failed:
                        self.emit_song_update(failed)
            finally:
                self._active_song_id = None
                self._queue.task_done()

    def _update_progress(self, song_id: str, progress: int, label: str, status: str = "processing") -> None:
        if self._is_cancelled(song_id):
            return
        updated = self.store.update_song(
            song_id,
            {"status": status, "progress": progress, "stage_label": label},
        )
        if updated:
            self.emit_song_update(updated)

    def _clear_pitch_cache(self, stem_dir: Path) -> None:
        for p in stem_dir.glob("*_pitch_*.mp3"):
            p.unlink(missing_ok=True)

    def _run_separation(self, song_id: str, model_key: str) -> None:
        song = self.store.get_song(song_id)
        if not song:
            return
        src_path = UPLOADS_DIR / song["original_file"]
        if not src_path.exists():
            raise FileNotFoundError(f"No s'ha trobat el fitxer d'àudio: {src_path.name}")

        stem_dir = STEMS_DIR / song_id
        stem_dir.mkdir(parents=True, exist_ok=True)
        self._clear_pitch_cache(stem_dir)

        models = {m["id"]: m for m in get_available_models()}
        if not models:
            raise RuntimeError("No hi ha cap motor d'IA instal·lat (audio-separator o demucs).")
        chosen = models.get(model_key) or models["fast"]

        engine = ENGINE_INFO["engine"]
        t0 = time.time()
        self._update_progress(song_id, 15, f"Carregant model {chosen['label']}…")

        with tempfile.TemporaryDirectory(prefix=f"canta_{song_id}_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            # Prepare clean 44.1kHz stereo WAV input for deterministic behavior across formats
            self._update_progress(song_id, 22, "Preparant l'àudio per a la IA…")
            wav_input = tmp_dir / "input.wav"
            ff_env = os.environ.copy()
            ff_env["PATH"] = f"{Path(sys.executable).parent}:/opt/homebrew/bin:/usr/local/bin:{ff_env.get('PATH', '')}"
            conv = subprocess.run(
                [
                    get_ffmpeg_bin(),
                    "-y",
                    "-i",
                    str(src_path),
                    "-vn",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    str(wav_input),
                ],
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
                env=ff_env,
            )
            if conv.returncode != 0 or not wav_input.exists():
                raise RuntimeError(f"No s'ha pogut llegir el fitxer d'àudio: {conv.stderr[-300:]}")

            if self._is_cancelled(song_id):
                return

            if engine == "audio-separator":
                raw_inst, raw_voc = self._separate_with_audio_separator(
                    wav_input, tmp_dir, chosen["model_file"], song_id
                )
            else:
                raw_inst, raw_voc = self._separate_with_demucs(
                    wav_input, tmp_dir, chosen["model_file"], song_id
                )

            if self._is_cancelled(song_id):
                return

            self._update_progress(song_id, 88, "Codificant pistes karaoke (MP3)…")
            inst_mp3 = stem_dir / "instrumental.mp3"
            voc_mp3 = stem_dir / "vocals.mp3"
            transcode_to_mp3(raw_inst, inst_mp3, bitrate="256k")
            transcode_to_mp3(raw_voc, voc_mp3, bitrate="256k")

            if not inst_mp3.exists() or inst_mp3.stat().st_size < 1024:
                raise RuntimeError("La pista instrumental generada és buida.")
            if not voc_mp3.exists() or voc_mp3.stat().st_size < 1024:
                raise RuntimeError("La pista de veu generada és buida.")

        elapsed = round(time.time() - t0, 1)
        ready = self.store.update_song(
            song_id,
            {
                "status": "ready",
                "progress": 100,
                "stage_label": f"Karaoke llest ({elapsed}s)",
                "has_instrumental": True,
                "has_vocals": True,
                "engine": engine,
                "model": model_key,
                "error": None,
            },
        )
        if ready:
            self.emit_song_update(ready)

    def _separate_with_audio_separator(
        self,
        wav_input: Path,
        tmp_dir: Path,
        model_filename: str,
        song_id: str,
    ) -> tuple[Path, Path]:
        from audio_separator.separator import Separator

        out_dir = tmp_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)

        self._update_progress(song_id, 30, f"Iniciant {model_filename}…")
        sep = Separator(
            output_dir=str(out_dir),
            output_format="WAV",
            model_file_dir=str(MODELS_DIR),
            normalization_threshold=0.9,
        )
        sep.load_model(model_filename=model_filename)
        self._update_progress(song_id, 48, "Separant la veu de la música…")
        output_files = sep.separate(str(wav_input))

        inst_path: Optional[Path] = None
        voc_path: Optional[Path] = None
        for f in output_files:
            p = Path(f)
            if not p.is_absolute():
                p = out_dir / p
            low = p.name.lower()
            if "instrumental" in low or "no_vocals" in low or "(no vocals)" in low:
                inst_path = p
            elif "vocal" in low:
                voc_path = p

        if not inst_path or not voc_path:
            # Fallback by listing output directory
            wavs = sorted(out_dir.glob("*.wav"))
            for p in wavs:
                low = p.name.lower()
                if not inst_path and ("inst" in low or "other" in low or "music" in low):
                    inst_path = p
                elif not voc_path and "voc" in low:
                    voc_path = p

        if not inst_path or not voc_path or not inst_path.exists() or not voc_path.exists():
            raise RuntimeError(f"audio-separator no ha generat ambdues pistes (sortida: {output_files})")

        return inst_path, voc_path

    def _separate_with_demucs(
        self,
        wav_input: Path,
        tmp_dir: Path,
        model_name: str,
        song_id: str,
    ) -> tuple[Path, Path]:
        import sys

        out_dir = tmp_dir / "demucs_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        device = "mps" if ENGINE_INFO["mps"] else "cpu"
        self._update_progress(song_id, 45, f"Separant amb Demucs ({device.upper()})…")

        cmd = [
            sys.executable,
            "-m",
            "demucs",
            "--two-stems=vocals",
            "-n",
            model_name,
            "-d",
            device,
            "-o",
            str(out_dir),
            str(wav_input),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
        if res.returncode != 0 and device == "mps":
            logger.warning("Demucs MPS failed, retrying on CPU: %s", res.stderr[-300:])
            cmd[cmd.index("mps")] = "cpu"
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Demucs ha fallat: {res.stderr[-400:]}")

        stem_folder = out_dir / model_name / wav_input.stem
        inst_path = stem_folder / "no_vocals.wav"
        voc_path = stem_folder / "vocals.wav"
        if not inst_path.exists() or not voc_path.exists():
            raise RuntimeError("Demucs no ha generat no_vocals.wav i vocals.wav.")
        return inst_path, voc_path


def cleanup_song_files(song_id: str, original_file: Optional[str], cover_filename: Optional[str]) -> None:
    """Remove all stored audio, stems, pitch caches, and covers for a deleted song."""
    if original_file:
        (UPLOADS_DIR / original_file).unlink(missing_ok=True)
    if cover_filename:
        from backend.storage import COVERS_DIR

        (COVERS_DIR / cover_filename).unlink(missing_ok=True)
    stem_dir = STEMS_DIR / song_id
    if stem_dir.exists():
        shutil.rmtree(stem_dir, ignore_errors=True)
