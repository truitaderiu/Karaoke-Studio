"""Complete studio discography of Manel (5 studio albums, 58 tracks) with fuzzy matching."""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Optional

MANEL_ALBUMS: list[dict[str, Any]] = [
    {
        "id": "els-millors-professors-europeus",
        "title": "Els millors professors europeus",
        "year": 2008,
        "accent": "#E5A93B",
        "tracks": [
            "En la que el Bernat se't troba",
            "Avís per a navegants",
            "Ai, Dolors",
            "Pla quinquennal",
            "Roma",
            "Captatio benevolentiae",
            "Nit freda per ser abril",
            "Al mar!",
            "Els guapos són els raros",
            "Dona estrangera",
            "Ceràmiques Guzmán",
            "Corrandes de la parella estable",
        ],
    },
    {
        "id": "10-milles-per-veure-una-bona-armadura",
        "title": "10 milles per veure una bona armadura",
        "year": 2011,
        "accent": "#D95D48",
        "tracks": [
            "Benvolgut",
            "La cançó del soldadet",
            "El gran salt",
            "Boomerang",
            "La bola de cristall",
            "Aniversari",
            "Flor groga",
            "Criticarem les noves modes de pentinats",
            "El Miquel i l'Olga tornen",
            "Deixa-la, Toni, deixa-la",
        ],
    },
    {
        "id": "atletes-baixin-de-lescenari",
        "title": "Atletes, baixin de l'escenari",
        "year": 2013,
        "accent": "#6FA38D",
        "tracks": [
            "Ai, Yoko",
            "Vés, bruixot!",
            "Ja era fort",
            "Banda de rock",
            "Deixar-te un dia",
            "Mort d'un heroi romàntic",
            "Imagina't un nen",
            "Teresa Rampell",
            "A veure què en fem",
            "Desapareixíem lentament",
            "Quin dia feia, amics...",
            "Fes-me petons",
            "Un directiu em va acomiadar",
        ],
    },
    {
        "id": "jo-competeixo",
        "title": "Jo competeixo",
        "year": 2016,
        "accent": "#6E95C2",
        "tracks": [
            "Les cosines",
            "Cançó del dubte",
            "Arriba l'alba a Sant Petersburg",
            "La serotonina",
            "Temptacions de Collserola",
            "M'hi vaig llançar",
            "L'espectre de Maria Antonieta",
            "BBVA",
            "Sabotatge",
            "Avança, vianant",
            "Jo competeixo",
        ],
    },
    {
        "id": "per-la-bona-gent",
        "title": "Per la bona gent",
        "year": 2019,
        "accent": "#C9859B",
        "tracks": [
            "Canvi de paradigma",
            "Per la bona gent",
            "Formigues",
            "Aquí tens el meu braç",
            "L'Adela i el marge",
            "Els entusiasmats",
            "Amb un ram de clamídies",
            "Les restes",
            "Tubs de ventilació",
            "Boy Band",
            "Les estrelles",
            "El vell músic (feat. Sisa)",
        ],
    },
]


def _normalize(text: str) -> str:
    """Lowercase, strip accents, punctuation, and extra spaces for resilient matching."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    ascii_str = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    ascii_str = re.sub(r"\([^)]*\)", " ", ascii_str)
    ascii_str = re.sub(r"[^a-z0-9]+", " ", ascii_str)
    return " ".join(ascii_str.split())


def get_catalog() -> list[dict[str, Any]]:
    """Return structured Manel catalog with stable track IDs."""
    result: list[dict[str, Any]] = []
    for album in MANEL_ALBUMS:
        tracks = []
        for idx, title in enumerate(album["tracks"], start=1):
            tracks.append(
                {
                    "id": f"{album['id']}--{idx:02d}",
                    "number": idx,
                    "title": title,
                    "artist": "Manel",
                    "album": album["title"],
                    "album_id": album["id"],
                    "year": album["year"],
                }
            )
        result.append(
            {
                "id": album["id"],
                "title": album["title"],
                "year": album["year"],
                "accent": album["accent"],
                "track_count": len(tracks),
                "tracks": tracks,
            }
        )
    return result


def match_manel_track(title: str, filename: str = "") -> Optional[dict[str, Any]]:
    """Attempt to match an uploaded file's title or filename to a known Manel track."""
    candidates = [_normalize(title), _normalize(filename)]
    candidates = [c for c in candidates if len(c) >= 3]
    if not candidates:
        return None

    best_match: Optional[dict[str, Any]] = None
    best_score = 0

    for album in MANEL_ALBUMS:
        for idx, track_title in enumerate(album["tracks"], start=1):
            t_norm = _normalize(track_title)
            if not t_norm:
                continue
            for cand in candidates:
                score = 0
                if cand == t_norm:
                    score = 100
                elif len(t_norm) >= 4 and t_norm in cand:
                    score = 75 + min(20, len(t_norm))
                elif len(cand) >= 5 and cand in t_norm:
                    score = 60 + min(15, len(cand))
                else:
                    # Token overlap fallback
                    t_tokens = set(t_norm.split())
                    c_tokens = set(cand.split())
                    if t_tokens and len(t_tokens & c_tokens) >= max(2, len(t_tokens) - 1):
                        ratio = len(t_tokens & c_tokens) / max(len(t_tokens), 1)
                        if ratio >= 0.75:
                            score = int(ratio * 70)

                if score > best_score:
                    best_score = score
                    best_match = {
                        "id": f"{album['id']}--{idx:02d}",
                        "number": idx,
                        "title": track_title,
                        "artist": "Manel",
                        "album": album["title"],
                        "album_id": album["id"],
                        "year": album["year"],
                        "score": score,
                    }

    return best_match if best_score >= 65 else None
