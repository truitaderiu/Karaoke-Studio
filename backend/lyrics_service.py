"""Free metadata lookup via Spotify oEmbed and synced Catalan lyrics via LRCLIB."""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

LRCLIB_SEARCH_URL = "https://lrclib.net/api/search"
SPOTIFY_OEMBED_URL = "https://open.spotify.com/oembed"
ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
HTTP_HEADERS = {
    "User-Agent": "KaraokeStudio/1.0 (Local AI Karaoke Generator)",
    "Accept": "application/json",
}


def _score_lrclib_result(item: dict[str, Any], title: str, artist: str) -> tuple[int, int, int]:
    """Rank LRCLIB candidates: synced lyrics first, matching artist/title, word sync bonus."""
    synced = 1 if item.get("syncedLyrics") else 0
    plain = 1 if item.get("plainLyrics") else 0
    has_word = 1 if item.get("hasWordSync") else 0

    item_title = (item.get("trackName") or item.get("name") or "").lower().strip()
    item_artist = (item.get("artistName") or "").lower().strip()
    t_norm = title.lower().strip()
    a_norm = artist.lower().strip()

    title_exact = 2 if item_title == t_norm else (1 if t_norm and t_norm in item_title else 0)
    artist_exact = 2 if a_norm and a_norm in item_artist else 0

    return (synced * 10 + title_exact * 3 + artist_exact * 2 + plain, has_word, int(item.get("duration") or 0))


async def search_lrclib(
    title: str,
    artist: str = "",
    album: Optional[str] = None,
) -> dict[str, Any]:
    """Query LRCLIB for synced LRC lyrics and plain fallback."""
    clean_title = re.sub(r"\s*\(.*?(remaster|version|edit|feat\..*?)\)", "", title, flags=re.I).strip() or title
    candidates: list[dict[str, Any]] = []

    async with httpx.AsyncClient(timeout=12.0, headers=HTTP_HEADERS, follow_redirects=True) as client:
        # 1. Structured search
        params = {"track_name": clean_title}
        if artist:
            params["artist_name"] = artist
        if album:
            params["album_name"] = album
        try:
            resp = await client.get(LRCLIB_SEARCH_URL, params=params)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    candidates.extend(data)
        except Exception as exc:
            logger.warning("LRCLIB structured search error: %s", exc)

        # 2. Fallback broad search if no synced lyrics found
        if not any(c.get("syncedLyrics") for c in candidates):
            query = f"{artist} {clean_title}".strip() if artist else clean_title
            try:
                resp = await client.get(LRCLIB_SEARCH_URL, params={"q": query})
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list):
                        seen_ids = {c.get("id") for c in candidates}
                        for row in data:
                            if row.get("id") not in seen_ids:
                                candidates.append(row)
            except Exception as exc:
                logger.warning("LRCLIB fallback search error: %s", exc)

    if not candidates:
        return {
            "found": False,
            "synced_lyrics": "",
            "plain_lyrics": "",
            "source": "lrclib",
            "matched_title": None,
            "matched_artist": None,
            "matched_album": None,
            "duration": None,
            "alternatives": [],
        }

    candidates.sort(key=lambda item: _score_lrclib_result(item, clean_title, artist), reverse=True)
    best = candidates[0]
    alternatives = [
        {
            "id": c.get("id"),
            "title": c.get("trackName") or c.get("name"),
            "artist": c.get("artistName"),
            "album": c.get("albumName"),
            "duration": c.get("duration"),
            "has_synced": bool(c.get("syncedLyrics")),
        }
        for c in candidates[:5]
    ]

    return {
        "found": True,
        "synced_lyrics": best.get("syncedLyrics") or "",
        "plain_lyrics": best.get("plainLyrics") or "",
        "source": "lrclib",
        "matched_title": best.get("trackName") or best.get("name"),
        "matched_artist": best.get("artistName"),
        "matched_album": best.get("albumName"),
        "duration": best.get("duration"),
        "has_word_sync": bool(best.get("hasWordSync")),
        "alternatives": alternatives,
    }


async def search_itunes_songs(query: str, limit: int = 10) -> list[dict[str, Any]]:
    """Search any song worldwide using Apple's public iTunes Search API (no API key required)."""
    q = query.strip()
    if not q:
        return []
    params = {
        "term": q,
        "entity": "song",
        "limit": str(max(1, min(limit, 20))),
        "country": "ES",
    }
    async with httpx.AsyncClient(timeout=12.0, headers=HTTP_HEADERS, follow_redirects=True) as client:
        resp = await client.get(ITUNES_SEARCH_URL, params=params)
        if resp.status_code != 200:
            raise RuntimeError(f"Error en la cerca de cançons (HTTP {resp.status_code}).")
        data = resp.json()

    results: list[dict[str, Any]] = []
    for row in data.get("results", []):
        track_name = (row.get("trackName") or "").strip()
        artist_name = (row.get("artistName") or "").strip()
        if not track_name:
            continue
        art = row.get("artworkUrl100") or ""
        cover_hd = art.replace("100x100bb.jpg", "600x600bb.jpg") if art else None
        dur_ms = row.get("trackTimeMillis") or 0
        release = row.get("releaseDate") or ""
        year = release[:4] if len(release) >= 4 else ""
        results.append(
            {
                "source": "itunes",
                "title": track_name,
                "artist": artist_name,
                "album": (row.get("collectionName") or "").strip(),
                "duration": round(dur_ms / 1000.0, 1) if dur_ms else 0.0,
                "cover_url": cover_hd,
                "preview_url": row.get("previewUrl") or None,
                "release_year": year,
                "spotify_url": None,
            }
        )
    return results


async def find_cover_for_song(title: str, artist: str = "") -> Optional[str]:
    """Find an official HD cover URL via iTunes Search for local tracks lacking embedded artwork."""
    clean_artist = "" if artist.lower() in {"artista desconegut", "desconegut", "karaoke studio · demo"} else artist
    q = f"{clean_artist} {title}".strip()
    if not q:
        return None
    try:
        items = await search_itunes_songs(q, limit=3)
        for item in items:
            if item.get("cover_url"):
                return item["cover_url"]
    except Exception as exc:
        logger.debug("Cover lookup skipped for %s: %s", q, exc)
    return None


def is_spotify_url(raw_url: str) -> bool:
    """Return True if the input string looks like a Spotify URL or URI."""
    entity_type, entity_id = _parse_spotify_url(raw_url)
    return bool(entity_type and entity_id)


def _parse_spotify_url(raw_url: str) -> tuple[Optional[str], Optional[str]]:
    """Extract (entity_type, entity_id) from open.spotify.com URLs or spotify: URIs."""
    raw = raw_url.strip()
    m_uri = re.match(r"^spotify:(track|album|playlist):([A-Za-z0-9]+)$", raw)
    if m_uri:
        return m_uri.group(1), m_uri.group(2)
    m_url = re.search(r"open\.spotify\.com/(?:intl-[a-z]{2}/)?(track|album|playlist)/([A-Za-z0-9]+)", raw)
    if m_url:
        return m_url.group(1), m_url.group(2)
    return None, None


async def lookup_spotify_oembed(url: str) -> dict[str, Any]:
    """Fetch public Spotify track/album metadata using oEmbed (no API key, DRM-respectful)."""
    entity_type, entity_id = _parse_spotify_url(url)
    if not entity_type or not entity_id:
        raise ValueError("L'enllaç no sembla una URL vàlida d'Spotify (track, àlbum o llista).")

    canonical_url = f"https://open.spotify.com/{entity_type}/{entity_id}"
    async with httpx.AsyncClient(timeout=12.0, headers=HTTP_HEADERS, follow_redirects=True) as client:
        resp = await client.get(SPOTIFY_OEMBED_URL, params={"url": canonical_url})
        if resp.status_code != 200:
            raise RuntimeError(f"Spotify no ha respost correctament (HTTP {resp.status_code}).")
        data = resp.json()

        # oEmbed returns title only; try fetching open.spotify.com/embed or og:description for artist when track
        title = (data.get("title") or "").strip()
        thumbnail_url = data.get("thumbnail_url")
        artist = ""
        album = ""

        # Lightweight attempt to read public meta description from canonical page for artist hint
        if entity_type in {"track", "album"}:
            try:
                page = await client.get(canonical_url, timeout=8.0)
                if page.status_code == 200:
                    html = page.text
                    # Typical meta: <meta name="description" content="Listen to Al Mar! on Spotify. Manel · Song · 2008.">
                    m_desc = re.search(r'<meta[^>]+name="description"[^>]+content="([^"]+)"', html, flags=re.I)
                    if m_desc:
                        desc = m_desc.group(1)
                        # Pattern: "... Spotify. ARTIST · Song/Album · YEAR."
                        m_artist = re.search(r"Spotify\.\s*([^·]+?)\s*·", desc)
                        if m_artist:
                            artist = m_artist.group(1).strip()
                    m_og = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', html, flags=re.I)
                    if m_og and not title:
                        title = m_og.group(1).strip()
            except Exception:
                pass

    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "spotify_url": canonical_url,
        "title": title or "Cançó d'Spotify",
        "artist": artist,
        "album": album,
        "thumbnail_url": thumbnail_url,
        "drm_note": (
            "L'àudio d'Spotify està protegit amb DRM i no es pot descarregar. "
            "Hem importat les metadades i les lletres perquè puguis arrossegar-hi el teu fitxer local (MP3, WAV, FLAC o M4A)."
        ),
    }


async def download_cover_image(url: str, dest_path) -> Optional[str]:
    """Download a public cover thumbnail to local disk for offline reliability."""
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=10.0, headers=HTTP_HEADERS, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code == 200 and resp.content:
                ctype = resp.headers.get("content-type", "").lower()
                ext = ".png" if "png" in ctype else ".jpg"
                target = dest_path.with_suffix(ext)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(resp.content)
                return target.name
    except Exception as exc:
        logger.debug("Cover download failed: %s", exc)
    return None
