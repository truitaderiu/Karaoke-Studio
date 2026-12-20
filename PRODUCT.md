# PRODUCT.md — Karaoke Studio

## Propòsit del producte
**Karaoke Studio** és una aplicació nativa de macOS (`Karaoke Studio.app`) en català per crear i cantar versions karaoke de qualsevol cançó, amb separació de veus local per IA a l'Apple M2 i lletres sincronitzades amb el color real de cada àlbum.

## Mode de superfície
**Operate + Experience** — Cromatisme neutre de reproductor d'àudio natiu de macOS (`#161618` / `#1d1d20`), amb l'escenari de lletres protagonitzat pel color dominant extret de cada portada (estil Spotify Lyrics).

## Flux principal
1. **Obrir `Karaoke Studio.app`**: arrenca automàticament el motor local en segon pla i obre una finestra nativa de macOS (`WKWebView`).
2. **Cerca universal o URL d'Spotify**: cerca qualsevol cançó (amb mostra oficial de 30 s) o enganxa una URL d'Spotify per importar portada, colors de l'àlbum i lletra sincronitzada via LRCLIB.
3. **Arrossegar àudio/vídeo o diàlegs natius**: accepta `MP3`, `M4A`, `FLAC`, `WAV`, `OGG`, `MP4`, `MOV`, `MKV` des de qualsevol lloc de la finestra o via `NSOpenPanel` / `NSSavePanel`.
4. **Cantar i exportar**: mesclador de veu (`0%`–`100%`), semitons (`-6` a `+6 st`), velocitat (`0.75x`–`1.25x`), pantalla completa (`F`) i exportació MP3.

## Restriccions respectades
- No s'implementa descàrrega ni extracció d'àudio d'Spotify ni de YouTube.
