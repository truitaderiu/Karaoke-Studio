/* Sample-accurate dual-stem Web Audio API karaoke player (zero-drift vocal & instrumental sync) */

export class DualStemAudioEngine {
  constructor() {
    this.ctx = null;
    this.instGain = null;
    this.vocalGain = null;
    this.masterGain = null;
    this.analyser = null;
    this.freqData = null;

    this.instBuffer = null;
    this.vocalBuffer = null;
    this.isDualStem = false;
    this.songId = null;
    this.semitones = 0;

    this.instSource = null;
    this.vocalSource = null;

    this.isPlaying = false;
    this.playbackRate = 1.0;
    this.vocalVolume = 0.0; // Karaoke default: vocals muted
    this.instVolume = 1.0;
    this.lastVocalBeforeMute = 0.85;
    this.duration = 0;

    // Position accounting: songTime = offsetAtStart + (ctx.currentTime - ctxTimeAtStart) * playbackRate
    this._offsetAtStart = 0;
    this._ctxTimeAtStart = 0;
    this._loadToken = 0;
    this._onEnded = null;
    this._endTimer = null;
  }

  _ensureContext() {
    if (!this.ctx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      this.ctx = new AudioCtx();
      this.instGain = this.ctx.createGain();
      this.vocalGain = this.ctx.createGain();
      this.masterGain = this.ctx.createGain();
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 64;
      this.analyser.smoothingTimeConstant = 0.78;
      this.freqData = new Uint8Array(this.analyser.frequencyBinCount);

      this.instGain.connect(this.masterGain);
      this.vocalGain.connect(this.masterGain);
      this.masterGain.connect(this.analyser);
      this.analyser.connect(this.ctx.destination);

      this._applyGains();
    }
    if (this.ctx.state === "suspended") {
      this.ctx.resume().catch(() => {});
    }
  }

  _applyGains() {
    if (!this.ctx || !this.instGain || !this.vocalGain) return;
    const now = this.ctx.currentTime;
    this.instGain.gain.setTargetAtTime(this.instVolume, now, 0.015);
    this.vocalGain.gain.setTargetAtTime(this.isDualStem ? this.vocalVolume : this.instVolume, now, 0.015);
  }

  _stopSources() {
    if (this._endTimer) {
      clearTimeout(this._endTimer);
      this._endTimer = null;
    }
    for (const key of ["instSource", "vocalSource"]) {
      const node = this[key];
      if (node) {
        try {
          node.onended = null;
          node.stop();
        } catch {
          // ignore if already stopped
        }
        try {
          node.disconnect();
        } catch {
          // ignore
        }
        this[key] = null;
      }
    }
  }

  async _fetchDecode(url, token) {
    const res = await fetch(url);
    if (!res.ok) {
      throw new Error(`No s'ha pogut carregar l'àudio (${res.status})`);
    }
    const buf = await res.arrayBuffer();
    if (token !== this._loadToken) return null;
    this._ensureContext();
    return await this.ctx.decodeAudioData(buf);
  }

  async loadSong(song, semitones = 0, preserveTime = false) {
    const token = ++this._loadToken;
    const prevTime = preserveTime ? this.getCurrentTime() : 0;
    const wasPlaying = preserveTime && this.isPlaying;

    this._stopSources();
    this.isPlaying = false;
    if (!preserveTime) {
      this.instBuffer = null;
      this.vocalBuffer = null;
      this.isDualStem = false;
      this.duration = 0;
      this._offsetAtStart = 0;
    }
    this._ensureContext();

    this.songId = song.id;
    this.semitones = semitones;
    const q = semitones !== 0 ? `?semitones=${encodeURIComponent(semitones)}` : "";

    if (song.has_instrumental && song.has_vocals) {
      const [instBuf, vocBuf] = await Promise.all([
        this._fetchDecode(`/api/songs/${song.id}/audio/instrumental${q}`, token),
        this._fetchDecode(`/api/songs/${song.id}/audio/vocals${q}`, token),
      ]);
      if (token !== this._loadToken || !instBuf || !vocBuf) return false;
      this.instBuffer = instBuf;
      this.vocalBuffer = vocBuf;
      this.isDualStem = true;
      this.duration = Math.max(instBuf.duration, vocBuf.duration);
    } else if (song.has_original) {
      const origBuf = await this._fetchDecode(`/api/songs/${song.id}/audio/original${q}`, token);
      if (token !== this._loadToken || !origBuf) return false;
      this.instBuffer = origBuf;
      this.vocalBuffer = null;
      this.isDualStem = false;
      this.duration = origBuf.duration;
    } else {
      this.instBuffer = null;
      this.vocalBuffer = null;
      this.isDualStem = false;
      this.duration = 0;
      this._offsetAtStart = 0;
      return false;
    }

    this._applyGains();
    this._offsetAtStart = Math.max(0, Math.min(prevTime, Math.max(0, this.duration - 0.1)));
    if (wasPlaying) {
      this.play();
    }
    return true;
  }

  unload() {
    this._loadToken++;
    this._stopSources();
    this.isPlaying = false;
    this.songId = null;
    this.instBuffer = null;
    this.vocalBuffer = null;
    this.isDualStem = false;
    this.duration = 0;
    this._offsetAtStart = 0;
  }

  onEnded(cb) {
    this._onEnded = cb;
  }

  play() {
    if (!this.instBuffer) return false;
    this._ensureContext();
    this._stopSources();

    const offset = Math.max(0, Math.min(this._offsetAtStart, Math.max(0, this.duration - 0.05)));
    if (offset >= this.duration - 0.05) {
      this._offsetAtStart = 0;
    }

    const startTime = this.ctx.currentTime + 0.02;
    const instNode = this.ctx.createBufferSource();
    instNode.buffer = this.instBuffer;
    instNode.playbackRate.value = this.playbackRate;
    instNode.connect(this.instGain);
    this.instSource = instNode;

    let vocNode = null;
    if (this.isDualStem && this.vocalBuffer) {
      vocNode = this.ctx.createBufferSource();
      vocNode.buffer = this.vocalBuffer;
      vocNode.playbackRate.value = this.playbackRate;
      vocNode.connect(this.vocalGain);
      this.vocalSource = vocNode;
    }

    // Start both stems at the exact same audio hardware timestamp
    const playFrom = this._offsetAtStart >= this.duration - 0.05 ? 0 : offset;
    instNode.start(startTime, playFrom);
    if (vocNode) {
      vocNode.start(startTime, playFrom);
    }

    this._offsetAtStart = playFrom;
    this._ctxTimeAtStart = startTime;
    this.isPlaying = true;
    this._scheduleEndCheck();
    return true;
  }

  _scheduleEndCheck() {
    if (this._endTimer) clearTimeout(this._endTimer);
    const remainingSec = (this.duration - this.getCurrentTime()) / this.playbackRate;
    if (remainingSec > 0 && Number.isFinite(remainingSec)) {
      this._endTimer = setTimeout(() => {
        if (this.isPlaying && this.getCurrentTime() >= this.duration - 0.08) {
          this.pause();
          this._offsetAtStart = 0;
          if (this._onEnded) this._onEnded();
        }
      }, Math.max(50, remainingSec * 1000 + 80));
    }
  }

  pause() {
    if (!this.isPlaying) return;
    this._offsetAtStart = this.getCurrentTime();
    this._stopSources();
    this.isPlaying = false;
  }

  seek(seconds) {
    if (!this.instBuffer) return;
    const clamped = Math.max(0, Math.min(seconds, Math.max(0, this.duration - 0.05)));
    this._offsetAtStart = clamped;
    if (this.isPlaying) {
      this.play();
    }
  }

  setVocalVolume(val) {
    const v = Math.max(0, Math.min(1.2, Number(val)));
    if (v > 0.02) this.lastVocalBeforeMute = v;
    this.vocalVolume = v;
    this._applyGains();
  }

  setInstVolume(val) {
    this.instVolume = Math.max(0, Math.min(1.2, Number(val)));
    this._applyGains();
  }

  toggleVocalMute() {
    if (this.vocalVolume > 0.01) {
      this.lastVocalBeforeMute = this.vocalVolume;
      this.setVocalVolume(0);
    } else {
      this.setVocalVolume(this.lastVocalBeforeMute || 0.85);
    }
    return this.vocalVolume;
  }

  setPlaybackRate(rate) {
    const clamped = Math.max(0.75, Math.min(1.25, Number(rate)));
    if (this.isPlaying) {
      this._offsetAtStart = this.getCurrentTime();
      this._ctxTimeAtStart = this.ctx.currentTime;
    }
    this.playbackRate = clamped;
    if (this.instSource) this.instSource.playbackRate.value = clamped;
    if (this.vocalSource) this.vocalSource.playbackRate.value = clamped;
    if (this.isPlaying) this._scheduleEndCheck();
  }

  getCurrentTime() {
    if (!this.ctx || !this.isPlaying) return this._offsetAtStart;
    const elapsed = Math.max(0, this.ctx.currentTime - this._ctxTimeAtStart);
    return Math.min(this.duration, this._offsetAtStart + elapsed * this.playbackRate);
  }

  getEnergyLevel() {
    if (!this.analyser || !this.isPlaying || !this.freqData) return 0;
    this.analyser.getByteFrequencyData(this.freqData);
    let sum = 0;
    for (let i = 0; i < 12; i++) sum += this.freqData[i];
    return sum / (12 * 255);
  }
}
