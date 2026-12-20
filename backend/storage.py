"""Thread-safe JSON library storage and synthetic studio demo track generator."""

from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import numpy as np
import soundfile as sf

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
STEMS_DIR = DATA_DIR / "stems"
COVERS_DIR = DATA_DIR / "covers"
MODELS_DIR = DATA_DIR / "models"
EXPORTS_DIR = DATA_DIR / "exports"
LIBRARY_FILE = DATA_DIR / "library.json"

for _d in (DATA_DIR, UPLOADS_DIR, STEMS_DIR, COVERS_DIR, MODELS_DIR, EXPORTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)


class LibraryStore:
    """Atomic JSON persistence for the local karaoke library."""

    def __init__(self, path: Path = LIBRARY_FILE) -> None:
        self.path = path
        self._lock = threading.RLock()
        if not self.path.exists():
            self._write_raw({"songs": []})

    def _read_raw(self) -> dict[str, Any]:
        try:
            text = self.path.read_text(encoding="utf-8")
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("songs"), list):
                return data
        except Exception as exc:
            logger.warning("Failed to read library.json, resetting: %s", exc)
        return {"songs": []}

    def _write_raw(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp.json")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list_songs(self) -> list[dict[str, Any]]:
        with self._lock:
            songs = self._read_raw()["songs"]
            songs.sort(key=lambda s: (0 if not s.get("is_demo") else 1, -(s.get("created_at") or 0)))
            return songs

    def get_song(self, song_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            for s in self._read_raw()["songs"]:
                if s["id"] == song_id:
                    return dict(s)
        return None

    def upsert_song(self, song: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_raw()
            songs = data["songs"]
            for i, existing in enumerate(songs):
                if existing["id"] == song["id"]:
                    songs[i] = song
                    self._write_raw(data)
                    return dict(song)
            songs.append(song)
            self._write_raw(data)
            return dict(song)

    def update_song(self, song_id: str, patch: dict[str, Any]) -> Optional[dict[str, Any]]:
        with self._lock:
            data = self._read_raw()
            for s in data["songs"]:
                if s["id"] == song_id:
                    s.update(patch)
                    s["updated_at"] = time.time()
                    self._write_raw(data)
                    return dict(s)
        return None

    def delete_song(self, song_id: str) -> bool:
        with self._lock:
            data = self._read_raw()
            before = len(data["songs"])
            data["songs"] = [s for s in data["songs"] if s["id"] != song_id]
            if len(data["songs"]) == before:
                return False
            self._write_raw(data)
            return True


def new_song_id() -> str:
    return uuid.uuid4().hex[:12]


def _encode_wav_to_mp3(wav_path: Path, mp3_path: Path) -> None:
    from backend.audio_utils import get_ffmpeg_bin

    cmd = [
        get_ffmpeg_bin(),
        "-y",
        "-i",
        str(wav_path),
        "-ar",
        "44100",
        "-ac",
        "2",
        "-codec:a",
        "libmp3lame",
        "-b:a",
        "192k",
        str(mp3_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Failed encoding demo stem: {res.stderr[-300:]}")


DEMO_LYRICS = """[00:00.00]♪ Introducció sintètica d'estudi ♪
[00:04.00]Benvingut a Karaoke Studio
[00:08.00]Aquesta pista és una prova sintètica
[00:12.00]Baixa el volum de la veu guia a zero
[00:16.00]I escolta com queda només la base musical
[00:20.00]Pots canviar el to amb els botons de semitons
[00:24.00]Cerca qualsevol cançó o arrossega un MP3 o FLAC
[00:28.00]♪ Final de la prova d'estudi ♪"""


def create_demo_song(store: LibraryStore) -> dict[str, Any]:
    """Create a clearly labeled synthetic dual-stem demo song so playback works out of the box."""
    existing = next((s for s in store.list_songs() if s.get("is_demo")), None)
    if existing:
        inst_file = STEMS_DIR / existing["id"] / "instrumental.mp3"
        voc_file = STEMS_DIR / existing["id"] / "vocals.mp3"
        if inst_file.exists() and voc_file.exists():
            return existing

    song_id = existing["id"] if existing else "demo-estudi"
    stem_dir = STEMS_DIR / song_id
    stem_dir.mkdir(parents=True, exist_ok=True)
    upload_path = UPLOADS_DIR / f"{song_id}.mp3"

    sr = 44100
    duration = 32.0
    t = np.linspace(0, duration, int(sr * duration), endpoint=False)

    # Warm acoustic-inspired chord progression (C - Am - F - G, 4s each, repeated twice)
    chords = [
        (130.81, 196.00, 261.63, 329.63),  # Cmaj
        (110.00, 164.81, 220.00, 261.63),  # Am
        (87.31, 174.61, 220.00, 261.63),   # Fmaj
        (98.00, 196.00, 246.94, 293.66),   # Gmaj
    ]
    inst = np.zeros_like(t)
    beat_env = 0.55 + 0.45 * np.exp(-((t % 0.5) * 6.5))  # gentle 120 BPM acoustic strum pulse
    for bar_idx in range(8):
        start = int(bar_idx * 4.0 * sr)
        end = int((bar_idx + 1) * 4.0 * sr)
        seg = t[start:end] - bar_idx * 4.0
        env = np.minimum(1.0, seg / 0.08) * np.minimum(1.0, (4.0 - seg) / 0.15)
        chord = chords[bar_idx % len(chords)]
        wave = sum(np.sin(2 * np.pi * f * seg) * (0.28 if i == 0 else 0.14) for i, f in enumerate(chord))
        # Subtle warm second harmonic
        wave += 0.06 * np.sin(2 * np.pi * chord[2] * 2 * seg)
        inst[start:end] = wave * env * beat_env[start:end]

    # Soft bass kick pulse every second
    kick_phase = (t % 1.0)
    kick = 0.22 * np.sin(2 * np.pi * (55 + 85 * np.exp(-kick_phase * 28)) * kick_phase) * np.exp(-kick_phase * 14)
    inst = np.clip((inst + kick) * 0.72, -0.95, 0.95)

    # Distinct vocal-guide melody (warm formant-like lead between 04s and 28s)
    notes = [
        (4.0, 4.9, 523.25), (5.0, 5.9, 587.33), (6.0, 7.6, 659.25),
        (8.0, 8.9, 659.25), (9.0, 9.9, 587.33), (10.0, 11.6, 523.25),
        (12.0, 12.9, 440.00), (13.0, 13.9, 523.25), (14.0, 15.6, 587.33),
        (16.0, 16.9, 587.33), (17.0, 17.9, 659.25), (18.0, 19.6, 493.88),
        (20.0, 20.9, 523.25), (21.0, 21.9, 659.25), (22.0, 23.6, 783.99),
        (24.0, 24.9, 698.46), (25.0, 25.9, 659.25), (26.0, 27.6, 523.25),
    ]
    voc = np.zeros_like(t)
    for n_start, n_end, freq in notes:
        i0 = int(n_start * sr)
        i1 = int(n_end * sr)
        seg = t[i0:i1] - n_start
        dur = n_end - n_start
        vib = 1.0 + 0.005 * np.sin(2 * np.pi * 5.2 * seg)
        env = np.minimum(1.0, seg / 0.04) * np.minimum(1.0, (dur - seg) / 0.08)
        voice_tone = (
            0.55 * np.sin(2 * np.pi * freq * vib * seg)
            + 0.25 * np.sin(2 * np.pi * freq * 2 * vib * seg)
            + 0.12 * np.sin(2 * np.pi * freq * 3 * vib * seg)
        )
        voc[i0:i1] = voice_tone * env * 0.42

    mix = np.clip(inst + voc * 0.9, -0.98, 0.98)

    # Stereo gentle width
    inst_st = np.column_stack([inst, inst * 0.96])
    voc_st = np.column_stack([voc, voc])
    mix_st = np.column_stack([mix, mix * 0.98])

    tmp_inst = stem_dir / "_tmp_inst.wav"
    tmp_voc = stem_dir / "_tmp_voc.wav"
    tmp_mix = stem_dir / "_tmp_mix.wav"
    try:
        sf.write(str(tmp_inst), inst_st, sr)
        sf.write(str(tmp_voc), voc_st, sr)
        sf.write(str(tmp_mix), mix_st, sr)
        _encode_wav_to_mp3(tmp_inst, stem_dir / "instrumental.mp3")
        _encode_wav_to_mp3(tmp_voc, stem_dir / "vocals.mp3")
        _encode_wav_to_mp3(tmp_mix, upload_path)
    finally:
        for p in (tmp_inst, tmp_voc, tmp_mix):
            p.unlink(missing_ok=True)

    now = time.time()
    song = {
        "id": song_id,
        "title": "Prova d'estudi (àudio sintètic)",
        "artist": "Karaoke Studio · Demo",
        "album": "Demostració local",
        "duration": duration,
        "status": "ready",
        "progress": 100,
        "stage_label": "Karaoke llest",
        "model": "demo",
        "engine": "synthetic",
        "is_demo": True,
        "has_original": True,
        "has_instrumental": True,
        "has_vocals": True,
        "original_file": upload_path.name,
        "cover_filename": None,
        "spotify_url": None,
        "manel_album_id": None,
        "lyrics_synced": DEMO_LYRICS,
        "lyrics_plain": "\n".join(line.split("]", 1)[1] for line in DEMO_LYRICS.splitlines()),
        "lyrics_source": "demo",
        "error": None,
        "created_at": now,
        "updated_at": now,
    }
    return store.upsert_song(song)
