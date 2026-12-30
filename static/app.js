const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const state = {
  tab: 'overview',
  sessionId: '',
  alertStatus: 'open',
  site: null,
  pollTimer: null,
};

let map = null;
let mapLayer = null;
let telemetryChart = null;
let searchTimer = null;
let toastTimer = null;

function esc(value = '') {
  return String(value).replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

function fmtTime(value, withDate = true) {
  if (!value) return '—';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString([], withDate
    ? { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }
    : { hour: '2-digit', minute: '2-digit' });
}

function toast(msg, duration = 3000) {
  const el = $('#toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), duration);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

function switchTab(tabName) {
  state.tab = tabName;
  $$('.nav-tab').forEach(btn => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-selected', String(active));
  });
  $$('.view').forEach(view => {
    view.classList.toggle('is-active', view.id === `view-${tabName}`);
  });
  if (tabName === 'overview' && map) {
    setTimeout(() => map.invalidateSize(), 60);
  }
  if (tabName === 'alerts') loadAlerts();
  if (tabName === 'evidence') loadFrames();
  if (tabName === 'report') loadReport();
}

function qsSession(extra = {}) {
  const p = new URLSearchParams();
  if (state.sessionId) p.set('session_id', state.sessionId);
  Object.entries(extra).forEach(([k, v]) => {
    if (v !== '' && v != null) p.set(k, String(v));
  });
  const str = p.toString();
  return str ? `?${str}` : '';
}

async function loadOverview() {
  try {
    const [ov, tel] = await Promise.all([
      api(`/api/overview${qsSession()}`),
      api(`/api/telemetry${qsSession()}`),
    ]);
    state.site = ov.site || null;
    populateSessions(ov.sessions || []);

    $('#siteTitle').textContent = ov.site?.name || 'Property overview';
    $('#shiftSummary').textContent = ov.summary || 'No patrol observations recorded yet.';

    // Honest, calm visual AI badge (no alarming red/amber error wall)
    const det = ov.detector || {};
    const liveAi = Boolean(det.available && det.mode === 'yolo');
    $('#visionDot').classList.toggle('demo', !liveAi);
    $('#visionLabel').textContent = liveAi
      ? `Detection: ${(det.model || 'YOLO').toUpperCase()} (${det.device || 'CPU'})`
      : 'Detection: Sample / metadata mode';

    $('#assistantModeChip').textContent = ov.assistant?.available
      ? `Local LLM: ${ov.assistant.model}`
      : 'Grounded local mode';

    // KPIs
    $('#kpiOpen').textContent = ov.open_events;
    $('#kpiOpen').classList.toggle('is-alert', ov.open_events > 0);
    $('#kpiOpenMeta').textContent = ov.open_events === 0 ? 'All clear' : 'Awaiting operator review';
    $('#kpiFrames').textContent = ov.frames;
    $('#kpiObjects').textContent = ov.objects;

    const badgeAlerts = $('#badgeAlerts');
    badgeAlerts.textContent = ov.open_events;
    badgeAlerts.classList.toggle('has-alert', ov.open_events > 0);
    $('#badgeFrames').textContent = ov.frames;

    const t = ov.telemetry;
    if (t) {
      $('#kpiDrone').textContent = t.status ? t.status.charAt(0).toUpperCase() + t.status.slice(1) : 'Active';
      const hasGps = Number.isFinite(Number(t.latitude)) && Number.isFinite(Number(t.longitude));
      $('#kpiTelemetry').textContent = hasGps ? `Updated ${fmtTime(t.timestamp, false)}` : 'GPS signal unavailable';
      $('#mapCoord').textContent = hasGps ? `${Number(t.latitude).toFixed(5)}°, ${Number(t.longitude).toFixed(5)}°` : 'No GPS fix';
      $('#flightMetrics').textContent = `Altitude ${t.altitude ?? '—'} m · Speed ${t.speed ?? '—'} m/s`;
    } else {
      $('#kpiDrone').textContent = 'Standby';
      $('#kpiTelemetry').textContent = 'No telemetry yet';
      $('#mapCoord').textContent = 'No GPS fix';
      $('#flightMetrics').textContent = 'Altitude — · Speed —';
    }

    renderMap(tel, ov.events || []);
    renderChart(tel);

    const openEvents = (ov.events || []).filter(e => e.status === 'open').slice(0, 3);
    renderAlertContainer($('#overviewAlerts'), openEvents, 'No open alerts — all clear.');
    renderObjectMix(ov.labels || []);
  } catch (err) {
    toast(`Could not load overview: ${err.message}`, 4500);
  }
}

function populateSessions(sessions = []) {
  const select = $('#sessionSelect');
  const html = ['<option value="">All patrols</option>']
    .concat(sessions.map(s => `<option value="${esc(s.id)}">${esc(s.name)}</option>`))
    .join('');
  if (select.innerHTML !== html) select.innerHTML = html;
  select.value = state.sessionId;
}

function renderMap(telemetry = [], events = []) {
  const el = $('#liveMap');
  if (!el || typeof window.L === 'undefined') return;
  const pts = telemetry
    .map(t => ({ lat: Number(t.latitude), lon: Number(t.longitude), alt: t.altitude, speed: t.speed, ts: t.timestamp }))
    .filter(p => Number.isFinite(p.lat) && Number.isFinite(p.lon));

  const fallback = state.site ? [state.site.lat, state.site.lon] : [0, 0];
  const center = pts.length ? [pts[pts.length - 1].lat, pts[pts.length - 1].lon] : fallback;

  if (!map) {
    map = L.map(el, { zoomControl: true }).setView(center, 16);
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; OpenStreetMap',
    }).addTo(map);
    mapLayer = L.layerGroup().addTo(map);
  }

  mapLayer.clearLayers();
  const bounds = [];

  if (pts.length) {
    const coords = pts.map(p => [p.lat, p.lon]);
    L.polyline(coords, { color: '#2563eb', weight: 3, dashArray: '6 5' }).addTo(mapLayer);
    coords.forEach(c => bounds.push(c));

    L.circleMarker(coords[0], {
      radius: 7, color: '#fff', weight: 2, fillColor: '#059669', fillOpacity: 1,
    }).bindPopup(`<b>Dock A</b><br>${esc(fmtTime(pts[0].ts))}`).addTo(mapLayer);

    const last = pts[pts.length - 1];
    L.circleMarker([last.lat, last.lon], {
      radius: 8, color: '#fff', weight: 2.5, fillColor: '#2563eb', fillOpacity: 1,
    }).bindPopup(`<b>Drone</b><br>${last.alt ?? '—'} m · ${last.speed ?? '—'} m/s`).addTo(mapLayer);
  }

  events.filter(e => e.status === 'open').forEach(ev => {
    const lat = Number(ev.latitude);
    const lon = Number(ev.longitude);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
    L.circleMarker([lat, lon], {
      radius: ev.severity === 'high' ? 8 : 6,
      color: '#fff', weight: 1.5,
      fillColor: ev.severity === 'high' ? '#dc2626' : '#d97706',
      fillOpacity: 0.95,
    }).bindPopup(`<b>${esc(ev.title)}</b><br>${esc(ev.severity.toUpperCase())}`).addTo(mapLayer);
    bounds.push([lat, lon]);
  });

  if (bounds.length > 1) map.fitBounds(bounds, { padding: [28, 28], maxZoom: 17 });
  else map.setView(center, 16);
}

function renderChart(series = []) {
  $('#chartCount').textContent = `${series.length} reading${series.length === 1 ? '' : 's'}`;
  const canvas = $('#telemetryChart');
  if (!canvas || typeof window.Chart === 'undefined') return;
  const recent = series.slice(-24);
  const labels = recent.map(r => fmtTime(r.timestamp, false));
  const altitudes = recent.map(r => r.altitude);
  const speeds = recent.map(r => r.speed);

  // Honest axis ranges so tiny 0.15 m/s noise doesn't look like a dramatic dive!
  const maxAlt = Math.max(60, ...altitudes.filter(Number.isFinite).map(v => v * 1.25));
  const maxSpd = Math.max(10, ...speeds.filter(Number.isFinite).map(v => v * 1.5));

  if (telemetryChart) {
    telemetryChart.data.labels = labels;
    telemetryChart.data.datasets[0].data = altitudes;
    telemetryChart.data.datasets[1].data = speeds;
    telemetryChart.options.scales.yAlt.max = Math.ceil(maxAlt / 10) * 10;
    telemetryChart.options.scales.ySpd.max = Math.ceil(maxSpd);
    telemetryChart.update();
    return;
  }

  telemetryChart = new Chart(canvas, {
    type: 'line',
    data: {
      labels,
      datasets: [
        {
          label: 'Altitude (m)',
          data: altitudes,
          borderColor: '#2563eb',
          backgroundColor: 'rgba(37,99,235,0.08)',
          fill: true,
          tension: 0.25,
          yAxisID: 'yAlt',
          pointRadius: 3,
        },
        {
          label: 'Speed (m/s)',
          data: speeds,
          borderColor: '#059669',
          backgroundColor: 'transparent',
          tension: 0.25,
          yAxisID: 'ySpd',
          pointRadius: 3,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: { legend: { position: 'bottom', labels: { boxWidth: 10, font: { size: 11 } } } },
      scales: {
        x: { grid: { display: false }, ticks: { font: { size: 10 }, maxTicksLimit: 6 } },
        yAlt: { position: 'left', min: 0, max: Math.ceil(maxAlt / 10) * 10, ticks: { font: { size: 10 } }, title: { display: true, text: 'm', font: { size: 10 } } },
        ySpd: { position: 'right', min: 0, max: Math.ceil(maxSpd), grid: { display: false }, ticks: { font: { size: 10 } }, title: { display: true, text: 'm/s', font: { size: 10 } } },
      },
    },
  });
}

function renderObjectMix(labels = []) {
  const total = labels.reduce((s, x) => s + Number(x.count || 0), 0);
  $('#mixTotal').textContent = `${total} total`;
  const box = $('#objectMix');
  if (!labels.length) {
    box.innerHTML = '<div class="card-sub" style="grid-column:1/-1;">No objects logged yet.</div>';
    return;
  }
  const max = Math.max(...labels.map(x => Number(x.count || 0)), 1);
  box.innerHTML = labels.slice(0, 6).map(x => {
    const pct = Math.max(4, Math.round((Number(x.count) / max) * 100));
    return `<div><div class="mix-top"><span>${esc(x.label)}</span><b>${x.count}</b></div><div class="mix-track"><div class="mix-fill" style="width:${pct}%"></div></div></div>`;
  }).join('');
}

function renderEvidenceChips(ev) {
  const items = ev.evidence_frames || [];
  if (!items.length) return '';
  return `<div class="chip-row">${items.slice(0, 4).map(f =>
    `<button type="button" class="evidence-chip" data-frame-id="${esc(f.frame_id)}">${esc(fmtTime(f.timestamp, false))} · ${esc(f.zone)} · ${esc(f.objects)}</button>`
  ).join('')}</div>`;
}

function renderAlertContainer(container, events, emptyText) {
  if (!events.length) {
    container.innerHTML = `<div class="empty-state">${esc(emptyText)}</div>`;
    return;
  }
  container.innerHTML = events.map(ev => {
    const sev = ['high', 'medium', 'low'].includes(ev.severity) ? ev.severity : 'medium';
    const resolved = ev.status !== 'open';
    const reviewedNote = ev.updated_at && resolved ? `<span>Reviewed ${esc(fmtTime(ev.updated_at))}</span>` : '';
    return `<article class="alert-item ${resolved ? 'is-resolved' : ''}">
      <div class="alert-icon ${sev}"><svg class="icon"><use href="#i-alert"/></svg></div>
      <div>
        <div class="alert-title">
          ${esc(ev.title)}
          ${resolved ? `<span class="badge ${ev.status === 'acknowledged' ? 'badge-ok' : 'badge-neutral'}">${esc(ev.status)}</span>` : ''}
        </div>
        <div class="alert-detail">${esc(ev.detail)}</div>
        <div class="alert-meta">
          <span>${esc(fmtTime(ev.created_at))}</span>
          <span>Risk ${ev.risk_score}/100</span>
          ${reviewedNote}
        </div>
        ${renderEvidenceChips(ev)}
        <div class="alert-actions">
          ${ev.status !== 'acknowledged' ? `<button type="button" class="btn btn-sm btn-ok" data-event-id="${esc(ev.id)}" data-status="acknowledged"><svg class="icon"><use href="#i-check"/></svg>Acknowledge</button>` : ''}
          ${ev.status !== 'dismissed' ? `<button type="button" class="btn btn-sm" data-event-id="${esc(ev.id)}" data-status="dismissed">Dismiss</button>` : ''}
          ${resolved ? `<button type="button" class="btn btn-sm" data-event-id="${esc(ev.id)}" data-status="open">Reopen</button>` : ''}
        </div>
      </div>
      <span class="badge badge-${sev}">${esc(sev)}</span>
    </article>`;
  }).join('');
}

async function loadAlerts() {
  try {
    const list = await api(`/api/events${qsSession({ status: state.alertStatus })}`);
    const emptyMsg = state.alertStatus === 'open'
      ? 'No open alerts awaiting review.'
      : `No ${state.alertStatus || ''} alerts found.`;
    renderAlertContainer($('#alertsList'), list, emptyMsg);
  } catch (err) {
    toast(`Could not load alerts: ${err.message}`, 4500);
  }
}

async function loadFrames() {
  try {
    const afterRaw = $('#afterInput').value;
    const beforeRaw = $('#beforeInput').value;
    const frames = await api(`/api/frames${qsSession({
      q: $('#searchInput').value.trim(),
      object: $('#objectFilter').value,
      event: $('#eventFilter').value,
      after: afterRaw ? new Date(afterRaw).toISOString() : '',
      before: beforeRaw ? new Date(beforeRaw).toISOString() : '',
      limit: 60,
    })}`);
    $('#evidenceCount').textContent = `${frames.length} frame${frames.length === 1 ? '' : 's'}`;
    const grid = $('#frameGrid');
    if (!frames.length) {
      grid.innerHTML = '<div class="empty-state" style="grid-column:1/-1;">No frames match your filters. Try clearing the search or date range.</div>';
      return;
    }
    grid.innerHTML = frames.map(f => {
      const label = f.objects || 'Unclassified';
      const icon = /person/i.test(label) ? 'i-person' : /car|truck|bus|motorcycle/i.test(label) ? 'i-car' : 'i-frames';
      const media = f.image_path
        ? `<img loading="lazy" src="/api/frames/${encodeURIComponent(f.id)}/image" alt="${esc(label)}">`
        : `<svg class="icon" style="width:28px;height:28px;"><use href="#${icon}"/></svg>`;
      return `<button type="button" class="frame-card" data-frame-id="${esc(f.id)}">
        <div class="frame-thumb">${media}</div>
        <div class="frame-title"><span>${esc(label)}</span><span class="badge badge-neutral">${esc(f.zone || 'Perimeter')}</span></div>
        <div class="frame-desc">${esc(f.description)}</div>
        <div class="frame-foot"><span>${esc(fmtTime(f.timestamp))}</span><span>${esc(f.source === 'simulated' ? 'Sample data' : 'Uploaded video')}</span></div>
      </button>`;
    }).join('');
  } catch (err) {
    toast(`Could not search frames: ${err.message}`, 4500);
  }
}

function drawBoxes(canvas, url, details = []) {
  const ctx = canvas.getContext('2d');
  const img = new Image();
  img.onload = () => {
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    ctx.drawImage(img, 0, 0);
    details.forEach(o => {
      if (!Array.isArray(o.bbox) || o.bbox.length !== 4) return;
      const [x1, y1, x2, y2] = o.bbox;
      ctx.strokeStyle = o.label.toLowerCase() === 'person' ? '#dc2626' : '#2563eb';
      ctx.lineWidth = Math.max(2, img.naturalWidth / 240);
      ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
      const text = `${o.label} ${Math.round((o.confidence || 0) * 100)}%`;
      ctx.font = `bold ${Math.max(12, img.naturalWidth / 45)}px sans-serif`;
      const w = ctx.measureText(text).width + 8;
      ctx.fillStyle = ctx.strokeStyle;
      ctx.fillRect(x1, Math.max(0, y1 - 22), w, 22);
      ctx.fillStyle = '#fff';
      ctx.fillText(text, x1 + 4, Math.max(15, y1 - 6));
    });
  };
  img.src = url;
}

async function openFrameModal(id) {
  try {
    const f = await api(`/api/frames/${encodeURIComponent(id)}`);
    $('#modalTitle').textContent = `${f.objects || 'Unclassified'} · ${f.zone || 'Perimeter'}`;
    const media = f.has_image
      ? '<div class="canvas-wrap"><canvas id="modalCanvas"></canvas></div>'
      : '<div class="no-media">No image stored for this sample observation. Upload a video clip to inspect real frames with bounding boxes.</div>';
    const detections = (f.objects_detail || [])
      .map(o => `${esc(o.label)} (${Math.round((o.confidence || 0) * 100)}%)`)
      .join(', ') || 'None';
    $('#modalBody').innerHTML = `${media}
      <div class="meta-grid">
        <div class="meta-box"><span>Observed</span><b>${esc(fmtTime(f.timestamp))}</b></div>
        <div class="meta-box"><span>Zone</span><b>${esc(f.zone || 'Perimeter')}</b></div>
        <div class="meta-box"><span>Detections</span><b>${detections}</b></div>
        <div class="meta-box"><span>Source</span><b>${esc(f.source === 'simulated' ? 'Sample data' : 'Uploaded video')}</b></div>
        <div class="meta-box meta-wide"><span>Description</span><b>${esc(f.description)}</b></div>
        ${f.latitude != null ? `<div class="meta-box meta-wide"><span>Telemetry</span><b>${Number(f.latitude).toFixed(5)}°, ${Number(f.longitude).toFixed(5)}° · Alt ${f.altitude ?? '—'} m · Speed ${f.speed ?? '—'} m/s</b></div>` : ''}
      </div>`;
    $('#frameModal').showModal();
    if (f.has_image) drawBoxes($('#modalCanvas'), `/api/frames/${encodeURIComponent(id)}/image`, f.objects_detail || []);
  } catch (err) {
    toast(`Could not load frame: ${err.message}`, 4500);
  }
}

async function sendChat(question) {
  const clean = question.trim();
  if (!clean) return;
  const stream = $('#chatStream');
  stream.insertAdjacentHTML('beforeend', `<div class="chat-msg user"><strong>You</strong>${esc(clean)}</div>`);
  const pending = document.createElement('div');
  pending.className = 'chat-msg assistant';
  pending.innerHTML = '<strong>Aegis Assistant</strong>Searching patrol evidence…';
  stream.appendChild(pending);
  $('#chatInput').value = '';
  stream.scrollTop = stream.scrollHeight;
  try {
    const res = await api('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: clean, session_id: state.sessionId }),
    });
    const chips = (res.evidence || []).slice(0, 6).map(e =>
      `<button type="button" class="evidence-chip" data-frame-id="${esc(e.frame_id)}">${esc(fmtTime(e.timestamp, false))} · ${esc(e.zone || 'Perimeter')} · ${esc(e.objects || 'Frame')}</button>`
    ).join('');
    const traceHtml = (res.trace || []).length
      ? `<details class="trace-box"><summary>How this was checked (${res.trace.length} step${res.trace.length === 1 ? '' : 's'})</summary>${res.trace.map(t => `<div><code>${esc(t.tool)}</code> → ${t.results} result(s)</div>`).join('')}</details>`
      : '';
    pending.innerHTML = `<strong>Aegis Assistant</strong>${esc(res.answer)}${chips ? `<div class="chip-row">${chips}</div>` : ''}${traceHtml}`;
  } catch (err) {
    pending.innerHTML = `<strong>Aegis Assistant</strong>Error: ${esc(err.message)}`;
  }
  stream.scrollTop = stream.scrollHeight;
}

async function loadReport() {
  try {
    const r = await api(`/api/report${qsSession()}`);
    const objSummary = (r.object_counts || []).map(x => `${esc(x.label)} (${x.count})`).join(', ') || 'None';
    $('#reportCard').innerHTML = `
      <div class="card-head">
        <h2>${state.sessionId ? 'Selected patrol briefing' : 'All patrols briefing'}</h2>
        <span class="card-sub">Generated ${esc(fmtTime(r.generated_at))}</span>
      </div>
      <p style="font-size:14px;margin:0 0 12px;">${esc(r.one_sentence_summary)}</p>
      <div class="report-metrics">
        <div class="report-metric"><b>${r.frames}</b><span>Frames</span></div>
        <div class="report-metric"><b>${r.objects}</b><span>Detections</span></div>
        <div class="report-metric"><b>${r.open_events}</b><span>Open alerts</span></div>
        <div class="report-metric"><b>${r.acknowledged_events}</b><span>Reviewed</span></div>
      </div>
      <p style="font-size:13px;"><b>Objects observed:</b> ${objSummary}</p>
      <h3 style="font-size:13px;margin:14px 0 6px;">Recommended actions</h3>
      <ul class="rec-list">${(r.recommendations || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul>`;
  } catch (err) {
    toast(`Could not load report: ${err.message}`, 4500);
  }
}

function pollJob(sessionId, filename) {
  const banner = $('#jobBanner');
  banner.hidden = false;
  $('#jobText').textContent = `Processing "${filename}" in the background…`;
  clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    try {
      const s = await api(`/api/sessions/${encodeURIComponent(sessionId)}`);
      if (s.status === 'complete') {
        clearInterval(state.pollTimer);
        banner.hidden = true;
        toast(`Finished indexing ${s.frames} frame(s) from "${filename}"`);
        state.sessionId = sessionId;
        refreshAll();
      } else if (s.status === 'failed') {
        clearInterval(state.pollTimer);
        banner.hidden = true;
        toast(`Processing failed for "${filename}"`, 5000);
      }
    } catch {
      clearInterval(state.pollTimer);
      banner.hidden = true;
    }
  }, 1500);
}

async function refreshAll() {
  await loadOverview();
  if (state.tab === 'alerts') loadAlerts();
  if (state.tab === 'evidence') loadFrames();
  if (state.tab === 'report') loadReport();
}

// Event bindings
$$('.nav-tab').forEach(btn => btn.addEventListener('click', () => switchTab(btn.dataset.tab)));
document.addEventListener('click', async e => {
  const link = e.target.closest('[data-tab-link]');
  if (link) { e.preventDefault(); switchTab(link.dataset.tabLink); return; }

  const frameBtn = e.target.closest('[data-frame-id]');
  if (frameBtn) { openFrameModal(frameBtn.dataset.frameId); return; }

  const statusBtn = e.target.closest('[data-event-id]');
  if (statusBtn) {
    try {
      await api(`/api/events/${encodeURIComponent(statusBtn.dataset.eventId)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: statusBtn.dataset.status }),
      });
      toast(`Alert marked as ${statusBtn.dataset.status}`);
      await refreshAll();
    } catch (err) {
      toast(`Could not update alert: ${err.message}`, 4500);
    }
    return;
  }

  const promptBtn = e.target.closest('[data-prompt]');
  if (promptBtn) { sendChat(promptBtn.dataset.prompt); return; }

  // Close demo menu on outside click
  if (!e.target.closest('.menu-wrap')) {
    $('#demoMenu').hidden = true;
    $('#demoMenuBtn').setAttribute('aria-expanded', 'false');
  }
});

$('#demoMenuBtn').addEventListener('click', () => {
  const menu = $('#demoMenu');
  menu.hidden = !menu.hidden;
  $('#demoMenuBtn').setAttribute('aria-expanded', String(!menu.hidden));
});

$$('#demoMenu [data-scenario]').forEach(btn => btn.addEventListener('click', async () => {
  $('#demoMenu').hidden = true;
  try {
    const res = await api(`/api/simulate?scenario=${encodeURIComponent(btn.dataset.scenario)}`, { method: 'POST' });
    const count = (res.events_created || []).length;
    toast(count ? `Simulation complete (${count} new alert(s))` : 'Simulated event recorded');
    await refreshAll();
  } catch (err) {
    toast(`Simulation failed: ${err.message}`, 4500);
  }
}));

$('#sessionSelect').addEventListener('change', e => {
  state.sessionId = e.target.value;
  refreshAll();
});

$$('.seg-btn[data-alert-status]').forEach(btn => btn.addEventListener('click', () => {
  $$('.seg-btn').forEach(b => b.classList.remove('is-active'));
  btn.classList.add('is-active');
  state.alertStatus = btn.dataset.alertStatus;
  loadAlerts();
}));

$('#searchInput').addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(loadFrames, 180);
});
['#objectFilter', '#eventFilter', '#afterInput', '#beforeInput'].forEach(sel => {
  $(sel).addEventListener('change', loadFrames);
});
$('#clearFilters').addEventListener('click', () => {
  $('#searchInput').value = '';
  $('#objectFilter').value = '';
  $('#eventFilter').value = '';
  $('#afterInput').value = '';
  $('#beforeInput').value = '';
  loadFrames();
});

$('#chatForm').addEventListener('submit', e => { e.preventDefault(); sendChat($('#chatInput').value); });
$('#refreshReport').addEventListener('click', loadReport);
$('#printReport').addEventListener('click', () => window.print());
$('#closeModal').addEventListener('click', () => $('#frameModal').close());
$('#frameModal').addEventListener('click', e => { if (e.target === $('#frameModal')) $('#frameModal').close(); });

$('#videoFile').addEventListener('change', async e => {
  const file = e.target.files?.[0];
  if (!file) return;
  try {
    const body = new FormData();
    body.append('file', file);
    const res = await api('/api/upload', { method: 'POST', body });
    pollJob(res.session_id, file.name);
  } catch (err) {
    toast(`Upload failed: ${err.message}`, 4500);
  } finally {
    e.target.value = '';
  }
});

document.addEventListener('keydown', e => {
  const typing = ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName);
  if (e.key === '/' && !typing) {
    e.preventDefault();
    switchTab('evidence');
    $('#searchInput').focus();
  }
});

refreshAll();

// Live SSE push (replaces blind polling)
if (typeof window.EventSource !== 'undefined') {
  const es = new EventSource('/api/stream');
  es.onmessage = event => {
    try {
      const msg = JSON.parse(event.data);
      if (['telemetry', 'alert_updated', 'simulation', 'upload_complete'].includes(msg.type)) {
        refreshAll();
      }
    } catch {
      // Ignore keepalive or non-JSON frames
    }
  };
}
