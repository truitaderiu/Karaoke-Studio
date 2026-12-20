/* LRC synchronized lyrics parser, formatter, and progress tracker */

const TIME_TAG_RE = /\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]/g;
const WORD_TAG_RE = /<\d{1,3}:\d{2}(?:[.:]\d{1,3})?>/g;

export function formatTimecode(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  const mins = Math.floor(seconds / 60);
  const secs = Math.floor(seconds % 60);
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function formatLrcTimestamp(seconds) {
  const safe = Math.max(0, Number(seconds) || 0);
  const mins = Math.floor(safe / 60);
  const secs = Math.floor(safe % 60);
  const cs = Math.floor((safe - Math.floor(safe)) * 100);
  return `[${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}.${String(cs).padStart(2, "0")}]`;
}

export function parseLrc(lrcText, offsetSec = 0) {
  if (!lrcText || !lrcText.trim()) return [];
  const entries = [];
  const lines = lrcText.replace(/\r\n/g, "\n").split("\n");

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) continue;
    // Skip metadata tags like [ar:Manel], [ti:Al mar!]
    if (/^\[[a-z]+:[^\]]*\]$/i.test(line)) continue;

    const times = [];
    let match;
    TIME_TAG_RE.lastIndex = 0;
    while ((match = TIME_TAG_RE.exec(line)) !== null) {
      const m = parseInt(match[1], 10);
      const s = parseInt(match[2], 10);
      const fracRaw = match[3] || "0";
      const frac = parseInt(fracRaw, 10) / Math.pow(10, fracRaw.length);
      times.push(m * 60 + s + frac + offsetSec);
    }

    if (times.length === 0) continue;
    const text = line.replace(TIME_TAG_RE, "").replace(WORD_TAG_RE, "").trim();
    for (const t of times) {
      entries.push({ time: Math.max(0, t), text: text || "· · ·" });
    }
  }

  entries.sort((a, b) => a.time - b.time);
  return entries;
}

export function findActiveLine(entries, currentTime) {
  if (!entries || entries.length === 0) return { index: -1, progress: 0 };
  let active = -1;
  for (let i = 0; i < entries.length; i++) {
    if (entries[i].time <= currentTime + 0.08) {
      active = i;
    } else {
      break;
    }
  }
  if (active === -1) return { index: -1, progress: 0 };

  const start = entries[active].time;
  const end = active + 1 < entries.length ? entries[active + 1].time : start + 4.0;
  const span = Math.max(0.25, end - start);
  const progress = Math.max(0, Math.min(1, (currentTime - start) / span));
  return { index: active, progress };
}

export function serializeLrc(entries) {
  return entries
    .filter((e) => e && Number.isFinite(e.time))
    .map((e) => `${formatLrcTimestamp(e.time)}${e.text || ""}`)
    .join("\n");
}
