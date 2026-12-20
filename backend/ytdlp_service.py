"""Standalone yt-dlp utility service (independent from the karaoke library & separator).

Provides URL probing, automatic song detection with public iTunes metadata enrichment,
background downloads (M4A / MP3 / MP4), and clean ID3 / MP4 tagging with cover art.
No DRM bypass, CAPTCHA bypass, or browser-cookie flags are used.
"""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import httpx
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TDRC, TIT2, TPE1
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image

from backend.audio_utils import ffmpeg_available, get_ffmpeg_bin
from backend.lyrics_service import HTTP_HEADERS, search_itunes_songs

logger = logging.getLogger(__name__)

DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads" / "KaraokeStudio"
ALLOWED_FORMATS = {"m4a", "mp3", "mp4"}

_NOISE_SUFFIX_RE = re.compile(
    r"\s*[\(\[]\s*(?:"
    r"official\s+(?:music\s+)?(?:video|audio|lyric(?:s)?\s+video|visualizer)|"
    r"videoclip\s+oficial|v[íi]deo\s+oficial|audio\s+oficial|"
    r"lyric(?:s)?|visualizer|hd|4k|uhd|hq|mv|audio|video"
    r")(?:\s+\d{4})?\s*[\)\]]",
    flags=re.I,
)
_PROGRESS_RE = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")


_INSTALL_LOCK = threading.Lock()
PYPI_YTDLP_URL = "https://pypi.org/pypi/yt-dlp/json"


def _augmented_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PATH"] = f"{Path(sys.executable).parent}:/opt/homebrew/bin:/usr/local/bin:{env.get('PATH', '')}"
    return env


def _venv_ytdlp_path() -> Path:
    return Path(sys.executable).parent / "yt-dlp"


def find_ytdlp_bin() -> Optional[str]:
    """Prefer venv-managed yt-dlp so install/update works identically for any user."""
    venv_bin = _venv_ytdlp_path()
    if venv_bin.exists():
        return str(venv_bin)
    found = shutil.which("yt-dlp")
    if found:
        return found
    fallback = Path("/opt/homebrew/bin/yt-dlp")
    return str(fallback) if fallback.exists() else None


def get_ytdlp_status() -> dict[str, Any]:
    binary = find_ytdlp_bin()
    version = None
    managed = False
    if binary:
        managed = Path(binary).resolve() == _venv_ytdlp_path().resolve()
        try:
            res = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=8, check=False)
            if res.returncode == 0:
                version = res.stdout.strip()
        except Exception:
            pass
    ffmpeg_ok = ffmpeg_available()
    return {
        "available": bool(binary),
        "path": binary,
        "version": version,
        "managed": managed,
        "ffmpeg_available": ffmpeg_ok,
        "default_dir": str(DEFAULT_DOWNLOAD_DIR),
    }


def _norm_calver(ver: Optional[str]) -> tuple[int, ...]:
    if not ver:
        return (0,)
    nums = []
    for part in str(ver).strip().split("."):
        try:
            nums.append(int(re.sub(r"\D.*", "", part) or "0"))
        except ValueError:
            nums.append(0)
    return tuple(nums)


async def check_ytdlp_update() -> dict[str, Any]:
    status = get_ytdlp_status()
    latest_version = None
    try:
        async with httpx.AsyncClient(timeout=10.0, headers=HTTP_HEADERS) as client:
            resp = await client.get(PYPI_YTDLP_URL)
            if resp.status_code == 200:
                latest_version = (resp.json().get("info") or {}).get("version")
    except Exception as exc:
        logger.debug("yt-dlp PyPI check failed: %s", exc)

    installed = status.get("version")
    update_available = bool(
        status["available"]
        and latest_version
        and _norm_calver(latest_version) > _norm_calver(installed)
    )
    return {
        **status,
        "installed_version": installed,
        "latest_version": latest_version,
        "update_available": update_available,
    }


def install_or_update_ytdlp() -> dict[str, Any]:
    """Install or upgrade yt-dlp directly inside the app's Python venv (no sudo/Homebrew needed)."""
    if not _INSTALL_LOCK.acquire(blocking=False):
        raise RuntimeError("Ja s'està instal·lant o actualitzant yt-dlp.")
    try:
        before = get_ytdlp_status()
        if importlib.util.find_spec("pip") is not None:
            cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp[default,deno]"]
        else:
            uv_bin = shutil.which("uv")
            if not uv_bin:
                for candidate in (Path.home() / ".local" / "bin" / "uv", Path.home() / ".cargo" / "bin" / "uv"):
                    if candidate.exists():
                        uv_bin = str(candidate)
                        break
            if not uv_bin:
                raise RuntimeError("No s'ha trobat ni pip ni uv per instal·lar yt-dlp.")
            cmd = [uv_bin, "pip", "install", "--python", sys.executable, "--upgrade", "yt-dlp[default,deno]"]
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()[-350:]
            raise RuntimeError(f"No s'ha pogut instal·lar yt-dlp: {err}")
        after = get_ytdlp_status()
        action = "actualitzat" if before["available"] else "instal·lat"
        return {
            **after,
            "previous_version": before.get("version"),
            "message": f"yt-dlp {after.get('version') or ''} {action} correctament.",
        }
    finally:
        _INSTALL_LOCK.release()


def _validate_url(url: str) -> str:
    clean = (url or "").strip()
    if not (clean.startswith("http://") or clean.startswith("https://")):
        raise ValueError("Introdueix un enllaç vàlid (http:// o https://).")
    return clean


def clean_media_title(raw: str) -> str:
    text = (raw or "").strip()
    while True:
        updated = _NOISE_SUFFIX_RE.sub("", text).strip()
        if updated == text:
            break
        text = updated
    text = re.sub(r"\s{2,}", " ", text).strip(" -–—")
    return text or (raw or "Video").strip()


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" ._")
    return cleaned[:160] or "download"


def search_youtube(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Search YouTube via yt-dlp flat-playlist (metadata only, no downloading)."""
    q = (query or "").strip()
    if not q:
        return []
    binary = find_ytdlp_bin()
    if not binary:
        raise RuntimeError("No s'ha trobat yt-dlp instal·lat. Instal·la'l primer amb el botó superior.")

    limit = max(1, min(int(limit), 15))
    cmd = [
        binary,
        "--flat-playlist",
        "--dump-single-json",
        "--no-warnings",
        f"ytsearch{limit}:{q}",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=25, check=False, env=_augmented_env())
    if res.returncode != 0 or not res.stdout.strip():
        err = (res.stderr or "").strip().splitlines()
        raise RuntimeError(err[-1] if err else "No s'ha pogut fer la cerca a YouTube.")

    data = json.loads(res.stdout)
    results: list[dict[str, Any]] = []
    for entry in data.get("entries") or []:
        if not entry:
            continue
        vid_id = (entry.get("id") or "").strip()
        url = (entry.get("url") or entry.get("webpage_url") or "").strip()
        if url and not url.startswith("http"):
            url = f"https://www.youtube.com/watch?v={vid_id or url}"
        elif not url and vid_id:
            url = f"https://www.youtube.com/watch?v={vid_id}"
        if not url:
            continue

        thumbs = entry.get("thumbnails") or []
        thumb = entry.get("thumbnail") or (thumbs[-1].get("url") if thumbs else None)
        results.append(
            {
                "id": vid_id,
                "title": (entry.get("title") or "Vídeo").strip(),
                "channel": (entry.get("channel") or entry.get("uploader") or "").strip(),
                "duration": float(entry.get("duration") or 0),
                "url": url,
                "thumbnail": thumb,
            }
        )
    return results


def probe_url(url: str) -> dict[str, Any]:
    """Inspect a public video/audio URL via yt-dlp --dump-single-json (no downloading)."""
    clean_url = _validate_url(url)
    binary = find_ytdlp_bin()
    if not binary:
        raise RuntimeError("No s'ha trobat yt-dlp instal·lat al sistema.")

    cmd = [binary, "--no-playlist", "--dump-single-json", "--no-warnings", clean_url]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=35, check=False)
    if res.returncode != 0 or not res.stdout.strip():
        err = (res.stderr or "").strip().splitlines()
        msg = err[-1] if err else "No s'ha pogut analitzar aquest enllaç."
        raise RuntimeError(msg[:350])

    data = json.loads(res.stdout)
    release_year = str(data.get("release_year") or "")
    if not release_year and data.get("upload_date"):
        ud = str(data["upload_date"])
        if len(ud) >= 4:
            release_year = ud[:4]

    return {
        "url": clean_url,
        "webpage_url": data.get("webpage_url") or clean_url,
        "title": (data.get("title") or "").strip(),
        "uploader": (data.get("uploader") or data.get("channel") or "").strip(),
        "duration": float(data.get("duration") or 0),
        "thumbnail": data.get("thumbnail") or None,
        "extractor": (data.get("extractor_key") or "").strip(),
        "track": (data.get("track") or "").strip(),
        "artist": (data.get("artist") or data.get("creator") or "").strip(),
        "album": (data.get("album") or "").strip(),
        "release_year": release_year,
        "categories": data.get("categories") or [],
    }


def _split_artist_title(raw_title: str) -> tuple[str, str]:
    cleaned = clean_media_title(raw_title)
    for sep in (" - ", " – ", " — "):
        if sep in cleaned:
            left, right = cleaned.split(sep, 1)
            left, right = left.strip(), right.strip()
            if left and right and len(left) <= 60:
                return left, right
    return "", cleaned


def _norm_basic(text: str) -> str:
    return re.sub(r"[^a-z0-9à-ÿ]+", " ", (text or "").lower()).strip()


async def detect_song_metadata(info: dict[str, Any]) -> dict[str, Any]:
    """Detect whether a probed video is a song and enrich tags with public iTunes metadata."""
    raw_title = info.get("title") or ""
    explicit_track = (info.get("track") or "").strip()
    explicit_artist = (info.get("artist") or "").strip()
    explicit_album = (info.get("album") or "").strip()
    explicit_year = str(info.get("release_year") or "").strip()
    categories = [str(c).lower() for c in (info.get("categories") or [])]

    artist_guess, title_guess = _split_artist_title(raw_title)
    has_music_cat = any("music" in c or "música" in c for c in categories)

    if explicit_track and explicit_artist:
        is_song = True
        title = clean_media_title(explicit_track)
        artist = explicit_artist.split(",")[0].strip()
    elif has_music_cat or bool(artist_guess):
        is_song = True
        title = clean_media_title(explicit_track or title_guess)
        artist = explicit_artist or artist_guess or re.sub(r"\s*-\s*Topic$", "", info.get("uploader") or "", flags=re.I).strip()
    else:
        return {
            "is_song": False,
            "title": clean_media_title(raw_title),
            "artist": info.get("uploader") or "",
            "album": "",
            "year": explicit_year,
            "cover_url": info.get("thumbnail") or None,
            "matched_itunes": False,
        }

    album = explicit_album
    year = explicit_year
    cover_url = info.get("thumbnail") or None
    matched_itunes = False

    # Enrich with public iTunes Search metadata when available
    query = f"{artist} {title}".strip() if artist else title
    if query:
        try:
            candidates = await search_itunes_songs(query, limit=4)
            t_norm = _norm_basic(title)
            a_norm = _norm_basic(artist)
            for cand in candidates:
                ct = _norm_basic(cand.get("title") or "")
                ca = _norm_basic(cand.get("artist") or "")
                title_ok = t_norm and (t_norm == ct or t_norm in ct or ct in t_norm)
                artist_ok = not a_norm or a_norm in ca or ca in a_norm
                if title_ok and artist_ok:
                    title = cand.get("title") or title
                    artist = cand.get("artist") or artist
                    album = cand.get("album") or album
                    year = cand.get("release_year") or year
                    cover_url = cand.get("cover_url") or cover_url
                    matched_itunes = True
                    break
        except Exception as exc:
            logger.debug("iTunes enrichment skipped for %s: %s", query, exc)

    return {
        "is_song": is_song,
        "title": title,
        "artist": artist,
        "album": album,
        "year": year,
        "cover_url": cover_url,
        "matched_itunes": matched_itunes,
    }


def _fetch_cover_bytes(cover_url: Optional[str]) -> tuple[Optional[bytes], str]:
    """Download cover art and normalize any format (including WebP) to clean RGB JPEG."""
    if not cover_url or not (cover_url.startswith("http://") or cover_url.startswith("https://")):
        return None, ""
    try:
        with httpx.Client(timeout=10.0, headers=HTTP_HEADERS, follow_redirects=True) as client:
            resp = client.get(cover_url)
            if resp.status_code == 200 and resp.content:
                with Image.open(io.BytesIO(resp.content)) as img:
                    rgb = img.convert("RGB")
                    buf = io.BytesIO()
                    rgb.save(buf, format="JPEG", quality=92)
                    return buf.getvalue(), "image/jpeg"
    except Exception as exc:
        logger.debug("Cover download/convert failed: %s", exc)
    return None, ""


def apply_song_tags(
    file_path: Path,
    title: str = "",
    artist: str = "",
    album: str = "",
    year: str = "",
    cover_url: Optional[str] = None,
) -> bool:
    """Write clean ID3v2.3 (MP3) or MP4 atoms (M4A/MP4) including embedded cover art."""
    ext = file_path.suffix.lower()
    cover_bytes, cover_mime = _fetch_cover_bytes(cover_url)

    try:
        if ext == ".mp3":
            try:
                tags = ID3(str(file_path))
            except ID3NoHeaderError:
                tags = ID3()
            if title:
                tags.delall("TIT2")
                tags.add(TIT2(encoding=3, text=title))
            if artist:
                tags.delall("TPE1")
                tags.add(TPE1(encoding=3, text=artist))
            if album:
                tags.delall("TALB")
                tags.add(TALB(encoding=3, text=album))
            if year:
                tags.delall("TDRC")
                tags.add(TDRC(encoding=3, text=str(year)[:4]))
            if cover_bytes:
                tags.delall("APIC")
                tags.add(
                    APIC(
                        encoding=3,
                        mime=cover_mime or "image/jpeg",
                        type=3,
                        desc="Cover",
                        data=cover_bytes,
                    )
                )
            tags.save(str(file_path), v2_version=3)
            return True

        if ext in {".m4a", ".mp4"}:
            mp4 = MP4(str(file_path))
            if mp4.tags is None:
                mp4.add_tags()
            if title:
                mp4.tags["\xa9nam"] = [title]
            if artist:
                mp4.tags["\xa9ART"] = [artist]
            if album:
                mp4.tags["\xa9alb"] = [album]
            if year:
                mp4.tags["\xa9day"] = [str(year)[:4]]
            if cover_bytes:
                fmt = MP4Cover.FORMAT_PNG if cover_mime == "image/png" else MP4Cover.FORMAT_JPEG
                mp4.tags["covr"] = [MP4Cover(cover_bytes, imageformat=fmt)]
            mp4.save(str(file_path))
            return True
    except Exception as exc:
        logger.warning("Failed writing tags to %s: %s", file_path, exc)
    return False


class YtdlpJobManager:
    """Thread-safe in-memory manager for standalone yt-dlp downloads."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [dict(j) for j in self._jobs.values()]
        items.sort(key=lambda j: -(j.get("created_at") or 0))
        return items

    def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            j = self._jobs.get(job_id)
            return dict(j) if j else None

    def _update(self, job_id: str, **patch: Any) -> None:
        with self._lock:
            if job_id in self._jobs:
                self._jobs[job_id].update(patch)
                self._jobs[job_id]["updated_at"] = time.time()

    def _prune(self) -> None:
        with self._lock:
            if len(self._jobs) <= 25:
                return
            ordered = sorted(self._jobs.values(), key=lambda j: j.get("created_at") or 0)
            for old in ordered[:-25]:
                self._jobs.pop(old["id"], None)

    def start_download(
        self,
        url: str,
        fmt: str = "m4a",
        output_dir: Optional[str] = None,
        is_song: bool = False,
        title: str = "",
        artist: str = "",
        album: str = "",
        year: str = "",
        cover_url: Optional[str] = None,
    ) -> dict[str, Any]:
        clean_url = _validate_url(url)
        fmt = (fmt or "m4a").lower()
        if fmt not in ALLOWED_FORMATS:
            raise ValueError("Format invàlid (usa m4a, mp3 o mp4).")
        binary = find_ytdlp_bin()
        if not binary:
            raise RuntimeError("No s'ha trobat yt-dlp instal·lat al sistema.")

        target_dir = Path(output_dir).expanduser() if output_dir else DEFAULT_DOWNLOAD_DIR
        target_dir.mkdir(parents=True, exist_ok=True)

        base_name = f"{artist} - {title}".strip(" -") if (is_song and artist and title) else (title or "%(title)s")
        safe_base = base_name if "%(" in base_name else sanitize_filename(base_name)

        job_id = uuid.uuid4().hex[:10]
        now = time.time()
        job = {
            "id": job_id,
            "url": clean_url,
            "format": fmt,
            "output_dir": str(target_dir),
            "output_path": None,
            "filename": None,
            "is_song": bool(is_song),
            "title": title or "Descàrrega",
            "artist": artist,
            "album": album,
            "year": year,
            "cover_url": cover_url,
            "status": "queued",
            "progress": 4,
            "stage": "Preparant yt-dlp…",
            "tagged": False,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._jobs[job_id] = job
        self._prune()

        thread = threading.Thread(
            target=self._run_job,
            args=(job_id, binary, clean_url, fmt, target_dir, safe_base, is_song, title, artist, album, year, cover_url),
            daemon=True,
        )
        thread.start()
        return dict(job)

    def _run_job(
        self,
        job_id: str,
        binary: str,
        url: str,
        fmt: str,
        target_dir: Path,
        safe_base: str,
        is_song: bool,
        title: str,
        artist: str,
        album: str,
        year: str,
        cover_url: Optional[str],
    ) -> None:
        try:
            self._update(job_id, status="downloading", progress=6, stage="Descarregant…")
            output_template = str(target_dir / f"{safe_base}.%(ext)s")

            cmd = [
                binary,
                "--no-playlist",
                "--newline",
                "--progress",
                "--no-warnings",
                "--embed-metadata",
                "--output",
                output_template,
                "--print",
                "after_move:filepath",
            ]
            if fmt == "mp3":
                cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
            elif fmt == "m4a":
                cmd += ["-x", "--audio-format", "m4a", "--audio-quality", "0"]
            else:
                cmd += ["-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best", "--merge-output-format", "mp4"]
            ff_bin = get_ffmpeg_bin()
            if ff_bin and Path(ff_bin).exists():
                cmd += ["--ffmpeg-location", str(Path(ff_bin).parent)]
            cmd.append(url)

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=_augmented_env(),
            )

            last_lines: list[str] = []
            printed_path: Optional[Path] = None
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                last_lines.append(line)
                if len(last_lines) > 15:
                    last_lines.pop(0)

                m = _PROGRESS_RE.search(line)
                if m:
                    pct = float(m.group(1))
                    mapped = min(85, max(8, int(pct * 0.85)))
                    self._update(job_id, progress=mapped, stage=f"Descarregant… {int(pct)}%")
                elif "[ExtractAudio]" in line or "[Merger]" in line:
                    self._update(job_id, progress=87, stage="Convertint format…")
                elif line.startswith("/") and Path(line).exists():
                    printed_path = Path(line)

            ret = proc.wait()
            if ret != 0:
                err_msg = last_lines[-1] if last_lines else f"yt-dlp ha sortit amb codi {ret}."
                if "403" in err_msg:
                    err_msg = f"{err_msg} (Prova de fer clic a 'Actualitzar yt-dlp' o triar un altre resultat)"
                self._update(job_id, status="error", progress=0, stage="Error", error=err_msg[:350])
                return

            if not printed_path or not printed_path.exists():
                candidate = target_dir / f"{safe_base}.{fmt}"
                if candidate.exists():
                    printed_path = candidate
                else:
                    matches = sorted(target_dir.glob(f"*.{fmt}"), key=lambda p: p.stat().st_mtime, reverse=True)
                    printed_path = matches[0] if matches else None

            if not printed_path or not printed_path.exists():
                self._update(job_id, status="error", progress=0, stage="Error", error="No s'ha trobat el fitxer generat.")
                return

            tagged = False
            if is_song or title or artist:
                self._update(job_id, progress=92, stage="Escrivint metadades…")
                tagged = apply_song_tags(
                    printed_path,
                    title=title,
                    artist=artist,
                    album=album,
                    year=year,
                    cover_url=cover_url,
                )

            self._update(
                job_id,
                status="done",
                progress=100,
                stage="Descàrrega completada",
                output_path=str(printed_path),
                filename=printed_path.name,
                tagged=tagged,
            )
        except Exception as exc:
            logger.exception("yt-dlp job %s failed: %s", job_id, exc)
            self._update(job_id, status="error", progress=0, stage="Error", error=str(exc)[:350])

    def reveal_job_file(self, job_id: str) -> str:
        job = self.get_job(job_id)
        if not job:
            raise FileNotFoundError("No s'ha trobat aquesta descàrrega.")
        out_path = job.get("output_path")
        if not out_path or not Path(out_path).exists():
            raise FileNotFoundError("El fitxer ja no existeix al disc.")
        subprocess.Popen(["open", "-R", str(out_path)])
        return str(out_path)
