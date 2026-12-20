"""Karaoke Studio — FastAPI server for universal local AI vocal separation & synced karaoke."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import socket
import time
import urllib.parse
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.audio_utils import (
    extract_album_palette,
    extract_metadata,
    ffmpeg_available,
    has_rubberband,
    render_mixed_export,
    render_pitch_shifted,
)
from backend.lyrics_service import (
    download_cover_image,
    find_cover_for_song,
    is_spotify_url,
    lookup_spotify_oembed,
    search_itunes_songs,
    search_lrclib,
)
from backend.manel_catalog import get_catalog, match_manel_track
from backend.separator import (
    ENGINE_INFO,
    SeparationManager,
    cleanup_song_files,
    get_available_models,
)
from backend.storage import (
    BASE_DIR,
    COVERS_DIR,
    EXPORTS_DIR,
    STEMS_DIR,
    UPLOADS_DIR,
    LibraryStore,
    create_demo_song,
    new_song_id,
)
from backend.updater_service import (
    GITHUB_REPO_URL,
    apply_app_update,
    check_app_update,
    read_local_version,
)
from backend.ytdlp_service import (
    YtdlpJobManager,
    check_ytdlp_update,
    detect_song_metadata,
    get_ytdlp_status,
    install_or_update_ytdlp,
    probe_url,
    search_youtube,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("karaoke-studio")

FRONTEND_DIR = BASE_DIR / "frontend"
ALLOWED_EXTENSIONS = {
    ".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus", ".aac", ".webm",
    ".mp4", ".mov", ".mkv",
}

store = LibraryStore()
ytdlp_manager = YtdlpJobManager()


def _get_lan_ip() -> Optional[str]:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


def _serialize_song(song: dict[str, Any]) -> dict[str, Any]:
    out = dict(song)
    cover = out.get("cover_filename")
    cover_path = COVERS_DIR / cover if cover and (COVERS_DIR / cover).exists() else None
    out["cover_url"] = f"/covers/{cover}" if cover_path else None
    sid = out["id"]
    if out.get("status") in {"queued", "processing"} and "sep_manager" in globals():
        live = sep_manager.get_live_progress(sid)
        if live:
            out.update(live)
    out["has_instrumental"] = bool((STEMS_DIR / sid / "instrumental.mp3").exists())
    out["has_vocals"] = bool((STEMS_DIR / sid / "vocals.mp3").exists())
    out["has_original"] = bool(out.get("original_file") and (UPLOADS_DIR / out["original_file"]).exists())
    if not out.get("album_palette") or (cover_path and not out.get("palette_from_cover")):
        out["album_palette"] = extract_album_palette(cover_path, f"{out.get('artist','')}-{out.get('title','')}")
        out["palette_from_cover"] = bool(cover_path)
    return out


sep_manager = SeparationManager(store, serializer=_serialize_song)


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9À-ÿ._ -]+", "_", name).strip(" ._")
    return cleaned or "karaoke-studio"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Ensure demo track exists when library is empty so users can test immediately
    if not store.list_songs():
        try:
            create_demo_song(store)
            logger.info("Created built-in synthetic demo track.")
        except Exception as exc:
            logger.warning("Could not create demo track: %s", exc)
    else:
        # Reset any interrupted processing jobs from a previous shutdown
        for s in store.list_songs():
            if s.get("status") in {"queued", "processing"}:
                if (STEMS_DIR / s["id"] / "instrumental.mp3").exists():
                    store.update_song(s["id"], {"status": "ready", "progress": 100, "stage_label": "Karaoke llest"})
                elif s.get("original_file"):
                    store.update_song(s["id"], {"status": "uploaded", "progress": 0, "stage_label": "Pendent de separar"})
                else:
                    store.update_song(s["id"], {"status": "pending_audio", "progress": 0, "stage_label": "Falta el fitxer d'àudio"})

    sep_manager.start()
    yield
    await sep_manager.stop()


app = FastAPI(title="Karaoke Studio", version="2.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Health & Catalog
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def health() -> dict[str, Any]:
    lan_ip = _get_lan_ip()
    return {
        "status": "ok",
        "app": "Karaoke Studio",
        "version": read_local_version(),
        "repo_url": GITHUB_REPO_URL,
        "engine": ENGINE_INFO["engine"],
        "mps": ENGINE_INFO["mps"],
        "chip": ENGINE_INFO.get("chip", ""),
        "device_label": ENGINE_INFO.get("device_label", "CPU"),
        "ffmpeg": ffmpeg_available(),
        "rubberband": has_rubberband(),
        "models": get_available_models(),
        "lan_url": f"http://{lan_ip}:8765" if lan_ip else None,
        "local_url": "http://localhost:8765",
    }


@app.get("/api/catalog/search")
async def catalog_search(q: str = Query("", min_length=1, max_length=250)) -> dict[str, Any]:
    """Universal search: accepts either a Spotify URL/URI or any song/artist query."""
    query = q.strip()
    if not query:
        return {"query": "", "mode": "search", "results": [], "drm_note": None}

    if is_spotify_url(query):
        try:
            info = await lookup_spotify_oembed(query)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        return {
            "query": query,
            "mode": "spotify",
            "drm_note": info.get("drm_note"),
            "results": [
                {
                    "source": "spotify",
                    "title": info["title"],
                    "artist": info.get("artist") or "",
                    "album": info.get("album") or "",
                    "duration": 0.0,
                    "cover_url": info.get("thumbnail_url"),
                    "release_year": "",
                    "spotify_url": info.get("spotify_url"),
                }
            ],
        }

    try:
        results = await search_itunes_songs(query, limit=10)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"query": query, "mode": "search", "results": results, "drm_note": None}


class FromSearchRequest(BaseModel):
    title: str
    artist: str = ""
    album: str = ""
    duration: float = 0.0
    cover_url: Optional[str] = None
    spotify_url: Optional[str] = None


@app.post("/api/songs/from-search")
async def create_song_from_search(body: FromSearchRequest) -> dict[str, Any]:
    """Add any searched/Spotify song as a pending entry with cover art & LRCLIB synced lyrics."""
    title = body.title.strip()
    artist = body.artist.strip()
    album = body.album.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Falta el títol de la cançó.")

    song_id = new_song_id()
    cover_name = None
    if body.cover_url:
        cover_name = await download_cover_image(body.cover_url, COVERS_DIR / song_id)

    lyrics = await search_lrclib(title=title, artist=artist, album=album or None)
    now = time.time()
    song = {
        "id": song_id,
        "title": title,
        "artist": artist or "Artista desconegut",
        "album": album,
        "duration": float(body.duration or lyrics.get("duration") or 0),
        "status": "pending_audio",
        "progress": 0,
        "stage_label": "Arrossega el fitxer d'àudio",
        "model": "fast",
        "engine": ENGINE_INFO["engine"],
        "is_demo": False,
        "has_original": False,
        "has_instrumental": False,
        "has_vocals": False,
        "original_file": None,
        "cover_filename": cover_name,
        "spotify_url": body.spotify_url,
        "manel_album_id": None,
        "manel_track_id": None,
        "lyrics_synced": lyrics.get("synced_lyrics") or "",
        "lyrics_plain": lyrics.get("plain_lyrics") or "",
        "lyrics_source": "lrclib" if lyrics.get("found") else None,
        "error": None,
        "created_at": now,
        "updated_at": now,
    }
    store.upsert_song(song)
    ser = _serialize_song(song)
    sep_manager.emit_song_update(ser, event_type="song_created")
    return {
        "song": ser,
        "lyrics_found": bool(lyrics.get("found")),
        "has_synced": bool(lyrics.get("synced_lyrics")),
    }


@app.get("/api/catalog/manel")
async def manel_catalog() -> dict[str, Any]:
    albums = get_catalog()
    songs = store.list_songs()
    linked_by_track: dict[str, dict[str, Any]] = {}
    for s in songs:
        if s.get("manel_track_id"):
            linked_by_track[s["manel_track_id"]] = _serialize_song(s)

    for album in albums:
        for tr in album["tracks"]:
            linked = linked_by_track.get(tr["id"])
            tr["library_song_id"] = linked["id"] if linked else None
            tr["status"] = linked["status"] if linked else "not_added"
            tr["has_instrumental"] = linked["has_instrumental"] if linked else False
    return {"albums": albums, "total_tracks": sum(a["track_count"] for a in albums)}


@app.get("/api/songs")
async def list_songs() -> dict[str, Any]:
    return {"songs": [_serialize_song(s) for s in store.list_songs()]}


@app.get("/api/songs/{song_id}")
async def get_song(song_id: str) -> dict[str, Any]:
    song = store.get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="No s'ha trobat la cançó.")
    return _serialize_song(song)


# ---------------------------------------------------------------------------
# Upload, Spotify oEmbed, Catalog linking, and Separation
# ---------------------------------------------------------------------------

async def _autofetch_lyrics_bg(song_id: str, title: str, artist: str, album: str) -> None:
    try:
        clean_artist = "" if artist.lower() in {"artista desconegut", "desconegut"} else artist
        res = await search_lrclib(title=title, artist=clean_artist, album=album or None)
        if res.get("found") and (res.get("synced_lyrics") or res.get("plain_lyrics")):
            updated = store.update_song(
                song_id,
                {
                    "lyrics_synced": res.get("synced_lyrics") or "",
                    "lyrics_plain": res.get("plain_lyrics") or "",
                    "lyrics_source": "lrclib",
                },
            )
            if updated:
                sep_manager.emit_song_update(_serialize_song(updated))
    except Exception as exc:
        logger.debug("Auto lyrics fetch failed for %s: %s", song_id, exc)


async def _autofetch_cover_bg(song_id: str, title: str, artist: str) -> None:
    try:
        song = store.get_song(song_id)
        if not song or song.get("cover_filename"):
            return
        cover_url = await find_cover_for_song(title, artist)
        if not cover_url:
            return
        saved = await download_cover_image(cover_url, COVERS_DIR / song_id)
        if not saved:
            return
        palette = extract_album_palette(COVERS_DIR / saved, f"{artist}-{title}")
        updated = store.update_song(
            song_id,
            {"cover_filename": saved, "album_palette": palette, "palette_from_cover": True},
        )
        if updated:
            sep_manager.emit_song_update(_serialize_song(updated))
    except Exception as exc:
        logger.debug("Auto cover fetch failed for %s: %s", song_id, exc)


def _ingest_local_path(src_path: Path, model: str = "fast", auto_separate: bool = True) -> dict[str, Any]:
    """Import a local audio/video file from disk directly (used by native macOS NSOpenPanel)."""
    orig_name = src_path.name
    ext = src_path.suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Format no compatible ({ext or 'desconegut'})")

    song_id = new_song_id()
    saved_name = f"{song_id}{ext}"
    dest = UPLOADS_DIR / saved_name
    if src_path.stat().st_size == 0:
        raise ValueError("El fitxer està buit (0 bytes)")
    shutil.copy2(src_path, dest)

    meta = extract_metadata(dest, orig_name, COVERS_DIR / song_id)
    artist_raw = (meta["artist"] or "").strip()
    is_manel_or_blank = not artist_raw or "manel" in artist_raw.lower()
    match = match_manel_track(meta["title"], orig_name) if is_manel_or_blank else None

    title = match["title"] if match else meta["title"]
    artist = match["artist"] if match else (artist_raw or "Artista desconegut")
    album = match["album"] if match else (meta["album"] or "")
    cover_path = COVERS_DIR / meta["cover_filename"] if meta.get("cover_filename") else None
    palette = extract_album_palette(cover_path, f"{artist}-{title}")

    now = time.time()
    song = {
        "id": song_id,
        "title": title,
        "artist": artist,
        "album": album,
        "duration": meta["duration"],
        "status": "uploaded",
        "progress": 0,
        "stage_label": "Pendent de separar",
        "model": model if model in {"fast", "studio"} else "fast",
        "engine": ENGINE_INFO["engine"],
        "is_demo": False,
        "has_original": True,
        "has_instrumental": False,
        "has_vocals": False,
        "original_file": saved_name,
        "cover_filename": meta["cover_filename"],
        "album_palette": palette,
        "palette_from_cover": bool(cover_path),
        "spotify_url": None,
        "manel_album_id": match["album_id"] if match else None,
        "manel_track_id": match["id"] if match else None,
        "lyrics_synced": "",
        "lyrics_plain": "",
        "lyrics_source": None,
        "error": None,
        "created_at": now,
        "updated_at": now,
    }
    store.upsert_song(song)
    sep_manager.emit_song_update(_serialize_song(song), event_type="song_created")

    asyncio.create_task(_autofetch_lyrics_bg(song_id, title, artist, album))
    if not meta.get("cover_filename"):
        asyncio.create_task(_autofetch_cover_bg(song_id, title, artist))

    if auto_separate:
        queued = sep_manager.enqueue(song_id, model)
        if queued:
            song = queued
    return _serialize_song(song)


class ImportPathsRequest(BaseModel):
    paths: list[str]
    model: str = "fast"
    auto_separate: bool = True


@app.post("/api/songs/import-paths")
async def import_paths(body: ImportPathsRequest) -> dict[str, Any]:
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for raw in body.paths:
        p = Path(raw).expanduser()
        if not p.exists() or not p.is_file():
            skipped.append({"filename": str(raw), "reason": "Fitxer no trobat"})
            continue
        try:
            created.append(_ingest_local_path(p, body.model, body.auto_separate))
        except Exception as exc:
            skipped.append({"filename": p.name, "reason": str(exc)})
    if not created and skipped:
        raise HTTPException(status_code=400, detail=skipped[0]["reason"])
    return {"songs": created, "skipped": skipped}


class AttachPathRequest(BaseModel):
    path: str
    model: str = "fast"
    auto_separate: bool = True


@app.post("/api/songs/{song_id}/attach-path")
async def attach_path(song_id: str, body: AttachPathRequest) -> dict[str, Any]:
    song = store.get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="No s'ha trobat la cançó.")
    src_path = Path(body.path).expanduser()
    if not src_path.exists() or not src_path.is_file():
        raise HTTPException(status_code=404, detail="No s'ha trobat el fitxer seleccionat.")
    ext = src_path.suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Format no compatible ({ext}).")

    saved_name = f"{song_id}{ext}"
    dest = UPLOADS_DIR / saved_name
    old_file = song.get("original_file")
    if old_file and old_file != saved_name:
        (UPLOADS_DIR / old_file).unlink(missing_ok=True)
    stem_dir = STEMS_DIR / song_id
    if stem_dir.exists():
        shutil.rmtree(stem_dir, ignore_errors=True)
    shutil.copy2(src_path, dest)
    meta = extract_metadata(dest, src_path.name, COVERS_DIR / song_id)
    patch: dict[str, Any] = {
        "original_file": saved_name,
        "has_original": True,
        "duration": meta["duration"] or song.get("duration") or 0,
        "status": "uploaded",
        "progress": 0,
        "stage_label": "Àudio vinculat",
        "error": None,
    }
    if not song.get("cover_filename") and meta.get("cover_filename"):
        patch["cover_filename"] = meta["cover_filename"]
        patch["album_palette"] = extract_album_palette(COVERS_DIR / meta["cover_filename"], song["title"])
        patch["palette_from_cover"] = True
    updated = store.update_song(song_id, patch)
    if body.auto_separate and updated:
        updated = sep_manager.enqueue(song_id, body.model) or updated
    elif updated:
        sep_manager.emit_song_update(_serialize_song(updated))
    return {"song": _serialize_song(updated)}


@app.post("/api/songs/upload")
async def upload_songs(
    files: list[UploadFile] = File(...),
    model: str = Form("fast"),
    auto_separate: bool = Form(True),
) -> dict[str, Any]:
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    for up in files:
        orig_name = up.filename or "audio.mp3"
        ext = Path(orig_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            skipped.append({"filename": orig_name, "reason": f"Format no compatible ({ext or 'desconegut'})"})
            continue

        song_id = new_song_id()
        saved_name = f"{song_id}{ext}"
        dest = UPLOADS_DIR / saved_name

        with dest.open("wb") as f:
            shutil.copyfileobj(up.file, f)

        if not dest.exists() or dest.stat().st_size == 0:
            dest.unlink(missing_ok=True)
            skipped.append({"filename": orig_name, "reason": "El fitxer està buit (0 bytes)"})
            continue

        meta = extract_metadata(dest, orig_name, COVERS_DIR / song_id)
        artist_raw = (meta["artist"] or "").strip()
        is_manel_or_blank = not artist_raw or "manel" in artist_raw.lower()
        match = match_manel_track(meta["title"], orig_name) if is_manel_or_blank else None

        title = match["title"] if match else meta["title"]
        artist = match["artist"] if match else (artist_raw or "Artista desconegut")
        album = match["album"] if match else (meta["album"] or "")
        cover_path = COVERS_DIR / meta["cover_filename"] if meta.get("cover_filename") else None
        palette = extract_album_palette(cover_path, f"{artist}-{title}")

        now = time.time()
        song = {
            "id": song_id,
            "title": title,
            "artist": artist,
            "album": album,
            "duration": meta["duration"],
            "status": "uploaded",
            "progress": 0,
            "stage_label": "Pendent de separar",
            "model": model if model in {"fast", "studio"} else "fast",
            "engine": ENGINE_INFO["engine"],
            "is_demo": False,
            "has_original": True,
            "has_instrumental": False,
            "has_vocals": False,
            "original_file": saved_name,
            "cover_filename": meta["cover_filename"],
            "album_palette": palette,
            "palette_from_cover": bool(cover_path),
            "spotify_url": None,
            "manel_album_id": match["album_id"] if match else None,
            "manel_track_id": match["id"] if match else None,
            "lyrics_synced": "",
            "lyrics_plain": "",
            "lyrics_source": None,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        store.upsert_song(song)
        sep_manager.emit_song_update(_serialize_song(song), event_type="song_created")

        # Auto-fetch synced lyrics & cover art in background
        asyncio.create_task(_autofetch_lyrics_bg(song_id, title, artist, album))
        if not meta.get("cover_filename"):
            asyncio.create_task(_autofetch_cover_bg(song_id, title, artist))

        if auto_separate:
            queued = sep_manager.enqueue(song_id, model)
            if queued:
                song = queued

        created.append(_serialize_song(song))

    if not created and skipped:
        raise HTTPException(
            status_code=400,
            detail=f"Cap fitxer compatible. Formats acceptats: MP3, WAV, FLAC, M4A, OGG, MP4, MOV. ({skipped[0]['reason']})",
        )

    return {"songs": created, "skipped": skipped}


class SpotifyLookupRequest(BaseModel):
    url: str
    create_entry: bool = False


@app.post("/api/songs/spotify-lookup")
async def spotify_lookup(body: SpotifyLookupRequest) -> dict[str, Any]:
    try:
        info = await lookup_spotify_oembed(body.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    match = match_manel_track(info["title"], info["title"])
    if match:
        info["artist"] = info["artist"] or match["artist"]
        info["album"] = info["album"] or match["album"]
        info["manel_match"] = match

    lyrics = await search_lrclib(
        title=info["title"],
        artist=info["artist"] or "Manel",
        album=info["album"] or None,
    )
    info["lyrics"] = lyrics

    created_song = None
    if body.create_entry:
        song_id = new_song_id()
        cover_name = None
        if info.get("thumbnail_url"):
            cover_name = await download_cover_image(info["thumbnail_url"], COVERS_DIR / song_id)
        now = time.time()
        song = {
            "id": song_id,
            "title": info["title"],
            "artist": info["artist"] or "Manel",
            "album": info["album"] or "",
            "duration": float(lyrics.get("duration") or 0),
            "status": "pending_audio",
            "progress": 0,
            "stage_label": "Arrossega el fitxer d'àudio",
            "model": "fast",
            "engine": ENGINE_INFO["engine"],
            "is_demo": False,
            "has_original": False,
            "has_instrumental": False,
            "has_vocals": False,
            "original_file": None,
            "cover_filename": cover_name,
            "spotify_url": info["spotify_url"],
            "manel_album_id": match["album_id"] if match else None,
            "manel_track_id": match["id"] if match else None,
            "lyrics_synced": lyrics.get("synced_lyrics") or "",
            "lyrics_plain": lyrics.get("plain_lyrics") or "",
            "lyrics_source": "lrclib" if lyrics.get("found") else None,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        store.upsert_song(song)
        created_song = _serialize_song(song)
        sep_manager.emit_song_update(created_song, event_type="song_created")

    info["song"] = created_song
    return info


class CatalogEntryRequest(BaseModel):
    track_id: str


@app.post("/api/catalog/manel/ensure")
async def ensure_catalog_entry(body: CatalogEntryRequest) -> dict[str, Any]:
    """Create (or return existing) pending library entry for a Manel catalog song so user can preview lyrics & pair audio."""
    existing = next((s for s in store.list_songs() if s.get("manel_track_id") == body.track_id), None)
    if existing:
        return {"song": _serialize_song(existing), "created": False}

    found_track = None
    for alb in get_catalog():
        for tr in alb["tracks"]:
            if tr["id"] == body.track_id:
                found_track = tr
                break
        if found_track:
            break

    if not found_track:
        raise HTTPException(status_code=404, detail="No s'ha trobat aquesta cançó al catàleg de Manel.")

    lyrics = await search_lrclib(
        title=found_track["title"],
        artist="Manel",
        album=found_track["album"],
    )
    song_id = new_song_id()
    now = time.time()
    song = {
        "id": song_id,
        "title": found_track["title"],
        "artist": "Manel",
        "album": found_track["album"],
        "duration": float(lyrics.get("duration") or 0),
        "status": "pending_audio",
        "progress": 0,
        "stage_label": "Arrossega el fitxer d'àudio",
        "model": "fast",
        "engine": ENGINE_INFO["engine"],
        "is_demo": False,
        "has_original": False,
        "has_instrumental": False,
        "has_vocals": False,
        "original_file": None,
        "cover_filename": None,
        "spotify_url": None,
        "manel_album_id": found_track["album_id"],
        "manel_track_id": found_track["id"],
        "lyrics_synced": lyrics.get("synced_lyrics") or "",
        "lyrics_plain": lyrics.get("plain_lyrics") or "",
        "lyrics_source": "lrclib" if lyrics.get("found") else None,
        "error": None,
        "created_at": now,
        "updated_at": now,
    }
    store.upsert_song(song)
    ser = _serialize_song(song)
    sep_manager.emit_song_update(ser, event_type="song_created")
    return {"song": ser, "created": True}


@app.post("/api/songs/{song_id}/attach-audio")
async def attach_audio(
    song_id: str,
    file: UploadFile = File(...),
    model: str = Form("fast"),
    auto_separate: bool = Form(True),
) -> dict[str, Any]:
    song = store.get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="No s'ha trobat la cançó.")
    orig_name = file.filename or "audio.mp3"
    ext = Path(orig_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Format no compatible ({ext}). Usa MP3, WAV, FLAC, M4A o OGG.")

    saved_name = f"{song_id}{ext}"
    dest = UPLOADS_DIR / saved_name
    old_file = song.get("original_file")
    if old_file and old_file != saved_name:
        (UPLOADS_DIR / old_file).unlink(missing_ok=True)
    stem_dir = STEMS_DIR / song_id
    if stem_dir.exists():
        shutil.rmtree(stem_dir, ignore_errors=True)
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    if not dest.exists() or dest.stat().st_size == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="El fitxer està buit (0 bytes).")

    meta = extract_metadata(dest, orig_name, COVERS_DIR / song_id)
    patch: dict[str, Any] = {
        "original_file": saved_name,
        "has_original": True,
        "duration": meta["duration"] or song.get("duration") or 0,
        "status": "uploaded",
        "progress": 0,
        "stage_label": "Àudio vinculat",
        "error": None,
    }
    if not song.get("cover_filename") and meta.get("cover_filename"):
        patch["cover_filename"] = meta["cover_filename"]

    updated = store.update_song(song_id, patch)
    if auto_separate and updated:
        updated = sep_manager.enqueue(song_id, model) or updated
    elif updated:
        sep_manager.emit_song_update(_serialize_song(updated))

    return {"song": _serialize_song(updated)}


class SeparateRequest(BaseModel):
    model: str = "fast"


@app.post("/api/songs/{song_id}/separate")
async def start_separation(song_id: str, body: SeparateRequest = SeparateRequest()) -> dict[str, Any]:
    song = store.get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="No s'ha trobat la cançó.")
    if song.get("is_demo"):
        raise HTTPException(status_code=400, detail="La pista de demostració ja inclou les dues pistes separades.")
    if not song.get("original_file"):
        raise HTTPException(status_code=400, detail="Aquesta cançó encara no té cap fitxer d'àudio vinculat.")
    updated = sep_manager.enqueue(song_id, body.model)
    return {"song": _serialize_song(updated)}


@app.post("/api/songs/{song_id}/cancel")
async def cancel_separation(song_id: str) -> dict[str, Any]:
    song = store.get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="No s'ha trobat la cançó.")
    sep_manager.mark_cancelled(song_id)
    sep_manager.clear_live_progress(song_id)
    updated = song
    if song.get("status") in {"queued", "processing"}:
        res = store.update_song(
            song_id,
            {
                "status": "uploaded",
                "progress": 0,
                "stage": "idle",
                "stage_label": "Separació cancel·lada",
                "eta_seconds": None,
                "chunks_done": 0,
                "chunks_total": 0,
                "error": None,
            },
        )
        if res:
            updated = res
            sep_manager.emit_song_update(updated)
    return {"cancelled": True, "song": _serialize_song(updated)}


# ---------------------------------------------------------------------------
# Audio streaming, pitch shift & export
# ---------------------------------------------------------------------------

@app.get("/api/songs/{song_id}/audio/{stem}")
async def stream_audio(
    song_id: str,
    stem: str,
    semitones: int = Query(0, ge=-6, le=6),
):
    song = store.get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="No s'ha trobat la cançó.")

    if stem == "original":
        if not song.get("original_file"):
            raise HTTPException(status_code=404, detail="No hi ha àudio original.")
        src_path = UPLOADS_DIR / song["original_file"]
        cache_stem = STEMS_DIR / song_id / f"original_pitch_{semitones:+d}.mp3"
    elif stem in {"instrumental", "vocals"}:
        src_path = STEMS_DIR / song_id / f"{stem}.mp3"
        cache_stem = STEMS_DIR / song_id / f"{stem}_pitch_{semitones:+d}.mp3"
    else:
        raise HTTPException(status_code=400, detail="Pista invàlida (usa original, instrumental o vocals).")

    if not src_path.exists():
        raise HTTPException(status_code=404, detail=f"La pista '{stem}' encara no està disponible.")

    if semitones != 0:
        try:
            target = await asyncio.to_thread(render_pitch_shifted, src_path, cache_stem, semitones)
        except Exception as exc:
            logger.exception("Pitch shift failed for %s: %s", song_id, exc)
            raise HTTPException(status_code=500, detail=f"No s'ha pogut canviar el to: {exc}")
        return FileResponse(target, media_type="audio/mpeg", headers={"Cache-Control": "public, max-age=3600"})

    media_type = "audio/mpeg" if src_path.suffix.lower() == ".mp3" else "application/octet-stream"
    return FileResponse(src_path, media_type=media_type, headers={"Cache-Control": "no-cache"})


@app.get("/api/songs/{song_id}/export")
async def export_karaoke(
    song_id: str,
    vocal_volume: float = Query(0.0, ge=0.0, le=1.5),
    inst_volume: float = Query(1.0, ge=0.0, le=1.5),
    semitones: int = Query(0, ge=-6, le=6),
):
    song = store.get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="No s'ha trobat la cançó.")
    inst_path = STEMS_DIR / song_id / "instrumental.mp3"
    voc_path = STEMS_DIR / song_id / "vocals.mp3"
    if not inst_path.exists():
        raise HTTPException(status_code=400, detail="Primer cal separar la veu d'aquesta cançó.")

    out_path = EXPORTS_DIR / f"{song_id}_v{int(vocal_volume*100)}_i{int(inst_volume*100)}_p{semitones:+d}.mp3"
    try:
        await asyncio.to_thread(
            render_mixed_export,
            inst_path,
            voc_path if voc_path.exists() else None,
            out_path,
            vocal_volume,
            inst_volume,
            semitones,
        )
    except Exception as exc:
        logger.exception("Export failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"Error en exportar l'MP3: {exc}")

    suffix = "karaoke" if vocal_volume <= 0.01 else f"veu-{int(vocal_volume*100)}"
    if semitones != 0:
        suffix += f"-{semitones:+d}st"
    dl_name = f"{_safe_filename(song['title'])} ({suffix}).mp3"
    encoded_name = urllib.parse.quote(dl_name)
    return FileResponse(
        out_path,
        media_type="audio/mpeg",
        headers={"Content-Disposition": f"attachment; filename=\"karaoke.mp3\"; filename*=UTF-8''{encoded_name}"},
    )


# ---------------------------------------------------------------------------
# Lyrics & Delete & Demo
# ---------------------------------------------------------------------------

class LyricsPreviewQuery(BaseModel):
    title: str
    artist: str = ""
    album: Optional[str] = None


@app.post("/api/lyrics/search")
async def lyrics_search(body: LyricsPreviewQuery) -> dict[str, Any]:
    return await search_lrclib(body.title, body.artist, body.album)


@app.post("/api/songs/{song_id}/lyrics/fetch")
async def fetch_song_lyrics(song_id: str) -> dict[str, Any]:
    song = store.get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="No s'ha trobat la cançó.")
    artist = (song.get("artist") or "").strip()
    if artist.lower() in {"artista desconegut", "desconegut"}:
        artist = ""
    res = await search_lrclib(
        title=song["title"],
        artist=artist,
        album=song.get("album") or None,
    )
    if res.get("found"):
        updated = store.update_song(
            song_id,
            {
                "lyrics_synced": res.get("synced_lyrics") or "",
                "lyrics_plain": res.get("plain_lyrics") or "",
                "lyrics_source": "lrclib",
            },
        )
        if updated:
            sep_manager.emit_song_update(_serialize_song(updated))
        return {"found": True, "song": _serialize_song(updated), "result": res}
    return {"found": False, "song": _serialize_song(song), "result": res}


class LyricsUpdateBody(BaseModel):
    lyrics_synced: str = ""
    lyrics_plain: str = ""


@app.put("/api/songs/{song_id}/lyrics")
async def update_song_lyrics(song_id: str, body: LyricsUpdateBody) -> dict[str, Any]:
    song = store.get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="No s'ha trobat la cançó.")
    updated = store.update_song(
        song_id,
        {
            "lyrics_synced": body.lyrics_synced,
            "lyrics_plain": body.lyrics_plain,
            "lyrics_source": "manual",
        },
    )
    if updated:
        sep_manager.emit_song_update(_serialize_song(updated))
    return {"song": _serialize_song(updated)}


@app.delete("/api/songs/{song_id}")
async def delete_song(song_id: str) -> dict[str, Any]:
    song = store.get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="No s'ha trobat la cançó.")
    sep_manager.mark_cancelled(song_id)
    sep_manager.clear_live_progress(song_id)
    store.delete_song(song_id)
    cleanup_song_files(song_id, song.get("original_file"), song.get("cover_filename"))
    sep_manager._emit_sync({"type": "song_deleted", "song_id": song_id})
    return {"deleted": True, "song_id": song_id}


@app.post("/api/demo/create")
async def ensure_demo() -> dict[str, Any]:
    demo = await asyncio.to_thread(create_demo_song, store)
    ser = _serialize_song(demo)
    sep_manager.emit_song_update(ser, event_type="song_created")
    return {"song": ser}


# ---------------------------------------------------------------------------
# Standalone yt-dlp utility (independent from karaoke library)
# ---------------------------------------------------------------------------

class YtdlpProbeRequest(BaseModel):
    url: str


@app.get("/api/ytdlp/status")
async def ytdlp_status() -> dict[str, Any]:
    return await asyncio.to_thread(get_ytdlp_status)


@app.get("/api/ytdlp/check-update")
async def ytdlp_check_update_route() -> dict[str, Any]:
    return await check_ytdlp_update()


@app.post("/api/ytdlp/install-or-update")
async def ytdlp_install_or_update_route() -> dict[str, Any]:
    try:
        return await asyncio.to_thread(install_or_update_ytdlp)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# ---------------------------------------------------------------------------
# App Self-Updater (GitHub truitaderiu/karaoke-studio)
# ---------------------------------------------------------------------------

@app.get("/api/app/update-check")
async def app_update_check() -> dict[str, Any]:
    try:
        return await check_app_update()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/app/update-apply")
async def app_update_apply() -> dict[str, Any]:
    try:
        return await asyncio.to_thread(apply_app_update)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/ytdlp/search")
async def ytdlp_search(q: str = Query(..., min_length=1, max_length=200), limit: int = Query(8, ge=1, le=15)) -> dict[str, Any]:
    try:
        results = await asyncio.to_thread(search_youtube, q, limit)
        return {"query": q, "results": results}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/ytdlp/probe")
async def ytdlp_probe(body: YtdlpProbeRequest) -> dict[str, Any]:
    try:
        info = await asyncio.to_thread(probe_url, body.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    suggested = await detect_song_metadata(info)
    return {"info": info, "suggested": suggested}


class YtdlpDownloadRequest(BaseModel):
    url: str
    format: str = "m4a"
    output_dir: Optional[str] = None
    is_song: bool = False
    title: str = ""
    artist: str = ""
    album: str = ""
    year: str = ""
    cover_url: Optional[str] = None


@app.post("/api/ytdlp/download")
async def ytdlp_download(body: YtdlpDownloadRequest) -> dict[str, Any]:
    try:
        job = ytdlp_manager.start_download(
            url=body.url,
            fmt=body.format,
            output_dir=body.output_dir,
            is_song=body.is_song,
            title=body.title,
            artist=body.artist,
            album=body.album,
            year=body.year,
            cover_url=body.cover_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    return {"job": job}


@app.get("/api/ytdlp/jobs")
async def ytdlp_list_jobs() -> dict[str, Any]:
    return {"jobs": ytdlp_manager.list_jobs()}


@app.get("/api/ytdlp/jobs/{job_id}")
async def ytdlp_get_job(job_id: str) -> dict[str, Any]:
    job = ytdlp_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="No s'ha trobat aquesta descàrrega.")
    return {"job": job}


@app.post("/api/ytdlp/jobs/{job_id}/reveal")
async def ytdlp_reveal_job(job_id: str) -> dict[str, Any]:
    try:
        path = ytdlp_manager.reveal_job_file(job_id)
        return {"revealed": True, "path": path}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# ---------------------------------------------------------------------------
# SSE Live Progress Stream
# ---------------------------------------------------------------------------

@app.get("/api/events")
async def sse_events():
    q = sep_manager.subscribe()

    async def gen():
        try:
            yield f"data: {json.dumps({'type': 'connected'})}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=20.0)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            sep_manager.unsubscribe(q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Static mounts (covers + frontend SPA)
# ---------------------------------------------------------------------------

app.mount("/covers", StaticFiles(directory=str(COVERS_DIR)), name="covers")
app.mount("/styles", StaticFiles(directory=str(FRONTEND_DIR / "styles")), name="styles")
app.mount("/js", StaticFiles(directory=str(FRONTEND_DIR / "js")), name="js")
app.mount("/fonts", StaticFiles(directory=str(FRONTEND_DIR / "fonts")), name="fonts")


@app.get("/")
async def index():
    return FileResponse(FRONTEND_DIR / "index.html")
