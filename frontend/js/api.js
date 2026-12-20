/* Backend API client + SSE event subscription */

async function request(url, opts = {}) {
  const res = await fetch(url, opts);
  let data = null;
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    data = await res.json();
  } else {
    data = await res.text();
  }
  if (!res.ok) {
    const msg = (data && data.detail) || (typeof data === "string" && data) || `Error HTTP ${res.status}`;
    throw new Error(msg);
  }
  return data;
}

export const api = {
  health: () => request("/api/health"),
  listSongs: () => request("/api/songs"),
  searchCatalog: (query) => request(`/api/catalog/search?q=${encodeURIComponent(query)}`),

  addFromSearch(payload) {
    return request("/api/songs/from-search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  },

  uploadFiles(files, model = "fast", autoSeparate = true) {
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    fd.append("model", model);
    fd.append("auto_separate", String(autoSeparate));
    return request("/api/songs/upload", { method: "POST", body: fd });
  },

  importPaths(paths, model = "fast", autoSeparate = true) {
    return request("/api/songs/import-paths", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths, model, auto_separate: autoSeparate }),
    });
  },

  attachPath(songId, path, model = "fast", autoSeparate = true) {
    return request(`/api/songs/${songId}/attach-path`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, model, auto_separate: autoSeparate }),
    });
  },

  spotifyLookup: (url, createEntry = false) =>
    request("/api/songs/spotify-lookup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, create_entry: createEntry }),
    }),

  ensureManelTrack: (trackId) =>
    request("/api/catalog/manel/ensure", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ track_id: trackId }),
    }),

  attachAudio(songId, file, model = "fast", autoSeparate = true) {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("model", model);
    fd.append("auto_separate", String(autoSeparate));
    return request(`/api/songs/${songId}/attach-audio`, { method: "POST", body: fd });
  },

  separateSong: (songId, model = "fast") =>
    request(`/api/songs/${songId}/separate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model }),
    }),

  cancelSeparation: (songId) =>
    request(`/api/songs/${songId}/cancel`, { method: "POST" }),

  fetchLyrics: (songId) =>
    request(`/api/songs/${songId}/lyrics/fetch`, { method: "POST" }),

  saveLyrics: (songId, lyricsSynced, lyricsPlain = "") =>
    request(`/api/songs/${songId}/lyrics`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lyrics_synced: lyricsSynced, lyrics_plain: lyricsPlain }),
    }),

  deleteSong: (songId) =>
    request(`/api/songs/${songId}`, { method: "DELETE" }),

  exportUrl(songId, vocalVolume = 0, instVolume = 1, semitones = 0) {
    const params = new URLSearchParams({
      vocal_volume: String(vocalVolume.toFixed(2)),
      inst_volume: String(instVolume.toFixed(2)),
      semitones: String(semitones),
    });
    return `/api/songs/${songId}/export?${params.toString()}`;
  },

  ytdlpStatus: () => request("/api/ytdlp/status"),

  ytdlpSearch: (q, limit = 8) =>
    request(`/api/ytdlp/search?q=${encodeURIComponent(q)}&limit=${encodeURIComponent(limit)}`),

  ytdlpCheckUpdate: () => request("/api/ytdlp/check-update"),

  ytdlpInstallOrUpdate: () =>
    request("/api/ytdlp/install-or-update", { method: "POST" }),

  appUpdateCheck: () => request("/api/app/update-check"),

  appUpdateApply: () => request("/api/app/update-apply", { method: "POST" }),

  ytdlpProbe: (url) =>
    request("/api/ytdlp/probe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    }),

  ytdlpDownload: (payload) =>
    request("/api/ytdlp/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  ytdlpJobs: () => request("/api/ytdlp/jobs"),

  ytdlpReveal: (jobId) =>
    request(`/api/ytdlp/jobs/${jobId}/reveal`, { method: "POST" }),

  subscribeEvents(onEvent, onReconnect) {
    const es = new EventSource("/api/events");
    let hadError = false;
    es.onopen = () => {
      if (hadError) {
        hadError = false;
        if (typeof onReconnect === "function") onReconnect();
      }
    };
    es.onerror = () => {
      hadError = true;
    };
    es.onmessage = (e) => {
      try {
        const parsed = JSON.parse(e.data);
        onEvent(parsed);
      } catch {
        // ignore keepalive parse errors
      }
    };
    return es;
  },
};
