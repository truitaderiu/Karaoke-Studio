"""Audio metadata extraction, transcoding, pitch shifting, and mixing via mutagen & ffmpeg."""

from __future__ import annotations

import colorsys
import hashlib
import logging
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

import numpy as np
from mutagen import File as MutagenFile
from mutagen.flac import FLAC
from mutagen.id3 import APIC, ID3
from mutagen.mp4 import MP4
from PIL import Image

logger = logging.getLogger(__name__)

_RUBBERBAND_AVAILABLE: Optional[bool] = None
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_SAMPLERATE_RE = re.compile(r"(\d{4,6})\s*Hz")


def _search_path() -> str:
    venv_bin = str(Path(sys.executable).parent)
    return f"{venv_bin}:/opt/homebrew/bin:/usr/local/bin:{os.environ.get('PATH', '')}"


def get_ffmpeg_bin() -> str:
    """Resolve ffmpeg binary: system/venv PATH first, then bundled imageio-ffmpeg."""
    found = shutil.which("ffmpeg", path=_search_path())
    if found:
        return found
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return str(exe)
    except Exception:
        pass
    return "ffmpeg"


def ffmpeg_available() -> bool:
    bin_path = get_ffmpeg_bin()
    if bin_path != "ffmpeg":
        return Path(bin_path).exists()
    return shutil.which("ffmpeg", path=_search_path()) is not None


def has_rubberband() -> bool:
    """Detect once whether local ffmpeg has the librubberband filter compiled in."""
    global _RUBBERBAND_AVAILABLE
    if _RUBBERBAND_AVAILABLE is not None:
        return _RUBBERBAND_AVAILABLE
    try:
        res = subprocess.run(
            [get_ffmpeg_bin(), "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        _RUBBERBAND_AVAILABLE = "rubberband" in res.stdout.lower()
    except Exception:
        _RUBBERBAND_AVAILABLE = False
    return _RUBBERBAND_AVAILABLE


def clean_title_from_filename(filename: str) -> tuple[str, Optional[str]]:
    """Convert filenames like '01 - Manel - Al mar!.mp3' into (title, artist_guess)."""
    stem = Path(filename).stem
    stem = stem.replace("_", " ").strip()
    # Strip leading track numbers like "01 ", "01. ", "1 - ", "01-"
    stem = re.sub(r"^\d{1,3}[\s._\-]+", "", stem).strip()
    # Split on " - " if present
    if " - " in stem:
        parts = [p.strip() for p in stem.split(" - ", 1)]
        if parts[0] and parts[1]:
            return parts[1], parts[0]
    return stem or Path(filename).stem, None


def probe_duration(file_path: Path) -> float:
    """Return audio duration in seconds via ffprobe, falling back to ffmpeg -i."""
    ffprobe = shutil.which("ffprobe", path=_search_path())
    if ffprobe:
        try:
            res = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(file_path),
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            val = res.stdout.strip()
            if val:
                return float(val)
        except Exception:
            pass
    try:
        res = subprocess.run(
            [get_ffmpeg_bin(), "-hide_banner", "-i", str(file_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        m = _DURATION_RE.search(res.stderr or "")
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0.0


def probe_sample_rate(file_path: Path) -> int:
    """Return sample rate of the first audio stream via ffprobe, falling back to ffmpeg -i."""
    ffprobe = shutil.which("ffprobe", path=_search_path())
    if ffprobe:
        try:
            res = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "stream=sample_rate",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(file_path),
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            val = res.stdout.strip()
            if val:
                return int(val)
        except Exception:
            pass
    try:
        res = subprocess.run(
            [get_ffmpeg_bin(), "-hide_banner", "-i", str(file_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        m = _SAMPLERATE_RE.search(res.stderr or "")
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 44100


def _save_embedded_cover(audio: Any, cover_out_path: Path) -> Optional[str]:
    """Extract embedded cover art if present. Returns suffix or None."""
    try:
        data: Optional[bytes] = None
        ext = ".jpg"

        if hasattr(audio, "tags") and audio.tags is not None:
            tags = audio.tags
            if isinstance(tags, ID3):
                for key in tags.keys():
                    if key.startswith("APIC"):
                        frame: APIC = tags[key]
                        data = frame.data
                        if frame.mime and "png" in frame.mime.lower():
                            ext = ".png"
                        break
            elif isinstance(audio, MP4) and "covr" in tags and tags["covr"]:
                covr = tags["covr"][0]
                data = bytes(covr)
                if getattr(covr, "imageformat", None) == 14:
                    ext = ".png"
            elif isinstance(audio, FLAC) and audio.pictures:
                pic = audio.pictures[0]
                data = pic.data
                if pic.mime and "png" in pic.mime.lower():
                    ext = ".png"
            else:
                for key in list(tags.keys()):
                    if key.startswith("APIC"):
                        frame = tags[key]
                        data = getattr(frame, "data", None)
                        mime = getattr(frame, "mime", "") or ""
                        if "png" in mime.lower():
                            ext = ".png"
                        if data:
                            break

        if data:
            target = cover_out_path.with_suffix(ext)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            return target.name
    except Exception as exc:
        logger.debug("Cover extraction skipped: %s", exc)
    return None


def extract_metadata(file_path: Path, original_filename: str, cover_out_path: Path) -> dict[str, Any]:
    """Extract tags (title, artist, album, duration, cover) with filename fallbacks."""
    fallback_title, fallback_artist = clean_title_from_filename(original_filename)
    meta: dict[str, Any] = {
        "title": fallback_title,
        "artist": fallback_artist or "",
        "album": "",
        "duration": 0.0,
        "cover_filename": None,
    }
    try:
        audio = MutagenFile(str(file_path))
        if audio is not None:
            if getattr(audio, "info", None) and getattr(audio.info, "length", None):
                meta["duration"] = round(float(audio.info.length), 2)

            tags = MutagenFile(str(file_path), easy=True)
            if tags is not None and tags.tags:
                if "title" in tags.tags and tags.tags["title"]:
                    val = str(tags.tags["title"][0]).strip()
                    if val:
                        meta["title"] = val
                if "artist" in tags.tags and tags.tags["artist"]:
                    val = str(tags.tags["artist"][0]).strip()
                    if val:
                        meta["artist"] = val
                if "album" in tags.tags and tags.tags["album"]:
                    val = str(tags.tags["album"][0]).strip()
                    if val:
                        meta["album"] = val

            meta["cover_filename"] = _save_embedded_cover(audio, cover_out_path)
    except Exception as exc:
        logger.warning("Metadata read failed for %s: %s", file_path, exc)

    if meta["duration"] <= 0:
        meta["duration"] = round(probe_duration(file_path), 2)

    return meta


def transcode_to_mp3(src: Path, dst: Path, bitrate: str = "256k") -> Path:
    """Transcode any audio file to a clean 44.1kHz stereo MP3 for fast Web Audio decoding."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        get_ffmpeg_bin(),
        "-y",
        "-i",
        str(src),
        "-vn",
        "-ar",
        "44100",
        "-ac",
        "2",
        "-codec:a",
        "libmp3lame",
        "-b:a",
        bitrate,
        str(dst),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
    if res.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
        raise RuntimeError(f"ffmpeg transcode failed: {res.stderr[-400:]}")
    return dst


def decode_audio_to_pcm(src: Path, sample_rate: int = 44100) -> np.ndarray:
    """Decode any audio/video file directly into contiguous float32 stereo PCM with shape (2, N)."""
    ff_env = os.environ.copy()
    ff_env["PATH"] = _search_path()
    cmd = [
        get_ffmpeg_bin(),
        "-v",
        "error",
        "-i",
        str(src),
        "-vn",
        "-ar",
        str(sample_rate),
        "-ac",
        "2",
        "-f",
        "f32le",
        "pipe:1",
    ]
    res = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
        check=False,
        env=ff_env,
    )
    if res.returncode != 0 or not res.stdout:
        err = res.stderr.decode("utf-8", errors="replace")[-300:] if res.stderr else "sortida buida"
        raise RuntimeError(f"No s'ha pogut descodificar el fitxer d'àudio: {err}")

    raw = res.stdout
    usable_bytes = len(raw) - (len(raw) % 8)  # 2 channels * 4 bytes/float32
    if usable_bytes <= 0:
        raise RuntimeError("El fitxer d'àudio descodificat és buit.")
    pcm = np.frombuffer(raw, dtype=np.float32, count=usable_bytes // 4).reshape(-1, 2)
    return np.ascontiguousarray(pcm.T, dtype=np.float32)


def encode_pcm_to_mp3(
    audio: np.ndarray,
    dst: Path,
    sample_rate: int = 44100,
    bitrate: str = "256k",
) -> Path:
    """Stream float32 stereo PCM directly into ffmpeg libmp3lame without writing an intermediate WAV."""
    arr = np.asarray(audio, dtype=np.float32)
    if arr.ndim == 1:
        arr = np.column_stack([arr, arr])
    elif arr.ndim == 2:
        if arr.shape[0] == 2 and arr.shape[1] != 2:
            arr = arr.T
        elif arr.shape[1] == 1:
            arr = np.repeat(arr, 2, axis=1)
        elif arr.shape[1] > 2:
            arr = arr[:, :2]
    else:
        raise ValueError(f"Forma d'àudio invàlida per codificar a MP3: {arr.shape}")

    arr = np.ascontiguousarray(np.clip(arr, -1.0, 1.0), dtype=np.float32)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp.mp3")

    ff_env = os.environ.copy()
    ff_env["PATH"] = _search_path()
    cmd = [
        get_ffmpeg_bin(),
        "-y",
        "-v",
        "error",
        "-f",
        "f32le",
        "-ar",
        str(sample_rate),
        "-ac",
        "2",
        "-i",
        "pipe:0",
        "-codec:a",
        "libmp3lame",
        "-b:a",
        bitrate,
        str(tmp),
    ]

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=ff_env,
    )
    chunk_frames = 262144
    write_error: Optional[Exception] = None
    try:
        assert proc.stdin is not None
        for offset in range(0, arr.shape[0], chunk_frames):
            proc.stdin.write(memoryview(arr[offset : offset + chunk_frames]).cast("B"))
        proc.stdin.close()
    except BrokenPipeError as exc:
        write_error = exc
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
    except Exception as exc:
        write_error = exc
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass

    stderr_bytes = b""
    try:
        if proc.stderr is not None:
            stderr_bytes = proc.stderr.read()
            proc.stderr.close()
        proc.wait(timeout=180)
    except subprocess.TimeoutExpired:
        proc.kill()
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except Exception:
                pass
        proc.wait()
        tmp.unlink(missing_ok=True)
        raise RuntimeError("ffmpeg MP3 encode ha superat el temps límit.")

    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        err_text = stderr_bytes.decode("utf-8", errors="replace")[-400:] if stderr_bytes else str(write_error or "error desconegut")
        raise RuntimeError(f"ffmpeg MP3 encode ha fallat: {err_text}")

    tmp.replace(dst)
    return dst


def _build_pitch_filter(semitones: int, sample_rate: int) -> str:
    """Build an ffmpeg filter string for pitch shifting without tempo change."""
    ratio = math.pow(2.0, semitones / 12.0)
    if has_rubberband():
        return f"rubberband=pitch={ratio:.6f}:formant=preserved"
    # Fallback: asetrate + aresample + chained atempo (each atempo must stay in [0.5, 2.0])
    inv = 1.0 / ratio
    atempo_parts: list[str] = []
    remaining = inv
    while remaining > 2.0:
        atempo_parts.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        atempo_parts.append("atempo=0.5")
        remaining /= 0.5
    atempo_parts.append(f"atempo={remaining:.6f}")
    return f"asetrate={int(sample_rate * ratio)},aresample={sample_rate}," + ",".join(atempo_parts)


def render_pitch_shifted(src: Path, dst: Path, semitones: int) -> Path:
    """Generate a cached pitch-shifted MP3 for the given semitone offset (-6..+6)."""
    if semitones == 0:
        return src
    if dst.exists() and dst.stat().st_size > 1024:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    sr = probe_sample_rate(src)
    af = _build_pitch_filter(semitones, sr)
    tmp = dst.with_suffix(".tmp.mp3")
    cmd = [
        get_ffmpeg_bin(),
        "-y",
        "-i",
        str(src),
        "-vn",
        "-af",
        af,
        "-ar",
        "44100",
        "-ac",
        "2",
        "-codec:a",
        "libmp3lame",
        "-b:a",
        "224k",
        str(tmp),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
    if res.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg pitch-shift failed: {res.stderr[-400:]}")
    tmp.replace(dst)
    return dst


def render_mixed_export(
    inst_path: Path,
    voc_path: Optional[Path],
    out_path: Path,
    vocal_volume: float = 0.0,
    inst_volume: float = 1.0,
    semitones: int = 0,
) -> Path:
    """Export a final MP3 mixing instrumental + optional vocal guide + optional pitch shift."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp.mp3")
    vocal_volume = max(0.0, min(1.5, float(vocal_volume)))
    inst_volume = max(0.0, min(1.5, float(inst_volume)))

    sr = probe_sample_rate(inst_path)
    pitch_suffix = f",{_build_pitch_filter(semitones, sr)}" if semitones != 0 else ""

    if voc_path and voc_path.exists() and vocal_volume > 0.001:
        filter_complex = (
            f"[0:a]volume={inst_volume:.3f}[i];"
            f"[1:a]volume={vocal_volume:.3f}[v];"
            f"[i][v]amix=inputs=2:duration=longest:normalize=0{pitch_suffix}[out]"
        )
        cmd = [
            get_ffmpeg_bin(),
            "-y",
            "-i",
            str(inst_path),
            "-i",
            str(voc_path),
            "-filter_complex",
            filter_complex,
            "-map",
            "[out]",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-codec:a",
            "libmp3lame",
            "-b:a",
            "256k",
            str(tmp),
        ]
    else:
        af = f"volume={inst_volume:.3f}{pitch_suffix}"
        cmd = [
            get_ffmpeg_bin(),
            "-y",
            "-i",
            str(inst_path),
            "-af",
            af,
            "-ar",
            "44100",
            "-ac",
            "2",
            "-codec:a",
            "libmp3lame",
            "-b:a",
            "256k",
            str(tmp),
        ]

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
    if res.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg export failed: {res.stderr[-400:]}")
    tmp.replace(out_path)
    return out_path


_FALLBACK_ALBUM_HEXES = [
    "#A84B36",  # terracotta
    "#2F608F",  # Mediterranean blue
    "#7C3F63",  # warm plum
    "#9B6A26",  # ochre bronze
    "#4A588A",  # slate indigo
    "#9B4A5A",  # dusty rose
    "#995334",  # burnt sienna
    "#2A6975",  # petrol blue
]


def _hls_to_hex(h: float, l: float, s: float) -> str:
    r, g, b = colorsys.hls_to_rgb(h % 1.0, max(0.0, min(1.0, l)), max(0.0, min(1.0, s)))
    return f"#{int(round(r * 255)):02x}{int(round(g * 255)):02x}{int(round(b * 255)):02x}"


def _build_palette_from_hls(h: float, s: float, l: float) -> dict[str, str]:
    """Tune any hue into a luminous Spotify-style mid-tone band (never pitch black, AA contrast for white lyrics)."""
    base_s = max(0.42, min(0.66, s))
    base_l = max(0.36, min(0.44, l))
    return {
        "bg": _hls_to_hex(h, base_l, base_s),
        "bg_light": _hls_to_hex(h, min(0.54, base_l + 0.08), min(0.70, base_s + 0.04)),
        "bg_deep": _hls_to_hex(h, max(0.24, base_l - 0.11), min(0.68, base_s + 0.02)),
        "accent": _hls_to_hex(h, 0.60, min(0.74, max(0.50, base_s))),
    }


def extract_album_palette(cover_path: Optional[Path], seed_text: str = "") -> dict[str, str]:
    """Extract a rich Spotify-style mid-tone album color palette from cover art (or warm fallback)."""
    if cover_path and cover_path.exists():
        try:
            with Image.open(cover_path) as img:
                rgb = img.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
                pixels = list(rgb.getdata())

            # Quantize hues into 24 buckets weighted by vibrancy
            buckets: list[dict[str, float]] = [
                {"weight": 0.0, "h_sin": 0.0, "h_cos": 0.0, "s_sum": 0.0, "l_sum": 0.0}
                for _ in range(24)
            ]
            fallback_buckets: list[dict[str, float]] = [
                {"weight": 0.0, "h_sin": 0.0, "h_cos": 0.0, "s_sum": 0.0, "l_sum": 0.0}
                for _ in range(24)
            ]

            for r, g, b in pixels:
                h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
                idx = int(h * 24) % 24
                w_all = 1.0 + s
                fb = fallback_buckets[idx]
                fb["weight"] += w_all
                fb["h_sin"] += math.sin(2 * math.pi * h) * w_all
                fb["h_cos"] += math.cos(2 * math.pi * h) * w_all
                fb["s_sum"] += s * w_all
                fb["l_sum"] += l * w_all

                if 0.12 <= l <= 0.88 and s >= 0.14:
                    w = (0.35 + s * 2.2) * (1.0 - abs(l - 0.5) * 0.6)
                    bk = buckets[idx]
                    bk["weight"] += w
                    bk["h_sin"] += math.sin(2 * math.pi * h) * w
                    bk["h_cos"] += math.cos(2 * math.pi * h) * w
                    bk["s_sum"] += s * w
                    bk["l_sum"] += l * w

            chosen_pool = buckets if max(b["weight"] for b in buckets) > 2.0 else fallback_buckets
            best = max(chosen_pool, key=lambda b: b["weight"])
            if best["weight"] > 0:
                avg_h = math.atan2(best["h_sin"], best["h_cos"]) / (2 * math.pi)
                if avg_h < 0:
                    avg_h += 1.0
                avg_s = best["s_sum"] / best["weight"]
                avg_l = best["l_sum"] / best["weight"]
                # If cover is nearly monochrome, keep a tasteful warm slate-indigo instead of muddy gray
                if avg_s < 0.12:
                    return _build_palette_from_hls(0.62, 0.32, 0.38)
                return _build_palette_from_hls(avg_h, avg_s, avg_l)
        except Exception as exc:
            logger.debug("Album color extraction failed for %s: %s", cover_path, exc)

    digest = hashlib.md5((seed_text or "karaoke").encode("utf-8")).hexdigest()
    hex_color = _FALLBACK_ALBUM_HEXES[int(digest[:4], 16) % len(_FALLBACK_ALBUM_HEXES)]
    r = int(hex_color[1:3], 16) / 255.0
    g = int(hex_color[3:5], 16) / 255.0
    b = int(hex_color[5:7], 16) / 255.0
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    return _build_palette_from_hls(h, s, l)
