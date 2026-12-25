/**
 * PhoneBox custom runtime hooks — zero upstream JS patching required.
 *
 * Loaded via index.html in place of main.js: installs property interceptors on
 * registry.js's W object BEFORE dynamically importing ./main.js so all custom
 * widget behaviors attach cleanly on first render and survive upstream refactors.
 */
import { W } from './registry.js';

let M = null;
let lyricsOverlay = null;
let quotaProviderOrder = null;

// ---------------------------------------------------------------------------
// 1. D.quotas normalizer:
//    - Drop empty / error-only providers (uninstalled or signed-out AIs)
//    - Strip Claude/GPT buckets from Antigravity so it uses the 2-ring layout
//      and shows the Gemini 5h bucket in the Home status bar
//    - Preserve active provider rotation order across 30s quota polls
// ---------------------------------------------------------------------------
function normalizeQuotas(val) {
  if (!val || typeof val !== 'object' || !Array.isArray(val.providers)) return val;
  let providers = val.providers
    .filter((p) => p && ((Array.isArray(p.limits) && p.limits.length > 0) || !p.error))
    .map((p) => {
      const baseId = String(p.id || '').split('@')[0];
      if (baseId === 'antigravity' && Array.isArray(p.limits)) {
        const filtered = p.limits.filter((l) => !/claude|gpt/i.test(l?.label || ''));
        return { ...p, limits: filtered.length ? filtered : p.limits };
      }
      return p;
    });

  if (Array.isArray(quotaProviderOrder) && quotaProviderOrder.length) {
    const rank = new Map(quotaProviderOrder.map((id, idx) => [id, idx]));
    providers = [...providers].sort((a, b) => {
      const ra = rank.has(a.id) ? rank.get(a.id) : 9999;
      const rb = rank.has(b.id) ? rank.get(b.id) : 9999;
      return ra - rb;
    });
  }
  return { ...val, providers };
}

function installQuotasNormalizer(mod) {
  const D = mod?.D;
  if (!D || Object.getOwnPropertyDescriptor(D, 'quotas')?.get?._pbNorm) return;
  let current = normalizeQuotas(D.quotas);
  const getter = function () { return current; };
  getter._pbNorm = true;
  Object.defineProperty(D, 'quotas', {
    configurable: true,
    enumerable: true,
    get: getter,
    set(val) {
      current = normalizeQuotas(val);
    },
  });
}

// ---------------------------------------------------------------------------
// 2. Dark / monochrome album-cover ambient color (avoids bright teal fallback)
// ---------------------------------------------------------------------------
function pbDarkAverageColor(img) {
  try {
    const c = document.createElement('canvas');
    c.width = c.height = 16;
    const g = c.getContext('2d');
    if (!g) return null;
    g.drawImage(img, 0, 0, 16, 16);
    const d = g.getImageData(0, 0, 16, 16).data;
    let n = 0, ra = 0, ga = 0, ba = 0, na = 0;
    for (let i = 0; i < d.length; i += 4) {
      if (d[i + 3] < 16) continue;
      ra += d[i]; ga += d[i + 1]; ba += d[i + 2]; na++;
      const mx = Math.max(d[i], d[i + 1], d[i + 2]);
      const mn = Math.min(d[i], d[i + 1], d[i + 2]);
      if (mx < 30 || mx - mn < 20) continue;
      n++;
    }
    // Only override when upstream averageColor would fall back or pick up noisy pixels
    if (n >= 10 || !na) return null;
    const Ra = ra / na, Ga = ga / na, Ba = ba / na;
    const lum = Ra * 0.299 + Ga * 0.587 + Ba * 0.114;
    const v = Math.round(118 + Math.min(1, lum / 220) * 92);
    const mxA = Math.max(Ra, Ga, Ba), mnA = Math.min(Ra, Ga, Ba);
    if (mxA - mnA >= 8 && mxA > 15) {
      const kA = v / mxA;
      return [Ra, Ga, Ba].map((x) => Math.round(Math.min(220, x * kA))).join(', ');
    }
    return `${v}, ${v}, ${v}`;
  } catch (_) {
    return null;
  }
}

// ---------------------------------------------------------------------------
// 3. Home status bar filter (show ONLY the currently active AI from pb_active_ai)
// ---------------------------------------------------------------------------
function filterStatusBar(statusEl) {
  if (!statusEl || !M?.D) return;
  const activeData = M.D.push?.pb_active_ai?.data;
  if (!activeData || typeof activeData !== 'object') return;
  const active = activeData.active ? String(activeData.active).toLowerCase() : '';
  const qms = statusEl.querySelectorAll('.qm');
  if (!qms.length) return;

  if (!active) {
    qms.forEach((el) => el.remove());
    return;
  }

  const providers = Array.isArray(M.D.quotas?.providers) ? M.D.quotas.providers : [];
  const allowedNames = new Set(
    providers
      .filter((p) => String(p.id || '').split('@')[0].toLowerCase() === active)
      .map((p) => String(p.name || p.id || '').trim().toLowerCase())
      .filter(Boolean)
  );
  allowedNames.add(active);

  qms.forEach((el) => {
    const raw = (el.textContent || '')
      .replace(/^[\s·•]+/, '')
      .replace(/\s*\d+\s*%\s*$/, '')
      .trim()
      .toLowerCase();
    if (!allowedNames.has(raw)) el.remove();
  });
}

// ---------------------------------------------------------------------------
// 4. Widget wrappers (registered via registry.js property interceptors)
// ---------------------------------------------------------------------------
function withNeeds(base, extra) {
  const arr = Array.isArray(base) ? [...base] : [];
  if (!arr.includes(extra)) arr.push(extra);
  return arr;
}

// 4a. W.html — Persistent phonebox.save(v) / 'saved' bridge via parent localStorage
function wrapHtml(orig) {
  if (!orig || orig._pbWrapped) return orig;
  return {
    ...orig,
    _pbWrapped: true,
    create(box, ctx) {
      const o = ctx?.o || {};
      const hasInlineHtml = !o.url && typeof o.html === 'string';
      const saveToken = hasInlineHtml
        ? Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, '0')).join('')
        : '';
      const saveShim = hasInlineHtml
        ? `<script>(function(){if(!window.phonebox)return;if(!window.phonebox.save){window.phonebox.save=function(v){parent.postMessage({phonebox:'save',_pbToken:'${saveToken}',value:v},'*')};}})();</script>`
        : '';

      const nextCtx = hasInlineHtml ? { ...ctx, o: { ...o, html: saveShim + o.html } } : ctx;
      const inst = orig.create.call(this, box, nextCtx) || {};

      if (!hasInlineHtml) return inst;

      const frame = box.querySelector('iframe.html-frame') || box.querySelector('iframe');
      if (!frame) return inst;

      const storeKey = 'pb.html.' + (ctx?.w?.id || 'default');
      const sendSaved = () => {
        try {
          const raw = localStorage.getItem(storeKey);
          if (raw != null) {
            frame.contentWindow?.postMessage(
              { phonebox: 'data', kind: 'saved', value: JSON.parse(raw) },
              '*'
            );
          }
        } catch (_) {}
      };
      frame.addEventListener('load', sendSaved);

      const onMsg = (e) => {
        const m = e.data;
        if (!m || m.phonebox !== 'save') return;
        if (e.source !== frame.contentWindow && m._pbToken !== saveToken) return;
        try { localStorage.setItem(storeKey, JSON.stringify(m.value)); } catch (_) {}
      };
      window.addEventListener('message', onMsg);

      const origDestroy = inst.destroy;
      return {
        ...inst,
        destroy(...args) {
          setTimeout(() => window.removeEventListener('message', onMsg), 1000);
          return origDestroy?.call(this, ...args);
        },
      };
    },
  };
}

// 4b. W.media — Tap album art for fullscreen lyrics/karaoke + dark-cover tint + fallback streaming cover art
function getMatchingFallbackArt(m) {
  if (!m || m.idle || m.phone || m.artId || !m.title) return null;
  const entry = M?.D?.push?.pb_media_art;
  const art = entry && typeof entry === 'object'
    ? (entry.data && typeof entry.data === 'object' ? entry.data : entry)
    : null;
  if (!art || !art.uri) return null;
  const sameTitle = String(art.title || '').trim() === String(m.title || '').trim();
  const sameApp = !art.app || String(art.app) === String(m.app || '');
  const sameArtist = String(art.artist || '').trim() === String(m.artist || '').trim();
  return (sameTitle && sameApp && sameArtist) ? art : null;
}

function wrapMedia(orig) {
  if (!orig || orig._pbWrapped) return orig;
  const baseNeeds = withNeeds(orig.needs, 'push');
  return {
    ...orig,
    _pbWrapped: true,
    needs: baseNeeds,
    create(box, ctx) {
      const o = ctx?.o || {};
      const source = ['auto', 'auto-phone', 'phone', 'pc'].includes(o.source) ? o.source : 'auto';
      const widgetKey = ctx?.page?.id && ctx?.w?.id ? `${ctx.page.id}/${ctx.w.id}` : '';
      const currentMedia = () => (M?.resolveMedia ? M.resolveMedia(source, widgetKey)?.media : M?.media);

      const inst = orig.create.call(this, box, ctx) || {};

      const artWrap = box.querySelector('.art-wrap');
      if (artWrap) {
        artWrap.setAttribute('role', 'button');
        artWrap.setAttribute('aria-label', 'Abrir letras y karaoke');
        artWrap.addEventListener('click', (e) => {
          e.stopPropagation();
          try { M?.haptic?.(); } catch (_) {}
          try { lyricsOverlay?.openLyricsOverlay?.(); } catch (_) {}
        });
      }

      const img = box.querySelector('.art');
      let fbUri = '';
      let fbColored = '';
      let destroyed = false;

      const paintFallbackLoaded = () => {
        if (destroyed || !fbUri || !img) return;
        if (img.getAttribute('src') !== fbUri) return;
        img.classList.add('on');
        if (fbColored !== fbUri && M?.setArtColor) {
          fbColored = fbUri;
          const col = pbDarkAverageColor(img) || M?.averageColor?.(img) || null;
          M.setArtColor(col, img);
        }
      };

      const syncFallbackArt = () => {
        if (destroyed || !img) return;
        const m = currentMedia();
        const art = getMatchingFallbackArt(m);
        if (art) {
          if (fbUri !== art.uri) {
            fbUri = art.uri;
            fbColored = '';
            img.src = art.uri;
          }
          box.classList.toggle('pb-poster-art', art.aspect === 'poster');
          if (img.complete && img.naturalWidth > 0) paintFallbackLoaded();
          const titleEl = box.querySelector('.m-title');
          const artistEl = box.querySelector('.m-artist');
          if (titleEl && art.cleanTitle) titleEl.textContent = art.cleanTitle;
          if (artistEl && !m.artist && !m.album && art.subtitle) artistEl.textContent = art.subtitle;
        } else if (fbUri) {
          fbUri = '';
          fbColored = '';
          box.classList.remove('pb-poster-art');
          if (!m || m.idle || !m.artId) {
            img.classList.remove('on');
            img.removeAttribute('src');
            M?.setArtColor?.(null);
          }
        }
      };

      if (img) {
        img.addEventListener('load', () => {
          if (fbUri && img.getAttribute('src') === fbUri) {
            paintFallbackLoaded();
            return;
          }
          if (!img.classList.contains('on') || !M?.setArtColor) return;
          const darkColor = pbDarkAverageColor(img);
          if (darkColor) M.setArtColor(darkColor, img);
        });
        img.addEventListener('error', () => {
          if (fbUri && img.getAttribute('src') === fbUri) {
            fbUri = '';
            fbColored = '';
            img.classList.remove('on');
            M?.setArtColor?.(null);
          }
        });
      }

      const syncFallbackProgress = () => {
        if (destroyed) return;
        const m = currentMedia();
        if (!m || m.idle || m.app === 'Internet Radio' || m.durMs > 0) return;
        const pos = M?.mediaPosMs ? M.mediaPosMs(m) : (Number(m.posMs) || 0);
        if (!(pos > 0) && !m.playing) return;

        const art = getMatchingFallbackArt(m);
        const estDurMs = Number(art?.estDurMs) || 0;
        const fmt = M?.fmtTime || ((ms) => {
          const s = Math.max(0, Math.floor(ms / 1000));
          const mn = Math.floor(s / 60);
          return (mn >= 60 ? Math.floor(mn / 60) + ':' + String(mn % 60).padStart(2, '0') : mn) + ':' + String(s % 60).padStart(2, '0');
        });

        box.classList.remove('no-length');
        const posEl = box.querySelector('.m-pos');
        const durEl = box.querySelector('.m-dur');
        const fillEl = box.querySelector('.fill');

        if (posEl) posEl.textContent = fmt(pos);
        if (estDurMs > 0 && pos <= estDurMs) {
          if (durEl) durEl.textContent = '~' + fmt(estDurMs);
          if (fillEl) fillEl.style.width = ((pos / estDurMs) * 100).toFixed(2) + '%';
        } else if (estDurMs > 0) {
          if (durEl) durEl.textContent = '—';
          if (fillEl) fillEl.style.width = '100%';
        } else {
          if (durEl) durEl.textContent = '—';
          if (fillEl) fillEl.style.width = '0%';
        }
      };

      const instNeeds = withNeeds(inst.needs || baseNeeds, 'push');
      const origUpdate = inst.update;
      const origDestroy = inst.destroy;
      return {
        ...inst,
        needs: instNeeds,
        update(kind, ...rest) {
          const res = origUpdate?.call(this, kind, ...rest);
          if (kind !== 'fast') {
            syncFallbackArt();
            syncFallbackProgress();
            try { lyricsOverlay?.syncLyricsOverlay?.(kind); } catch (_) {}
          } else {
            syncFallbackProgress();
          }
          return res;
        },
        destroy(...args) {
          destroyed = true;
          fbUri = '';
          fbColored = '';
          return origDestroy?.call(this, ...args);
        },
      };
    },
  };
}

// 4c. W.clock — Sync to PC agentClock() + subscribe to 'push' + filter Home AI status bar
function syncClockToPc(box, o) {
  if (!M?.agentClock) return;
  const now = new Date(M.agentClock());
  const hh = box.querySelector('.hh');
  const mm = box.querySelector('.mm');
  const ss = box.querySelector('.sec');
  const ap = box.querySelector('.ap');
  const colon = box.querySelector('.colon');
  const dateEl = box.querySelector('.date');
  const h12 = M.hour12 ? M.hour12() : false;
  const pad2 = M.pad || ((n) => String(n).padStart(2, '0'));
  const H = now.getHours();
  if (hh) hh.textContent = h12 ? String(H % 12 || 12) : pad2(H);
  if (ap) ap.textContent = h12 ? (M.clockPeriod ? M.clockPeriod(now) : (H >= 12 ? 'PM' : 'AM')) : '';
  if (mm) mm.textContent = pad2(now.getMinutes());
  if (ss) ss.textContent = M.cfg?.display?.showSeconds === false ? '' : pad2(now.getSeconds());
  if (colon) colon.classList.toggle('dim', o?.blinkColon !== false && now.getSeconds() % 2 === 1);
  if (dateEl) {
    try {
      dateEl.textContent = now.toLocaleDateString(M.LOCALE || undefined, {
        weekday: 'long', day: 'numeric', month: 'long',
      });
    } catch (_) {}
  }
}

function wrapClock(orig) {
  if (!orig || orig._pbWrapped) return orig;
  const baseNeeds = withNeeds(orig.needs, 'push');
  return {
    ...orig,
    _pbWrapped: true,
    needs: baseNeeds,
    create(box, ctx) {
      const o = ctx?.o || {};
      const inst = orig.create.call(this, box, ctx) || {};
      const statusEl = box.querySelector('.status');

      let obs = null;
      if (statusEl) {
        obs = new MutationObserver(() => filterStatusBar(statusEl));
        obs.observe(statusEl, { childList: true });
      }

      const instNeeds = withNeeds(inst.needs || baseNeeds, 'push');
      const origUpdate = inst.update;
      const origDestroy = inst.destroy;
      return {
        ...inst,
        needs: instNeeds,
        update(kind, ...rest) {
          const res = origUpdate?.call(this, kind, ...rest);
          if (kind === 'tick') syncClockToPc(box, o);
          if (statusEl) filterStatusBar(statusEl);
          return res;
        },
        destroy(...args) {
          obs?.disconnect();
          return origDestroy?.call(this, ...args);
        },
      };
    },
  };
}

// 4d. W.quotas — Active-AI auto-focus, pageSize=1 when rotate=false, double-tap, Antigravity '% left'
function enhanceAntigravityCards(box) {
  const cards = box.querySelectorAll('.q-card');
  cards.forEach((card) => {
    const name = (card.querySelector('.q-name')?.textContent || '').trim().toLowerCase();
    if (!name.startsWith('antigravity')) return;
    card.querySelectorAll('.q-ring').forEach((ring) => {
      if (ring.querySelector('.q-left')) return;
      const pctText = ring.querySelector('.q-pct')?.textContent || '';
      const pct = parseInt(pctText, 10);
      if (!Number.isFinite(pct)) return;
      const left = Math.max(0, Math.min(100, Math.round(100 - pct)));
      const label = M?.tpv ? M.tpv('{n}% left', { n: left }) : `${left}% left`;
      const leftEl = document.createElement('div');
      leftEl.className = 'q-left';
      leftEl.textContent = label;
      const lblEl = ring.querySelector('.q-label');
      const metaEl = ring.querySelector('.q-meta');
      if (lblEl) lblEl.after(leftEl);
      else if (metaEl) metaEl.prepend(leftEl);
    });
  });
}

function rotateProvidersForActiveAi(box, o, activeAi) {
  const providers = M?.D?.quotas?.providers;
  if (!Array.isArray(providers) || providers.length < 2) return false;
  const want = M.providersFor ? M.providersFor(o) : null;
  const wantedCheck = M.quotaWanted || ((w, id) => !w || w.includes(id) || w.includes(String(id).split('@')[0]));

  const wantedIndices = [];
  for (let i = 0; i < providers.length; i++) {
    if (!want || wantedCheck(want, providers[i].id)) wantedIndices.push(i);
  }
  if (wantedIndices.length < 2) return false;

  const aiPosInWanted = wantedIndices.findIndex(
    (idx) => String(providers[idx].id || '').split('@')[0].toLowerCase() === activeAi.toLowerCase()
  );
  if (aiPosInWanted < 0) return false;

  const dots = [...box.querySelectorAll('.q-dot')];
  let targetPos = dots.findIndex((d) => d.classList.contains('active'));
  if (targetPos < 0 || targetPos >= wantedIndices.length) targetPos = 0;

  if (aiPosInWanted === targetPos) return true;

  // Rotate only the wanted subset so activeAi lands at targetPos without vibrating
  const wantedItems = wantedIndices.map((idx) => providers[idx]);
  const n = wantedItems.length;
  const shift = (aiPosInWanted - targetPos + n) % n;
  const rotated = wantedItems.slice(shift).concat(wantedItems.slice(0, shift));

  const nextProviders = [...providers];
  for (let i = 0; i < wantedIndices.length; i++) {
    nextProviders[wantedIndices[i]] = rotated[i];
  }
  quotaProviderOrder = nextProviders.map((p) => p.id);
  M.D.quotas = { ...M.D.quotas, providers: nextProviders };
  return true;
}

function wrapQuotas(orig) {
  if (!orig || orig._pbWrapped) return orig;
  const baseNeeds = withNeeds(orig.needs, 'push');
  return {
    ...orig,
    _pbWrapped: true,
    needs: baseNeeds,
    create(box, ctx) {
      const origO = ctx?.o || {};
      const origRotateExplicitFalse = origO.rotate === false;
      // Enable paging natively even when user disabled auto-rotation
      const nextCtx = origRotateExplicitFalse
        ? { ...ctx, o: { ...origO, rotate: true, rotateInterval: 300 } }
        : ctx;

      const inst = orig.create.call(this, box, nextCtx) || {};
      let lastSyncedAi = null;
      let lastAgeRefresh = Date.now();

      // Double-tap (380ms window) to cycle cards instead of accidental single tap
      let lastTapAt = 0;
      const onCaptureClick = (e) => {
        if (origO.layout === 'list') return;
        if (e.target && e.target.closest && e.target.closest('.q-dot')) return;
        const now = Date.now();
        if (now - lastTapAt > 380) {
          lastTapAt = now;
          e.stopImmediatePropagation();
          e.preventDefault();
          return;
        }
        lastTapAt = 0;
      };
      box.addEventListener('click', onCaptureClick, true);

      // Keep Antigravity '% left' line present across every redraw (including taps)
      const obs = new MutationObserver(() => enhanceAntigravityCards(box));
      obs.observe(box, { childList: true, subtree: true });

      const instNeeds = withNeeds(inst.needs || baseNeeds, 'push');
      const origUpdate = inst.update;
      const origDestroy = inst.destroy;

      const syncActiveAi = () => {
        const activeAi = M?.D?.push?.pb_active_ai?.data?.active || null;
        if (!activeAi || activeAi === lastSyncedAi) return false;
        if (rotateProvidersForActiveAi(box, origO, activeAi)) {
          lastSyncedAi = activeAi;
          return true;
        }
        return false;
      };

      return {
        ...inst,
        needs: instNeeds,
        update(kind, ...rest) {
          const isRotateOff = origRotateExplicitFalse ||
            (origO.rotate == null && M?.cfg?.codexBar?.rotate === false);

          if (kind === 'tick' && isRotateOff) {
            // Never auto-rotate when rotate is disabled; still refresh 'X ago' every 30s
            if (Date.now() - lastAgeRefresh > 30_000) {
              lastAgeRefresh = Date.now();
              const r = origUpdate?.call(this, 'quotas', ...rest);
              enhanceAntigravityCards(box);
              return r;
            }
            return;
          }

          if (kind === 'push' || kind === 'quotas') {
            const changed = syncActiveAi();
            if (kind === 'push' && !changed) return;
            const r = origUpdate?.call(this, 'quotas', ...rest);
            enhanceAntigravityCards(box);
            return r;
          }

          const r = origUpdate?.call(this, kind, ...rest);
          enhanceAntigravityCards(box);
          return r;
        },
        destroy(...args) {
          obs.disconnect();
          box.removeEventListener('click', onCaptureClick, true);
          return origDestroy?.call(this, ...args);
        },
      };
    },
  };
}

// ---------------------------------------------------------------------------
// 5. Install interceptors on registry.js's W BEFORE main.js imports widgets
// ---------------------------------------------------------------------------
function interceptWidget(name, wrapper) {
  try {
    let val = W[name] ? wrapper(W[name]) : undefined;
    Object.defineProperty(W, name, {
      configurable: true,
      enumerable: true,
      get() { return val; },
      set(next) { val = next ? wrapper(next) : next; },
    });
  } catch (err) {
    console.error('[pb_custom] interceptWidget failed for', name, err);
  }
}

interceptWidget('html', wrapHtml);
interceptWidget('media', wrapMedia);
interceptWidget('clock', wrapClock);
interceptWidget('quotas', wrapQuotas);
interceptWidget('codexbar', wrapQuotas);

// ---------------------------------------------------------------------------
// 6. Boot PhoneBox main.js and attach post-load hooks
// ---------------------------------------------------------------------------
import('./main.js')
  .then((mod) => {
    M = mod;
    try { installQuotasNormalizer(mod); } catch (e) { console.error('[pb_custom] quotas norm:', e); }
    try {
      document.querySelectorAll('.w-clock .status').forEach(filterStatusBar);
      document.querySelectorAll('.w-quotas, .w-codexbar').forEach(enhanceAntigravityCards);
    } catch (_) {}
    return import('./lyrics_overlay.js')
      .then((lo) => { lyricsOverlay = lo; })
      .catch((e) => console.error('[pb_custom] lyrics_overlay:', e));
  })
  .catch((err) => {
    console.error('[pb_custom] failed to boot main.js:', err);
  });
