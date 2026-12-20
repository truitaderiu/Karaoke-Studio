# Karaoke Studio

Aplicació nativa de macOS (i servidor web local) per crear i cantar karaokes en local amb separació de veus per IA (Apple Silicon M1/M2/M3/M4), lletres sincronitzades amb el **color real de cada àlbum** i un descarregador `yt-dlp` independent amb detecció automàtica de metadades.

## Instal·lació ràpida

En un Mac amb Apple Silicon (`arm64`):

```bash
git clone https://github.com/truitaderiu/karaoke-studio.git
cd karaoke-studio
chmod +x install.sh && ./install.sh
```

Després fes doble clic a **`Karaoke Studio.app`** (la pots arrossegar a `/Aplicacions` o al Dock).

> **Per què s'executa en local i no a GitHub Pages?**
> GitHub Pages només serveix pàgines estàtiques (`HTML/CSS/JS`) i no pot executar Python (`audio-separator`), `ffmpeg` ni la GPU del teu Mac. Executar-ho localment és gratis, privat i no puja el teu àudio enlloc.

## Característiques
- **Lletres amb el color de l'àlbum** (estil Spotify): extreu automàticament la paleta de cada portada (i permet triar-ne una manualment).
- **Cerca universal i Spotify**: API pública d'iTunes (amb **mostra oficial de 30 s**) i Spotify `oEmbed` + lletres sincronitzades via LRCLIB.
- **Separació de veus local per IA**: arrossega fitxers d'àudio o vídeo locals (`MP3`, `M4A`, `FLAC`, `WAV`, `OGG`, `MP4`, `MOV`, `MKV`) o usa els diàlegs natius de macOS.
- **Mesclador de doble pista**: controla la veu de `0%` a `100%`, canvia el to (`-6` a `+6 st`), la velocitat (`0.75x`–`1.25x`), mode TV pantalla completa (`F`) i exporta a `MP3`.
- **Descarregador `yt-dlp` integrat i independent**:
  - Instal·lació i actualització en un clic dins del mateix `.venv` de l'app (no cal Homebrew ni permisos d'administrador).
  - Detecció automàtica de cançons i escriptura de metadades `ID3v2.3` / `MP4` + portada JPEG normalitzada.
  - Eina separada de la biblioteca karaoke; usa-la només amb contingut propi o del qual tinguis permís.
- **Auto-actualitzador integrat**: botó **Actualitzar** a la barra lateral que comprova noves versions a GitHub i s'actualitza preservant sempre intactes `data/` i `.venv/`.

## Ús des del navegador / iPad / TV
També pots arrencar el servidor local sense finestra nativa:
```bash
./start.sh
```
I obrir `http://localhost:8765` (o la IP de xarxa local mostrada a la barra lateral des d'un iPad o TV).
