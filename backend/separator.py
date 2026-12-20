"""AI vocal separation queue with fast PyTorch MPS/CUDA FP16 MDX, cached RoFormer FP16, and live progress."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import numpy as np

from backend.audio_utils import decode_audio_to_pcm, encode_pcm_to_mp3, get_ffmpeg_bin, transcode_to_mp3
from backend.storage import MODELS_DIR, STEMS_DIR, UPLOADS_DIR, LibraryStore

logger = logging.getLogger(__name__)

_PCT_RE = re.compile(r"(\d{1,3})%\|")


class _SeparationCancelled(Exception):
    """Raised internally to abort an active separation cleanly."""


def _detect_chip_name() -> str:
    if sys.platform == "darwin":
        try:
            out = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            ).strip()
            if out:
                return out
        except Exception:
            pass
    return platform.processor() or "CPU"


def _detect_engine() -> dict[str, Any]:
    """Detect installed separation backend and GPU acceleration."""
    has_mps = False
    has_cuda = False
    try:
        import torch

        has_cuda = bool(torch.cuda.is_available())
        has_mps = bool(torch.backends.mps.is_available())
    except Exception:
        has_mps = False
        has_cuda = False

    chip = _detect_chip_name()
    if has_cuda:
        device_label = "CUDA GPU · FP16"
    elif has_mps:
        short_chip = chip if chip and chip != "arm" else "Apple Silicon"
        device_label = f"{short_chip} GPU · FP16"
    else:
        device_label = "CPU"

    try:
        import audio_separator.separator  # noqa: F401

        return {
            "engine": "audio-separator",
            "mps": has_mps,
            "cuda": has_cuda,
            "chip": chip,
            "device_label": device_label,
        }
    except Exception:
        pass

    try:
        import demucs  # noqa: F401

        return {
            "engine": "demucs",
            "mps": has_mps,
            "cuda": has_cuda,
            "chip": chip,
            "device_label": device_label,
        }
    except Exception:
        pass

    return {
        "engine": "none",
        "mps": has_mps,
        "cuda": has_cuda,
        "chip": chip,
        "device_label": device_label,
    }


ENGINE_INFO = _detect_engine()


def get_available_models() -> list[dict[str, Any]]:
    if ENGINE_INFO["engine"] == "audio-separator":
        fast_desc = (
            "Molt bona neteja instrumental en ~10–25 s amb GPU Apple Silicon (MPS · FP16). Funciona bé des de 8 GB de RAM."
            if ENGINE_INFO.get("mps")
            else "Molt bona neteja instrumental amb acceleració local MDX-Net HQ. Funciona bé des de 8 GB de RAM."
        )
        studio_desc = (
            "Qualitat màxima de karaoke (FP16 a la GPU, 16 GB+ de RAM recomanats, primera descàrrega ~340 MB)."
            if (ENGINE_INFO.get("mps") or ENGINE_INFO.get("cuda"))
            else "Qualitat màxima de karaoke (16 GB+ de RAM recomanats, primera descàrrega ~340 MB, més lent)."
        )
        return [
            {
                "id": "fast",
                "label": "Ràpid · MDX-Net HQ",
                "ram_hint": "8 GB+ RAM",
                "model_file": "UVR-MDX-NET-Inst_HQ_3.onnx",
                "description": fast_desc,
                "recommended": True,
            },
            {
                "id": "studio",
                "label": "Estudi · BS-RoFormer",
                "ram_hint": "16 GB+ RAM",
                "model_file": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
                "description": studio_desc,
                "recommended": False,
            },
        ]
    if ENGINE_INFO["engine"] == "demucs":
        return [
            {
                "id": "fast",
                "label": "Ràpid · Demucs HT",
                "ram_hint": "8 GB+ RAM",
                "model_file": "htdemucs",
                "description": "Separació equilibrada i ràpida amb Meta Demucs. Funciona bé des de 8 GB de RAM.",
                "recommended": True,
            },
            {
                "id": "studio",
                "label": "Estudi · Demucs Fine-Tuned",
                "ram_hint": "16 GB+ RAM",
                "model_file": "htdemucs_ft",
                "description": "Model Demucs afinat per a màxima qualitat instrumental. 16 GB+ de RAM recomanats.",
                "recommended": False,
            },
        ]
    return []


def _format_mb(num_bytes: float) -> str:
    return f"{num_bytes / (1024 * 1024):.1f} MB"


@contextlib.contextmanager
def _intercept_tqdm(
    on_download: Optional[Callable[[int, int], None]] = None,
    on_chunk: Optional[Callable[[int, int], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Iterator[None]:
    """Temporarily wrap tqdm inside audio-separator modules to surface live progress & cancellation."""
    import importlib

    targets: list[tuple[Any, Any]] = []
    module_names = (
        "audio_separator.separator.separator",
        "audio_separator.separator.architectures.mdxc_separator",
        "audio_separator.separator.architectures.mdx_separator",
    )
    for mod_name in module_names:
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        if hasattr(mod, "tqdm"):
            targets.append((mod, getattr(mod, "tqdm")))

    if not targets:
        yield
        return

    class _TrackedTqdm:
        def __init__(self, iterable=None, *args: Any, **kwargs: Any) -> None:
            self._iterable = iterable
            self._total = kwargs.get("total")
            self._unit = str(kwargs.get("unit") or "")
            self._count = 0
            if self._total is None and iterable is not None:
                try:
                    self._total = len(iterable)
                except Exception:
                    self._total = None

        def __iter__(self):
            if self._iterable is None:
                return
            total = self._total or 0
            for idx, item in enumerate(self._iterable, start=1):
                if is_cancelled and is_cancelled():
                    raise _SeparationCancelled()
                yield item
                self._count = idx
                if on_chunk and total > 0:
                    on_chunk(idx, total)

        def update(self, n: int = 1) -> None:
            if is_cancelled and is_cancelled():
                raise _SeparationCancelled()
            self._count += n
            if self._unit.lower() == "ib" and on_download and self._total:
                on_download(self._count, int(self._total))

        def close(self) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc: Any) -> bool:
            return False

    for mod, _orig in targets:
        setattr(mod, "tqdm", _TrackedTqdm)
    try:
        yield
    finally:
        for mod, orig in targets:
            setattr(mod, "tqdm", orig)


def _ensure_safe_stdio() -> None:
    """Replace revoked/broken stdout or stderr (e.g., closed PTY) so Errno 5 cannot abort separation."""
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
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            except OSError:
                pass


def _clear_torch_cache(device: Any) -> None:
    try:
        import torch

        dev_type = getattr(device, "type", str(device))
        if dev_type == "mps" and hasattr(torch.mps, "empty_cache"):
            torch.mps.empty_cache()
        elif dev_type == "cuda" and torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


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
        self._live_lock = threading.Lock()
        self._live_progress: dict[str, dict[str, Any]] = {}
        self._cache_lock = threading.Lock()
        self._mdx_cache: dict[str, dict[str, Any]] = {}
        self._sep_cache: dict[tuple[str, bool], Any] = {}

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
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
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

    def get_live_progress(self, song_id: str) -> Optional[dict[str, Any]]:
        with self._live_lock:
            entry = self._live_progress.get(song_id)
            return dict(entry) if entry is not None else None

    def clear_live_progress(self, song_id: str) -> None:
        with self._live_lock:
            self._live_progress.pop(song_id, None)

    def enqueue(self, song_id: str, model_key: str = "fast") -> Optional[dict[str, Any]]:
        with self._cancel_lock:
            self._cancelled_ids.discard(song_id)
        if model_key not in {"fast", "studio"}:
            model_key = "fast"
        patch = {
            "status": "queued",
            "progress": 2,
            "stage": "queued",
            "stage_label": "A la cua de separació",
            "eta_seconds": None,
            "elapsed_seconds": 0,
            "chunks_done": 0,
            "chunks_total": 0,
            "device_label": ENGINE_INFO.get("device_label", "CPU"),
            "model": model_key,
            "error": None,
        }
        with self._live_lock:
            self._live_progress[song_id] = {
                k: patch[k]
                for k in (
                    "status",
                    "progress",
                    "stage",
                    "stage_label",
                    "eta_seconds",
                    "elapsed_seconds",
                    "chunks_done",
                    "chunks_total",
                    "device_label",
                )
            }
        updated = self.store.update_song(song_id, patch)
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
                    self.clear_live_progress(song_id)
                    continue
                song = self.store.get_song(song_id)
                if not song or not song.get("original_file"):
                    self.clear_live_progress(song_id)
                    continue
                self._active_song_id = song_id
                await asyncio.to_thread(self._run_separation, song_id, model_key)
            except asyncio.CancelledError:
                raise
            except _SeparationCancelled:
                logger.info("Separation cancelled cleanly for %s", song_id)
                self.clear_live_progress(song_id)
            except Exception as exc:
                logger.exception("Separation worker failed for %s: %s", song_id, exc)
                self.clear_live_progress(song_id)
                if not self._is_cancelled(song_id):
                    failed = self.store.update_song(
                        song_id,
                        {
                            "status": "error",
                            "progress": 0,
                            "stage": "error",
                            "stage_label": "Error en la separació",
                            "eta_seconds": None,
                            "chunks_done": 0,
                            "chunks_total": 0,
                            "error": str(exc)[:400],
                        },
                    )
                    if failed:
                        self.emit_song_update(failed)
            finally:
                self._active_song_id = None
                self._queue.task_done()

    def _update_progress(
        self,
        song_id: str,
        progress: int,
        label: str,
        *,
        stage: str = "processing",
        status: str = "processing",
        persist: bool = False,
        eta_seconds: Optional[int] = None,
        elapsed_seconds: Optional[float] = None,
        chunks_done: Optional[int] = None,
        chunks_total: Optional[int] = None,
        device_label: Optional[str] = None,
    ) -> None:
        if self._is_cancelled(song_id):
            return
        clamped = max(0, min(100, int(progress)))
        live_patch: dict[str, Any] = {
            "status": status,
            "progress": clamped,
            "stage": stage,
            "stage_label": label,
            "device_label": device_label or ENGINE_INFO.get("device_label", "CPU"),
        }
        if eta_seconds is not None:
            live_patch["eta_seconds"] = max(0, int(eta_seconds))
        if elapsed_seconds is not None:
            live_patch["elapsed_seconds"] = round(max(0.0, float(elapsed_seconds)), 1)
        if chunks_done is not None:
            live_patch["chunks_done"] = int(chunks_done)
        if chunks_total is not None:
            live_patch["chunks_total"] = int(chunks_total)

        with self._live_lock:
            merged_live = dict(self._live_progress.get(song_id) or {})
            merged_live.update(live_patch)
            self._live_progress[song_id] = merged_live

        if persist:
            song = self.store.update_song(song_id, merged_live)
        else:
            base = self.store.get_song(song_id)
            if not base:
                return
            song = dict(base)
            song.update(merged_live)

        if song:
            self.emit_song_update(song)

    def _clear_pitch_cache(self, stem_dir: Path) -> None:
        for p in stem_dir.glob("*_pitch_*.mp3"):
            p.unlink(missing_ok=True)

    def _run_separation(self, song_id: str, model_key: str) -> None:
        _ensure_safe_stdio()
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
        model_filename = chosen["model_file"]
        t0 = time.perf_counter()

        inst_mp3 = stem_dir / "instrumental.mp3"
        voc_mp3 = stem_dir / "vocals.mp3"

        use_fast_mdx = (
            engine == "audio-separator"
            and model_filename.lower().endswith(".onnx")
            and bool(ENGINE_INFO.get("mps") or ENGINE_INFO.get("cuda"))
        )

        if use_fast_mdx:
            inst_arr, voc_arr, dev_label = self._separate_mdx_accelerated(
                src_path=src_path,
                model_filename=model_filename,
                song_id=song_id,
                t0=t0,
            )
            if self._is_cancelled(song_id):
                raise _SeparationCancelled()
            self._encode_stems_parallel(inst_arr, voc_arr, inst_mp3, voc_mp3, song_id, t0, dev_label)
        elif engine == "audio-separator":
            with tempfile.TemporaryDirectory(prefix=f"canta_{song_id}_") as tmp_dir_str:
                tmp_dir = Path(tmp_dir_str)
                result = self._separate_with_audio_separator(
                    src_path=src_path,
                    tmp_dir=tmp_dir,
                    model_filename=model_filename,
                    song_id=song_id,
                    t0=t0,
                )
                if self._is_cancelled(song_id):
                    raise _SeparationCancelled()
                kind, payload, dev_label = result
                if kind == "numpy":
                    inst_arr, voc_arr = payload
                    self._encode_stems_parallel(inst_arr, voc_arr, inst_mp3, voc_mp3, song_id, t0, dev_label)
                else:
                    raw_inst, raw_voc = payload
                    self._update_progress(
                        song_id,
                        90,
                        "Codificant pistes karaoke (MP3 en paral·lel)…",
                        stage="encoding",
                        persist=True,
                        eta_seconds=2,
                        elapsed_seconds=time.perf_counter() - t0,
                        device_label=dev_label,
                    )
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        f_inst = pool.submit(transcode_to_mp3, raw_inst, inst_mp3, "256k")
                        f_voc = pool.submit(transcode_to_mp3, raw_voc, voc_mp3, "256k")
                        f_inst.result()
                        f_voc.result()
        else:
            with tempfile.TemporaryDirectory(prefix=f"canta_{song_id}_") as tmp_dir_str:
                tmp_dir = Path(tmp_dir_str)
                self._update_progress(
                    song_id,
                    15,
                    "Descodificant àudio (44,1 kHz estèreo)…",
                    stage="decoding",
                    persist=True,
                    elapsed_seconds=time.perf_counter() - t0,
                )
                wav_input = tmp_dir / "input.wav"
                ff_env = os.environ.copy()
                ff_env["PATH"] = f"{Path(sys.executable).parent}:/opt/homebrew/bin:/usr/local/bin:{ff_env.get('PATH', '')}"
                conv = subprocess.run(
                    [get_ffmpeg_bin(), "-y", "-i", str(src_path), "-vn", "-ar", "44100", "-ac", "2", str(wav_input)],
                    capture_output=True,
                    text=True,
                    timeout=180,
                    check=False,
                    env=ff_env,
                )
                if conv.returncode != 0 or not wav_input.exists():
                    raise RuntimeError(f"No s'ha pogut llegir el fitxer d'àudio: {conv.stderr[-300:]}")
                if self._is_cancelled(song_id):
                    raise _SeparationCancelled()
                raw_inst, raw_voc = self._separate_with_demucs(wav_input, tmp_dir, model_filename, song_id, t0)
                if self._is_cancelled(song_id):
                    raise _SeparationCancelled()
                self._update_progress(
                    song_id,
                    90,
                    "Codificant pistes karaoke (MP3 en paral·lel)…",
                    stage="encoding",
                    persist=True,
                    eta_seconds=2,
                    elapsed_seconds=time.perf_counter() - t0,
                )
                with ThreadPoolExecutor(max_workers=2) as pool:
                    f_inst = pool.submit(transcode_to_mp3, raw_inst, inst_mp3, "256k")
                    f_voc = pool.submit(transcode_to_mp3, raw_voc, voc_mp3, "256k")
                    f_inst.result()
                    f_voc.result()

        if self._is_cancelled(song_id):
            raise _SeparationCancelled()

        if not inst_mp3.exists() or inst_mp3.stat().st_size < 1024:
            raise RuntimeError("La pista instrumental generada és buida.")
        if not voc_mp3.exists() or voc_mp3.stat().st_size < 1024:
            raise RuntimeError("La pista de veu generada és buida.")

        elapsed = round(time.perf_counter() - t0, 1)
        self.clear_live_progress(song_id)
        ready = self.store.update_song(
            song_id,
            {
                "status": "ready",
                "progress": 100,
                "stage": "ready",
                "stage_label": f"Karaoke llest ({elapsed}s)",
                "eta_seconds": 0,
                "elapsed_seconds": elapsed,
                "has_instrumental": True,
                "has_vocals": True,
                "engine": engine,
                "model": model_key,
                "device_label": ENGINE_INFO.get("device_label", "CPU"),
                "error": None,
            },
        )
        if ready:
            self.emit_song_update(ready)

    def _encode_stems_parallel(
        self,
        inst_arr: np.ndarray,
        voc_arr: np.ndarray,
        inst_mp3: Path,
        voc_mp3: Path,
        song_id: str,
        t0: float,
        device_label: str,
    ) -> None:
        self._update_progress(
            song_id,
            90,
            "Codificant pistes karaoke (MP3 en paral·lel)…",
            stage="encoding",
            persist=True,
            eta_seconds=2,
            elapsed_seconds=time.perf_counter() - t0,
            device_label=device_label,
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_inst = pool.submit(encode_pcm_to_mp3, inst_arr, inst_mp3, 44100, "256k")
            f_voc = pool.submit(encode_pcm_to_mp3, voc_arr, voc_mp3, 44100, "256k")
            f_inst.result()
            f_voc.result()

    def _get_or_load_mdx_model(self, model_filename: str, song_id: str, t0: float) -> dict[str, Any]:
        with self._cache_lock:
            cached = self._mdx_cache.get(model_filename)
        if cached is not None:
            self._update_progress(
                song_id,
                12,
                "Model en memòria (instantani)",
                stage="loading_model",
                persist=False,
                elapsed_seconds=time.perf_counter() - t0,
                device_label=cached["device_label"],
            )
            return cached

        import onnx2torch
        import torch
        from audio_separator.separator import Separator

        self._update_progress(
            song_id,
            8,
            f"Preparant model {model_filename}…",
            stage="loading_model",
            persist=True,
            elapsed_seconds=time.perf_counter() - t0,
        )

        last_dl_emit = 0.0

        def _on_download(done_bytes: int, total_bytes: int) -> None:
            nonlocal last_dl_emit
            now = time.perf_counter()
            if total_bytes <= 0:
                return
            if now - last_dl_emit < 0.2 and done_bytes < total_bytes:
                return
            last_dl_emit = now
            pct = 8 + int(round((done_bytes / total_bytes) * 6))
            self._update_progress(
                song_id,
                pct,
                f"Descarregant model… {_format_mb(done_bytes)} / {_format_mb(total_bytes)}",
                stage="loading_model",
                persist=False,
                elapsed_seconds=now - t0,
            )

        helper = Separator(model_file_dir=str(MODELS_DIR), info_only=True, log_level=logging.WARNING)
        with _intercept_tqdm(on_download=_on_download, is_cancelled=lambda: self._is_cancelled(song_id)):
            _fn, _mtype, _friendly, model_path, _yaml = helper.download_model_files(model_filename)
        model_data = helper.load_model_data_using_hash(model_path)

        if self._is_cancelled(song_id):
            raise _SeparationCancelled()

        device = torch.device("cuda" if ENGINE_INFO.get("cuda") else "mps")
        chip = ENGINE_INFO.get("chip", "Apple Silicon")
        short_chip = chip if chip and chip != "arm" else "Apple Silicon"
        base_chip = "CUDA" if device.type == "cuda" else short_chip

        pt_model = onnx2torch.convert(model_path).to(device).eval()
        dtype = torch.float32
        dev_label = f"{base_chip} GPU · FP32"
        try:
            pt_model.half()
            dtype = torch.float16
            dev_label = f"{base_chip} GPU · FP16"
        except Exception as exc:
            logger.warning("FP16 conversion failed for %s on %s, using FP32: %s", model_filename, device, exc)
            pt_model = onnx2torch.convert(model_path).to(device).eval()

        entry = {
            "model": pt_model,
            "model_path": model_path,
            "model_data": model_data,
            "device": device,
            "dtype": dtype,
            "device_label": dev_label,
            "base_chip": base_chip,
        }
        with self._cache_lock:
            self._mdx_cache[model_filename] = entry
        return entry

    def _reload_mdx_fp32(self, model_filename: str, entry: dict[str, Any]) -> dict[str, Any]:
        import onnx2torch
        import torch

        device = entry["device"]
        pt_model = onnx2torch.convert(entry["model_path"]).to(device).eval()
        updated = dict(entry)
        updated["model"] = pt_model
        updated["dtype"] = torch.float32
        updated["device_label"] = f"{entry['base_chip']} GPU · FP32"
        with self._cache_lock:
            self._mdx_cache[model_filename] = updated
        return updated

    def _separate_mdx_accelerated(
        self,
        src_path: Path,
        model_filename: str,
        song_id: str,
        t0: float,
    ) -> tuple[np.ndarray, np.ndarray, str]:
        """Fast direct PyTorch MPS/CUDA MDX inference (no CoreML graph fragmentation, no wasted 2nd pass)."""
        import torch
        from audio_separator.separator.uvr_lib_v5.stft import STFT

        entry = self._get_or_load_mdx_model(model_filename, song_id, t0)
        device = entry["device"]
        dtype = entry["dtype"]
        pt_model = entry["model"]
        model_data = entry["model_data"]
        dev_label = entry["device_label"]

        if self._is_cancelled(song_id):
            raise _SeparationCancelled()

        self._update_progress(
            song_id,
            15,
            "Descodificant àudio (44,1 kHz estèreo)…",
            stage="decoding",
            persist=True,
            elapsed_seconds=time.perf_counter() - t0,
            device_label=dev_label,
        )
        mix = decode_audio_to_pcm(src_path, sample_rate=44100)
        if self._is_cancelled(song_id):
            raise _SeparationCancelled()

        dim_f = int(model_data["mdx_dim_f_set"])
        dim_t = 2 ** int(model_data["mdx_dim_t_set"])
        n_fft = int(model_data["mdx_n_fft_scale_set"])
        compensate = float(model_data.get("compensate", 1.0))
        hop_length = 1024
        overlap = 0.25

        peak = float(np.abs(mix).max())
        if peak <= 0.0:
            raise RuntimeError("El fitxer d'àudio és silenciós.")
        if peak > 0.9:
            mix_norm = (mix * (0.9 / peak)).astype(np.float32, copy=False)
        else:
            mix_norm = mix.copy()

        n_samples = mix_norm.shape[1]
        trim = n_fft // 2
        chunk_size = hop_length * (dim_t - 1)
        gen_size = chunk_size - 2 * trim
        step = int((1.0 - overlap) * chunk_size)

        pad = gen_size + trim - (n_samples % gen_size)
        mixture = np.concatenate(
            (np.zeros((2, trim), dtype=np.float32), mix_norm, np.zeros((2, pad), dtype=np.float32)),
            axis=1,
        )
        mix_len = mixture.shape[1]
        result = np.zeros((2, mix_len), dtype=np.float32)
        divider = np.zeros((2, mix_len), dtype=np.float32)
        full_window = np.hanning(chunk_size).astype(np.float32)[None, :]
        stft = STFT(logger, n_fft, hop_length, dim_f, torch.device("cpu"))

        starts = list(range(0, mix_len, step))
        total_chunks = len(starts)
        self._update_progress(
            song_id,
            18,
            f"Separant amb {dev_label} · bloc 0/{total_chunks}",
            stage="separating",
            persist=True,
            elapsed_seconds=time.perf_counter() - t0,
            chunks_done=0,
            chunks_total=total_chunks,
            device_label=dev_label,
        )

        recent_durations: deque[float] = deque(maxlen=8)
        last_emit = 0.0
        chunk_buf = np.empty((2, chunk_size), dtype=np.float32)

        try:
            with torch.no_grad():
                for idx, start in enumerate(starts):
                    if self._is_cancelled(song_id):
                        raise _SeparationCancelled()
                    t_chunk = time.perf_counter()
                    end = min(start + chunk_size, mix_len)
                    actual = end - start

                    if actual == chunk_size:
                        chunk_buf[:] = mixture[:, start:end]
                        win = full_window
                    else:
                        chunk_buf[:, :actual] = mixture[:, start:end]
                        chunk_buf[:, actual:] = 0.0
                        win = np.hanning(actual).astype(np.float32)[None, :]

                    spek = stft(torch.from_numpy(chunk_buf).unsqueeze(0))
                    spek[:, :, :3, :] = 0.0

                    try:
                        pred_dev = pt_model(spek.to(device=device, dtype=dtype))
                        pred = pred_dev.to(device="cpu", dtype=torch.float32)
                        if dtype == torch.float16 and not torch.isfinite(pred).all():
                            raise FloatingPointError("Non-finite FP16 output detected")
                    except Exception as exc:
                        if dtype == torch.float16:
                            logger.warning(
                                "MDX FP16 fallback to FP32 for %s (chunk %d): %s",
                                model_filename,
                                idx + 1,
                                exc,
                            )
                            entry = self._reload_mdx_fp32(model_filename, entry)
                            pt_model = entry["model"]
                            dtype = entry["dtype"]
                            dev_label = entry["device_label"]
                            pred = pt_model(spek.to(device=device, dtype=dtype)).to(device="cpu", dtype=torch.float32)
                        else:
                            raise

                    tar_wave = stft.inverse(pred).squeeze(0).numpy()
                    result[:, start:end] += tar_wave[:, :actual] * win
                    divider[:, start:end] += win

                    chunk_dt = time.perf_counter() - t_chunk
                    if idx >= 1 or total_chunks <= 2:
                        recent_durations.append(chunk_dt)

                    done = idx + 1
                    now = time.perf_counter()
                    if done == 1 or done == total_chunks or (now - last_emit) >= 0.20:
                        last_emit = now
                        avg_dt = (sum(recent_durations) / len(recent_durations)) if recent_durations else chunk_dt
                        remaining = total_chunks - done
                        eta = int(round(avg_dt * remaining + 2.5))
                        pct = 18 + int(round((done / total_chunks) * 70))
                        self._update_progress(
                            song_id,
                            pct,
                            f"Separant amb {dev_label} · bloc {done}/{total_chunks}",
                            stage="separating",
                            persist=False,
                            eta_seconds=eta,
                            elapsed_seconds=now - t0,
                            chunks_done=done,
                            chunks_total=total_chunks,
                            device_label=dev_label,
                        )
        finally:
            _clear_torch_cache(device)

        tar = (result / np.maximum(divider, 1e-8))[:, trim : trim + n_samples]
        primary = tar * compensate
        secondary = mix_norm - primary

        # Preserve exact relative balance between instrumental and vocals while preventing clipping
        max_stem = max(float(np.abs(primary).max()), float(np.abs(secondary).max()), 1e-6)
        if max_stem > 0.95:
            scale = 0.92 / max_stem
            primary *= scale
            secondary *= scale

        primary_name = str(model_data.get("primary_stem", "Instrumental")).lower()
        if "inst" in primary_name or "no_voc" in primary_name or "karaoke" in primary_name:
            inst_arr = np.ascontiguousarray(primary.T, dtype=np.float32)
            voc_arr = np.ascontiguousarray(secondary.T, dtype=np.float32)
        else:
            voc_arr = np.ascontiguousarray(primary.T, dtype=np.float32)
            inst_arr = np.ascontiguousarray(secondary.T, dtype=np.float32)

        return inst_arr, voc_arr, dev_label

    def _get_or_load_separator(
        self,
        model_filename: str,
        out_dir: Path,
        song_id: str,
        t0: float,
    ) -> tuple[Any, str]:
        from audio_separator.separator import Separator

        use_fp16 = bool(ENGINE_INFO.get("mps") and "roformer" in model_filename.lower())
        cache_key = (model_filename, use_fp16)
        dev_label = ENGINE_INFO.get("device_label", "CPU")
        if not use_fp16 and ENGINE_INFO.get("mps") and "roformer" in model_filename.lower():
            dev_label = f"{ENGINE_INFO.get('chip', 'Apple Silicon')} GPU"
        elif not ENGINE_INFO.get("mps") and not ENGINE_INFO.get("cuda"):
            dev_label = "CPU"

        with self._cache_lock:
            cached = self._sep_cache.get(cache_key)

        if cached is not None:
            cached.output_dir = str(out_dir)
            if cached.model_instance is not None:
                cached.model_instance.output_dir = str(out_dir)
            self._update_progress(
                song_id,
                12,
                "Model en memòria (instantani)",
                stage="loading_model",
                persist=False,
                elapsed_seconds=time.perf_counter() - t0,
                device_label=dev_label,
            )
            return cached, dev_label

        self._update_progress(
            song_id,
            8,
            f"Carregant model {model_filename}…",
            stage="loading_model",
            persist=True,
            elapsed_seconds=time.perf_counter() - t0,
            device_label=dev_label,
        )

        last_dl_emit = 0.0

        def _on_download(done_bytes: int, total_bytes: int) -> None:
            nonlocal last_dl_emit
            now = time.perf_counter()
            if total_bytes <= 0:
                return
            if now - last_dl_emit < 0.2 and done_bytes < total_bytes:
                return
            last_dl_emit = now
            pct = 8 + int(round((done_bytes / total_bytes) * 8))
            self._update_progress(
                song_id,
                pct,
                f"Descarregant model… {_format_mb(done_bytes)} / {_format_mb(total_bytes)}",
                stage="loading_model",
                persist=False,
                elapsed_seconds=now - t0,
                device_label=dev_label,
            )

        sep = Separator(
            output_dir=str(out_dir),
            output_format="WAV",
            model_file_dir=str(MODELS_DIR),
            normalization_threshold=0.9,
            use_native_fp16=use_fp16,
            log_level=logging.WARNING,
        )
        with _intercept_tqdm(on_download=_on_download, is_cancelled=lambda: self._is_cancelled(song_id)):
            sep.load_model(model_filename=model_filename)

        with self._cache_lock:
            self._sep_cache[cache_key] = sep
        return sep, dev_label

    def _separate_with_audio_separator(
        self,
        src_path: Path,
        tmp_dir: Path,
        model_filename: str,
        song_id: str,
        t0: float,
    ) -> tuple[str, tuple[Any, Any], str]:
        out_dir = tmp_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)

        sep, dev_label = self._get_or_load_separator(model_filename, out_dir, song_id, t0)
        if self._is_cancelled(song_id):
            raise _SeparationCancelled()

        self._update_progress(
            song_id,
            16,
            "Descodificant àudio (44,1 kHz estèreo)…",
            stage="decoding",
            persist=True,
            elapsed_seconds=time.perf_counter() - t0,
            device_label=dev_label,
        )
        mix = decode_audio_to_pcm(src_path, sample_rate=44100)
        if self._is_cancelled(song_id):
            raise _SeparationCancelled()

        self._update_progress(
            song_id,
            18,
            f"Separant amb {dev_label}…",
            stage="separating",
            persist=True,
            elapsed_seconds=time.perf_counter() - t0,
            device_label=dev_label,
        )

        last_emit = 0.0
        last_chunk_ts = time.perf_counter()
        recent_dts: deque[float] = deque(maxlen=8)

        def _on_chunk(done: int, total: int) -> None:
            nonlocal last_emit, last_chunk_ts
            now = time.perf_counter()
            dt = now - last_chunk_ts
            last_chunk_ts = now
            if done >= 2 or total <= 2:
                recent_dts.append(dt)
            if done == 1 or done == total or (now - last_emit) >= 0.20:
                last_emit = now
                avg_dt = (sum(recent_dts) / len(recent_dts)) if recent_dts else dt
                eta = int(round(avg_dt * max(0, total - done) + 3.0))
                pct = 18 + int(round((done / total) * 70))
                self._update_progress(
                    song_id,
                    pct,
                    f"Separant amb {dev_label} · bloc {done}/{total}",
                    stage="separating",
                    persist=False,
                    eta_seconds=eta,
                    elapsed_seconds=now - t0,
                    chunks_done=done,
                    chunks_total=total,
                    device_label=dev_label,
                )

        try:
            with _intercept_tqdm(on_chunk=_on_chunk, is_cancelled=lambda: self._is_cancelled(song_id)):
                stems = sep.separate_numpy(mix.T, 44100)
            inst_arr: Optional[np.ndarray] = None
            voc_arr: Optional[np.ndarray] = None
            for name, arr in stems.items():
                low = name.lower()
                if "instrumental" in low or "no_vocals" in low or "(no vocals)" in low or "inst" in low:
                    inst_arr = arr
                elif "vocal" in low:
                    voc_arr = arr
            if inst_arr is None or voc_arr is None:
                raise RuntimeError(f"audio-separator no ha generat ambdues pistes (sortida: {list(stems.keys())})")
            return "numpy", (inst_arr, voc_arr), dev_label
        except NotImplementedError:
            wav_input = tmp_dir / "input.wav"
            ff_env = os.environ.copy()
            ff_env["PATH"] = f"{Path(sys.executable).parent}:/opt/homebrew/bin:/usr/local/bin:{ff_env.get('PATH', '')}"
            conv = subprocess.run(
                [get_ffmpeg_bin(), "-y", "-i", str(src_path), "-vn", "-ar", "44100", "-ac", "2", str(wav_input)],
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
                env=ff_env,
            )
            if conv.returncode != 0 or not wav_input.exists():
                raise RuntimeError(f"No s'ha pogut llegir el fitxer d'àudio: {conv.stderr[-300:]}")
            with _intercept_tqdm(on_chunk=_on_chunk, is_cancelled=lambda: self._is_cancelled(song_id)):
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
            if not inst_path or not voc_path or not inst_path.exists() or not voc_path.exists():
                raise RuntimeError(f"audio-separator no ha generat ambdues pistes (sortida: {output_files})")
            return "files", (inst_path, voc_path), dev_label

    def _run_demucs_cmd(self, cmd: list[str], song_id: str, device_label: str, t0: float) -> tuple[int, str]:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        tail: deque[str] = deque(maxlen=40)
        buf = ""
        last_emit = 0.0
        try:
            assert proc.stderr is not None
            while True:
                if self._is_cancelled(song_id):
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise _SeparationCancelled()
                ch = proc.stderr.read(64)
                if not ch:
                    break
                buf += ch
                while "\r" in buf or "\n" in buf:
                    sep_idx = min([i for i in (buf.find("\r"), buf.find("\n")) if i != -1])
                    line = buf[:sep_idx]
                    buf = buf[sep_idx + 1 :]
                    if line.strip():
                        tail.append(line.strip())
                    m = _PCT_RE.search(line)
                    if m:
                        raw_pct = max(0, min(100, int(m.group(1))))
                        now = time.perf_counter()
                        if raw_pct in (0, 100) or (now - last_emit) >= 0.25:
                            last_emit = now
                            mapped = 18 + int(round((raw_pct / 100.0) * 70))
                            self._update_progress(
                                song_id,
                                mapped,
                                f"Separant amb {device_label} ({raw_pct}%)…",
                                stage="separating",
                                persist=False,
                                elapsed_seconds=now - t0,
                                device_label=device_label,
                            )
            rc = proc.wait(timeout=600)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise RuntimeError("Demucs ha superat el temps límit.")
        return rc, "\n".join(tail)

    def _separate_with_demucs(
        self,
        wav_input: Path,
        tmp_dir: Path,
        model_name: str,
        song_id: str,
        t0: float,
    ) -> tuple[Path, Path]:
        out_dir = tmp_dir / "demucs_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        device = "mps" if ENGINE_INFO["mps"] else "cpu"
        dev_label = f"Demucs ({device.upper()})"
        self._update_progress(
            song_id,
            18,
            f"Separant amb {dev_label}…",
            stage="separating",
            persist=True,
            elapsed_seconds=time.perf_counter() - t0,
            device_label=dev_label,
        )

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
        rc, stderr_tail = self._run_demucs_cmd(cmd, song_id, dev_label, t0)
        if rc != 0 and device == "mps":
            logger.warning("Demucs MPS failed, retrying on CPU: %s", stderr_tail[-300:])
            cmd[cmd.index("mps")] = "cpu"
            rc, stderr_tail = self._run_demucs_cmd(cmd, song_id, "Demucs (CPU)", t0)
        if rc != 0:
            raise RuntimeError(f"Demucs ha fallat: {stderr_tail[-400:]}")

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
