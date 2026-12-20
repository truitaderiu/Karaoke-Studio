/* Karaoke Studio — Native macOS UI & Spotify-style Album-Color Lyrics Controller */

import { api } from "./api.js";
import { DualStemAudioEngine } from "./audioEngine.js";
import { Icons } from "./icons.js";
import {
  findActiveLine,
  formatLrcTimestamp,
  formatTimecode,
  parseLrc,
  serializeLrc,
} from "./lrcParser.js";

const engine = new DualStemAudioEngine();
const previewAudio = new Audio();
let activePreviewUrl = null;

const COLOR_OVERRIDES = [
  { id: "auto", label: "Color de l'àlbum", swatch: "conic-gradient(#b55442, #386996, #8f4e74, #b58434, #b55442)" },
  { id: "terracotta", label: "Terracota", bg: "#9e4836", bg_light: "#bd5944", bg_deep: "#6e3024" },
  { id: "blue", label: "Blau mediterrani", bg: "#2e5f8c", bg_light: "#3d78ad", bg_deep: "#1e3f5e" },
  { id: "plum", label: "Pruna", bg: "#7d3f64", bg_light: "#9c527e", bg_deep: "#532842" },
  { id: "amber", label: "Ocre càlid", bg: "#996523", bg_light: "#ba7d2f", bg_deep: "#694416" },
];

const state = {
  health: null,
  songs: [],
  selectedSongId: null,
  activeView: "stage", // stage | generate
  selectedModel: "fast",
  semitones: 0,
  searchQuery: "",
  parsedLyrics: [],
  lastActiveLine: -1,
  drawerOpen: false,
  drawerTab: "edit",
  colorOverride: "auto",
  fullscreen: false,
  isSeeking: false,
  audioLoading: false,
  pendingAttachSongId: null,
  syncEntries: [],
  syncCursor: 0,
  isSyncingMode: false,
  dragDepth: 0,
  ytdlpFormat: "m4a",
  ytdlpProbed: null,
  ytdlpJobs: [],
  ytdlpPollTimer: null,
  ytdlpAvailable: false,
  appUpdateState: "idle", // idle | available | restart
  sepClockTimer: null,
  sepClockBaseMs: 0,
  sepClockBaseElapsed: 0,
  sepClockSongId: null,
};

const $ = (id) => document.getElementById(id);

function hasNativeBridge() {
  return Boolean(window.pywebview && window.pywebview.api);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function showToast(message, kind = "info") {
  const container = $("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  const icon = kind === "success" ? Icons.check(15) : Icons.info(15);
  el.innerHTML = `${icon}<span>${escapeHtml(message)}</span>`;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 220ms";
    setTimeout(() => el.remove(), 240);
  }, 3600);
}

function getSelectedSong() {
  return state.songs.find((s) => s.id === state.selectedSongId) || null;
}

function formatElapsed(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}m ${String(rem).padStart(2, "0")}s`;
}

function formatEta(seconds) {
  if (seconds === null || seconds === undefined || !Number.isFinite(Number(seconds))) return "";
  const s = Math.max(0, Math.ceil(Number(seconds)));
  if (s <= 0) return "quasi llest";
  if (s < 60) return `~${s}s restants`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `~${m}m ${String(rem).padStart(2, "0")}s restants`;
}

const SEP_STEPS = [
  { id: "loading_model", label: "Model" },
  { id: "decoding", label: "Àudio" },
  { id: "separating", label: "IA" },
  { id: "encoding", label: "MP3" },
];

function sepStepIndex(stage) {
  switch (stage) {
    case "loading_model":
      return 0;
    case "decoding":
      return 1;
    case "separating":
      return 2;
    case "encoding":
      return 3;
    case "ready":
      return 4;
    default:
      return -1;
  }
}

function buildSepStepsHtml(song) {
  const activeIdx = sepStepIndex(song.stage);
  const hasChunks = song.chunks_total > 0 && song.stage === "separating";
  return SEP_STEPS.map((step, idx) => {
    let cls = "pending";
    if (activeIdx > idx) cls = "done";
    else if (activeIdx === idx) cls = "active";
    const extra = hasChunks && step.id === "separating" ? ` (${song.chunks_done || 0}/${song.chunks_total})` : "";
    const marker = cls === "done" ? "✓" : "";
    return `<div class="sep-step ${cls}" data-step-id="${step.id}">
      <span class="sep-step-dot">${marker}</span>
      <span class="sep-step-text">${step.label}${extra}</span>
    </div>`;
  }).join("");
}

function formatSepTimers(song) {
  let elapsed = Number(song.elapsed_seconds) || 0;
  if (state.sepClockSongId === song.id && state.sepClockBaseMs > 0) {
    elapsed = state.sepClockBaseElapsed + (Date.now() - state.sepClockBaseMs) / 1000;
  }
  const parts = [];
  if (elapsed >= 0.5) parts.push(formatElapsed(elapsed));
  const etaStr = song.status === "processing" ? formatEta(song.eta_seconds) : "";
  if (etaStr) parts.push(etaStr);
  return parts.join(" · ");
}

function buildProgressCardHtml(song) {
  const pct = Math.max(2, Math.min(100, Math.round(Number(song.progress) || 0)));
  const isQueued = song.status === "queued";
  const devLabel = song.device_label || state.health?.device_label || "Local";
  const title = isQueued ? "A la cua de separació…" : "Separant la veu en local…";
  const label = song.stage_label || (isQueued ? "Esperant el torn…" : "Processant la pista…");
  const timers = formatSepTimers(song);
  return `
    <div class="stage-notice sep-progress-card" id="sepProgressCard" data-song-id="${escapeHtml(song.id)}">
      <div class="sep-head">
        <div class="sep-head-left">
          <h2 id="sepCardTitle">${escapeHtml(title)}</h2>
          <span class="sep-chip" id="sepCardDevice">${escapeHtml(devLabel)}</span>
        </div>
        <span class="sep-pct mono" id="sepCardPct">${pct}%</span>
      </div>
      <div class="progress-meter" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}" id="sepCardMeter">
        <div class="progress-meter-fill ${isQueued ? "" : "active"}" id="sepCardFill" style="width:${pct}%"></div>
      </div>
      <div class="sep-steps" id="sepCardSteps">${buildSepStepsHtml(song)}</div>
      <div class="sep-foot">
        <div class="sep-foot-meta">
          <span class="sep-stage-label" id="sepCardLabel">${escapeHtml(label)}</span>
          <span class="sep-timers mono" id="sepCardTimers">${escapeHtml(timers)}</span>
        </div>
        <button type="button" class="sep-cancel-btn" id="sepCancelBtn">Cancel·lar</button>
      </div>
    </div>`;
}

function syncSepClock(song) {
  if (song && (song.status === "processing" || song.status === "queued")) {
    state.sepClockSongId = song.id;
    state.sepClockBaseElapsed = Number(song.elapsed_seconds) || 0;
    state.sepClockBaseMs = Date.now();
    if (!state.sepClockTimer) {
      state.sepClockTimer = setInterval(() => {
        const current = getSelectedSong();
        if (!current || (current.status !== "processing" && current.status !== "queued")) {
          stopSepClock();
          return;
        }
        const timersEl = $("sepCardTimers");
        if (timersEl) timersEl.textContent = formatSepTimers(current);
      }, 1000);
    }
  } else {
    stopSepClock();
  }
}

function stopSepClock() {
  if (state.sepClockTimer) {
    clearInterval(state.sepClockTimer);
    state.sepClockTimer = null;
  }
  state.sepClockSongId = null;
  state.sepClockBaseMs = 0;
  state.sepClockBaseElapsed = 0;
}

function updateStageProgressCard(song) {
  const card = $("sepProgressCard");
  if (!card || card.dataset.songId !== song.id) return false;
  const pct = Math.max(2, Math.min(100, Math.round(Number(song.progress) || 0)));
  const isQueued = song.status === "queued";
  const devLabel = song.device_label || state.health?.device_label || "Local";

  const titleEl = $("sepCardTitle");
  if (titleEl) titleEl.textContent = isQueued ? "A la cua de separació…" : "Separant la veu en local…";

  const devEl = $("sepCardDevice");
  if (devEl) devEl.textContent = devLabel;

  const pctEl = $("sepCardPct");
  if (pctEl) pctEl.textContent = `${pct}%`;

  const meterEl = $("sepCardMeter");
  if (meterEl) meterEl.setAttribute("aria-valuenow", String(pct));

  const fillEl = $("sepCardFill");
  if (fillEl) {
    fillEl.style.width = `${pct}%`;
    fillEl.classList.toggle("active", !isQueued);
  }

  const stepsEl = $("sepCardSteps");
  if (stepsEl) stepsEl.innerHTML = buildSepStepsHtml(song);

  const labelEl = $("sepCardLabel");
  if (labelEl) labelEl.textContent = song.stage_label || (isQueued ? "Esperant el torn…" : "Processant la pista…");

  syncSepClock(song);
  const timersEl = $("sepCardTimers");
  if (timersEl) timersEl.textContent = formatSepTimers(song);

  const statusGroup = $("stageStatusGroup");
  if (statusGroup) {
    const st = statusMeta(song);
    statusGroup.innerHTML = `<span class="stage-badge"><span class="status-dot ${st.dot}"></span>${escapeHtml(st.label)}</span>`;
  }
  return true;
}

function updateSongRowProgress(song) {
  const list = $("songList");
  if (!list) return false;
  const row = list.querySelector(`.song-row[data-song-id="${CSS.escape(song.id)}"]`);
  if (!row) return false;
  const st = statusMeta(song);
  const sub = row.querySelector(".song-sub");
  if (sub) {
    sub.innerHTML = `<span class="status-dot ${st.dot}"></span><span>${escapeHtml(st.label)}</span>`;
  }
  const bar = row.querySelector(".song-row-progress-bar");
  if (bar) {
    bar.style.width = `${Math.max(4, Math.min(100, Math.round(Number(song.progress) || 0)))}%`;
    return true;
  }
  return false;
}

async function handleCancelSeparation(songId) {
  const btn = $("sepCancelBtn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Cancel·lant…";
  }
  try {
    const res = await api.cancelSeparation(songId);
    if (res.song) {
      upsertLocalSong(res.song);
      stopSepClock();
      renderSongList();
      if (state.selectedSongId === songId) renderStage();
    }
    showToast("Separació cancel·lada.", "info");
  } catch (err) {
    showToast(err.message, "error");
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Cancel·lar";
    }
  }
}

function statusMeta(song) {
  if (song.is_demo) return { dot: "ready", label: "Prova sintètica" };
  switch (song.status) {
    case "ready":
      return { dot: "ready", label: "Karaoke llest" };
    case "queued":
      return { dot: "queued", label: "A la cua…" };
    case "processing": {
      const pct = Math.max(0, Math.min(100, Math.round(Number(song.progress) || 0)));
      const eta = song.eta_seconds > 0 ? ` · ~${song.eta_seconds < 60 ? `${song.eta_seconds}s` : `${Math.floor(song.eta_seconds / 60)}m`}` : "";
      return { dot: "processing", label: `Separant · ${pct}%${eta}` };
    }
    case "error":
      return { dot: "error", label: "Error" };
    case "pending_audio":
      return { dot: "pending", label: "Falta el fitxer" };
    default:
      return { dot: "pending", label: song.stage_label || "Pendent" };
  }
}

/* ---------- Album Color Backdrop ---------- */
function applyAlbumPalette(song) {
  const root = document.documentElement;
  let pal = null;
  if (state.colorOverride !== "auto") {
    pal = COLOR_OVERRIDES.find((c) => c.id === state.colorOverride);
  }
  if (!pal && song?.album_palette) {
    pal = song.album_palette;
  }
  if (!pal) {
    pal = COLOR_OVERRIDES[1];
  }
  root.style.setProperty("--album-bg", pal.bg);
  root.style.setProperty("--album-bg-light", pal.bg_light || pal.bg);
  root.style.setProperty("--album-bg-deep", pal.bg_deep || pal.bg);
}

function renderSwatches() {
  const wrap = $("swatchPicker");
  const song = getSelectedSong();
  wrap.innerHTML = COLOR_OVERRIDES.map((c) => {
    const bgStyle = c.id === "auto"
      ? (song?.album_palette?.bg || c.swatch)
      : c.bg;
    return `<button type="button" class="swatch-dot ${state.colorOverride === c.id ? "active" : ""}" data-color-id="${c.id}" title="${escapeHtml(c.label)}" aria-label="${escapeHtml(c.label)}" style="background:${bgStyle};"></button>`;
  }).join("");

  wrap.querySelectorAll(".swatch-dot").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.colorOverride = btn.dataset.colorId;
      applyAlbumPalette(getSelectedSong());
      renderSwatches();
    });
  });
}

/* ---------- Icons ---------- */
function hydrateStaticIcons() {
  $("brandGlyph").innerHTML = Icons.vinylMark(21);
  $("railCloseBtn").innerHTML = Icons.close(18);
  $("mobileMenuBtnStage").innerHTML = Icons.menu(18);
  $("mobileMenuBtnGen").innerHTML = Icons.menu(18);
  $("mobileMenuBtnYtdlp").innerHTML = Icons.menu(18);
  $("searchIconWrap").innerHTML = Icons.search(14);
  $("universalSearchIcon").innerHTML = Icons.search(16);
  $("navStage").querySelector(".nav-icon").innerHTML = Icons.lyrics(17);
  $("navGenerate").querySelector(".nav-icon").innerHTML = Icons.plus(17);
  $("navYtdlp").querySelector(".nav-icon").innerHTML = Icons.download(17);
  $("ytdlpLinkIcon").innerHTML = Icons.search(16);
  $("ytdlpProbeBtn").innerHTML = `${Icons.search(15)}<span>Cercar / Analitzar</span>`;
  $("ytdlpNote").insertAdjacentHTML("afterbegin", Icons.info(14));
  $("ytdlpPickFolderBtn").innerHTML = `${Icons.folder(14)}<span>Canviar</span>`;
  $("ytdlpDownloadBtn").innerHTML = `${Icons.download(15)}<span>Descarregar</span>`;
  $("toggleDrawerBtn").innerHTML = `${Icons.edit(15)}<span>Lletra</span>`;
  $("fullscreenBtn").innerHTML = `${Icons.expand(15)}<span>TV</span>`;
  $("exportBtn").innerHTML = `${Icons.download(15)}<span>Exportar</span>`;
  $("fetchLyricsBtn").innerHTML = `${Icons.refresh(14)}<span>Buscar lletra</span>`;
  $("closeDrawerBtn").innerHTML = Icons.close(16);
  $("drawerFetchBtn").innerHTML = `${Icons.refresh(14)}<span>Cercar lletra</span>`;
  $("saveLyricsBtn").innerHTML = `${Icons.check(14)}<span>Desar</span>`;
  $("tapSyncBtn").innerHTML = `${Icons.clock(15)}<span>Marcar línia (Espai)</span>`;
  $("universalSearchBtn").innerHTML = `${Icons.search(15)}<span>Cercar</span>`;
  $("drmHint").insertAdjacentHTML("afterbegin", Icons.info(14));
  $("dropzoneIcon").innerHTML = Icons.upload(22);
  $("globalDropIcon").innerHTML = Icons.upload(30);
  $("pickFilesBtn").innerHTML = `${Icons.music(15)}<span>Triar fitxers</span>`;
  $("pickFolderBtn").innerHTML = `${Icons.folder(15)}<span>Triar carpeta</span>`;
  $("rewindBtn").innerHTML = Icons.skipBack(16);
  $("playPauseBtn").innerHTML = Icons.play(18);
  $("forwardBtn").innerHTML = Icons.skipForward(16);
  $("vocalMuteBtn").innerHTML = Icons.micOff(16);
  $("pitchDownBtn").innerHTML = Icons.minus(14);
  $("pitchUpBtn").innerHTML = Icons.plus(14);
  $("dockCover").innerHTML = Icons.music(18);
}

/* ---------- Navigation ---------- */
function setView(viewName) {
  state.activeView = viewName;
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  $("panelStage").classList.toggle("active", viewName === "stage");
  $("panelGenerate").classList.toggle("active", viewName === "generate");
  $("panelYtdlp").classList.toggle("active", viewName === "ytdlp");
  $("sidebar").classList.remove("open");
  $("drawerBackdrop").classList.remove("open");
  if (viewName === "ytdlp") refreshYtdlpStatusAndJobs();
}

/* ---------- Sidebar Library ---------- */
function renderSongList() {
  const list = $("songList");
  const q = state.searchQuery.trim().toLowerCase();
  const filtered = state.songs.filter((s) => {
    if (!q) return true;
    return `${s.title} ${s.artist || ""} ${s.album || ""}`.toLowerCase().includes(q);
  });

  $("libraryCount").textContent = String(state.songs.length);

  if (filtered.length === 0) {
    list.innerHTML = `<p style="padding:18px 10px;color:var(--text-muted);font-size:12.5px;text-align:center;">
      ${state.songs.length === 0 ? "Cap cançó encara. Cerca-la o arrossega fitxers." : "Cap coincidència."}
    </p>`;
    return;
  }

  list.innerHTML = filtered
    .map((song) => {
      const st = statusMeta(song);
      const selected = song.id === state.selectedSongId;
      const thumb = song.cover_url
        ? `<img src="${escapeHtml(song.cover_url)}" alt="" />`
        : Icons.music(16);
      const progBar =
        song.status === "processing" || song.status === "queued"
          ? `<div class="song-row-progress"><div class="song-row-progress-bar" style="width:${Math.max(6, song.progress || 8)}%"></div></div>`
          : "";
      return `
        <div class="song-row ${selected ? "selected" : ""}" role="listitem" tabindex="0" data-song-id="${escapeHtml(song.id)}">
          <div class="song-thumb">${thumb}</div>
          <div class="song-meta">
            <div class="song-name">${escapeHtml(song.title)}</div>
            <div class="song-sub">
              <span class="status-dot ${st.dot}"></span>
              <span>${escapeHtml(st.label)}</span>
            </div>
          </div>
          <button class="song-del-btn" data-del-id="${escapeHtml(song.id)}" title="Eliminar" aria-label="Eliminar ${escapeHtml(song.title)}">
            ${Icons.trash(14)}
          </button>
          ${progBar}
        </div>`;
    })
    .join("");

  list.querySelectorAll(".song-row").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.closest("[data-del-id]")) return;
      selectSong(row.dataset.songId, true);
    });
    row.addEventListener("keydown", (e) => {
      if (e.key === "Enter") selectSong(row.dataset.songId, true);
    });
  });

  list.querySelectorAll("[data-del-id]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const id = btn.dataset.delId;
      const target = state.songs.find((s) => s.id === id);
      if (!target) return;
      try {
        await api.deleteSong(id);
        state.songs = state.songs.filter((s) => s.id !== id);
        if (state.selectedSongId === id) {
          engine.unload();
          state.semitones = 0;
          state.lastActiveLine = -1;
          updatePitchUI();
          const nextSong = state.songs[0] || null;
          if (nextSong) {
            await selectSong(nextSong.id, false);
          } else {
            state.selectedSongId = null;
            state.parsedLyrics = [];
            state.syncEntries = [];
            state.colorOverride = "auto";
            $("lrcTextarea").value = "";
            $("currentTimeLabel").textContent = "0:00";
            $("durationLabel").textContent = "0:00";
            $("seekSlider").value = "0";
            applyAlbumPalette(null);
            renderSwatches();
          }
        }
        renderSongList();
        renderStage();
        renderDock();
        showToast(`"${target.title}" eliminada.`);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
}

/* ---------- Selection & Audio ---------- */
async function selectSong(songId, switchToStage = false) {
  const changed = state.selectedSongId !== songId;
  state.selectedSongId = songId;
  if (changed) {
    state.semitones = 0;
    state.lastActiveLine = -1;
    state.colorOverride = "auto";
    updatePitchUI();
  }
  const song = getSelectedSong();
  if (song) {
    state.parsedLyrics = parseLrc(song.lyrics_synced || "");
    $("lrcTextarea").value = song.lyrics_synced || song.lyrics_plain || "";
    prepareSyncEntriesFromSong(song);
  }
  applyAlbumPalette(song);
  renderSwatches();
  if (switchToStage) setView("stage");
  renderSongList();
  renderStage();
  renderDock();
  if (changed) {
    await loadSelectedSongAudio(false);
  }
}

async function loadSelectedSongAudio(preserveTime = false) {
  const song = getSelectedSong();
  if (!song || (!song.has_instrumental && !song.has_original)) {
    engine.unload();
    renderDock();
    return;
  }
  state.audioLoading = true;
  renderDock();
  try {
    stopPreview();
    const ok = await engine.loadSong(song, state.semitones, preserveTime);
    if (ok) {
      $("seekSlider").max = String(Math.max(1, engine.duration));
      $("durationLabel").textContent = formatTimecode(engine.duration);
    }
  } catch (err) {
    showToast(`Error carregant l'àudio: ${err.message}`, "error");
  } finally {
    state.audioLoading = false;
    renderDock();
    updateVocalPresetButtons();
  }
}

/* ---------- 30s Search Preview ---------- */
function stopPreview() {
  previewAudio.pause();
  activePreviewUrl = null;
  document.querySelectorAll(".preview-btn").forEach((b) => {
    b.classList.remove("playing");
    b.innerHTML = `${Icons.playCircle(14)}<span>Mostra</span>`;
  });
}

function togglePreview(url, btn) {
  if (activePreviewUrl === url && !previewAudio.paused) {
    stopPreview();
    return;
  }
  stopPreview();
  if (engine.isPlaying) {
    engine.pause();
    renderDock();
  }
  activePreviewUrl = url;
  previewAudio.src = url;
  previewAudio.play().catch(() => showToast("No s'ha pogut reproduir la mostra.", "error"));
  btn.classList.add("playing");
  btn.innerHTML = `${Icons.pauseCircle(14)}<span>Aturar</span>`;
}
previewAudio.addEventListener("ended", stopPreview);

/* ---------- Universal Search ---------- */
async function handleUniversalSearch(e) {
  e.preventDefault();
  const q = $("universalSearchInput").value.trim();
  if (!q) return;

  const area = $("searchResultsArea");
  const btn = $("universalSearchBtn");
  btn.disabled = true;
  stopPreview();
  area.innerHTML = `<p style="color:var(--text-secondary);margin:6px 0 0;">Cercant…</p>`;

  try {
    const data = await api.searchCatalog(q);
    const results = data.results || [];
    if (results.length === 0) {
      area.innerHTML = `<p style="color:var(--text-muted);margin:6px 0 0;">Cap resultat per a "${escapeHtml(q)}".</p>`;
      return;
    }

    const noteHtml = data.drm_note
      ? `<p style="margin:0 0 8px;font-size:12.5px;color:var(--status-processing);">${escapeHtml(data.drm_note)}</p>`
      : "";

    area.innerHTML =
      noteHtml +
      `<div class="search-results-list">
        ${results
          .map(
            (r, idx) => `
          <div class="result-row">
            <div class="result-cover">${r.cover_url ? `<img src="${escapeHtml(r.cover_url)}" alt="" />` : Icons.music(18)}</div>
            <div class="result-info">
              <div class="result-title">${escapeHtml(r.title)}</div>
              <div class="result-sub">${escapeHtml([r.artist, r.album, r.release_year].filter(Boolean).join(" · ") || (r.source === "spotify" ? "Spotify" : ""))}</div>
            </div>
            <div class="result-dur">${r.duration ? formatTimecode(r.duration) : ""}</div>
            ${r.preview_url ? `<button type="button" class="preview-btn" data-preview-idx="${idx}">${Icons.playCircle(14)}<span>Mostra</span></button>` : `<div></div>`}
            <button type="button" class="btn btn-primary" data-add-idx="${idx}">
              ${Icons.plus(14)}<span>Afegir</span>
            </button>
          </div>`
          )
          .join("")}
      </div>`;

    area.querySelectorAll("[data-preview-idx]").forEach((pBtn) => {
      pBtn.addEventListener("click", () => {
        const item = results[parseInt(pBtn.dataset.previewIdx, 10)];
        if (item?.preview_url) togglePreview(item.preview_url, pBtn);
      });
    });

    area.querySelectorAll("[data-add-idx]").forEach((addBtn) => {
      addBtn.addEventListener("click", async () => {
        const item = results[parseInt(addBtn.dataset.addIdx, 10)];
        if (!item) return;
        addBtn.disabled = true;
        stopPreview();
        try {
          const saved = await api.addFromSearch({
            title: item.title,
            artist: item.artist || "",
            album: item.album || "",
            duration: item.duration || 0,
            cover_url: item.cover_url || null,
            spotify_url: item.spotify_url || null,
          });
          if (saved.song) {
            upsertLocalSong(saved.song);
            await selectSong(saved.song.id, true);
            showToast(
              saved.has_synced
                ? "Lletra sincronitzada trobada! Ara vincula-hi el fitxer local."
                : "Cançó afegida. Vincula-hi el teu fitxer local per separar la veu.",
              "success"
            );
          }
        } catch (err) {
          showToast(err.message, "error");
        } finally {
          addBtn.disabled = false;
        }
      });
    });
  } catch (err) {
    area.innerHTML = `<p style="color:var(--status-error);margin:6px 0 0;">${escapeHtml(err.message)}</p>`;
  } finally {
    btn.disabled = false;
  }
}

/* ---------- Model Quality Selector ---------- */
function renderModelSelector() {
  const wrap = $("modelSelector");
  const hintEl = $("modelHint");
  const models = state.health?.models || [
    { id: "fast", label: "Ràpid · MDX-Net HQ", ram_hint: "8 GB+ RAM", description: "Separació neta en pocs segons. Funciona bé des de 8 GB de RAM." },
    { id: "studio", label: "Estudi · BS-RoFormer", ram_hint: "16 GB+ RAM", description: "Qualitat màxima de karaoke. Recomanat amb 16 GB+ de RAM." },
  ];
  wrap.innerHTML = models
    .map(
      (m) => `
      <button type="button" class="model-pill ${state.selectedModel === m.id ? "selected" : ""}" data-model="${escapeHtml(m.id)}" aria-pressed="${state.selectedModel === m.id ? "true" : "false"}" title="${escapeHtml(m.description || "")}">
        <span class="model-pill-label">${escapeHtml(m.label)}</span>
        ${m.ram_hint ? `<span class="model-pill-ram">${escapeHtml(m.ram_hint)}</span>` : ""}
      </button>`
    )
    .join("");

  if (hintEl) {
    const active = models.find((m) => m.id === state.selectedModel) || models[0];
    hintEl.textContent = active?.description || "";
  }

  wrap.querySelectorAll(".model-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedModel = btn.dataset.model;
      renderModelSelector();
    });
  });
}

/* ---------- Stage Rendering ---------- */
function renderStage() {
  const song = getSelectedSong();
  const statusGroup = $("stageStatusGroup");
  const container = $("lyricsContainer");

  $("stageTitle").textContent = song ? song.title : "Karaoke Studio";
  $("stageSubtitle").textContent = song ? [song.artist, song.album].filter(Boolean).join(" · ") : "Tria o cerca una cançó";
  $("stageArt").innerHTML = song?.cover_url ? `<img src="${escapeHtml(song.cover_url)}" alt="" />` : Icons.music(20);
  $("toggleDrawerBtn").style.display = song ? "inline-flex" : "none";
  $("exportBtn").style.display = song && song.has_instrumental ? "inline-flex" : "none";

  if (!song) {
    statusGroup.innerHTML = "";
    container.innerHTML = `
      <div class="stage-notice" style="margin-top:6vh;">
        <h2>Afegeix la teva primera cançó</h2>
        <p>Cerca qualsevol tema per importar portada i lletra sincronitzada, o arrossega un fitxer MP3, M4A, FLAC, WAV o MP4 damunt d'aquesta finestra.</p>
        <div>
          <button class="btn btn-primary" id="emptyGoGenBtn">${Icons.search(15)}<span>Cercar i afegir</span></button>
        </div>
      </div>`;
    $("emptyGoGenBtn")?.addEventListener("click", () => setView("generate"));
    return;
  }

  const st = statusMeta(song);
  statusGroup.innerHTML = `<span class="stage-badge"><span class="status-dot ${st.dot}"></span>${escapeHtml(st.label)}</span>`;

  document.querySelectorAll(".preset-btn").forEach((b) => {
    b.disabled = !song.has_instrumental;
  });

  let noticeHtml = "";
  if (song.status === "pending_audio") {
    noticeHtml = `
      <div class="stage-notice">
        <h2>Vincula el fitxer local per treure la veu</h2>
        <p>Ja tenim la portada${song.lyrics_synced ? " i la lletra sincronitzada" : ""} de <strong>${escapeHtml(song.title)}</strong>. Selecciona o arrossega el teu fitxer MP3, M4A, FLAC, WAV o MP4.</p>
        <button type="button" class="inline-drop-btn" id="stageAttachBtn">
          ${Icons.upload(18)}<span>Seleccionar o arrossegar fitxer</span>
        </button>
      </div>`;
  } else if (song.status === "queued" || song.status === "processing") {
    syncSepClock(song);
    noticeHtml = buildProgressCardHtml(song);
  } else if (song.status === "error") {
    stopSepClock();
    noticeHtml = `
      <div class="stage-notice">
        <h2>No s'ha pogut separar aquesta cançó</h2>
        <p>${escapeHtml(song.error || "Error desconegut.")}</p>
        <button class="btn btn-primary" id="stageRetryBtn">${Icons.refresh(15)}<span>Tornar-ho a provar</span></button>
      </div>`;
  } else if (!song.has_instrumental && song.has_original) {
    noticeHtml = `
      <div class="stage-notice">
        <h2>Llest per separar les veus</h2>
        <p>Prem el botó per generar la versió instrumental i activar el mesclador de veu.</p>
        <button class="btn btn-primary" id="stageStartSepBtn">${Icons.music(15)}<span>Separar veu ara</span></button>
      </div>`;
  }

  let lyricsHtml = "";
  if (state.parsedLyrics.length > 0) {
    lyricsHtml = `<div class="lyrics-lines" id="lyricsLines">
      ${state.parsedLyrics
        .map(
          (line, idx) => `
          <div class="lyric-line" data-line-index="${idx}" data-time="${line.time}">
            <span>${escapeHtml(line.text)}</span>
            <div class="lyric-progress"><div class="lyric-progress-fill"></div></div>
          </div>`
        )
        .join("")}
    </div>`;
  } else if (song.lyrics_plain && song.lyrics_plain.trim()) {
    lyricsHtml = `<div class="lyric-plain-block">${escapeHtml(song.lyrics_plain)}</div>
      <div style="max-width:720px;margin:24px auto 0;">
        <button class="btn stage-btn" id="openSyncFromStageBtn">${Icons.clock(15)}<span>Sincronitzar lletra al vol</span></button>
      </div>`;
  } else {
    lyricsHtml = `<div style="max-width:620px;margin:28px auto 0;color:rgba(255,255,255,0.88);">
      <p style="font-size:1.1rem;font-weight:600;margin:0 0 14px;">Encara no hi ha lletra per a aquesta cançó.</p>
      <div style="display:flex;gap:10px;flex-wrap:wrap;">
        <button class="btn stage-btn" id="emptyFetchLyricsBtn">${Icons.refresh(15)}<span>Buscar lletra</span></button>
        <button class="btn stage-btn" id="emptyEditLyricsBtn">${Icons.edit(15)}<span>Enganxar lletra</span></button>
      </div>
    </div>`;
  }

  container.innerHTML = noticeHtml + lyricsHtml;

  const attachBtn = $("stageAttachBtn");
  if (attachBtn) {
    attachBtn.addEventListener("click", () => openAttachDialog(song.id));
    attachBtn.addEventListener("dragover", (e) => {
      e.preventDefault();
      attachBtn.classList.add("dragover");
    });
    attachBtn.addEventListener("dragleave", () => attachBtn.classList.remove("dragover"));
    attachBtn.addEventListener("drop", (e) => {
      e.preventDefault();
      e.stopPropagation();
      attachBtn.classList.remove("dragover");
      const file = e.dataTransfer?.files?.[0];
      if (file) attachAudioToSong(song.id, file);
    });
  }

  $("stageRetryBtn")?.addEventListener("click", () => triggerSeparate(song.id));
  $("stageStartSepBtn")?.addEventListener("click", () => triggerSeparate(song.id));
  $("sepCancelBtn")?.addEventListener("click", () => handleCancelSeparation(song.id));
  $("openSyncFromStageBtn")?.addEventListener("click", () => openDrawer("sync"));
  $("emptyFetchLyricsBtn")?.addEventListener("click", () => fetchLyricsForSong(song.id));
  $("emptyEditLyricsBtn")?.addEventListener("click", () => openDrawer("edit"));

  container.querySelectorAll(".lyric-line").forEach((el) => {
    el.addEventListener("click", () => {
      const t = parseFloat(el.dataset.time);
      if (Number.isFinite(t) && engine.duration > 0) {
        engine.seek(t);
        if (!engine.isPlaying) {
          engine.play();
          renderDock();
        }
      }
    });
  });
}

/* ---------- Dock & Mixer ---------- */
function renderDock() {
  const song = getSelectedSong();
  const hasAudio = Boolean(song && (song.has_instrumental || song.has_original));

  $("dockTitle").textContent = song ? song.title : "Cap cançó seleccionada";
  $("dockArtist").textContent = state.audioLoading
    ? "Carregant àudio…"
    : song
      ? song.artist || song.album || ""
      : "Tria una pista a la biblioteca";

  $("dockCover").innerHTML = song?.cover_url ? `<img src="${escapeHtml(song.cover_url)}" alt="" />` : Icons.music(18);
  $("playPauseBtn").disabled = !hasAudio || state.audioLoading;
  $("rewindBtn").disabled = !hasAudio || state.audioLoading;
  $("forwardBtn").disabled = !hasAudio || state.audioLoading;
  $("seekSlider").disabled = !hasAudio || state.audioLoading;
  $("playPauseBtn").innerHTML = engine.isPlaying ? Icons.pause(18) : Icons.play(18);

  const dualReady = Boolean(song && song.has_instrumental && song.has_vocals);
  $("vocalSlider").disabled = !dualReady;
  $("vocalMuteBtn").disabled = !dualReady;
  $("pitchDownBtn").disabled = !hasAudio || state.audioLoading;
  $("pitchUpBtn").disabled = !hasAudio || state.audioLoading;

  const pct = Math.round(engine.vocalVolume * 100);
  $("vocalSlider").value = String(pct);
  $("vocalPctLabel").textContent = dualReady ? `${pct}%` : "—";
  $("vocalMuteBtn").classList.toggle("muted", dualReady && pct === 0);
  $("vocalMuteBtn").innerHTML = dualReady && pct === 0 ? Icons.micOff(16) : Icons.mic(16);
}

function updateVocalPresetButtons() {
  const v = engine.vocalVolume;
  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.classList.toggle("active", Math.abs(v - parseFloat(btn.dataset.vocal)) < 0.03);
  });
}

function updatePitchUI() {
  const s = state.semitones;
  $("pitchVal").textContent = `${s > 0 ? "+" : ""}${s} st`;
}

/* ---------- Animation Loop ---------- */
function tick() {
  if (engine.isPlaying && !state.isSeeking) {
    const t = engine.getCurrentTime();
    $("currentTimeLabel").textContent = formatTimecode(t);
    $("seekSlider").value = String(t);
    syncLyricHighlight(t);
  }
  requestAnimationFrame(tick);
}

function syncLyricHighlight(currentTime) {
  if (state.parsedLyrics.length === 0) return;
  const { index, progress } = findActiveLine(state.parsedLyrics, currentTime);
  const lineEls = $("lyricsLines")?.children;
  if (!lineEls) return;

  if (index !== state.lastActiveLine) {
    for (let i = 0; i < lineEls.length; i++) {
      const el = lineEls[i];
      el.classList.toggle("active", i === index);
      el.classList.toggle("past", index !== -1 && i < index);
      el.classList.toggle("next", index !== -1 && i === index + 1);
      if (i !== index) {
        const fill = el.querySelector(".lyric-progress-fill");
        if (fill) fill.style.width = i < index ? "100%" : "0%";
      }
    }
    state.lastActiveLine = index;
    if (index >= 0 && lineEls[index]) {
      lineEls[index].scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }
  if (index >= 0 && lineEls[index]) {
    const fill = lineEls[index].querySelector(".lyric-progress-fill");
    if (fill) fill.style.width = `${(progress * 100).toFixed(1)}%`;
  }
}

/* ---------- Native macOS Dialogs + Browser Fallbacks ---------- */
async function openPickFilesDialog() {
  if (hasNativeBridge()) {
    try {
      const paths = await window.pywebview.api.pick_files();
      if (paths && paths.length > 0) {
        showToast(`Important ${paths.length} ${paths.length === 1 ? "fitxer" : "fitxers"}…`);
        const res = await api.importPaths(paths, state.selectedModel, true);
        handleImportedSongs(res.songs || []);
      }
    } catch (err) {
      showToast(err.message || "Error obrint els fitxers.", "error");
    }
    return;
  }
  $("fileInput").click();
}

async function openPickFolderDialog() {
  if (hasNativeBridge()) {
    try {
      const paths = await window.pywebview.api.pick_folder();
      if (paths && paths.length > 0) {
        showToast(`Important ${paths.length} cançons de la carpeta…`);
        const res = await api.importPaths(paths, state.selectedModel, true);
        handleImportedSongs(res.songs || []);
      } else if (paths && paths.length === 0) {
        showToast("No s'han trobat fitxers d'àudio o vídeo a la carpeta.");
      }
    } catch (err) {
      showToast(err.message || "Error llegint la carpeta.", "error");
    }
    return;
  }
  $("folderInput").click();
}

async function openAttachDialog(songId) {
  if (hasNativeBridge()) {
    try {
      const paths = await window.pywebview.api.pick_files();
      if (paths && paths.length > 0) {
        showToast("Vinculant fitxer i separant la veu…");
        const res = await api.attachPath(songId, paths[0], state.selectedModel, true);
        if (res.song) {
          upsertLocalSong(res.song);
          renderSongList();
          if (state.selectedSongId === songId) {
            renderStage();
            renderDock();
          }
          showToast("Fitxer vinculat! Separant en local…", "success");
        }
      }
    } catch (err) {
      showToast(err.message || "Error vinculant el fitxer.", "error");
    }
    return;
  }
  state.pendingAttachSongId = songId;
  $("attachFileInput").click();
}

async function handleExport() {
  const song = getSelectedSong();
  if (!song || !song.has_instrumental) return;
  if (hasNativeBridge()) {
    try {
      const res = await window.pywebview.api.export_mp3(
        song.id,
        song.title,
        engine.vocalVolume,
        engine.instVolume,
        state.semitones
      );
      if (res && res.saved) {
        showToast(`Exportat a: ${res.filename}`, "success");
      }
    } catch (err) {
      showToast(err.message || "Error en exportar.", "error");
    }
    return;
  }
  window.location.href = api.exportUrl(song.id, engine.vocalVolume, engine.instVolume, state.semitones);
  showToast("Preparant descàrrega MP3…", "success");
}

async function handleImportedSongs(added) {
  for (const s of added) upsertLocalSong(s);
  if (added.length > 0) {
    await selectSong(added[0].id, true);
    showToast(`${added.length} ${added.length === 1 ? "cançó afegida" : "cançons afegides"} a la cua.`, "success");
  }
  renderSongList();
}

async function handleUploadFiles(fileList) {
  const files = Array.from(fileList || []).filter((f) =>
    /\.(mp3|wav|flac|m4a|ogg|opus|aac|webm|mp4|mov|mkv)$/i.test(f.name)
  );
  if (files.length === 0) {
    showToast("Cap fitxer d'àudio o vídeo compatible.", "error");
    return;
  }
  showToast(`Pujant ${files.length} ${files.length === 1 ? "fitxer" : "fitxers"}…`);
  try {
    const res = await api.uploadFiles(files, state.selectedModel, true);
    await handleImportedSongs(res.songs || []);
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function attachAudioToSong(songId, file) {
  showToast(`Vinculant "${file.name}"…`);
  try {
    const res = await api.attachAudio(songId, file, state.selectedModel, true);
    if (res.song) {
      upsertLocalSong(res.song);
      renderSongList();
      if (state.selectedSongId === songId) {
        renderStage();
        renderDock();
      }
      showToast("Fitxer vinculat! Separant la veu en local…", "success");
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function triggerSeparate(songId) {
  try {
    const res = await api.separateSong(songId, state.selectedModel);
    if (res.song) {
      upsertLocalSong(res.song);
      renderSongList();
      renderStage();
      showToast("Enviada a la cua de separació.");
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function fetchLyricsForSong(songId) {
  showToast("Cercant lletra sincronitzada…");
  try {
    const res = await api.fetchLyrics(songId);
    if (res.song) upsertLocalSong(res.song);
    if (res.found) {
      if (state.selectedSongId === songId) {
        state.parsedLyrics = parseLrc(res.song.lyrics_synced || "");
        state.lastActiveLine = -1;
        $("lrcTextarea").value = res.song.lyrics_synced || res.song.lyrics_plain || "";
        prepareSyncEntriesFromSong(res.song);
        renderStage();
      }
      showToast(res.song.lyrics_synced ? "Lletra sincronitzada trobada!" : "Lletra trobada (sense temps).", "success");
    } else {
      showToast("No s'ha trobat cap lletra.");
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

function upsertLocalSong(song) {
  const idx = state.songs.findIndex((s) => s.id === song.id);
  if (idx >= 0) state.songs[idx] = song;
  else state.songs.unshift(song);
  state.songs.sort((a, b) => (a.is_demo ? 1 : 0) - (b.is_demo ? 1 : 0) || (b.created_at || 0) - (a.created_at || 0));
}

/* ---------- Drawer & Sync ---------- */
function openDrawer(tab = "edit") {
  state.drawerOpen = true;
  $("lyricDrawer").hidden = false;
  $("stageBody").classList.add("with-drawer");
  $("toggleDrawerBtn").classList.add("active");
  setDrawerTab(tab);
}

function closeDrawer() {
  state.drawerOpen = false;
  state.isSyncingMode = false;
  $("lyricDrawer").hidden = true;
  $("stageBody").classList.remove("with-drawer");
  $("toggleDrawerBtn").classList.remove("active");
}

function setDrawerTab(tab) {
  state.drawerTab = tab;
  state.isSyncingMode = tab === "sync";
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $("drawerEditTab").hidden = tab !== "edit";
  $("drawerSyncTab").hidden = tab !== "sync";
  if (tab === "sync") renderSyncList();
}

function prepareSyncEntriesFromSong(song) {
  const plainLines = (song.lyrics_plain || "").split("\n").map((l) => l.trim()).filter(Boolean);
  if (plainLines.length > 0) state.syncEntries = plainLines.map((text) => ({ text, time: null }));
  else if (state.parsedLyrics.length > 0) state.syncEntries = state.parsedLyrics.map((e) => ({ text: e.text, time: e.time }));
  else state.syncEntries = [];
  state.syncCursor = 0;
}

function renderSyncList() {
  const wrap = $("syncList");
  if (!state.syncEntries.length) {
    wrap.innerHTML = `<p style="color:var(--text-muted);font-size:13px;">Primer enganxa o cerca una lletra a l'Editor LRC.</p>`;
    return;
  }
  wrap.innerHTML = state.syncEntries
    .map(
      (item, i) => `
      <div class="sync-item ${i === state.syncCursor ? "current" : item.time !== null ? "done" : ""}">
        <span class="sync-time">${item.time !== null ? formatLrcTimestamp(item.time) : "--:--.--"}</span>
        <span>${escapeHtml(item.text)}</span>
      </div>`
    )
    .join("");
}

function tapSyncLine() {
  if (!state.syncEntries.length || state.syncCursor >= state.syncEntries.length) return;
  state.syncEntries[state.syncCursor].time = engine.getCurrentTime();
  state.syncCursor++;
  renderSyncList();
  $("syncList").querySelector(".sync-item.current")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function toggleFullscreen() {
  state.fullscreen = !state.fullscreen;
  $("appShell").classList.toggle("fullscreen-mode", state.fullscreen);
  $("fullscreenBtn").innerHTML = state.fullscreen
    ? `${Icons.minimize(15)}<span>Sortir</span>`
    : `${Icons.expand(15)}<span>TV</span>`;
  if (state.fullscreen) document.documentElement.requestFullscreen?.().catch(() => {});
  else if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
}

/* ---------- Events ---------- */
function wireEvents() {
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.dataset.view));
  });

  const openMobile = () => {
    $("sidebar").classList.add("open");
    $("drawerBackdrop").classList.add("open");
  };
  const closeMobile = () => {
    $("sidebar").classList.remove("open");
    $("drawerBackdrop").classList.remove("open");
  };
  $("mobileMenuBtnStage").addEventListener("click", openMobile);
  $("mobileMenuBtnGen").addEventListener("click", openMobile);
  $("mobileMenuBtnYtdlp").addEventListener("click", openMobile);
  $("railCloseBtn").addEventListener("click", closeMobile);
  $("drawerBackdrop").addEventListener("click", closeMobile);

  $("librarySearch").addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    renderSongList();
  });

  $("toggleDrawerBtn").addEventListener("click", () => (state.drawerOpen ? closeDrawer() : openDrawer("edit")));
  $("closeDrawerBtn").addEventListener("click", closeDrawer);
  $("fullscreenBtn").addEventListener("click", toggleFullscreen);
  $("exportBtn").addEventListener("click", handleExport);
  $("fetchLyricsBtn").addEventListener("click", () => {
    const song = getSelectedSong();
    if (song) fetchLyricsForSong(song.id);
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => setDrawerTab(btn.dataset.tab));
  });
  $("drawerFetchBtn").addEventListener("click", () => {
    const song = getSelectedSong();
    if (song) fetchLyricsForSong(song.id);
  });
  $("saveLyricsBtn").addEventListener("click", async () => {
    const song = getSelectedSong();
    if (!song) return;
    const text = $("lrcTextarea").value;
    const hasLrc = /\[\d{1,3}:\d{2}/.test(text);
    const synced = hasLrc ? text : "";
    const plain = hasLrc ? text.replace(/\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]/g, "").trim() : text;
    try {
      const res = await api.saveLyrics(song.id, synced, plain);
      upsertLocalSong(res.song);
      state.parsedLyrics = parseLrc(synced);
      state.lastActiveLine = -1;
      prepareSyncEntriesFromSong(res.song);
      renderStage();
      showToast("Lletra desada.", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("tapSyncBtn").addEventListener("click", tapSyncLine);
  $("resetSyncBtn").addEventListener("click", () => {
    const song = getSelectedSong();
    if (song) {
      prepareSyncEntriesFromSong(song);
      renderSyncList();
    }
  });
  $("saveSyncedBtn").addEventListener("click", async () => {
    const song = getSelectedSong();
    if (!song) return;
    const lrc = serializeLrc(state.syncEntries);
    if (!lrc) return;
    try {
      const res = await api.saveLyrics(song.id, lrc, state.syncEntries.map((e) => e.text).join("\n"));
      upsertLocalSong(res.song);
      state.parsedLyrics = parseLrc(lrc);
      $("lrcTextarea").value = lrc;
      state.lastActiveLine = -1;
      renderStage();
      setDrawerTab("edit");
      showToast("Sincronització desada!", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      engine.setVocalVolume(parseFloat(btn.dataset.vocal));
      updateVocalPresetButtons();
      renderDock();
    });
  });

  $("playPauseBtn").addEventListener("click", () => {
    stopPreview();
    if (engine.isPlaying) engine.pause();
    else engine.play();
    renderDock();
  });
function seekBy(delta) {
  if (engine.duration <= 0) return;
  engine.seek(engine.getCurrentTime() + delta);
  const t = engine.getCurrentTime();
  $("currentTimeLabel").textContent = formatTimecode(t);
  $("seekSlider").value = String(t);
  syncLyricHighlight(t);
}

  $("rewindBtn").addEventListener("click", () => seekBy(-5));
  $("forwardBtn").addEventListener("click", () => seekBy(5));

  const seek = $("seekSlider");
  const endSeek = () => { state.isSeeking = false; };
  seek.addEventListener("pointerdown", () => { state.isSeeking = true; });
  seek.addEventListener("pointerup", endSeek);
  seek.addEventListener("pointercancel", endSeek);
  seek.addEventListener("input", () => { $("currentTimeLabel").textContent = formatTimecode(parseFloat(seek.value)); });
  seek.addEventListener("change", () => {
    const t = parseFloat(seek.value);
    engine.seek(t);
    state.isSeeking = false;
    syncLyricHighlight(t);
  });

  document.addEventListener("fullscreenchange", () => {
    const isFull = Boolean(document.fullscreenElement);
    if (!isFull && state.fullscreen) {
      state.fullscreen = false;
      $("appShell").classList.remove("fullscreen-mode");
      $("fullscreenBtn").innerHTML = `${Icons.expand(15)}<span>TV</span>`;
    }
  });

  $("vocalSlider").addEventListener("input", (e) => {
    engine.setVocalVolume(parseInt(e.target.value, 10) / 100);
    updateVocalPresetButtons();
    renderDock();
  });
  $("vocalMuteBtn").addEventListener("click", () => {
    engine.toggleVocalMute();
    updateVocalPresetButtons();
    renderDock();
  });

  const changePitch = async (delta) => {
    const next = Math.max(-6, Math.min(6, state.semitones + delta));
    if (next === state.semitones) return;
    state.semitones = next;
    updatePitchUI();
    showToast(`To: ${next > 0 ? "+" : ""}${next} semitons…`);
    await loadSelectedSongAudio(true);
  };
  $("pitchDownBtn").addEventListener("click", () => changePitch(-1));
  $("pitchUpBtn").addEventListener("click", () => changePitch(1));
  $("speedSelect").addEventListener("change", (e) => engine.setPlaybackRate(parseFloat(e.target.value)));

  engine.onEnded(() => {
    renderDock();
    $("currentTimeLabel").textContent = "0:00";
    $("seekSlider").value = "0";
    state.lastActiveLine = -1;
    syncLyricHighlight(0);
  });

  $("universalSearchForm").addEventListener("submit", handleUniversalSearch);

  // Standalone yt-dlp utility handlers
  $("ytdlpProbeForm").addEventListener("submit", handleYtdlpProbe);
  $("ytdlpIsSong").addEventListener("change", () => {
    $("ytdlpMetaFields").hidden = !$("ytdlpIsSong").checked;
  });
  $("ytdlpFormatPills").querySelectorAll(".model-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.ytdlpFormat = btn.dataset.fmt;
      $("ytdlpFormatPills").querySelectorAll(".model-pill").forEach((b) => {
        b.classList.toggle("selected", b.dataset.fmt === state.ytdlpFormat);
      });
    });
  });
  $("ytdlpPickFolderBtn").addEventListener("click", async () => {
    if (hasNativeBridge() && window.pywebview.api.pick_output_folder) {
      const folder = await window.pywebview.api.pick_output_folder();
      if (folder) $("ytdlpOutputDir").value = folder;
    } else {
      $("ytdlpOutputDir").focus();
      showToast("Escriu la ruta de la carpeta (o fes servir Karaoke Studio.app per al selector natiu).");
    }
  });
  $("ytdlpDownloadBtn").addEventListener("click", handleYtdlpDownload);
  $("ytdlpManageBtn").addEventListener("click", handleYtdlpInstallOrUpdate);
  $("ytdlpBannerInstallBtn").addEventListener("click", handleYtdlpInstallOrUpdate);
  $("appUpdateBtn").addEventListener("click", handleAppUpdateClick);

  // File pickers & dropzone
  const dz = $("mainDropzone");
  $("pickFilesBtn").addEventListener("click", (e) => { e.stopPropagation(); openPickFilesDialog(); });
  $("pickFolderBtn").addEventListener("click", (e) => { e.stopPropagation(); openPickFolderDialog(); });
  dz.addEventListener("click", openPickFilesDialog);
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    e.stopPropagation();
    dz.classList.remove("dragover");
    handleUploadFiles(e.dataTransfer?.files);
  });
  $("fileInput").addEventListener("change", (e) => { handleUploadFiles(e.target.files); e.target.value = ""; });
  $("folderInput").addEventListener("change", (e) => { handleUploadFiles(e.target.files); e.target.value = ""; });

  $("attachFileInput").addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (file && state.pendingAttachSongId) attachAudioToSong(state.pendingAttachSongId, file);
    state.pendingAttachSongId = null;
    e.target.value = "";
  });

  // Global window drag-and-drop overlay
  const overlay = $("globalDropOverlay");
  window.addEventListener("dragenter", (e) => {
    if (!e.dataTransfer?.types?.includes("Files")) return;
    state.dragDepth++;
    overlay.hidden = false;
  });
  window.addEventListener("dragover", (e) => {
    if (!e.dataTransfer?.types?.includes("Files")) return;
    e.preventDefault();
  });
  window.addEventListener("dragleave", () => {
    state.dragDepth = Math.max(0, state.dragDepth - 1);
    if (state.dragDepth === 0) overlay.hidden = true;
  });
  window.addEventListener("drop", (e) => {
    e.preventDefault();
    state.dragDepth = 0;
    overlay.hidden = true;
    const files = e.dataTransfer?.files;
    if (!files || files.length === 0) return;
    const selected = getSelectedSong();
    if (state.activeView === "stage" && selected && selected.status === "pending_audio" && files.length === 1) {
      attachAudioToSong(selected.id, files[0]);
    } else {
      handleUploadFiles(files);
    }
  });

  window.addEventListener("keydown", (e) => {
    const tag = document.activeElement?.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (e.code === "Space") {
      e.preventDefault();
      if (state.isSyncingMode && state.drawerOpen && engine.isPlaying) { tapSyncLine(); return; }
      if (engine.duration > 0) {
        if (engine.isPlaying) engine.pause();
        else engine.play();
        renderDock();
      }
    } else if (e.key.toLowerCase() === "v" && !$("vocalMuteBtn").disabled) {
      engine.toggleVocalMute();
      updateVocalPresetButtons();
      renderDock();
    } else if (e.key.toLowerCase() === "f" && state.activeView === "stage") {
      toggleFullscreen();
    } else if (e.key === "ArrowLeft" && engine.duration > 0) {
      seekBy(-5);
    } else if (e.key === "ArrowRight" && engine.duration > 0) {
      seekBy(5);
    }
  });
}

/* ---------- Standalone yt-dlp Utility ---------- */
async function refreshYtdlpStatusAndJobs() {
  try {
    const [st, jobsData] = await Promise.all([api.ytdlpStatus(), api.ytdlpJobs()]);
    state.ytdlpAvailable = Boolean(st.available);
    const badge = $("ytdlpVersionBadge");
    const manageBtn = $("ytdlpManageBtn");
    const missingBanner = $("ytdlpMissingBanner");
    const probeBtn = $("ytdlpProbeBtn");

    if (st.available) {
      badge.textContent = `yt-dlp ${st.version || "llest"}`;
      manageBtn.textContent = "Actualitzar yt-dlp";
      missingBanner.hidden = true;
      probeBtn.disabled = false;
    } else {
      badge.textContent = "No instal·lat";
      manageBtn.textContent = "Instal·lar yt-dlp";
      missingBanner.hidden = false;
      probeBtn.disabled = true;
    }
    if (!$("ytdlpOutputDir").value && st.default_dir) {
      $("ytdlpOutputDir").value = st.default_dir;
    }
    state.ytdlpJobs = jobsData.jobs || [];
    renderYtdlpJobs();
    scheduleYtdlpPolling();

    // Non-blocking PyPI check for newer yt-dlp version
    if (st.available) {
      api.ytdlpCheckUpdate().then((u) => {
        if (u.update_available && u.latest_version) {
          manageBtn.textContent = `Actualitzar (${u.latest_version})`;
          manageBtn.classList.add("btn-primary");
          manageBtn.classList.remove("btn-secondary");
        }
      }).catch(() => {});
    }
  } catch (err) {
    $("ytdlpVersionBadge").textContent = "Error";
    showToast(err.message, "error");
  }
}

async function handleYtdlpInstallOrUpdate() {
  const manageBtn = $("ytdlpManageBtn");
  const bannerBtn = $("ytdlpBannerInstallBtn");
  manageBtn.disabled = true;
  bannerBtn.disabled = true;
  const actionLabel = state.ytdlpAvailable ? "Actualitzant yt-dlp…" : "Instal·lant yt-dlp…";
  manageBtn.textContent = actionLabel;
  showToast(actionLabel);
  try {
    const res = await api.ytdlpInstallOrUpdate();
    showToast(res.message || "yt-dlp llest!", "success");
    manageBtn.classList.remove("btn-primary");
    manageBtn.classList.add("btn-secondary");
    await refreshYtdlpStatusAndJobs();
  } catch (err) {
    showToast(err.message, "error");
    manageBtn.textContent = state.ytdlpAvailable ? "Actualitzar yt-dlp" : "Instal·lar yt-dlp";
  } finally {
    manageBtn.disabled = false;
    bannerBtn.disabled = false;
  }
}

/* ---------- App Self-Updater (GitHub) ---------- */
async function handleAppUpdateClick() {
  const btn = $("appUpdateBtn");
  if (state.appUpdateState === "restart") {
    if (hasNativeBridge() && window.pywebview.api.restart_app) {
      await window.pywebview.api.restart_app();
    } else {
      window.location.reload();
    }
    return;
  }
  if (state.appUpdateState === "available") {
    btn.disabled = true;
    btn.textContent = "Actualitzant…";
    try {
      const res = await api.appUpdateApply();
      $("appVersionText").textContent = `v${res.current_version}`;
      state.appUpdateState = "restart";
      btn.textContent = "Reiniciar";
      btn.classList.add("has-update");
      showToast("Actualitzat! Prem Reiniciar per aplicar els canvis.", "success");
    } catch (err) {
      showToast(err.message, "error");
      btn.textContent = "Actualitzar";
      state.appUpdateState = "idle";
    } finally {
      btn.disabled = false;
    }
    return;
  }

  btn.disabled = true;
  btn.textContent = "Comprovant…";
  try {
    const info = await api.appUpdateCheck();
    if (info.update_available) {
      state.appUpdateState = "available";
      btn.textContent = "Instal·lar";
      btn.classList.add("has-update");
      showToast(`Nova versió disponible (${info.latest_version || info.remote_short_sha})!`, "success");
    } else {
      btn.textContent = "Al dia";
      showToast("Tens l'última versió de Karaoke Studio.", "success");
      setTimeout(() => {
        if (state.appUpdateState === "idle") btn.textContent = "Actualitzar";
      }, 3000);
    }
  } catch (err) {
    btn.textContent = "Actualitzar";
    showToast(`No s'ha pogut comprovar: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
}

async function probeAndDisplayYtdlpUrl(url) {
  const btn = $("ytdlpProbeBtn");
  btn.disabled = true;
  $("ytdlpProbeCard").hidden = true;
  showToast("Analitzant l'enllaç amb yt-dlp…");
  try {
    const data = await api.ytdlpProbe(url);
    state.ytdlpProbed = data;
    const { info, suggested } = data;
    const cover = suggested.cover_url || info.thumbnail;
    $("ytdlpThumb").innerHTML = cover
      ? `<img src="${escapeHtml(cover)}" alt="" />`
      : Icons.music(22);
    $("ytdlpRawTitle").textContent = info.title || suggested.title || "Sense títol";
    const dur = info.duration ? ` · ${formatTimecode(info.duration)}` : "";
    $("ytdlpRawSub").textContent = `${info.uploader || info.extractor || ""}${dur}`;

    const isSong = Boolean(suggested.is_song);
    $("ytdlpIsSong").checked = isSong;
    $("ytdlpDetectLabel").textContent = isSong
      ? (suggested.matched_itunes ? "Cançó detectada (metadades i portada d'àlbum trobades)" : "Cançó detectada (revisa les metadades)")
      : "Etiquetar com a cançó";
    $("ytdlpMetaFields").hidden = !isSong;
    $("ytdlpMetaTitle").value = suggested.title || info.title || "";
    $("ytdlpMetaArtist").value = suggested.artist || "";
    $("ytdlpMetaAlbum").value = suggested.album || "";
    $("ytdlpMetaYear").value = suggested.year || "";
    $("ytdlpProbeCard").hidden = false;
    $("ytdlpProbeCard").scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
}

async function handleYtdlpProbe(e) {
  e.preventDefault();
  const input = $("ytdlpUrlInput").value.trim();
  if (!input) return;

  const resultsWrap = $("ytdlpSearchResults");
  if (/^https?:\/\//i.test(input)) {
    resultsWrap.innerHTML = "";
    await probeAndDisplayYtdlpUrl(input);
    return;
  }

  // Text query -> search YouTube via yt-dlp
  const btn = $("ytdlpProbeBtn");
  btn.disabled = true;
  $("ytdlpProbeCard").hidden = true;
  resultsWrap.innerHTML = `<p style="color:var(--text-secondary);margin:4px 0 0;">Cercant a YouTube…</p>`;
  try {
    const data = await api.ytdlpSearch(input, 8);
    const items = data.results || [];
    if (items.length === 0) {
      resultsWrap.innerHTML = `<p style="color:var(--text-muted);margin:4px 0 0;">Cap resultat a YouTube per a "${escapeHtml(input)}".</p>`;
      return;
    }
    resultsWrap.innerHTML = `<div class="search-results-list">
      ${items
        .map(
          (r, idx) => `
        <div class="result-row" style="grid-template-columns:68px minmax(0,1fr) auto auto;">
          <div class="result-cover" style="width:68px;height:44px;">${r.thumbnail ? `<img src="${escapeHtml(r.thumbnail)}" alt="" />` : Icons.music(18)}</div>
          <div class="result-info">
            <div class="result-title">${escapeHtml(r.title)}</div>
            <div class="result-sub">${escapeHtml(r.channel || "YouTube")}</div>
          </div>
          <div class="result-dur">${r.duration ? formatTimecode(r.duration) : ""}</div>
          <button type="button" class="btn btn-secondary" data-yt-pick="${idx}">Seleccionar</button>
        </div>`
        )
        .join("")}
    </div>`;

    resultsWrap.querySelectorAll("[data-yt-pick]").forEach((pickBtn) => {
      pickBtn.addEventListener("click", async () => {
        const chosen = items[parseInt(pickBtn.dataset.ytPick, 10)];
        if (!chosen?.url) return;
        $("ytdlpUrlInput").value = chosen.url;
        resultsWrap.innerHTML = "";
        await probeAndDisplayYtdlpUrl(chosen.url);
      });
    });
  } catch (err) {
    resultsWrap.innerHTML = `<p style="color:var(--status-error);margin:4px 0 0;">${escapeHtml(err.message)}</p>`;
  } finally {
    btn.disabled = false;
  }
}

async function handleYtdlpDownload() {
  const probed = state.ytdlpProbed;
  if (!probed) return;
  const isSong = $("ytdlpIsSong").checked;
  const btn = $("ytdlpDownloadBtn");
  btn.disabled = true;
  try {
    const res = await api.ytdlpDownload({
      url: probed.info.url || $("ytdlpUrlInput").value.trim(),
      format: state.ytdlpFormat,
      output_dir: $("ytdlpOutputDir").value.trim() || null,
      is_song: isSong,
      title: $("ytdlpMetaTitle").value.trim(),
      artist: $("ytdlpMetaArtist").value.trim(),
      album: $("ytdlpMetaAlbum").value.trim(),
      year: $("ytdlpMetaYear").value.trim(),
      cover_url: probed.suggested.cover_url || probed.info.thumbnail || null,
    });
    if (res.job) {
      state.ytdlpJobs.unshift(res.job);
      renderYtdlpJobs();
      scheduleYtdlpPolling();
      showToast("Descàrrega iniciada!", "success");
    }
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
}

function renderYtdlpJobs() {
  const wrap = $("ytdlpJobsList");
  if (!state.ytdlpJobs.length) {
    wrap.innerHTML = `<p style="margin:0;color:var(--text-muted);font-size:13px;">Encara no hi ha cap descàrrega en aquesta sessió.</p>`;
    return;
  }
  wrap.innerHTML = state.ytdlpJobs
    .map((j) => {
      const done = j.status === "done";
      const err = j.status === "error";
      const metaLabel = j.is_song ? [j.artist, j.album, j.year].filter(Boolean).join(" · ") : "";
      const tagBadge = j.tagged ? `<span class="job-tag">Metadades escrites</span>` : "";
      return `
        <div class="job-row">
          <div class="job-meta">
            <div class="job-title">${escapeHtml(j.filename || j.title)}</div>
            <div class="job-sub">
              <span class="mono">${escapeHtml((j.format || "").toUpperCase())}</span>
              <span>${escapeHtml(err ? (j.error || "Error") : j.stage)}</span>
              ${metaLabel ? `<span>· ${escapeHtml(metaLabel)}</span>` : ""}
              ${tagBadge}
            </div>
            <div class="job-bar"><div class="job-bar-fill ${done ? "done" : ""}" style="width:${j.progress || 0}%"></div></div>
          </div>
          ${done ? `<button type="button" class="btn btn-secondary" data-reveal-id="${escapeHtml(j.id)}">${Icons.folder(14)}<span>Finder</span></button>` : ""}
        </div>`;
    })
    .join("");

  wrap.querySelectorAll("[data-reveal-id]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api.ytdlpReveal(btn.dataset.revealId);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
}

function scheduleYtdlpPolling() {
  if (state.ytdlpPollTimer) {
    clearTimeout(state.ytdlpPollTimer);
    state.ytdlpPollTimer = null;
  }
  const hasActive = state.ytdlpJobs.some((j) => j.status === "queued" || j.status === "downloading");
  if (!hasActive) return;

  state.ytdlpPollTimer = setTimeout(async () => {
    try {
      const prevById = new Map(state.ytdlpJobs.map((j) => [j.id, j.status]));
      const data = await api.ytdlpJobs();
      state.ytdlpJobs = data.jobs || [];
      for (const j of state.ytdlpJobs) {
        const prev = prevById.get(j.id);
        if (prev && prev !== "done" && j.status === "done") {
          showToast(`Descarregat: ${j.filename || j.title}`, "success");
        } else if (prev && prev !== "error" && j.status === "error") {
          showToast(`Error: ${j.error || "No s'ha pogut descarregar."}`, "error");
        }
      }
      renderYtdlpJobs();
      scheduleYtdlpPolling();
    } catch {
      // retry next tick silently
      scheduleYtdlpPolling();
    }
  }, 1000);
}

/* ---------- SSE Updates ---------- */
function subscribeLiveUpdates() {
  api.subscribeEvents(
    async (ev) => {
      if (ev.type === "song_updated" || ev.type === "song_created") {
        const s = ev.song;
        if (!s) return;
        const prev = state.songs.find((x) => x.id === s.id);
        const justBecameReady = prev?.status !== "ready" && s.status === "ready";
        const statusChanged = prev?.status !== s.status;
        const isActiveJob = s.status === "queued" || s.status === "processing";
        upsertLocalSong(s);

        if (!statusChanged && isActiveJob && updateSongRowProgress(s)) {
          // Updated sidebar row progress bar in place without full re-render
        } else {
          renderSongList();
        }

        if (s.id === state.selectedSongId) {
          const lyricsChanged = Boolean(s.lyrics_synced && s.lyrics_synced !== prev?.lyrics_synced);
          if (lyricsChanged) {
            state.parsedLyrics = parseLrc(s.lyrics_synced);
            if (document.activeElement !== $("lrcTextarea")) {
              $("lrcTextarea").value = s.lyrics_synced;
            }
            state.lastActiveLine = -1;
          }

          if (!statusChanged && isActiveJob && !lyricsChanged && updateStageProgressCard(s)) {
            return;
          }

          if (!isActiveJob) stopSepClock();
          applyAlbumPalette(s);
          renderSwatches();
          renderStage();
          renderDock();
          if (justBecameReady) {
            await loadSelectedSongAudio(false);
            showToast(`"${s.title}" llesta per cantar!`, "success");
          }
        } else if (justBecameReady) {
          showToast(`Karaoke llest: "${s.title}"`, "success");
        }
      } else if (ev.type === "song_deleted") {
        state.songs = state.songs.filter((s) => s.id !== ev.song_id);
        if (state.selectedSongId === ev.song_id) stopSepClock();
        renderSongList();
      }
    },
    async () => {
      try {
        const data = await api.listSongs();
        state.songs = data.songs || [];
        renderSongList();
        renderStage();
        renderDock();
      } catch {
        // silent reconnect retry
      }
    }
  );
}

/* ---------- Bootstrap ---------- */
async function init() {
  hydrateStaticIcons();
  wireEvents();
  requestAnimationFrame(tick);

  try {
    const [health, songsData] = await Promise.all([api.health(), api.listSongs()]);
    state.health = health;
    state.songs = songsData.songs || [];

    const devLabel = health.device_label || (health.mps ? "Apple Silicon GPU" : "CPU");
    const engLabel =
      health.engine === "audio-separator"
        ? `IA · ${devLabel}`
        : health.engine === "demucs"
          ? `Demucs · ${health.mps ? "MPS" : "CPU"}`
          : "Motor IA no detectat";
    $("engineStatusText").textContent = engLabel;
    const dropNote = $("dropzoneNote");
    if (dropNote && health.chip) {
      dropNote.textContent = `Processament 100% local · ${health.device_label || health.chip}`;
    }
    if (health.version) {
      $("appVersionText").textContent = `v${health.version}`;
    }
    if (health.ffmpeg === false) {
      showToast("Falta ffmpeg al sistema. Instal·la'l amb: brew install ffmpeg", "error");
    }
    if (health.lan_url) {
      $("lanHintText").textContent = `Xarxa local: ${health.lan_url}`;
    }

    renderModelSelector();
    renderSongList();

    if (state.songs.length > 0) {
      // Prefer a song that has synced lyrics or cover art so the album-color stage shines immediately
      const preferred =
        state.songs.find((s) => s.lyrics_synced && s.cover_url) ||
        state.songs.find((s) => s.status === "ready") ||
        state.songs[0];
      await selectSong(preferred.id, false);
      setView("stage");
    } else {
      applyAlbumPalette(null);
      renderSwatches();
      renderStage();
      renderDock();
      setView("generate");
    }
    subscribeLiveUpdates();
  } catch (err) {
    $("engineStatusText").textContent = "Error de connexió";
    showToast(`No s'ha pogut connectar amb el servidor: ${err.message}`, "error");
  }
}

init();
