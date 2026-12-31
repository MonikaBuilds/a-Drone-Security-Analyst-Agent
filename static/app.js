const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

const state = {
  tab: 'console',
  sessionId: 'demo-session',
  alertFilter: 'open',
  selectedFrameId: null,
  selectedEventId: null,
  frames: [],
  events: [],
  telemetry: [],
  site: null,
  pollTimer: null,
  playTimer: null,
  frameCache: new Map(),
  lastMapSession: null,
};

let map = null;
let mapLayer = null;
let droneMarker = null;
let dockVector = null;
let dockLatLon = null;
let liveTrail = null;
let _lastMapFrameId = null;
let chart = null;
let toastTimer = null;
let searchTimer = null;

function esc(v = '') {
  return String(v).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function summarizeObjects(raw) {
  if (!raw) return 'Scanning…';
  const counts = {};
  raw.split(',').map(s => s.trim()).filter(Boolean).forEach(lbl => {
    const k = lbl.toLowerCase();
    counts[k] = (counts[k] || 0) + 1;
  });
  const entries = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  if (!entries.length) return 'Scanning…';
  if (entries.length === 1 && entries[0][1] === 1) return entries[0][0];
  return entries.slice(0, 3).map(([k, n]) => `${n} ${k}`).join(' · ') + (entries.length > 3 ? ` +${entries.length - 3}` : '');
}

function fmtTime(val, withDate = true) {
  if (!val) return '—';
  const d = new Date(val);
  if (Number.isNaN(d.getTime())) return val;
  return d.toLocaleString([], withDate
    ? { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }
    : { hour: '2-digit', minute: '2-digit' });
}

function refreshIcons() {
  if (window.lucide?.createIcons) window.lucide.createIcons();
}

function toast(msg, ms = 3000) {
  const el = $('#toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), ms);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

function qs(extra = {}) {
  const p = new URLSearchParams();
  if (state.sessionId) p.set('session_id', state.sessionId);
  Object.entries(extra).forEach(([k, v]) => { if (v !== '' && v != null) p.set(k, String(v)); });
  const str = p.toString();
  return str ? `?${str}` : '';
}

function switchTab(tab) {
  state.tab = tab;
  $$('.rail-btn[data-tab]').forEach(b => b.classList.toggle('is-active', b.dataset.tab === tab));
  $$('.view').forEach(v => v.classList.toggle('is-active', v.id === `view-${tab}`));
  if (tab === 'console' && map) setTimeout(() => map.invalidateSize(), 60);
  if (tab === 'alerts') loadAlertsPage();
  if (tab === 'evidence') loadEvidence();
  if (tab === 'report') loadReport();
}

function drawTacticalBox(canvas, imageUrl, details = [], { showLabel = true } = {}) {
  const ctx = canvas.getContext('2d');
  const img = new Image();
  img.onload = () => {
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    ctx.drawImage(img, 0, 0);

    details.forEach(o => {
      if (!Array.isArray(o.bbox) || o.bbox.length !== 4) return;
      const [x1, y1, x2, y2] = o.bbox;
      const color = String(o.label).toLowerCase() === 'person' ? '#ef4444' : '#38bdf8';
      const w = x2 - x1;
      const h = y2 - y1;
      const cLen = Math.max(12, Math.min(26, w * 0.22, h * 0.22));

      // Subtle translucent fill + crisp SOC corner brackets
      ctx.fillStyle = color === '#ef4444' ? 'rgba(239,68,68,0.10)' : 'rgba(56,189,248,0.10)';
      ctx.fillRect(x1, y1, w, h);

      ctx.strokeStyle = color;
      ctx.lineWidth = Math.max(2.5, img.naturalWidth / 340);
      ctx.beginPath();
      // TL
      ctx.moveTo(x1, y1 + cLen); ctx.lineTo(x1, y1); ctx.lineTo(x1 + cLen, y1);
      // TR
      ctx.moveTo(x2 - cLen, y1); ctx.lineTo(x2, y1); ctx.lineTo(x2, y1 + cLen);
      // BL
      ctx.moveTo(x1, y2 - cLen); ctx.lineTo(x1, y2); ctx.lineTo(x1 + cLen, y2);
      // BR
      ctx.moveTo(x2 - cLen, y2); ctx.lineTo(x2, y2); ctx.lineTo(x2, y2 - cLen);
      ctx.stroke();

      if (showLabel) {
        const text = `${o.label.toUpperCase()} ${Math.round((o.confidence || 0.9) * 100)}%`;
        ctx.font = `600 ${Math.max(11, Math.round(img.naturalWidth / 58))}px "Inter", -apple-system, sans-serif`;
        const tw = ctx.measureText(text).width + 12;
        const th = 22;
        const ty = Math.max(4, y1 - th - 4);
        ctx.fillStyle = color;
        ctx.fillRect(x1, ty, tw, th);
        ctx.fillStyle = '#070a0f';
        ctx.fillText(text, x1 + 6, ty + 15);
      }
    });
  };
  img.src = imageUrl;
}

function drawFrameCached(canvas, frameId, details = []) {
  const cached = state.frameCache.get(frameId);
  if (cached?.img?.complete) {
    drawTacticalBoxImg(canvas, cached.img, details);
    return;
  }
  const img = new Image();
  img.onload = () => {
    state.frameCache.set(frameId, { ...(state.frameCache.get(frameId) || {}), img });
    if (state.selectedFrameId === frameId) drawTacticalBoxImg(canvas, img, details);
  };
  img.src = `/api/frames/${encodeURIComponent(frameId)}/image`;
}

function drawTacticalBoxImg(canvas, img, details = [], { showLabel = true } = {}) {
  const ctx = canvas.getContext('2d');
  if (canvas.width !== img.naturalWidth) canvas.width = img.naturalWidth;
  if (canvas.height !== img.naturalHeight) canvas.height = img.naturalHeight;
  ctx.drawImage(img, 0, 0);

  details.forEach(o => {
    if (!Array.isArray(o.bbox) || o.bbox.length !== 4) return;
    const [x1, y1, x2, y2] = o.bbox;
    const color = String(o.label).toLowerCase() === 'person' ? '#ef4444' : '#38bdf8';
    const w = x2 - x1;
    const h = y2 - y1;
    const cLen = Math.max(12, Math.min(26, w * 0.22, h * 0.22));
    ctx.fillStyle = color === '#ef4444' ? 'rgba(239,68,68,0.10)' : 'rgba(56,189,248,0.10)';
    ctx.fillRect(x1, y1, w, h);
    ctx.strokeStyle = color;
    ctx.lineWidth = Math.max(2.5, img.naturalWidth / 340);
    ctx.beginPath();
    ctx.moveTo(x1, y1 + cLen); ctx.lineTo(x1, y1); ctx.lineTo(x1 + cLen, y1);
    ctx.moveTo(x2 - cLen, y1); ctx.lineTo(x2, y1); ctx.lineTo(x2, y1 + cLen);
    ctx.moveTo(x1, y2 - cLen); ctx.lineTo(x1, y2); ctx.lineTo(x1 + cLen, y2);
    ctx.moveTo(x2 - cLen, y2); ctx.lineTo(x2, y2); ctx.lineTo(x2, y2 - cLen);
    ctx.stroke();
    if (showLabel) {
      const text = `${o.label.toUpperCase()} ${Math.round((o.confidence || 0.9) * 100)}%`;
      ctx.font = `600 ${Math.max(11, Math.round(img.naturalWidth / 58))}px "Inter", -apple-system, sans-serif`;
      const tw = ctx.measureText(text).width + 12;
      const th = 22;
      const ty = Math.max(4, y1 - th - 4);
      ctx.fillStyle = color;
      ctx.fillRect(x1, ty, tw, th);
      ctx.fillStyle = '#070a0f';
      ctx.fillText(text, x1 + 6, ty + 15);
    }
  });
}

function preloadNeighbors(idx) {
  [idx + 1, idx + 2, idx + 3].forEach(i => {
    const f = state.frames[i];
    if (!f || state.frameCache.has(f.id)) return;
    const entry = { img: null, detail: null };
    state.frameCache.set(f.id, entry);
    const img = new Image();
    img.src = `/api/frames/${encodeURIComponent(f.id)}/image`;
    entry.img = img;
    api(`/api/frames/${encodeURIComponent(f.id)}`).then(d => { entry.detail = d; }).catch(() => {});
  });
}

function applyHeroDetail(f) {
  $('#hudFeedLabel').textContent = `OPTICAL · ${(f.zone || 'PERIMETER').toUpperCase()}`;
  $('#hudTelemetry').textContent = `ALT ${f.altitude ?? '—'}m · SPD ${f.speed ?? '—'}m/s`;
  $('#hudCoords').textContent = f.latitude != null
    ? `${Number(f.latitude).toFixed(5)}°N, ${Number(f.longitude).toFixed(5)}°W`
    : 'NO GPS FIX';
  $('#hudTime').textContent = fmtTime(f.timestamp);
  if (f.has_image) drawFrameCached($('#heroCanvas'), f.id, f.objects_detail || []);
}

function triggerLiveAlertFeedback(ev, { showToast = true } = {}) {
  if (!ev) return;
  state.selectedEventId = ev.id;
  const isMed = ev.severity === 'medium';
  $$('.inbox-card').forEach(c => {
    const match = c.dataset.eventId === ev.id;
    c.classList.toggle('is-selected', match);
    if (match) {
      c.classList.remove('is-live-hit', 'is-medium');
      void c.offsetWidth; // restart CSS animation cleanly
      c.classList.add('is-live-hit');
      if (isMed) c.classList.add('is-medium');
      let badge = c.querySelector('.live-pill');
      if (!badge) {
        const top = c.querySelector('.inbox-top');
        if (top) {
          badge = document.createElement('span');
          badge.className = 'live-pill';
          badge.textContent = 'LIVE';
          top.insertBefore(badge, top.children[1] || null);
        }
      }
      c.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } else {
      c.querySelector('.live-pill')?.remove();
      c.classList.remove('is-live-hit', 'is-medium');
    }
  });
  const countEl = $('#inboxCount');
  if (countEl) {
    countEl.classList.remove('is-pulsing');
    void countEl.offsetWidth;
    countEl.classList.add('is-pulsing');
  }
  if (showToast) toast(`LIVE ALERT · ${ev.title}`, 3500);
}

function selectHeroFrame(frameId, eventId = null) {
  if (!frameId) return;
  state.selectedFrameId = frameId;
  if (eventId !== null) state.selectedEventId = eventId;

  const idx = state.frames.findIndex(f => f.id === frameId);
  if (idx >= 0) {
    const fMeta = state.frames[idx];
    if ($('#tlCounter')) $('#tlCounter').textContent = `${idx + 1} / ${state.frames.length} · ${fMeta.zone || 'Zone'}`;
    if ($('#tlActiveTitle')) $('#tlActiveTitle').textContent = `${fmtTime(fMeta.timestamp, false)} · ${summarizeObjects(fMeta.objects)}`;
    const pct = state.frames.length > 1 ? (idx / (state.frames.length - 1)) * 100 : 100;
    const prog = $('#tlProgress');
    if (prog) prog.style.width = `${pct}%`;
    preloadNeighbors(idx);
  }

  $$('.tl-tick').forEach(n => n.classList.toggle('is-active', n.dataset.frameId === frameId));
  const hitEv = (state.events || []).find(e => e.status === 'open' && (e.frame_ids || []).includes(frameId));
  if (hitEv) {
    const firstTime = state.playTimer && !_seenLiveAlertIds.has(hitEv.id);
    if (firstTime) _seenLiveAlertIds.add(hitEv.id);
    triggerLiveAlertFeedback(hitEv, { showToast: Boolean(firstTime) });
  } else {
    $$('.inbox-card').forEach(c => c.classList.toggle('is-selected', c.dataset.eventId === state.selectedEventId));
  }

  const cached = state.frameCache.get(frameId);
  if (cached?.detail) {
    applyHeroDetail(cached.detail);
  } else {
    api(`/api/frames/${encodeURIComponent(frameId)}`).then(f => {
      state.frameCache.set(frameId, { ...(state.frameCache.get(frameId) || {}), detail: f });
      if (state.selectedFrameId === frameId) applyHeroDetail(f);
    }).catch(() => {});
  }

  // Only re-render map markers when NOT rapidly playing to avoid lag
  if (map && !state.playTimer) {
    const active = state.frames[idx];
    if (active?.latitude != null && active?.longitude != null) {
      map.panTo([Number(active.latitude), Number(active.longitude)], { animate: true, duration: 0.25 });
    }
  }
}

async function loadConsole() {
  try {
    const [ov, frames, tel] = await Promise.all([
      api(`/api/overview${qs()}`),
      api(`/api/frames${qs({ limit: 200 })}`),
      api(`/api/telemetry${qs()}`),
    ]);
    state.site = ov.site;
    state.events = ov.events || [];
    state.frames = [...frames].sort((a, b) => (a.timestamp || '').localeCompare(b.timestamp || ''));
    state.telemetry = tel;

    $('#siteTitle').textContent = `Aegis · ${ov.site?.name || 'North Perimeter'}`;
    populateSessions(ov.sessions || []);

    const openBadge = $('#railAlertBadge');
    openBadge.textContent = ov.open_events;
    openBadge.hidden = ov.open_events === 0;
    $('#inboxCount').textContent = `${ov.open_events} open`;
    $('#mapStatus').textContent = `${tel.length} waypoints`;

    renderInbox(state.events.filter(e => e.status === 'open'));
    renderTimeline(state.frames, state.events);
    renderMap(tel, state.events);
    renderChart(tel);

    // Default hero frame: showcase the crisp white coupe (demo-f003) or latest available
    if (!state.selectedFrameId || !state.frames.some(f => f.id === state.selectedFrameId)) {
      const hero = state.frames.find(f => f.id === 'demo-f003') || state.frames[state.frames.length - 1];
      if (hero) selectHeroFrame(hero.id);
    }
    refreshIcons();
  } catch (err) {
    toast(`Load failed: ${err.message}`, 4500);
  }
}

function populateSessions(sessions = []) {
  state.sessions = sessions;
  const menu = $('#sessionMenu');
  const label = $('#sessionLabel');
  if (!menu) return;
  if (sessions.length && !sessions.some(s => s.id === state.sessionId)) {
    state.sessionId = sessions[0].id;
  }
  const current = sessions.find(s => s.id === state.sessionId);
  if (label) label.textContent = current ? current.name : 'Select patrol';
  if ($('#aiContextName')) $('#aiContextName').textContent = current ? current.name : 'Active patrol';
  menu.innerHTML = sessions.map(s =>
    `<button type="button" class="menu-item" data-pick-session="${esc(s.id)}"><b>${esc(s.name)}</b><span>${esc(s.source === 'uploaded_video' ? 'Real YOLO11n video run' : 'Sample patrol')}</span></button>`
  ).join('');
  syncVideoToggle();
}

function syncVideoToggle() {
  const s = (state.sessions || []).find(x => x.id === state.sessionId);
  const toggleBtn = $('#toggleVideoMode');
  const heroVideo = $('#heroVideo');
  const heroCanvas = $('#heroCanvas');
  if (!toggleBtn || !heroVideo || !heroCanvas) return;
  const isVideo = Boolean(s && s.source === 'uploaded_video');
  // Hide unrelated mock-demo triggers when viewing a real YOLO video session
  $$('#demoMenu [data-scenario]').forEach(item => {
    const isRealVideoBtn = item.dataset.scenario === 'video_patrol';
    item.style.display = (isVideo && !isRealVideoBtn) ? 'none' : '';
  });
  if (isVideo) {
    toggleBtn.style.display = 'inline-flex';
    const src = `/api/sessions/${encodeURIComponent(s.id)}/video`;
    if (heroVideo.dataset.src !== src) {
      heroVideo.dataset.src = src;
      heroVideo.src = src;
    }
  } else {
    toggleBtn.style.display = 'none';
    heroVideo.pause();
    heroVideo.style.display = 'none';
    heroCanvas.style.display = 'block';
    toggleBtn.textContent = '▶ 30 FPS Video';
  }
}

function renderInbox(events = []) {
  const list = $('#inboxList');
  if (!events.length) {
    list.innerHTML = '<div class="empty">All alerts cleared. Monitoring perimeter.</div>';
    return;
  }
  list.innerHTML = events.map(ev => {
    const first = (ev.evidence_frames || [])[0];
    const thumb = first ? `/api/frames/${encodeURIComponent(first.frame_id)}/image` : '';
    const sev = ['high', 'medium', 'low'].includes(ev.severity) ? ev.severity : 'medium';
    const thumbHtml = thumb
      ? `<img class="inbox-thumb" src="${thumb}" alt="${esc(ev.title)}" onerror="this.style.display='none';this.closest('.inbox-card')?.classList.add('no-thumb')">`
      : `<div class="inbox-thumb" style="display:grid;place-items:center;color:var(--ink-3);"><i data-lucide="shield-alert"></i></div>`;
    return `<article class="inbox-card ${ev.id === state.selectedEventId ? 'is-selected' : ''}" data-event-id="${esc(ev.id)}" data-focus-frame="${esc(first?.frame_id || '')}">
      ${thumbHtml}
      <div class="inbox-body">
        <div class="inbox-top">
          <span class="sev sev-${sev}">${sev}</span>
          <span class="inbox-meta">${esc(fmtTime(ev.created_at, false))}</span>
        </div>
        <div class="inbox-title" title="${esc(ev.title)}">${esc(ev.title)}</div>
        <div class="inbox-meta">${esc(first?.zone || 'Perimeter')} · Risk ${ev.risk_score}/100</div>
        <div class="inbox-actions">
          <button type="button" class="btn btn-sm btn-ok" data-patch-id="${esc(ev.id)}" data-patch-status="acknowledged">Ack</button>
          <button type="button" class="btn btn-sm" data-patch-id="${esc(ev.id)}" data-patch-status="dismissed">Dismiss</button>
        </div>
      </div>
    </article>`;
  }).join('');
}

function renderTimeline(frames = [], events = []) {
  const track = $('#timelineTrack');
  if (!frames.length) {
    track.innerHTML = '<div class="tl-rail"></div>';
    if ($('#tlCounter')) $('#tlCounter').textContent = '0 / 0';
    if ($('#tlStartTime')) $('#tlStartTime').textContent = '—';
    if ($('#tlEndTime')) $('#tlEndTime').textContent = '—';
    return;
  }
  const eventByFrame = {};
  events.forEach(ev => (ev.frame_ids || []).forEach(fid => {
    if (!eventByFrame[fid] || ev.severity === 'high') eventByFrame[fid] = ev;
  }));
  const idx = Math.max(0, frames.findIndex(f => f.id === state.selectedFrameId));
  const pct = frames.length > 1 ? (idx / (frames.length - 1)) * 100 : 100;
  const activeF = frames[idx];
  if ($('#tlCounter')) $('#tlCounter').textContent = `${idx + 1} / ${frames.length} · ${activeF.zone || 'Zone'}`;
  if ($('#tlActiveTitle')) $('#tlActiveTitle').textContent = `${fmtTime(activeF.timestamp, false)} · ${summarizeObjects(activeF.objects)}`;
  if ($('#tlStartTime')) $('#tlStartTime').textContent = fmtTime(frames[0].timestamp, false);
  if ($('#tlEndTime')) $('#tlEndTime').textContent = fmtTime(frames[frames.length - 1].timestamp, false);

  const ticks = frames.map((f, i) => {
    const pos = frames.length > 1 ? (i / (frames.length - 1)) * 100 : 50;
    const ev = eventByFrame[f.id];
    const cls = ev ? ev.severity : (f.objects ? '' : 'quiet');
    const title = `${fmtTime(f.timestamp, false)} · ${f.zone || 'Zone'} · ${f.objects || 'No detections'}${ev ? ' (' + ev.severity.toUpperCase() + ')' : ''}`;
    return `<button type="button" class="tl-tick ${cls} ${f.id === state.selectedFrameId ? 'is-active' : ''}" style="left:${pos}%;" data-frame-id="${esc(f.id)}" title="${esc(title)}" aria-label="${esc(title)}"></button>`;
  }).join('');

  track.innerHTML = `<div class="tl-rail"><div id="tlProgress" class="tl-progress" style="width:${pct}%;"></div>${ticks}</div>`;
}

function renderMap(telemetry = [], events = []) {
  const el = $('#liveMap');
  if (!el || typeof window.L === 'undefined') return;
  const pts = telemetry
    .map(t => ({ lat: Number(t.latitude), lon: Number(t.longitude), alt: t.altitude, speed: t.speed }))
    .filter(p => Number.isFinite(p.lat) && Number.isFinite(p.lon) && (Math.abs(p.lat) > 0.001 || Math.abs(p.lon) > 0.001));
  const fallback = state.site ? [state.site.lat, state.site.lon] : [37.6745, -122.3925];
  const center = pts.length ? [pts[pts.length - 1].lat, pts[pts.length - 1].lon] : fallback;

  if (!map) {
    map = L.map(el, { zoomControl: false, attributionControl: false }).setView(center, 16);
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19 }).addTo(map);
    mapLayer = L.layerGroup().addTo(map);
  }
  mapLayer.clearLayers();
  droneMarker = null;
  dockVector = null;
  dockLatLon = null;
  liveTrail = null;
  _lastMapFrameId = null;
  const bounds = [];

  const isDense = state.frames.length > 12;

  // Draw clean perimeter geofence (and patrol route only on sparse curated sessions)
  if (pts.length) {
    const ll = pts.map(p => [p.lat, p.lon]);
    const lats = ll.map(p => p[0]);
    const lons = ll.map(p => p[1]);
    const pad = 0.00035;
    const fence = [
      [Math.min(...lats) - pad, Math.min(...lons) - pad],
      [Math.min(...lats) - pad, Math.max(...lons) + pad],
      [Math.max(...lats) + pad, Math.max(...lons) + pad],
      [Math.max(...lats) + pad, Math.min(...lons) - pad],
    ];
    L.polygon(fence, { color: '#2563eb', weight: 1.5, dashArray: '6 5', fillColor: '#2563eb', fillOpacity: 0.06 }).addTo(mapLayer);
    // Single clean geofence zone badge at top-center
    const zoneName = (state.frames[0]?.zone || state.site?.name || 'PERIMETER').toUpperCase();
    L.marker([Math.max(...lats) + pad, (Math.min(...lons) + Math.max(...lons)) / 2], {
      interactive: false,
      icon: L.divIcon({ className: 'zone-tt-clear', html: `<span class="zone-fence-tag">${esc(zoneName)}</span>`, iconAnchor: [48, 12] }),
    }).addTo(mapLayer);
    if (!isDense) {
      L.polyline(ll, { color: '#818cf8', weight: 2, dashArray: '5 5', opacity: 0.75 }).addTo(mapLayer);
    }
    ll.forEach(c => bounds.push(c));

    // Dock A anchor + clean label
    dockLatLon = ll[0];
    L.circleMarker(ll[0], { radius: 6, color: '#fff', weight: 2, fillColor: '#10b981', fillOpacity: 1 })
      .bindPopup('<b>Dock A · Home Base</b>').addTo(mapLayer);
  }

  // Only plot individual frame pins on sparse curated patrols; keep dense video maps calm & clean
  const alertFrameIds = new Set(events.filter(e => e.status === 'open').flatMap(e => e.frame_ids || []));
  if (!isDense) {
    state.frames.forEach(f => {
      if (f.latitude == null || f.longitude == null) return;
      const lat = Number(f.latitude), lon = Number(f.longitude);
      if (!Number.isFinite(lat) || !Number.isFinite(lon) || (Math.abs(lat) < 0.001 && Math.abs(lon) < 0.001)) return;
      const isActive = f.id === state.selectedFrameId;
      const isAlert = alertFrameIds.has(f.id);
      const color = isActive ? '#2563eb' : isAlert ? '#ef4444' : '#71717a';

      L.circleMarker([lat, lon], {
        radius: isActive ? 8 : isAlert ? 6 : 4.5,
        color: '#ffffff',
        weight: isActive ? 2.5 : 1.5,
        fillColor: color,
        fillOpacity: 1,
      })
        .bindTooltip(`<span class="zone-label ${isAlert ? 'is-alert' : ''}">${esc(f.zone || 'Zone')}</span>`, {
          permanent: isActive || isAlert,
          direction: 'top',
          offset: [0, -8],
          className: 'zone-tt-clear',
        })
        .on('click', () => selectHeroFrame(f.id))
        .addTo(mapLayer);
      bounds.push([lat, lon]);
    });
  } else {
    state.frames.forEach(f => {
      if (f.latitude == null || f.longitude == null) return;
      const lat = Number(f.latitude), lon = Number(f.longitude);
      if (Number.isFinite(lat) && Number.isFinite(lon) && (Math.abs(lat) > 0.001 || Math.abs(lon) > 0.001)) {
        bounds.push([lat, lon]);
      }
    });
  }

  if (bounds.length > 1) {
    state.lastMapSession = state.sessionId;
    map.fitBounds(bounds, { padding: [26, 26], maxZoom: 17 });
  } else {
    map.setView(center, 16);
  }
}

function renderChart(series = []) {
  const canvas = $('#telemetryChart');
  if (!canvas || typeof window.Chart === 'undefined') return;
  const recent = series.slice(-16);
  const labels = recent.map(r => fmtTime(r.timestamp, false));
  const alts = recent.map(r => r.altitude);
  const spds = recent.map(r => r.speed);

  // Clean monochrome ink icons on minimal light theme
  if (chart) {
    chart.data.labels = labels;
    chart.data.datasets[0].data = alts;
    chart.data.datasets[1].data = spds;
    chart.update();
    return;
  }

  chart = new Chart(canvas, {
    type: 'line',
    data: {
      labels,
      datasets: [
        { label: 'Alt (m)', data: alts, borderColor: '#09090b', backgroundColor: 'rgba(9,9,11,0.06)', fill: true, tension: 0.3, yAxisID: 'yA', pointRadius: 2 },
        { label: 'Spd (m/s)', data: spds, borderColor: '#10b981', backgroundColor: 'transparent', tension: 0.3, yAxisID: 'yS', pointRadius: 2 },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: true, position: 'bottom', labels: { color: '#64748b', boxWidth: 8, font: { size: 10 } } } },
      scales: {
        x: { ticks: { color: '#64748b', font: { size: 9 }, maxTicksLimit: 5 }, grid: { color: 'rgba(100,116,139,0.10)' } },
        yA: { position: 'left', min: 0, suggestedMax: 60, ticks: { color: '#64748b', font: { size: 9 } }, grid: { color: 'rgba(100,116,139,0.12)' } },
        yS: { position: 'right', min: 0, suggestedMax: 10, ticks: { color: '#64748b', font: { size: 9 } }, grid: { display: false } },
      },
    },
  });
}

async function loadAlertsPage() {
  const list = await api(`/api/events${qs({ status: state.alertFilter })}`);
  const box = $('#alertsFullList');
  if (!list.length) {
    box.innerHTML = `<div class="panel empty">No ${state.alertFilter || ''} alerts found.</div>`;
    return;
  }
  box.innerHTML = list.map(ev => {
    const first = (ev.evidence_frames || [])[0];
    const thumb = first ? `/api/frames/${encodeURIComponent(first.frame_id)}/image` : '';
    const sev = ['high', 'medium', 'low'].includes(ev.severity) ? ev.severity : 'medium';
    return `<div class="inbox-card" style="grid-template-columns:130px minmax(0,1fr) auto;align-items:center;" data-open-modal="${esc(first?.frame_id || '')}">
      ${thumb ? `<img class="inbox-thumb" style="width:130px;height:82px;" src="${thumb}" alt="${esc(ev.title)}">` : `<div class="inbox-thumb" style="width:130px;height:82px;"></div>`}
      <div class="inbox-body">
        <div class="inbox-title">${esc(ev.title)}</div>
        <div style="font-size:12px;color:var(--text-2);margin:2px 0;">${esc(ev.detail)}</div>
        <div class="inbox-meta">${esc(fmtTime(ev.created_at))} · Risk ${ev.risk_score}/100 · Status: ${esc(ev.status.toUpperCase())}</div>
      </div>
      <div style="display:flex;flex-direction:column;align-items:flex-end;gap:6px;">
        <span class="sev sev-${sev}">${sev}</span>
        <div style="display:flex;gap:5px;">
          ${ev.status !== 'acknowledged' ? `<button type="button" class="btn btn-sm btn-ok" data-patch-id="${esc(ev.id)}" data-patch-status="acknowledged">Acknowledge</button>` : ''}
          ${ev.status !== 'dismissed' ? `<button type="button" class="btn btn-sm" data-patch-id="${esc(ev.id)}" data-patch-status="dismissed">Dismiss</button>` : ''}
          ${ev.status !== 'open' ? `<button type="button" class="btn btn-sm" data-patch-id="${esc(ev.id)}" data-patch-status="open">Reopen</button>` : ''}
        </div>
      </div>
    </div>`;
  }).join('');
}

async function loadEvidence() {
  const frames = await api(`/api/frames${qs({
    q: $('#searchInput').value.trim(),
    object: $('#objectFilter').value,
    event: $('#eventFilter').value,
    limit: 60,
  })}`);
  $('#evCount').textContent = `${frames.length} frames`;
  const grid = $('#evidenceGrid');
  if (!frames.length) {
    grid.innerHTML = '<div class="panel empty" style="grid-column:1/-1;">No matching captures found.</div>';
    return;
  }
  grid.innerHTML = frames.map(f => `<button type="button" class="ev-card" data-open-modal="${esc(f.id)}">
    <div class="ev-thumb-wrap">
      ${f.image_path ? `<img loading="lazy" src="/api/frames/${encodeURIComponent(f.id)}/image" alt="${esc(f.objects || 'Frame')}">` : ''}
      <span class="ev-overlay-tag">${esc((f.zone || 'ZONE').toUpperCase())}</span>
    </div>
    <div class="ev-meta">
      <b><span>${esc(summarizeObjects(f.objects))}</span></b>
      <span>${esc((f.description || '').length > 96 ? `${(f.objects || '').split(',').filter(Boolean).length} objects indexed in ${f.zone || 'Perimeter'}` : (f.description || ''))}</span>
      <small>${esc(fmtTime(f.timestamp))} · ALT ${f.altitude ?? '—'}m · SPD ${f.speed ?? '—'}m/s</small>
    </div>
  </button>`).join('');
}

function summarizeDetectionsDetail(details = []) {
  if (!details.length) return { compact: 'None', summary: 'No objects detected in this frame.' };
  const groups = {};
  details.forEach(o => {
    const k = String(o.label || 'object').toLowerCase();
    if (!groups[k]) groups[k] = { count: 0, sumConf: 0, maxConf: 0 };
    groups[k].count += 1;
    const c = Number(o.confidence || 0);
    groups[k].sumConf += c;
    if (c > groups[k].maxConf) groups[k].maxConf = c;
  });
  const sorted = Object.entries(groups).sort((a, b) => b[1].count - a[1].count);
  const compact = sorted.map(([k, g]) => `${esc(k)} ×${g.count} (avg ${Math.round((g.sumConf / g.count) * 100)}%)`).join(' · ');
  const total = details.length;
  const topList = sorted.map(([k, g]) => `${g.count} ${k}${g.count > 1 ? 's' : ''}`).join(', ');
  const summary = `Detected ${total} object${total === 1 ? '' : 's'}: ${topList}. Peak confidence ${Math.round(Math.max(...sorted.map(([, g]) => g.maxConf)) * 100)}%.`;
  return { compact, summary };
}

async function openModal(frameId) {
  if (!frameId) return;
  try {
    const f = await api(`/api/frames/${encodeURIComponent(frameId)}`);
    const detInfo = summarizeDetectionsDetail(f.objects_detail || []);
    const isLongDesc = (f.description || '').length > 140;
    $('#modalTitle').textContent = `${summarizeObjects(f.objects)} · ${f.zone || 'Perimeter'}`;
    $('#modalBody').innerHTML = `
      <canvas id="modalCanvas"></canvas>
      <div class="meta-grid">
        <div class="meta-cell"><span>Timestamp</span><b>${esc(fmtTime(f.timestamp))}</b></div>
        <div class="meta-cell"><span>Zone</span><b>${esc(f.zone || 'Perimeter')}</b></div>
        <div class="meta-cell meta-wide"><span>Detections</span><b>${detInfo.compact}</b></div>
        <div class="meta-cell"><span>Telemetry</span><b>ALT ${f.altitude ?? '—'}m · SPD ${f.speed ?? '—'}m/s</b></div>
        <div class="meta-cell"><span>Total tracks</span><b>${(f.objects_detail || []).length}</b></div>
        <div class="meta-cell meta-wide"><span>Summary</span><b>${esc(isLongDesc ? detInfo.summary : (f.description || detInfo.summary))}</b>${isLongDesc ? `<details style="margin-top:6px;font-size:11px;color:var(--ink-2);"><summary style="cursor:pointer;">View raw frame log</summary><div style="margin-top:4px;max-height:90px;overflow-y:auto;line-height:1.4;">${esc(f.description)}</div></details>` : ''}</div>
      </div>`;
    $('#frameModal').showModal();
    if (f.has_image) drawTacticalBox($('#modalCanvas'), `/api/frames/${encodeURIComponent(frameId)}/image`, f.objects_detail || []);
  } catch (err) {
    toast(`Could not load frame: ${err.message}`);
  }
}

const TOOL_LABELS = {
  count_objects: 'Object counts',
  list_events: 'Alert log',
  search_frames: 'Frame search',
  get_telemetry_summary: 'Telemetry readings',
};

function renderAiWelcome() {
  const stream = $('#chatStream');
  if (!stream) return;
  const current = (state.sessions || []).find(s => s.id === state.sessionId);
  const patrolName = current ? current.name : 'this patrol';
  stream.innerHTML = `
    <div class="ai-welcome">
      <div class="ai-welcome-hero">
        <div class="ai-welcome-icon"><i data-lucide="sparkles"></i></div>
        <h3>Ask anything about this patrol</h3>
        <p>Instant answers grounded in frames, detections, alerts, and telemetry from <b>${esc(patrolName)}</b>.</p>
      </div>
      <div class="ai-starter-grid">
        <button type="button" class="ai-starter-card" data-prompt="What objects were in the video?">
          <span class="ai-starter-ic blue"><i data-lucide="scan-search"></i></span>
          <span class="ai-starter-copy"><b>Objects seen</b><span>Count people &amp; vehicles</span></span>
        </button>
        <button type="button" class="ai-starter-card" data-prompt="Give me a one-sentence summary">
          <span class="ai-starter-ic indigo"><i data-lucide="file-text"></i></span>
          <span class="ai-starter-copy"><b>Shift summary</b><span>One-sentence briefing</span></span>
        </button>
        <button type="button" class="ai-starter-card" data-prompt="What happened at midnight?">
          <span class="ai-starter-ic rose"><i data-lucide="moon"></i></span>
          <span class="ai-starter-copy"><b>After-hours</b><span>Check midnight alerts</span></span>
        </button>
        <button type="button" class="ai-starter-card" data-prompt="Any telemetry anomalies?">
          <span class="ai-starter-ic emerald"><i data-lucide="activity"></i></span>
          <span class="ai-starter-copy"><b>Telemetry</b><span>Altitude &amp; speed check</span></span>
        </button>
      </div>
    </div>`;
  if ($('#aiQuickChips')) $('#aiQuickChips').hidden = true;
  refreshIcons();
}

function openAiDrawer() {
  const drawer = $('#aiDrawer');
  const backdrop = $('#aiBackdrop');
  if (!drawer) return;
  if (!$('#chatStream').children.length) renderAiWelcome();
  drawer.hidden = false;
  if (backdrop) backdrop.hidden = false;
  requestAnimationFrame(() => {
    drawer.classList.add('is-open');
    backdrop?.classList.add('is-open');
  });
  refreshIcons();
  setTimeout(() => $('#chatInput')?.focus(), 120);
}

function closeAiDrawer() {
  const drawer = $('#aiDrawer');
  const backdrop = $('#aiBackdrop');
  if (!drawer || drawer.hidden) return;
  drawer.classList.remove('is-open');
  backdrop?.classList.remove('is-open');
  setTimeout(() => {
    drawer.hidden = true;
    if (backdrop) backdrop.hidden = true;
  }, 220);
}

async function sendChat(question) {
  const clean = question.trim();
  if (!clean) return;
  const stream = $('#chatStream');
  const welcome = stream.querySelector('.ai-welcome');
  if (welcome) welcome.remove();
  if ($('#aiQuickChips')) $('#aiQuickChips').hidden = false;

  stream.insertAdjacentHTML('beforeend', `<div class="chat-row user"><div class="chat-msg user">${esc(clean)}</div></div>`);
  const pendingRow = document.createElement('div');
  pendingRow.className = 'chat-row assistant';
  pendingRow.innerHTML = `<div class="chat-msg assistant"><div class="chat-msg-head"><span class="chat-sender"><span class="chat-sender-dot"><i data-lucide="sparkles"></i></span>Aegis Analyst</span></div><div class="ai-typing" aria-label="Thinking"><span></span><span></span><span></span></div></div>`;
  stream.appendChild(pendingRow);
  $('#chatInput').value = '';
  refreshIcons();
  stream.scrollTop = stream.scrollHeight;

  try {
    const res = await api('/api/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: clean, session_id: state.sessionId }),
    });
    const evList = (res.evidence || []).slice(0, 4);
    const evCards = evList.length
      ? `<div class="ai-evidence-wrap"><div class="ai-section-label"><i data-lucide="images"></i>Supporting frames (${res.evidence.length})</div><div class="ai-ev-strip">${evList.map(e => `
          <button type="button" class="ai-ev-card" data-open-modal="${esc(e.frame_id)}" title="Open annotated frame">
            <div class="ai-ev-thumb">
              <img src="/api/frames/${encodeURIComponent(e.frame_id)}/image" alt="${esc(e.objects || 'Frame')}" loading="lazy" onerror="this.style.display='none'">
              <span class="ai-ev-time">${esc(fmtTime(e.timestamp, false))}</span>
            </div>
            <div class="ai-ev-meta">
              <b>${esc(e.objects || 'Patrol frame')}</b>
              <span>${esc(e.zone || 'Perimeter')}</span>
            </div>
          </button>`).join('')}</div></div>`
      : '';
    const alertsHtml = (res.events || []).length
      ? `<div class="ai-events-list">${res.events.slice(0, 3).map(ev => {
          const sev = ['high', 'medium', 'low'].includes(ev.severity) ? ev.severity : 'medium';
          return `<div class="ai-ev-alert"><b title="${esc(ev.title)}">${esc(ev.title)}</b><span class="sev sev-${sev}">${sev}</span></div>`;
        }).join('')}</div>`
      : '';
    const sourcesHtml = (res.trace || []).length
      ? `<details class="trace-box"><summary><i data-lucide="database" style="width:11px;height:11px;"></i>View ${res.trace.length} verified source${res.trace.length === 1 ? '' : 's'}</summary><div class="trace-list">${res.trace.map(t => `<span class="trace-pill">${esc(TOOL_LABELS[t.tool] || t.tool)} · ${t.results}</span>`).join('')}</div></details>`
      : '';
    const answerEncoded = esc(res.answer);
    pendingRow.innerHTML = `
      <div class="chat-msg assistant">
        <div class="chat-msg-head">
          <span class="chat-sender"><span class="chat-sender-dot"><i data-lucide="sparkles"></i></span>Aegis Analyst</span>
          <button type="button" class="chat-copy-btn" data-copy-text="${answerEncoded}" title="Copy answer"><i data-lucide="copy"></i> Copy</button>
        </div>
        <div class="chat-answer">${answerEncoded}</div>
        ${alertsHtml}
        ${evCards}
        ${sourcesHtml}
      </div>`;
  } catch (err) {
    pendingRow.innerHTML = `<div class="chat-msg assistant"><div class="chat-msg-head"><span class="chat-sender"><span class="chat-sender-dot"><i data-lucide="sparkles"></i></span>Aegis Analyst</span></div><div class="chat-answer" style="color:var(--danger);">Could not analyze right now: ${esc(err.message)}</div></div>`;
  }
  refreshIcons();
  stream.scrollTop = stream.scrollHeight;
}

async function loadReport() {
  const r = await api(`/api/report${qs()}`);
  const objs = (r.object_counts || []).map(x => `${esc(x.label)} (${x.count})`).join(', ') || 'None';
  $('#reportBody').innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
      <b style="font-size:15px;">North Perimeter Shift Briefing</b>
      <span style="font-family:var(--mono);font-size:11px;color:var(--text-3);">${esc(fmtTime(r.generated_at))}</span>
    </div>
    <p style="font-size:13.5px;color:var(--text-2);margin:0 0 12px;">${esc(r.one_sentence_summary)}</p>
    <div class="kpi-strip">
      <div class="kpi-tile"><b>${r.frames}</b><span>Captures</span></div>
      <div class="kpi-tile"><b>${r.objects}</b><span>Detections</span></div>
      <div class="kpi-tile"><b>${r.open_events}</b><span>Open alerts</span></div>
      <div class="kpi-tile"><b>${r.acknowledged_events}</b><span>Reviewed</span></div>
    </div>
    <p style="font-size:13px;"><b>Objects observed:</b> ${objs}</p>
    <h3 style="font-size:12px;text-transform:uppercase;color:var(--text-3);margin:14px 0 6px;">Recommendations</h3>
    <ul style="margin:0;padding-left:18px;color:var(--text-2);">${(r.recommendations || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul>`;
}

// Event delegation
$$('.rail-btn[data-tab]').forEach(b => b.addEventListener('click', () => switchTab(b.dataset.tab)));
$('#refreshBtn').addEventListener('click', () => { loadConsole(); toast('Console refreshed'); });
$('#sessionMenuBtn')?.addEventListener('click', () => {
  $('#demoMenu').hidden = true;
  const m = $('#sessionMenu');
  m.hidden = !m.hidden;
  $('#sessionMenuBtn').setAttribute('aria-expanded', String(!m.hidden));
});
$('#printReport').addEventListener('click', () => window.print());
$('#closeModal').addEventListener('click', () => $('#frameModal').close());
$('#frameModal').addEventListener('click', e => { if (e.target === $('#frameModal')) $('#frameModal').close(); });

document.addEventListener('click', async e => {
  const patchBtn = e.target.closest('[data-patch-id]');
  if (patchBtn) {
    e.stopPropagation();
    await api(`/api/events/${encodeURIComponent(patchBtn.dataset.patchId)}`, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: patchBtn.dataset.patchStatus }),
    });
    toast(`Alert marked ${patchBtn.dataset.patchStatus}`);
    loadConsole();
    if (state.tab === 'alerts') loadAlertsPage();
    return;
  }
  const modalBtn = e.target.closest('[data-open-modal]');
  if (modalBtn && modalBtn.dataset.openModal) { openModal(modalBtn.dataset.openModal); return; }

  const inboxCard = e.target.closest('.inbox-card[data-focus-frame]');
  if (inboxCard && inboxCard.dataset.focusFrame) {
    selectHeroFrame(inboxCard.dataset.focusFrame, inboxCard.dataset.eventId);
    return;
  }
  const tlNode = e.target.closest('.tl-tick[data-frame-id]');
  if (tlNode) {
    const fid = tlNode.dataset.frameId;
    const hv = $('#heroVideo');
    if (hv && hv.style.display !== 'none' && hv.duration && state.frames.length) {
      const targetF = state.frames.find(fr => fr.id === fid);
      const maxFrameNo = Math.max(1, ...state.frames.map(fr => Number(fr.frame_no) || 0));
      if (targetF) hv.currentTime = ((Number(targetF.frame_no) || 0) / maxFrameNo) * hv.duration;
    }
    selectHeroFrame(fid, null);
    return;
  }

  const copyBtn = e.target.closest('[data-copy-text]');
  if (copyBtn) {
    try {
      await navigator.clipboard.writeText(copyBtn.dataset.copyText);
      copyBtn.classList.add('is-copied');
      copyBtn.innerHTML = '<i data-lucide="check"></i> Copied';
      refreshIcons();
      setTimeout(() => {
        copyBtn.classList.remove('is-copied');
        copyBtn.innerHTML = '<i data-lucide="copy"></i> Copy';
        refreshIcons();
      }, 1500);
    } catch {}
    return;
  }

  const promptBtn = e.target.closest('[data-prompt]');
  if (promptBtn) { sendChat(promptBtn.dataset.prompt); return; }

  const pickSession = e.target.closest('[data-pick-session]');
  if (pickSession) {
    state.sessionId = pickSession.dataset.pickSession;
    state.selectedFrameId = null;
    state.selectedEventId = null;
    $('#sessionMenu').hidden = true;
    $('#sessionMenuBtn')?.setAttribute('aria-expanded', 'false');
    await refreshAllViews();
    return;
  }

  if (!e.target.closest('.menu-wrap')) {
    $('#demoMenu').hidden = true;
    const sm = $('#sessionMenu');
    if (sm) sm.hidden = true;
  }
});

$('#demoMenuBtn').addEventListener('click', () => { $('#demoMenu').hidden = !$('#demoMenu').hidden; });
$$('#demoMenu [data-scenario]').forEach(b => b.addEventListener('click', async () => {
  $('#demoMenu').hidden = true;
  const scenario = b.dataset.scenario;
  try {
    const sidParam = scenario !== 'video_patrol' && state.sessionId
      ? `&session_id=${encodeURIComponent(state.sessionId)}`
      : '';
    const res = await api(`/api/simulate?scenario=${encodeURIComponent(scenario)}${sidParam}`, { method: 'POST' });
    if (scenario === 'video_patrol' && res.session_id) {
      pollVideoSession(res.session_id, 'sample_patrol.mp4');
      return;
    }
    if (res.session_id) state.sessionId = res.session_id;
    toast(`Test event added (${(res.events_created || []).length} new alert(s))`);
    await refreshAllViews({ focusFrameId: res.frame_id || null });
    const newestOpen = (state.events || []).find(e => e.status === 'open');
    if (newestOpen && (res.events_created || []).length) {
      triggerLiveAlertFeedback(newestOpen, { showToast: false });
    }
  } catch (err) {
    toast(`Simulation failed: ${err.message}`, 4500);
  }
}));

$$('.seg-btn[data-status]').forEach(b => b.addEventListener('click', () => {
  $$('.seg-btn').forEach(x => x.classList.remove('is-active'));
  b.classList.add('is-active');
  state.alertFilter = b.dataset.status;
  loadAlertsPage();
}));

$('#searchInput').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadEvidence, 180); });
['#objectFilter', '#eventFilter'].forEach(s => $(s).addEventListener('change', loadEvidence));
$('#clearFilters').addEventListener('click', () => { $('#searchInput').value = ''; $('#objectFilter').value = ''; $('#eventFilter').value = ''; loadEvidence(); });
$('#chatForm').addEventListener('submit', e => { e.preventDefault(); sendChat($('#chatInput').value); });
$('#openAiDrawer')?.addEventListener('click', openAiDrawer);
$('#closeAiDrawer')?.addEventListener('click', closeAiDrawer);
$('#aiBackdrop')?.addEventListener('click', closeAiDrawer);
$('#clearChatBtn')?.addEventListener('click', renderAiWelcome);
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !$('#aiDrawer').hidden) closeAiDrawer();
});

$('#videoFile').addEventListener('change', async e => {
  const file = e.target.files?.[0];
  if (!file) return;
  const fd = new FormData(); fd.append('file', file);
  const res = await api('/api/upload', { method: 'POST', body: fd });
  $('#jobBanner').hidden = false;
  $('#jobBanner').textContent = `Processing "${file.name}" in background…`;
  clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    const s = await api(`/api/sessions/${encodeURIComponent(res.session_id)}`);
    if (s.status === 'complete' || s.status === 'failed') {
      clearInterval(state.pollTimer);
      $('#jobBanner').hidden = true;
      toast(s.status === 'complete' ? `Indexed ${s.frames} frames from ${file.name}` : `Upload failed for ${file.name}`);
      if (s.status === 'complete') { state.sessionId = res.session_id; state.selectedFrameId = null; loadConsole(); }
    }
  }, 1500);
  e.target.value = '';
});

// Live SSE push (cascades across whichever tab is open)
if (typeof window.EventSource !== 'undefined') {
  const es = new EventSource('/api/stream');
  es.onmessage = ev => {
    try {
      const m = JSON.parse(ev.data);
      if (['telemetry', 'alert_updated', 'simulation', 'upload_complete'].includes(m.type)) {
        refreshAllViews();
      }
    } catch {}
  };
}

refreshIcons();
loadConsole();

async function refreshAllViews({ focusFrameId = null } = {}) {
  await loadConsole();
  if (focusFrameId) {
    selectHeroFrame(focusFrameId);
  }
  if (state.tab === 'alerts') await loadAlertsPage();
  if (state.tab === 'evidence') await loadEvidence();
  if (state.tab === 'report') await loadReport();
}

function pollVideoSession(sessionId, labelText) {
  const banner = $('#jobBanner');
  banner.hidden = false;
  banner.textContent = `Running live YOLO11n detection on "${labelText}"…`;
  clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    try {
      const s = await api(`/api/sessions/${encodeURIComponent(sessionId)}`);
      if (s.status === 'complete' || s.status === 'failed') {
        clearInterval(state.pollTimer);
        banner.hidden = true;
        if (s.status === 'complete') {
          state.sessionId = sessionId;
          state.selectedFrameId = null;
          state.selectedEventId = null;
          toast(`YOLO11n indexed ${s.frames} snapshots & ${s.events} alert(s) — playing`);
          await refreshAllViews();
          const firstWithObj = state.frames.find(f => f.objects) || state.frames[0];
          if (firstWithObj) selectHeroFrame(firstWithObj.id);
          if (!state.playTimer) $('#tlPlay')?.click();
        } else {
          toast(`Video processing failed for ${labelText}`, 4500);
        }
      }
    } catch {
      clearInterval(state.pollTimer);
      banner.hidden = true;
    }
  }, 1200);
}
function stepTimeline(dir) {
  if (!state.frames.length) return;
  const idx = state.frames.findIndex(f => f.id === state.selectedFrameId);
  const nextIdx = (idx + dir + state.frames.length) % state.frames.length;
  selectHeroFrame(state.frames[nextIdx].id);
}

$('#tlPrev')?.addEventListener('click', () => stepTimeline(-1));
$('#tlNext')?.addEventListener('click', () => stepTimeline(1));
$('#tlPlay')?.addEventListener('click', () => {
  const btn = $('#tlPlay');
  const heroVideo = $('#heroVideo');
  const heroCanvas = $('#heroCanvas');
  if (heroVideo && heroVideo.dataset.src && state.sessions?.find(x => x.id === state.sessionId)?.source === 'uploaded_video') {
    if (heroVideo.style.display === 'none') {
      heroCanvas.style.display = 'none';
      heroVideo.style.display = 'block';
      heroVideo.play().catch(() => {});
      btn.classList.add('is-playing');
      btn.innerHTML = '<i data-lucide="pause"></i>';
      $('#toggleVideoMode').textContent = '◎ Snapshots';
      refreshIcons();
      return;
    }
    if (!heroVideo.paused) {
      heroVideo.pause();
      btn.classList.remove('is-playing');
      btn.innerHTML = '<i data-lucide="play" class="ic-emerald"></i>';
      refreshIcons();
      return;
    }
    heroVideo.play().catch(() => {});
    btn.classList.add('is-playing');
    btn.innerHTML = '<i data-lucide="pause"></i>';
    refreshIcons();
    return;
  }
  if (state.playTimer) {
    clearInterval(state.playTimer);
    state.playTimer = null;
    btn.classList.remove('is-playing');
    btn.innerHTML = '<i data-lucide="play" class="ic-emerald"></i>';
    refreshIcons();
  } else {
    btn.classList.add('is-playing');
    btn.innerHTML = '<i data-lucide="pause"></i>';
    refreshIcons();
    state.playTimer = setInterval(() => stepTimeline(1), 350);
  }
});

function drawOverlayBoxes(overlay, videoEl, details = []) {
  if (!overlay || !videoEl || !videoEl.videoWidth) return;
  if (overlay.width !== videoEl.videoWidth) overlay.width = videoEl.videoWidth;
  if (overlay.height !== videoEl.videoHeight) overlay.height = videoEl.videoHeight;
  const ctx = overlay.getContext('2d');
  ctx.clearRect(0, 0, overlay.width, overlay.height);
  const showAllLabels = details.length <= 16;
  details.forEach((o, i) => {
    if (!Array.isArray(o.bbox) || o.bbox.length !== 4) return;
    const [x1, y1, x2, y2] = o.bbox;
    const color = String(o.label).toLowerCase() === 'person' ? '#ef4444' : '#38bdf8';
    const w = x2 - x1, h = y2 - y1;
    const cLen = Math.max(10, Math.min(24, w * 0.22, h * 0.22));
    ctx.strokeStyle = color;
    ctx.lineWidth = Math.max(2, overlay.width / 380);
    ctx.beginPath();
    ctx.moveTo(x1, y1 + cLen); ctx.lineTo(x1, y1); ctx.lineTo(x1 + cLen, y1);
    ctx.moveTo(x2 - cLen, y1); ctx.lineTo(x2, y1); ctx.lineTo(x2, y1 + cLen);
    ctx.moveTo(x1, y2 - cLen); ctx.lineTo(x1, y2); ctx.lineTo(x1 + cLen, y2);
    ctx.moveTo(x2 - cLen, y2); ctx.lineTo(x2, y2); ctx.lineTo(x2, y2 - cLen);
    ctx.stroke();
    if (showAllLabels || (o.confidence || 0) >= 0.45) {
      const text = `${o.label.toUpperCase()} ${Math.round((o.confidence || 0.9) * 100)}%`;
      ctx.font = `600 ${Math.max(10, Math.round(overlay.width / 68))}px "Inter", sans-serif`;
      const tw = ctx.measureText(text).width + 8;
      const ty = Math.max(4, y1 - 20);
      ctx.fillStyle = color;
      ctx.fillRect(x1, ty, tw, 17);
      ctx.fillStyle = '#09090b';
      ctx.fillText(text, x1 + 4, ty + 12);
    }
  });
}

// Smooth 60 FPS overlay sync using requestAnimationFrame while video plays
let _rafId = null;
function syncVideoOverlay() {
  const v = $('#heroVideo');
  const ov = $('#heroOverlay');
  if (!v || v.style.display === 'none' || !v.duration || !state.frames.length) return;
  const ratio = Math.min(1, Math.max(0, v.currentTime / v.duration));
  const maxFrameNo = Math.max(1, ...state.frames.map(fr => Number(fr.frame_no) || 0));
  const targetFrameNo = ratio * maxFrameNo;
  let idx = 0;
  let bestDelta = Infinity;
  for (let i = 0; i < state.frames.length; i++) {
    const d = Math.abs((Number(state.frames[i].frame_no) || 0) - targetFrameNo);
    if (d < bestDelta) { bestDelta = d; idx = i; }
  }
  const f = state.frames[idx];
  const prog = $('#tlProgress');
  if (prog) prog.style.width = `${ratio * 100}%`;
  if ($('#tlCounter')) $('#tlCounter').textContent = `${idx + 1} / ${state.frames.length} · ${f.zone || 'Zone'}`;
  if ($('#tlActiveTitle')) $('#tlActiveTitle').textContent = `${fmtTime(f.timestamp, false)} · ${summarizeObjects(f.objects)}`;
  $('#hudFeedLabel').textContent = `LIVE 30 FPS · ${(f.zone || 'NORTH ACCESS').toUpperCase()} · ${summarizeObjects(f.objects).toUpperCase()}`;
  $('#hudTelemetry').textContent = `ALT ${f.altitude ?? '—'}m · SPD ${f.speed ?? '—'}m/s`;
  $('#hudCoords').textContent = f.latitude != null
    ? `${Number(f.latitude).toFixed(5)}°N, ${Number(f.longitude).toFixed(5)}°W`
    : 'NO GPS FIX';
  $('#hudTime').textContent = fmtTime(f.timestamp);
  if (ov) {
    ov.style.display = 'block';
    const cached = state.frameCache.get(f.id);
    if (cached?.detail) {
      drawOverlayBoxes(ov, v, cached.detail.objects_detail || []);
    } else {
      api(`/api/frames/${encodeURIComponent(f.id)}`).then(d => {
        state.frameCache.set(f.id, { ...(state.frameCache.get(f.id) || {}), detail: d });
      }).catch(() => {});
    }
  }
  preloadNeighbors(idx);
  // Sync single clean pulsing drone radar pin & telemetry cursor (zero spaghetti trail)
  if (f.id !== _lastMapFrameId) {
    _lastMapFrameId = f.id;
    const lat = Number(f?.latitude), lon = Number(f?.longitude);
    if (map && f?.latitude != null && f?.longitude != null && Number.isFinite(lat) && Number.isFinite(lon) && (Math.abs(lat) > 0.001 || Math.abs(lon) > 0.001)) {
      if (!droneMarker) {
        droneMarker = L.marker([lat, lon], {
          zIndexOffset: 1000,
          icon: L.divIcon({
            className: 'live-drone-icon',
            html: '<div class="live-drone-wrap"><span class="live-drone-pulse"></span><span class="live-drone-core"></span></div>',
            iconSize: [28, 28],
            iconAnchor: [14, 14],
          }),
        }).addTo(mapLayer);
      } else {
        droneMarker.setLatLng([lat, lon]);
      }
      if (dockLatLon) {
        if (!dockVector) {
          dockVector = L.polyline([dockLatLon, [lat, lon]], { color: '#2563eb', weight: 1.5, dashArray: '4 4', opacity: 0.65 }).addTo(mapLayer);
        } else {
          dockVector.setLatLngs([dockLatLon, [lat, lon]]);
        }
      }
      const badge = $('#mapLiveBadge');
      if (badge) badge.textContent = `${f.zone || 'Zone'} · ${f.altitude ?? '—'}m · ${f.speed ?? '—'} m/s`;
      map.panTo([lat, lon], { animate: true, duration: 0.35 });
    }
    // Highlight active point on Flight telemetry chart
    if (chart && chart.data?.datasets?.length >= 2) {
      const n = chart.data.labels.length;
      const chartIdx = state.frames.length > 1 ? Math.round((idx / (state.frames.length - 1)) * (n - 1)) : 0;
      const radii = Array.from({ length: n }, (_, k) => (k === chartIdx ? 6 : 2));
      chart.data.datasets[0].pointRadius = radii;
      chart.data.datasets[1].pointRadius = radii;
      chart.data.datasets[0].pointBackgroundColor = Array.from({ length: n }, (_, k) => (k === chartIdx ? '#2563eb' : '#09090b'));
      chart.data.datasets[1].pointBackgroundColor = Array.from({ length: n }, (_, k) => (k === chartIdx ? '#2563eb' : '#10b981'));
      chart.update('none');
    }
  }
  $$('.tl-tick').forEach(n => n.classList.toggle('is-active', n.dataset.frameId === f.id));
  const hitEv = (state.events || []).find(e => e.status === 'open' && (e.frame_ids || []).includes(f.id));
  if (hitEv) {
    const firstTime = !_seenLiveAlertIds.has(hitEv.id);
    if (firstTime) {
      _seenLiveAlertIds.add(hitEv.id);
      triggerLiveAlertFeedback(hitEv, { showToast: true });
    } else {
      $$('.inbox-card').forEach(c => c.classList.toggle('is-selected', c.dataset.eventId === hitEv.id));
    }
  }
}
function _videoLoop() {
  const v = $('#heroVideo');
  if (v && !v.paused && !v.ended && v.style.display !== 'none') {
    syncVideoOverlay();
    _rafId = requestAnimationFrame(_videoLoop);
  } else {
    _rafId = null;
  }
}
const _seenLiveAlertIds = new Set();
$('#heroVideo')?.addEventListener('play', () => { if (!_rafId) _rafId = requestAnimationFrame(_videoLoop); });
$('#heroVideo')?.addEventListener('seeked', syncVideoOverlay);
$('#heroVideo')?.addEventListener('ended', () => _seenLiveAlertIds.clear());

// Toggle native 30 FPS MP4 vs YOLO-annotated Snapshot Canvas
$('#toggleVideoMode')?.addEventListener('click', () => {
  const heroVideo = $('#heroVideo');
  const heroCanvas = $('#heroCanvas');
  const btn = $('#toggleVideoMode');
  if (heroVideo.style.display === 'none') {
    clearInterval(state.playTimer); state.playTimer = null;
    heroCanvas.style.display = 'none';
    heroVideo.style.display = 'block';
    const ov = $('#heroOverlay'); if (ov) ov.style.display = 'block';
    heroVideo.play().catch(() => {});
    btn.textContent = '◎ Snapshots';
  } else {
    heroVideo.pause();
    heroVideo.style.display = 'none';
    const ov = $('#heroOverlay'); if (ov) ov.style.display = 'none';
    heroCanvas.style.display = 'block';
    btn.textContent = '▶ 30 FPS Video';
  }
});

// Expandable / maximizable Perimeter Map
$('#toggleMapExpand')?.addEventListener('click', () => {
  const card = $('#mapCard');
  const expanded = card.classList.toggle('is-expanded');
  const btn = $('#toggleMapExpand');
  btn.innerHTML = expanded
    ? '<i data-lucide="minimize-2" style="width:13px;height:13px;"></i>'
    : '<i data-lucide="maximize-2" style="width:13px;height:13px;"></i>';
  btn.title = expanded ? 'Collapse map' : 'Expand map';
  refreshIcons();
  if (map) setTimeout(() => map.invalidateSize(), 120);
});

// Vibrant Midnight Indigo <-> Light Slate theme switcher
$('#themeBtn')?.addEventListener('click', () => {
  const root = document.documentElement;
  const next = root.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
  root.setAttribute('data-theme', next);
  toast(next === 'light' ? 'Light theme active' : 'Midnight theme active');
});
