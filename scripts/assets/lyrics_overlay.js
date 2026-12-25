import * as M from './main.js';

const API = M.API || '/agent/api';
const D = M.D || {};
const api = (...a) => (M.api ? M.api(...a) : Promise.reject(new Error('api unavailable')));
const emit = (...a) => M.emit?.(...a);
const fmtTime = (ms) => (M.fmtTime ? M.fmtTime(ms) : `${Math.floor((ms || 0) / 60000)}:${String(Math.floor(((ms || 0) / 1000) % 60)).padStart(2, '0')}`);
const haptic = () => M.haptic?.();
const getMedia = () => M.media || (M.resolveMedia ? M.resolveMedia('auto', '')?.media : null);
const mediaPosMs = (m) => (M.mediaPosMs ? M.mediaPosMs(m) : (Number(m?.posMs) || 0));
const phoneAudio = () => M.phoneAudio?.();
const phoneMediaArt = (id) => M.phoneMediaArt?.(id) || '';
const phoneMediaControl = (...a) => M.phoneMediaControl?.(...a);
const phoneMute = () => M.phoneMute?.();
const phoneVolume = (v) => M.phoneVolume?.(v);
const setMediaState = (m) => M.setMediaState?.(m);
const store = M.store || { get: (_k, d) => d, set: () => {} };

const STORAGE_KARAOKE = 'pb.lyrics.karaoke';
const SEEK_GAP_DOT_MS = 3800;

let root = null;
let open = false;
let karaokeOn = true;
let rafId = 0;

// Active rendering state
let curKey = '';
let curArtSrc = '';
let curLyricsKey = '';
let curLyricsStatus = '';
let curWordSync = false;
let lines = [];       // [{ ms, endMs, text, words: [{ ms, endMs, text }] }]
let lineEls = [];     // [{ el, wordEls: [{ el, ms, endMs }] }]
let activeIdx = -2;
let userScrollUntil = 0;
let scrubState = null;
let volDrag = false;
let volTimer = 0;
let fallbackFetchKey = '';
let fallbackLyrics = null; // { key, status, wordSync, lines, plain }

// DOM refs
let bgImg, artImg, artPh, titleEl, artistEl, badgeEl;
let playBtn, fillEl, posEl, durEl, progBar;
let volTrack, volFill, muteBtn;
let listEl, statusEl, karaokeBtn;

const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);

function parseLrcFallback(text) {
  const out = [];
  for (const raw of String(text || '').split(/\r?\n/)) {
    const lead = raw.match(/^\s*(?:\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]\s*)+/);
    if (!lead) continue;
    const stamps = [...lead[0].matchAll(/\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g)];
    const words = raw.slice(lead[0].length).trim();
    for (const m of stamps) {
      const frac = m[3] || '0';
      const msFrac = frac.length === 1 ? +frac * 100 : frac.length === 2 ? +frac * 10 : +frac.slice(0, 3);
      out.push({ ms: (+m[1] * 60 + +m[2]) * 1000 + msFrac, text: words });
    }
  }
  out.sort((a, b) => a.ms - b.ms);
  return out.map((ln, i) => ({
    ms: ln.ms,
    endMs: i + 1 < out.length ? Math.max(ln.ms + 250, out[i + 1].ms) : ln.ms + 5000,
    text: ln.text,
    words: null,
  }));
}

function synthesizeWords(text, startMs, endMs) {
  const tokens = String(text || '').match(/\S+\s*/g);
  if (!tokens || !tokens.length) return [];
  const totalDur = clamp(endMs - startMs, 350, 7200);
  const weights = tokens.map((t) => Math.max(1, t.trim().length));
  const sum = weights.reduce((a, b) => a + b, 0);
  let cursor = startMs;
  return tokens.map((tok, i) => {
    const dur = (totalDur * weights[i]) / sum;
    const ws = cursor;
    const we = i === tokens.length - 1 ? startMs + totalDur : cursor + dur;
    cursor = we;
    return { ms: ws, endMs: Math.max(ws + 70, we), text: tok };
  });
}

function normalizeBridgeLines(rawLines) {
  if (!Array.isArray(rawLines)) return [];
  return rawLines.map((ln, idx) => {
    const ms = Number(ln[0]) || 0;
    const nextMs = idx + 1 < rawLines.length ? Number(rawLines[idx + 1][0]) || (ms + 4000) : ms + 5000;
    const endMs = Math.max(ms + 200, Number(ln[1]) || nextMs);
    const text = String(ln[2] || '').trim();
    let words = null;
    if (Array.isArray(ln[3]) && ln[3].length) {
      words = ln[3].map((w) => ({
        ms: Number(w[0]) || ms,
        endMs: Math.max((Number(w[0]) || ms) + 60, Number(w[1]) || endMs),
        text: String(w[2] || ''),
      }));
    }
    return { ms, endMs, text, words };
  });
}

function getPushData(key) {
  const entry = D.push && D.push[key];
  if (!entry || typeof entry !== 'object') return null;
  return entry.data && typeof entry.data === 'object' ? entry.data : entry;
}

function getActivePlayback() {
  const media = getMedia();
  if (media && media.title) {
    return {
      source: media.phone ? 'phone' : 'pc',
      app: media.app || 'Media',
      title: media.title || '',
      artist: media.artist || '',
      album: media.album || '',
      playing: !!media.playing,
      durMs: Number(media.durMs) || 0,
      canSeek: !!media.canSeek,
      artId: media.artId || 0,
      phone: !!media.phone,
      key: `${media.app || ''}\n${media.title || ''}\n${media.artist || ''}\n${Number(media.durMs) || 0}`,
      posMs: () => (scrubState ? scrubState.ms : mediaPosMs(media)),
    };
  }
  const pushed = getPushData('pb_lyrics');
  const sp = pushed && pushed.spotify;
  if (pushed && pushed.title && sp && sp.remote) {
    const basePos = Number(sp.posMs) || 0;
    const baseTs = Number(sp.ts) || Date.now();
    const durMs = Number(pushed.durMs) || 0;
    return {
      source: 'spotify-remote',
      app: sp.device ? `Spotify · ${sp.device}` : 'Spotify',
      title: pushed.title || '',
      artist: pushed.artist || '',
      album: pushed.album || '',
      playing: !!sp.playing,
      durMs,
      canSeek: false,
      artId: 0,
      phone: false,
      remoteVolume: sp.volume,
      key: pushed.key || '',
      posMs: () => {
        if (!sp.playing) return basePos;
        const elapsed = Math.max(0, Date.now() - baseTs);
        return durMs > 0 ? Math.min(durMs, basePos + elapsed) : basePos + elapsed;
      },
    };
  }
  return null;
}

function resolveFallbackMediaArt(pb) {
  if (!pb || pb.phone || pb.artId || !pb.title) return null;
  const art = getPushData('pb_media_art');
  if (!art || !art.uri) return null;
  const sameTitle = String(art.title || '').trim() === String(pb.title || '').trim();
  const sameApp = !art.app || String(art.app) === String(pb.app || '');
  const sameArtist = String(art.artist || '').trim() === String(pb.artist || '').trim();
  return (sameTitle && sameApp && sameArtist) ? art : null;
}

function resolveArtSrc(pb) {
  if (!pb) return '';
  const pushedArt = getPushData('pb_lyrics_art');
  if (pushedArt && pushedArt.uri && (!pushedArt.key || pushedArt.key === pb.key)) {
    return pushedArt.uri;
  }
  if (pb.artId) {
    if (pb.phone) return phoneMediaArt(pb.artId) || '';
    return `${API}/art?id=${pb.artId}`;
  }
  const mediaArt = resolveFallbackMediaArt(pb);
  if (mediaArt) return mediaArt.uri;
  return '';
}

function resolveLyrics(pb) {
  if (!pb) return { key: '', status: 'idle', wordSync: false, lines: [], plain: '' };
  const pushed = getPushData('pb_lyrics');
  if (pushed && pushed.key && (pushed.key === pb.key || (pushed.title === pb.title && pushed.artist === pb.artist))) {
    return {
      key: `${pushed.key}|${pushed.status}|${pushed.wordSync ? 1 : 0}|${(pushed.lines || []).length}`,
      status: pushed.status || 'notfound',
      wordSync: !!pushed.wordSync,
      lines: normalizeBridgeLines(pushed.lines),
      plain: pushed.plain || '',
      source: pushed.source || 'bridge',
    };
  }
  if (fallbackLyrics && fallbackLyrics.trackKey === pb.key) {
    return fallbackLyrics;
  }
  // If bridge hasn't pushed yet, trigger lightweight built-in fallback after short grace
  if (pb.source === 'pc' && fallbackFetchKey !== pb.key) {
    fallbackFetchKey = pb.key;
    setTimeout(() => {
      const latestPush = getPushData('pb_lyrics');
      if (latestPush && latestPush.key === pb.key) return;
      api('/lyrics', 'GET', 12000).then((ans) => {
        if (!ans || typeof ans !== 'object') return;
        const parsed = ans.synced ? parseLrcFallback(ans.synced) : [];
        fallbackLyrics = {
          trackKey: pb.key,
          key: `${pb.key}|fb|${ans.status}|${parsed.length}`,
          status: parsed.length ? 'ok' : (ans.plain ? 'plain' : (ans.instrumental ? 'instrumental' : 'notfound')),
          wordSync: false,
          lines: parsed,
          plain: ans.plain || '',
          source: 'fallback',
        };
        if (open) syncLyricsOverlay('push');
      }).catch(() => {});
    }, 1800);
  }
  return { key: `${pb.key}|loading`, status: 'loading', wordSync: false, lines: [], plain: '' };
}

function buildDom() {
  if (root) return;
  try { karaokeOn = store.get(STORAGE_KARAOKE, true) !== false; } catch (_) { karaokeOn = true; }
  root = document.createElement('div');
  root.id = 'pb-lyrics-overlay';
  root.setAttribute('role', 'dialog');
  root.setAttribute('aria-modal', 'true');
  root.setAttribute('aria-label', 'Letras y Karaoke');
  root.innerHTML = `
    <div class="pbl-bg">
      <img class="pbl-bg-img" alt="">
      <div class="pbl-bg-scrim"></div>
    </div>

    <div class="pbl-topbar">
      <div class="pbl-badge" hidden></div>
      <button type="button" class="pbl-pill pbl-karaoke-btn" aria-pressed="true">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 14a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v5a3 3 0 0 0 3 3zm5-3a1 1 0 1 0-2 0 3 3 0 0 1-6 0 1 1 0 1 0-2 0 5 5 0 0 0 4 4.9V19H9a1 1 0 1 0 0 2h6a1 1 0 1 0 0-2h-2v-3.1A5 5 0 0 0 17 11z"/></svg>
        <span class="pbl-k-label">Karaoke</span>
      </button>
      <button type="button" class="pbl-pill pbl-close-btn" aria-label="Cerrar">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M18.3 5.7a1 1 0 0 0-1.4 0L12 10.6 7.1 5.7a1 1 0 0 0-1.4 1.4l4.9 4.9-4.9 4.9a1 1 0 1 0 1.4 1.4l4.9-4.9 4.9 4.9a1 1 0 0 0 1.4-1.4L13.4 12l4.9-4.9a1 1 0 0 0 0-1.4z"/></svg>
      </button>
    </div>

    <div class="pbl-stage">
      <div class="pbl-left">
        <div class="pbl-vol-col">
          <button type="button" class="pbl-mute" aria-label="Silenciar">
            <svg class="i-vol" viewBox="0 0 24 24"><path d="M3 9v6h4l5 5V4L7 9H3zm13.5 3A4.5 4.5 0 0 0 14 7.97v8.05c1.48-.73 2.5-2.25 2.5-4.02zM14 3.23v2.06c2.89.86 5 3.54 5 6.71s-2.11 5.85-5 6.71v2.06c4.01-.91 7-4.49 7-8.77s-2.99-7.86-7-8.77z"/></svg>
            <svg class="i-mute" viewBox="0 0 24 24"><path d="M16.5 12A4.5 4.5 0 0 0 14 7.97v2.21l2.45 2.45c.03-.2.05-.41.05-.63zm2.5 0c0 .94-.2 1.82-.54 2.64l1.51 1.51A8.8 8.8 0 0 0 21 12c0-4.28-2.99-7.86-7-8.77v2.06c2.89.86 5 3.54 5 6.71zM4.27 3 3 4.27 7.73 9H3v6h4l5 5v-6.73l4.25 4.25c-.67.52-1.42.93-2.25 1.18v2.06a8.99 8.99 0 0 0 3.69-1.81L19.73 21 21 19.73l-9-9L4.27 3zM12 4 9.91 6.09 12 8.18V4z"/></svg>
          </button>
          <div class="pbl-vol-hit" role="slider" aria-label="Volumen" aria-valuemin="0" aria-valuemax="100">
            <div class="pbl-vol-track"><div class="pbl-vol-fill"></div></div>
          </div>
        </div>

        <div class="pbl-meta-col">
          <div class="pbl-cover-row">
            <div class="pbl-art-wrap">
              <img class="pbl-art" alt="">
              <div class="pbl-art-ph">&#9834;</div>
            </div>
            <div class="pbl-titles">
              <div class="pbl-title">Sin reproducción</div>
              <div class="pbl-artist">Inicia Spotify o música en tu PC</div>
            </div>
          </div>

          <div class="pbl-ctrl-row">
            <div class="pbl-btns">
              <button type="button" class="pbl-ic" data-pbl-media="prev" aria-label="Anterior">
                <svg viewBox="0 0 24 24"><path d="M6 6h2v12H6zm3.5 6 8.5 6V6z"/></svg>
              </button>
              <button type="button" class="pbl-ic pbl-play" data-pbl-media="playpause" aria-label="Reproducir o pausar">
                <svg class="i-play" viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>
                <svg class="i-pause" viewBox="0 0 24 24"><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg>
              </button>
              <button type="button" class="pbl-ic" data-pbl-media="next" aria-label="Siguiente">
                <svg viewBox="0 0 24 24"><path d="M16 6h2v12h-2zM6 18l8.5-6L6 6z"/></svg>
              </button>
            </div>
            <div class="pbl-prog-wrap">
              <span class="pbl-time pbl-pos">0:00</span>
              <div class="pbl-bar" role="slider" aria-label="Progreso">
                <div class="pbl-bar-bg"><div class="pbl-bar-fill"></div></div>
              </div>
              <span class="pbl-time pbl-dur">0:00</span>
            </div>
          </div>
        </div>
      </div>

      <div class="pbl-right">
        <div class="pbl-lyrics" tabindex="0"></div>
        <div class="pbl-status" hidden></div>
      </div>
    </div>
  `;

  // Prevent page swipe gestures from bleeding through to the underlying PhoneBox pager
  for (const ev of ['touchstart', 'touchmove', 'touchend', 'pointerdown']) {
    root.addEventListener(ev, (e) => e.stopPropagation(), { passive: true });
  }

  bgImg = root.querySelector('.pbl-bg-img');
  artImg = root.querySelector('.pbl-art');
  artPh = root.querySelector('.pbl-art-ph');
  titleEl = root.querySelector('.pbl-title');
  artistEl = root.querySelector('.pbl-artist');
  badgeEl = root.querySelector('.pbl-badge');
  playBtn = root.querySelector('.pbl-play');
  fillEl = root.querySelector('.pbl-bar-fill');
  posEl = root.querySelector('.pbl-pos');
  durEl = root.querySelector('.pbl-dur');
  progBar = root.querySelector('.pbl-bar');
  volTrack = root.querySelector('.pbl-vol-hit');
  volFill = root.querySelector('.pbl-vol-fill');
  muteBtn = root.querySelector('.pbl-mute');
  listEl = root.querySelector('.pbl-lyrics');
  statusEl = root.querySelector('.pbl-status');
  karaokeBtn = root.querySelector('.pbl-karaoke-btn');

  artImg.addEventListener('load', () => { artImg.classList.add('on'); artPh.classList.add('off'); });
  artImg.addEventListener('error', () => { artImg.classList.remove('on'); artPh.classList.remove('off'); });
  bgImg.addEventListener('load', () => bgImg.classList.add('on'));
  bgImg.addEventListener('error', () => bgImg.classList.remove('on'));

  // Close button & Escape key
  root.querySelector('.pbl-close-btn').addEventListener('click', () => { haptic(); closeLyricsOverlay(); });
  window.addEventListener('keydown', (e) => {
    if (open && e.key === 'Escape') { e.preventDefault(); closeLyricsOverlay(); }
  });

  // Karaoke mode toggle
  const applyKaraokeUi = () => {
    root.classList.toggle('karaoke', karaokeOn);
    karaokeBtn.classList.toggle('active', karaokeOn);
    karaokeBtn.setAttribute('aria-pressed', String(karaokeOn));
    karaokeBtn.querySelector('.pbl-k-label').textContent = karaokeOn ? 'Karaoke' : 'Líneas';
    updateBadge();
  };
  karaokeBtn.addEventListener('click', () => {
    haptic();
    karaokeOn = !karaokeOn;
    store.set(STORAGE_KARAOKE, karaokeOn);
    applyKaraokeUi();
    // Re-center active line smoothly after typography scale change
    if (activeIdx >= 0 && lineEls[activeIdx]) {
      setTimeout(() => scrollToLine(activeIdx, false), 60);
    }
  });
  applyKaraokeUi();

  // Playback buttons
  root.querySelectorAll('[data-pbl-media]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      haptic();
      const media = getMedia();
      const action = btn.dataset.pblMedia;
      if (action === 'playpause' && media) {
        media.posMs = mediaPosMs(media);
        media.playing = !media.playing;
        media.at = performance.now();
        root.classList.toggle('playing', media.playing);
      }
      if (media?.phone) { phoneMediaControl(action); return; }
      try {
        const res = await api('/media/' + action, 'POST');
        if (res && typeof res === 'object' && 'media' in res) setMediaState(res.media);
        emit('tick');
      } catch (_) {}
    });
  });

  // Seekable progress bar
  const msFromX = (clientX, durMs) => {
    const r = progBar.getBoundingClientRect();
    return Math.round(clamp((clientX - r.left) / Math.max(1, r.width), 0, 1) * durMs);
  };
  progBar.addEventListener('pointerdown', (e) => {
    const pb = getActivePlayback();
    if (!pb || !pb.canSeek || pb.durMs <= 0) return;
    scrubState = { id: e.pointerId, ms: msFromX(e.clientX, pb.durMs), durMs: pb.durMs };
    progBar.classList.add('scrubbing');
    try { progBar.setPointerCapture(e.pointerId); } catch (_) {}
    paintProgress(scrubState.ms, pb.durMs);
  });
  progBar.addEventListener('pointermove', (e) => {
    if (!scrubState || e.pointerId !== scrubState.id) return;
    scrubState.ms = msFromX(e.clientX, scrubState.durMs);
    paintProgress(scrubState.ms, scrubState.durMs);
  });
  const finishScrub = (commit) => {
    if (!scrubState) return;
    const ms = Math.round(scrubState.ms);
    scrubState = null;
    progBar.classList.remove('scrubbing');
    if (commit) commitSeek(ms);
  };
  progBar.addEventListener('pointerup', (e) => { if (scrubState && e.pointerId === scrubState.id) finishScrub(true); });
  progBar.addEventListener('pointercancel', () => finishScrub(false));

  // Vertical volume slider (bottom=0%, top=100%)
  const pctFromY = (clientY) => {
    const r = volTrack.getBoundingClientRect();
    return Math.round(clamp(1 - (clientY - r.top) / Math.max(1, r.height), 0, 1) * 100);
  };
  const sendVol = (v) => {
    volFill.style.height = v + '%';
    clearTimeout(volTimer);
    const toPhone = !!getMedia()?.phone;
    volTimer = setTimeout(() => {
      if (toPhone) phoneVolume(v);
      else api('/volume?level=' + v, 'POST').catch(() => {});
    }, 90);
  };
  volTrack.addEventListener('pointerdown', (e) => {
    volDrag = true;
    try { volTrack.setPointerCapture(e.pointerId); } catch (_) {}
    sendVol(pctFromY(e.clientY));
  });
  volTrack.addEventListener('pointermove', (e) => {
    if (!volDrag) return;
    sendVol(pctFromY(e.clientY));
  });
  const endVol = () => { volDrag = false; };
  volTrack.addEventListener('pointerup', endVol);
  volTrack.addEventListener('pointercancel', endVol);

  muteBtn.addEventListener('click', async () => {
    haptic();
    if (getMedia()?.phone) { phoneMute(); setTimeout(() => emit('state'), 150); return; }
    if (!D.state?.audio || D.state.audio.canControl === false) return;
    try { const a = await api('/volume?op=mute', 'POST'); D.state.audio = a; emit('state'); } catch (_) {}
  });

  // Pause auto-scroll briefly when user scrolls manually
  const markManualScroll = () => { userScrollUntil = performance.now() + 4200; };
  listEl.addEventListener('wheel', markManualScroll, { passive: true });
  listEl.addEventListener('touchstart', markManualScroll, { passive: true });

  // Tap any lyric line to seek to that timestamp
  listEl.addEventListener('click', (e) => {
    const row = e.target.closest('.pbl-line[data-idx]');
    if (!row) return;
    const idx = Number(row.dataset.idx);
    if (!Number.isFinite(idx) || !lines[idx]) return;
    const pb = getActivePlayback();
    if (!pb || !pb.canSeek || pb.durMs <= 0) return;
    userScrollUntil = 0;
    commitSeek(Math.round(lines[idx].ms));
  });

  document.body.appendChild(root);
}

function commitSeek(ms) {
  const pb = getActivePlayback();
  if (!pb || !pb.canSeek || pb.durMs <= 0) return;
  const clamped = Math.round(clamp(ms, 0, pb.durMs));
  haptic();
  const media = getMedia();
  if (media) {
    media.posMs = clamped;
    media.at = performance.now();
    media.hold = performance.now() + 2500;
  }
  if (media?.phone) phoneMediaControl('seek', clamped);
  else api('/media/seek?ms=' + clamped, 'POST').catch(() => {});
  renderFrame();
}

function paintProgress(posMs, durMs, estDurMs = 0) {
  if (durMs > 0) {
    const pct = clamp((posMs / durMs) * 100, 0, 100);
    fillEl.style.width = pct.toFixed(2) + '%';
    posEl.textContent = fmtTime(posMs);
    durEl.textContent = fmtTime(durMs);
  } else if (estDurMs > 0) {
    const pct = clamp((posMs / estDurMs) * 100, 0, 100);
    fillEl.style.width = pct.toFixed(2) + '%';
    posEl.textContent = fmtTime(posMs);
    durEl.textContent = posMs <= estDurMs ? ('~' + fmtTime(estDurMs)) : '—';
  } else {
    fillEl.style.width = '0%';
    posEl.textContent = fmtTime(posMs);
    durEl.textContent = '—';
  }
}

function updateBadge() {
  if (!badgeEl) return;
  if (curLyricsStatus === 'ok' && karaokeOn && curWordSync) {
    badgeEl.textContent = 'Sílaba HD';
    badgeEl.hidden = false;
  } else {
    badgeEl.hidden = true;
  }
}

function renderLyricsDom(lyr) {
  lines = lyr.lines || [];
  lineEls = [];
  activeIdx = -2;
  curLyricsKey = lyr.key;
  curLyricsStatus = lyr.status;
  curWordSync = !!lyr.wordSync;
  updateBadge();

  listEl.replaceChildren();
  listEl.classList.remove('is-plain');

  if (lyr.status === 'idle') {
    statusEl.textContent = 'Reproduce una canción para ver la letra';
    statusEl.hidden = false;
    return;
  }
  if (lyr.status === 'loading') {
    statusEl.innerHTML = '<span class="pbl-dots"><i></i><i></i><i></i></span><span>Buscando letra sincronizada…</span>';
    statusEl.hidden = false;
    return;
  }
  if (lyr.status === 'instrumental') {
    statusEl.innerHTML = '<span>♪</span><span>Instrumental</span>';
    statusEl.hidden = false;
    return;
  }
  if (lyr.status === 'notfound') {
    statusEl.textContent = 'Letra no disponible para esta canción';
    statusEl.hidden = false;
    return;
  }
  if (lyr.status === 'plain' && lyr.plain) {
    statusEl.hidden = true;
    listEl.classList.add('is-plain');
    const frag = document.createDocumentFragment();
    for (const txt of String(lyr.plain).split(/\r?\n/)) {
      const div = document.createElement('div');
      div.className = 'pbl-line pbl-plain-line' + (txt.trim() ? '' : ' gap');
      div.textContent = txt.trim() || ' ';
      frag.appendChild(div);
    }
    listEl.appendChild(frag);
    listEl.scrollTop = 0;
    return;
  }

  statusEl.hidden = true;
  const frag = document.createDocumentFragment();

  // Optional intro waiting indicator if first lyric starts late (> 4s)
  if (lines.length && lines[0].ms > SEEK_GAP_DOT_MS) {
    const intro = document.createElement('div');
    intro.className = 'pbl-interlude';
    intro.dataset.interlude = 'intro';
    intro.innerHTML = '<i></i><i></i><i></i>';
    frag.appendChild(intro);
  }

  lines.forEach((ln, idx) => {
    const row = document.createElement('div');
    row.className = 'pbl-line' + (ln.text ? '' : ' gap');
    row.dataset.idx = String(idx);

    const wordEls = [];
    if (!ln.text) {
      row.innerHTML = '<span class="pbl-interlude inline"><i></i><i></i><i></i></span>';
    } else {
      const words = (ln.words && ln.words.length)
        ? ln.words
        : synthesizeWords(ln.text, ln.ms, ln.endMs);
      for (const w of words) {
        const span = document.createElement('span');
        span.className = 'pbl-w';
        span.textContent = w.text;
        row.appendChild(span);
        wordEls.push({ el: span, ms: w.ms, endMs: w.endMs });
      }
    }
    frag.appendChild(row);
    lineEls.push({ el: row, wordEls });
  });

  listEl.appendChild(frag);
  listEl.scrollTop = 0;
}

function findLineIndex(posMs) {
  let lo = 0, hi = lines.length - 1, at = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (lines[mid].ms <= posMs) { at = mid; lo = mid + 1; }
    else hi = mid - 1;
  }
  return at;
}

function scrollToLine(idx, instant) {
  if (!listEl || !lineEls.length) return;
  const target = idx >= 0 && lineEls[idx] ? lineEls[idx].el : listEl.firstElementChild;
  if (!target) return;
  const top = Math.max(0, target.offsetTop - listEl.clientHeight * 0.44 + target.offsetHeight / 2);
  if (instant) listEl.scrollTop = top;
  else if (listEl.scrollTo) listEl.scrollTo({ top, behavior: 'smooth' });
  else listEl.scrollTop = top;
}

function renderFrame() {
  if (!open || !root) return;
  const pb = getActivePlayback();
  if (!pb) return;

  const posMs = pb.posMs();
  const mediaArt = resolveFallbackMediaArt(pb);
  const estDurMs = Number(mediaArt?.estDurMs) || 0;
  if (!scrubState) paintProgress(posMs, pb.durMs, estDurMs);

  if (curLyricsStatus !== 'ok' || !lines.length) return;

  const at = findLineIndex(posMs);
  const introEl = listEl.querySelector('.pbl-interlude[data-interlude="intro"]');
  if (introEl) introEl.classList.toggle('active', at < 0 && posMs < lines[0].ms);

  if (at !== activeIdx) {
    const prevIdx = activeIdx;
    activeIdx = at;
    for (let i = 0; i < lineEls.length; i++) {
      const item = lineEls[i];
      const isNow = i === at;
      const isPast = i < at;
      const dist = Math.abs(i - Math.max(0, at));
      item.el.classList.toggle('now', isNow);
      item.el.classList.toggle('past', isPast);
      item.el.classList.toggle('near', !isNow && dist === 1);
      item.el.classList.toggle('far', dist >= 2);
      if (!isNow) {
        const pct = isPast ? '110%' : '-10%';
        for (const w of item.wordEls) {
          w.el.style.setProperty('--p', pct);
          w.el.classList.remove('sing');
        }
      }
    }
    if (performance.now() > userScrollUntil) {
      scrollToLine(at, prevIdx === -2);
    }
  }

  // Update word-by-word karaoke fill at 60fps for the active line
  if (karaokeOn && at >= 0 && lineEls[at]) {
    const words = lineEls[at].wordEls;
    for (let i = 0; i < words.length; i++) {
      const w = words[i];
      const dur = Math.max(70, w.endMs - w.ms);
      const frac = clamp((posMs - w.ms) / dur, 0, 1);
      const pct = frac <= 0 ? -10 : frac >= 1 ? 110 : (frac * 100);
      w.el.style.setProperty('--p', pct.toFixed(1) + '%');
      w.el.classList.toggle('sing', frac > 0.02 && frac < 0.99);
    }
  }
}

function tickLoop() {
  if (!open) { rafId = 0; return; }
  renderFrame();
  rafId = requestAnimationFrame(tickLoop);
}

export function syncLyricsOverlay(kind) {
  if (!open || !root) return;
  const pb = getActivePlayback();

  // Volume state
  if (!volDrag) {
    const a = pb?.phone ? phoneAudio() : D.state?.audio;
    const volVal = pb?.source === 'spotify-remote' && typeof pb.remoteVolume === 'number'
      ? pb.remoteVolume
      : (a ? a.volume : null);
    const muted = !!(a && a.muted);
    root.classList.toggle('muted', muted);
    if (typeof volVal === 'number') volFill.style.height = clamp(volVal, 0, 100) + '%';
  }

  if (!pb) {
    root.classList.remove('playing');
    titleEl.textContent = 'Sin reproducción';
    artistEl.textContent = 'Inicia Spotify o música en tu PC';
    if (curArtSrc) {
      curArtSrc = '';
      artImg.classList.remove('on');
      artPh.classList.remove('off');
      bgImg.classList.remove('on');
    }
    if (curLyricsStatus !== 'idle') {
      renderLyricsDom({ key: '', status: 'idle', wordSync: false, lines: [], plain: '' });
    }
    return;
  }

  const mediaArt = resolveFallbackMediaArt(pb);
  root.classList.toggle('playing', pb.playing);
  titleEl.textContent = mediaArt?.cleanTitle || pb.title || 'Sin título';
  artistEl.textContent = pb.artist || pb.album || mediaArt?.subtitle || pb.app || '';

  const artSrc = resolveArtSrc(pb);
  if (artSrc !== curArtSrc) {
    curArtSrc = artSrc;
    if (artSrc) {
      artImg.src = artSrc;
      bgImg.src = artSrc;
    } else {
      artImg.classList.remove('on');
      artPh.classList.remove('off');
      bgImg.classList.remove('on');
    }
  }

  if (pb.key !== curKey) {
    curKey = pb.key;
    userScrollUntil = 0;
  }

  const lyr = resolveLyrics(pb);
  if (lyr.key !== curLyricsKey) {
    renderLyricsDom(lyr);
    renderFrame();
  }
}

export function openLyricsOverlay() {
  buildDom();
  if (open) return;
  open = true;
  userScrollUntil = 0;
  curLyricsKey = ''; // force fresh paint
  root.classList.add('open');
  syncLyricsOverlay('open');
  if (!rafId) rafId = requestAnimationFrame(tickLoop);
}

export function closeLyricsOverlay() {
  if (!open || !root) return;
  open = false;
  root.classList.remove('open');
  if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
}
