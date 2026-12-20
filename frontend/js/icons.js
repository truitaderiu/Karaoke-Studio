/* Consistent 1.5px stroke SVG icon set (no emojis as UI chrome) */
const svgWrap = (inner, size = 18) =>
  `<svg class="icon" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inner}</svg>`;

export const Icons = {
  play: (s = 18) =>
    `<svg class="icon" width="${s}" height="${s}" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7.5 5.2v13.6a.8.8 0 0 0 1.22.68l10.6-6.8a.8.8 0 0 0 0-1.36L8.72 4.52a.8.8 0 0 0-1.22.68Z"/></svg>`,
  pause: (s = 18) =>
    `<svg class="icon" width="${s}" height="${s}" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6.5" y="5" width="4" height="14" rx="1"/><rect x="13.5" y="5" width="4" height="14" rx="1"/></svg>`,
  mic: (s = 18) =>
    svgWrap(`<path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3Z"/><path d="M19 11a7 7 0 0 1-14 0"/><path d="M12 18v3"/><path d="M8 21h8"/>`, s),
  micOff: (s = 18) =>
    svgWrap(`<line x1="3" y1="3" x2="21" y2="21"/><path d="M9 9v3a3 3 0 0 0 5.12 2.12"/><path d="M15 9.34V6a3 3 0 0 0-5.94-.6"/><path d="M19 11a7 7 0 0 1-1.66 4.5"/><path d="M5 11a7 7 0 0 0 9.66 6.48"/><path d="M12 18v3"/><path d="M8 21h8"/>`, s),
  music: (s = 18) =>
    svgWrap(`<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>`, s),
  upload: (s = 18) =>
    svgWrap(`<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>`, s),
  link: (s = 18) =>
    svgWrap(`<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>`, s),
  disc: (s = 18) =>
    svgWrap(`<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/><path d="M12 3a9 9 0 0 1 6.36 2.64"/>`, s),
  lyrics: (s = 18) =>
    svgWrap(`<line x1="4" y1="7" x2="20" y2="7"/><line x1="4" y1="12" x2="15" y2="12"/><line x1="4" y1="17" x2="12" y2="17"/><circle cx="18" cy="16" r="2.5"/>`, s),
  expand: (s = 18) =>
    svgWrap(`<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/>`, s),
  minimize: (s = 18) =>
    svgWrap(`<polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" y1="10" x2="21" y2="3"/><line x1="3" y1="21" x2="10" y2="14"/>`, s),
  download: (s = 18) =>
    svgWrap(`<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>`, s),
  trash: (s = 16) =>
    svgWrap(`<polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>`, s),
  check: (s = 16) =>
    svgWrap(`<polyline points="20 6 9 17 4 12"/>`, s),
  refresh: (s = 16) =>
    svgWrap(`<polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>`, s),
  search: (s = 16) =>
    svgWrap(`<circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>`, s),
  menu: (s = 18) =>
    svgWrap(`<line x1="3" y1="7" x2="21" y2="7"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="17" x2="21" y2="17"/>`, s),
  close: (s = 18) =>
    svgWrap(`<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>`, s),
  plus: (s = 16) =>
    svgWrap(`<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>`, s),
  minus: (s = 16) =>
    svgWrap(`<line x1="5" y1="12" x2="19" y2="12"/>`, s),
  sparkles: (s = 16) =>
    svgWrap(`<path d="M12 3l1.9 5.8a2 2 0 0 0 1.3 1.3L21 12l-5.8 1.9a2 2 0 0 0-1.3 1.3L12 21l-1.9-5.8a2 2 0 0 0-1.3-1.3L3 12l5.8-1.9a2 2 0 0 0 1.3-1.3L12 3Z"/>`, s),
  skipBack: (s = 16) =>
    svgWrap(`<polyline points="11 17 6 12 11 7"/><polyline points="18 17 13 12 18 7"/>`, s),
  skipForward: (s = 16) =>
    svgWrap(`<polyline points="13 17 18 12 13 7"/><polyline points="6 17 11 12 6 7"/>`, s),
  clock: (s = 16) =>
    svgWrap(`<circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15.5 14"/>`, s),
  folder: (s = 16) =>
    svgWrap(`<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>`, s),
  info: (s = 16) =>
    svgWrap(`<circle cx="12" cy="12" r="9"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>`, s),
  edit: (s = 16) =>
    svgWrap(`<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>`, s),
  vinylMark: (s = 22) =>
    `<svg class="icon" width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="12" cy="12" r="9.5"/><circle cx="12" cy="12" r="5.5" stroke-opacity="0.55"/><circle cx="12" cy="12" r="2" fill="currentColor" stroke="none"/></svg>`,
  playCircle: (s = 18) =>
    svgWrap(`<circle cx="12" cy="12" r="9"/><polygon points="10 8.5 16 12 10 15.5 10 8.5" fill="currentColor" stroke="none"/>`, s),
  pauseCircle: (s = 18) =>
    svgWrap(`<circle cx="12" cy="12" r="9"/><rect x="9" y="8.5" width="2.2" height="7" fill="currentColor" stroke="none"/><rect x="12.8" y="8.5" width="2.2" height="7" fill="currentColor" stroke="none"/>`, s),
  palette: (s = 15) =>
    svgWrap(`<circle cx="12" cy="12" r="9"/><circle cx="9" cy="10" r="1.2" fill="currentColor" stroke="none"/><circle cx="14.5" cy="9.5" r="1.2" fill="currentColor" stroke="none"/><circle cx="15.5" cy="14" r="1.2" fill="currentColor" stroke="none"/>`, s),
};
