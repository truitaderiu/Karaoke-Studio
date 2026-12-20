# Karaoke Studio

Aplicació nativa de macOS per crear i cantar karaokes en local amb separació de veus per IA (Apple Silicon M1/M2/M3/M4), lletres sincronitzades amb el **color real de cada àlbum** i un descarregador `yt-dlp` independent amb buscador de YouTube i detecció automàtica de metadades.

## Instal·lació ràpida (per a qualsevol Mac, sense coneixements tècnics)

No cal instal·lar Homebrew, ni Xcode, ni Python, ni `ffmpeg`. Només cal:

1. Prem **`Cmd + Espai`**, escriu **`Terminal`** i prem **Enter**.
2. Enganxa aquesta única línia i prem **Enter**:

```bash
curl -fsSL https://raw.githubusercontent.com/truitaderiu/Karaoke-Studio/main/setup_mac.sh | bash
```

3. Espera uns 2 minuts: s'instal·larà sola a **Aplicacions** i s'obrirà **`Karaoke Studio`**.

*(Pots arrossegar la icona al Dock i no caldrà que tornis a obrir el Terminal mai més. Per tenir novetats, prem el botó **Actualitzar** de baix a l'esquerra.)*

> **Per què s'executa en local i no a GitHub Pages?**
> GitHub Pages només serveix pàgines estàtiques (`HTML/CSS/JS`) i no pot executar la IA de separació de veus (`audio-separator`) ni usar la GPU del teu Mac. Executar-ho localment és gratis, privat i no puja el teu àudio enlloc.

## Característiques
- **Lletres amb el color de l'àlbum** (estil Spotify): extreu automàticament la paleta de cada portada (i permet triar-ne una manualment).
- **Cerca universal i Spotify**: API pública d'iTunes (amb **mostra oficial de 30 s**) i Spotify `oEmbed` + lletres sincronitzades via LRCLIB.
- **Separació de veus local per IA**: arrossega fitxers d'àudio o vídeo locals (`MP3`, `M4A`, `FLAC`, `WAV`, `OGG`, `MP4`, `MOV`, `MKV`) o usa els diàlegs natius de macOS.
- **Mesclador de doble pista**: controla la veu de `0%` a `100%`, canvia el to (`-6` a `+6 st`), la velocitat (`0.75x`–`1.25x`), mode TV pantalla completa (`F`) i exporta a `MP3`.
- **Descarregador `yt-dlp` integrat i independent**: buscador de YouTube, instal·lació/actualització en un clic dins del mateix `.venv`, detecció automàtica de cançons i escriptura de metadades `ID3v2.3` / `MP4` + portada JPEG.
- **Auto-actualitzador integrat**: botó **Actualitzar** a la barra lateral que comprova noves versions a GitHub i s'actualitza preservant sempre intactes `data/` i `.venv/`.

## Instal·lació per a desenvolupadors
```bash
git clone https://github.com/truitaderiu/Karaoke-Studio.git
cd Karaoke-Studio
chmod +x install.sh && ./install.sh
```
O per executar-la des del navegador/iPad/TV: `./start.sh` (`http://localhost:8765`).
