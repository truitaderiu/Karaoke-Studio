# DESIGN.md — Karaoke Studio

## Identitat visual
**Karaoke Studio** adopta una estètica sòbria d'aplicació nativa de música per a macOS: cromatisme grafit càlid (`#161618` / `#1d1d20` / `#232327`), sense verds ni icones genèriques d'IA, i amb l'**escenari de lletres tintat dinàmicament amb el color de l'àlbum** (estil Spotify Lyrics, lluminós i mai negre).

## Tokens principals
| Rol | Variable | Valor |
| --- | --- | --- |
| Fons base | `--bg-ground` | `#161618` |
| Rail lateral | `--bg-rail` | `#1d1d20` |
| Superfície | `--bg-surface` | `#232327` |
| Elevat | `--bg-elevated` | `#2c2c31` |
| Tinta principal | `--text-primary` | `#f5f5f7` |
| Tinta secundària | `--text-secondary` | `#b0b0ba` |
| Accent primari | `--accent-primary` | `#c93b2f` (corall-carmí d'alta fidelitat, WCAG AA amb `#ffffff`) |
| Fons lletra dinàmic | `--album-bg` | Extreta de la portada (`L=0.36–0.44`, `S=0.42–0.66`) |

## Escenari de lletres
- Gradient subtil `165deg` des de `--album-bg-light` fins a `--album-bg-deep`.
- Tipografia `Figtree` bold (`700`, `clamp(1.5rem, 3vw, 2.5rem)`), alineada a l'esquerra en columna centrada de `780px`.
- Vers actiu blanc pur (`#ffffff`) amb barra de progrés fina; versos passats atenuats (`rgba(255,255,255,0.45)`) i futurs (`rgba(255,255,255,0.72)`).
- Selector de 5 cercles de color a la barra superior (`Auto` + 4 tons càlids) per ajustar el fons en un clic.
- Logotip minimalista de vinil concèntric (`vinylMark`), sense icones d'espurnes ni quadrats verds.
