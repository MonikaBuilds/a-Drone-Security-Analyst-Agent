const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

let activeFilter = '';
let activeSession = '';
let searchTimer;
let toastTimer;

let leafletMap = null;
let leafletLayer = null;
let telemetryChart = null;

function esc(value = '') {
  return String(value).replace(/[&<>"']/g, char => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]
  ));
}

function formattedTime(value, includeDate = true) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString([], includeDate
    ? { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }
    : { hour: '2-digit', minute: '2-digit' });
}

function safeJsonArray(value) {
  if (Array.isArray(value)) return value;
  try {
    const parsed = JSON.parse(value || '[]');
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function toast(message) {
  const node = $('#toast');
  node.textContent = message;
  node.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.classList.remove('show'), 2800);
}

function setButtonBusy(button, busy, busyText = 'Working…') {
  if (busy) {
    button.dataset.originalText = button.innerHTML;
    button.innerHTML = `<span class="spinner" aria-hidden="true"></span>${esc(busyText)}`;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
  } else {
    button.innerHTML = button.dataset.originalText || button.innerHTML;
    button.disabled = false;
    button.removeAttribute('aria-busy');
  }
}

async function getJson(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

async function loadDashboard() {
  const refresh = $('#refresh');
  refresh.disabled = true;
  try {
    const qs = activeSession ? `?session_id=${encodeURIComponent(activeSession)}` : '';
    const [data, telSeries] = await Promise.all([
      getJson(`/api/overview${qs}`),
      getJson(`/api/telemetry${qs}`),
    ]);
    populateSessionSelect(data.sessions || []);
    const openCount = (data.events || []).filter(e => (e.status || 'open') === 'open').length;
    $('#mFrames').textContent = data.frames;
    $('#mObjects').textContent = data.objects;
    $('#mEvents').textContent = openCount;
    $('#frameNav').textContent = data.frames;
    $('#eventNav').textContent = openCount;
    $('#contextCount').textContent = `${data.frames} indexed frames`;
    renderDetector(data.detector);
    renderSummary(data.summary, data.assistant);
    renderTelemetry(data.telemetry);
    renderMap(telSeries, data.events || []);
    renderTelemetryChart(telSeries);
    renderEvents(data.events || []);
    renderObjectBreakdown(data.labels || []);
    await loadFrames();
  } catch (error) {
    toast(`Dashboard refresh failed: ${error.message}`);
  } finally {
    refresh.disabled = false;
  }
}

function populateSessionSelect(sessions = []) {
  const select = $('#sessionSelect');
  if (!select) return;
  const current = activeSession;
  const options = ['<option value="">All sessions</option>'].concat(
    sessions.map(s => `<option value="${esc(s.id)}">${esc(s.name)} (${esc(s.source)})</option>`)
  );
  select.innerHTML = options.join('');
  select.value = current;
}

function renderDetector(detector = {}) {
  const strip = $('#modelStrip');
  const configured = Boolean(detector.available && detector.mode === 'yolo');
  const modelName = detector.model ? String(detector.model).replace(/^yolo/i, 'YOLO') : 'YOLO';
  strip.classList.toggle('is-unavailable', !configured);
  $('#detectorTitle').textContent = configured ? `${modelName} object detection ready` : 'YOLO model not configured';
  $('#detectorMessage').textContent = detector.message || 'Video frames are indexed without claiming object detections.';
  $('#modelChip').textContent = configured ? `${modelName} · ${detector.device || 'READY'}` : 'NO MODEL';
}

function renderSummary(summaryText = '', assistant = {}) {
  const node = $('#oneSentenceSummary');
  if (node) node.textContent = summaryText || 'No indexed observations yet.';
  const chip = $('#assistantChip');
  if (chip) chip.textContent = assistant.available ? `OLLAMA · ${assistant.model || 'LOCAL'}` : 'FREE · LOCAL';
}

function renderTelemetry(item) {
  if (!item) {
    $('#mDrone').textContent = 'Standby';
    $('#mCoords').textContent = 'No telemetry received';
    $('#mapCoord').textContent = 'Waiting for GPS position';
    $('#feedState').textContent = 'AWAITING TELEMETRY';
    $('#altitude').innerHTML = '— <small>m</small>';
    $('#speed').innerHTML = '— <small>m/s</small>';
    $('#flightStatus').textContent = 'Standby';
    $('#telemetrySource').textContent = '—';
    return;
  }
  const lat = Number(item.latitude);
  const lon = Number(item.longitude);
  const hasGps = Number.isFinite(lat) && Number.isFinite(lon);
  const status = item.status || 'Unknown';
  $('#mDrone').textContent = status;
  $('#mCoords').textContent = hasGps ? `${lat.toFixed(4)}, ${lon.toFixed(4)}` : 'GPS unavailable';
  $('#mapCoord').textContent = hasGps ? `${lat.toFixed(5)}°, ${lon.toFixed(5)}°` : 'GPS position unavailable';
  $('#feedState').textContent = status.toUpperCase();
  $('#altitude').innerHTML = `${item.altitude ?? '—'} <small>m</small>`;
  $('#speed').innerHTML = `${item.speed ?? '—'} <small>m/s</small>`;
  $('#flightStatus').textContent = status;
  $('#telemetrySource').textContent = item.source || '—';
}

function renderMap(telemetrySeries = [], events = []) {
  const mapEl = $('#liveMap');
  if (!mapEl) return;
  if (typeof window.L === 'undefined') {
    mapEl.innerHTML = '<div class="event-empty" style="padding:24px;text-align:center;">Map library unavailable offline. GPS coordinates are displayed below.</div>';
    return;
  }
  const pts = telemetrySeries
    .map(t => ({ lat: Number(t.latitude), lon: Number(t.longitude), ts: t.timestamp, alt: t.altitude, speed: t.speed }))
    .filter(p => Number.isFinite(p.lat) && Number.isFinite(p.lon));

  const fallbackCenter = [37.4220, -122.0841];
  const center = pts.length ? [pts[pts.length - 1].lat, pts[pts.length - 1].lon] : fallbackCenter;

  if (!leafletMap) {
    leafletMap = L.map(mapEl, { zoomControl: true, attributionControl: true }).setView(center, 16);
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; OpenStreetMap',
    }).addTo(leafletMap);
    leafletLayer = L.layerGroup().addTo(leafletMap);
  }

  leafletLayer.clearLayers();
  const bounds = [];

  if (pts.length) {
    const latlngs = pts.map(p => [p.lat, p.lon]);
    L.polyline(latlngs, { color: '#315eea', weight: 3, dashArray: '6 5' }).addTo(leafletLayer);
    latlngs.forEach(ll => bounds.push(ll));

    // Dock A (first point)
    L.circleMarker(latlngs[0], {
      radius: 7, color: '#ffffff', weight: 2, fillColor: '#067647', fillOpacity: 1,
    }).bindPopup(`<b>Dock A</b><br>${esc(formattedTime(pts[0].ts))}`).addTo(leafletLayer);

    // Current Drone position (latest point)
    const latest = pts[pts.length - 1];
    L.circleMarker([latest.lat, latest.lon], {
      radius: 9, color: '#ffffff', weight: 2.5, fillColor: '#315eea', fillOpacity: 1,
    }).bindPopup(`<b>Drone Position</b><br>Alt: ${latest.alt ?? '—'} m · Speed: ${latest.speed ?? '—'} m/s<br>${esc(formattedTime(latest.ts))}`).addTo(leafletLayer);
  }

  // Alert pins
  events.forEach(ev => {
    const lat = Number(ev.latitude);
    const lon = Number(ev.longitude);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
    const isHigh = String(ev.severity).toLowerCase() === 'high';
    L.circleMarker([lat, lon], {
      radius: isHigh ? 8 : 6,
      color: '#ffffff',
      weight: 1.5,
      fillColor: isHigh ? '#c43246' : '#d97706',
      fillOpacity: 0.9,
    }).bindPopup(`<b>${esc(ev.title)}</b><br>${esc(ev.severity.toUpperCase())} · Risk ${ev.risk_score}/100`).addTo(leafletLayer);
    bounds.push([lat, lon]);
  });

  if (bounds.length > 1) {
    leafletMap.fitBounds(bounds, { padding: [30, 30], maxZoom: 17 });
  } else {
    leafletMap.setView(center, 16);
  }
}

function renderTelemetryChart(series = []) {
  const canvas = $('#telemetryChart');
  const countNode = $('#telemetryPoints');
  if (countNode) countNode.textContent = `${series.length} reading${series.length === 1 ? '' : 's'}`;
  if (!canvas || typeof window.Chart === 'undefined') return;

  const recent = series.slice(-24);
  const labels = recent.map(r => formattedTime(r.timestamp, false));
  const altitudes = recent.map(r => r.altitude);
  const speeds = recent.map(r => r.speed);

  if (telemetryChart) {
    telemetryChart.data.labels = labels;
    telemetryChart.data.datasets[0].data = altitudes;
    telemetryChart.data.datasets[1].data = speeds;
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
          borderColor: '#315eea',
          backgroundColor: 'rgba(49, 94, 234, 0.1)',
          tension: 0.3,
          fill: true,
          yAxisID: 'yAlt',
          pointRadius: 3,
        },
        {
          label: 'Speed (m/s)',
          data: speeds,
          borderColor: '#067647',
          backgroundColor: 'transparent',
          tension: 0.3,
          yAxisID: 'ySpd',
          pointRadius: 3,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: { legend: { labels: { boxWidth: 10, font: { size: 10 } } } },
      scales: {
        x: { ticks: { font: { size: 9 }, maxTicksLimit: 6 }, grid: { display: false } },
        yAlt: { position: 'left', ticks: { font: { size: 9 } }, title: { display: true, text: 'm', font: { size: 9 } } },
        ySpd: { position: 'right', grid: { display: false }, ticks: { font: { size: 9 } }, title: { display: true, text: 'm/s', font: { size: 9 } } },
      },
    },
  });
}

function renderEvents(events = []) {
  const list = $('#eventList');
  if (!events.length) {
    list.innerHTML = '<div class="event-empty">No review events recorded. Rule matches will appear here with their supporting evidence.</div>';
    return;
  }
  list.innerHTML = events.slice(0, 6).map(event => {
    const severity = ['low', 'medium', 'high'].includes(String(event.severity).toLowerCase())
      ? String(event.severity).toLowerCase()
      : 'medium';
    const status = event.status || 'open';
    const frames = safeJsonArray(event.frame_ids);
    const statusBadge = status !== 'open'
      ? `<span class="status-pill ${esc(status)}">${esc(status)}</span>`
      : '';
    return `<article class="event-row is-${esc(status)}">
      <span class="event-symbol ${severity}" aria-hidden="true"><svg class="icon"><use href="#i-alert"/></svg></span>
      <div class="event-copy">
        <div class="event-title">${esc(event.title)} ${statusBadge}</div>
        <div class="event-detail">${esc(event.detail)}</div>
        <div class="event-time">
          <svg class="icon" aria-hidden="true"><use href="#i-clock"/></svg>${esc(formattedTime(event.created_at))}
          <span>·</span>Risk ${Number(event.risk_score) || 0}/100
          ${frames.length ? `<span>·</span>${frames.length} evidence frame${frames.length === 1 ? '' : 's'}` : ''}
        </div>
        ${frames.length ? `<div class="evidence-links">${frames.slice(0, 4).map(fid => `<button type="button" class="evidence-ref" data-frame-id="${esc(fid)}">${esc(fid)}</button>`).join('')}</div>` : ''}
        <div class="event-actions">
          ${status !== 'acknowledged' ? `<button type="button" class="event-action-btn ack" data-event-id="${esc(event.id)}" data-status="acknowledged"><svg class="icon"><use href="#i-check"/></svg>Acknowledge</button>` : ''}
          ${status !== 'dismissed' ? `<button type="button" class="event-action-btn" data-event-id="${esc(event.id)}" data-status="dismissed">Dismiss</button>` : ''}
          ${status !== 'open' ? `<button type="button" class="event-action-btn" data-event-id="${esc(event.id)}" data-status="open">Reopen</button>` : ''}
        </div>
      </div>
      <span class="severity ${severity}">${esc(severity)}</span>
    </article>`;
  }).join('') + '<div class="event-foot">Risk scores are rule-based prompts for human review.</div>';
}

function renderObjectBreakdown(labels = []) {
  const total = labels.reduce((sum, item) => sum + (Number(item.count) || 0), 0);
  $('#breakdownTotal').textContent = `${total} frame sighting${total === 1 ? '' : 's'}`;
  if (!labels.length) {
    $('#objectBreakdown').innerHTML = '<p class="breakdown-empty">Object labels will appear after model detections are indexed.</p>';
    return;
  }
  const max = Math.max(...labels.map(item => Number(item.count) || 0), 1);
  $('#objectBreakdown').innerHTML = labels.slice(0, 6).map(item => {
    const count = Number(item.count) || 0;
    const percent = Math.max(5, Math.round(count / max * 100));
    return `<div class="breakdown-item"><div class="breakdown-top"><span>${esc(item.label)}</span><b>${count}</b></div><div class="breakdown-track" role="progressbar" aria-label="${esc(item.label)} frame sightings" aria-valuemin="0" aria-valuemax="${max}" aria-valuenow="${count}"><i style="width:${percent}%"></i></div></div>`;
  }).join('');
}

async function loadFrames() {
  const query = $('#searchInput').value.trim();
  const eventVal = $('#eventFilter')?.value || '';
  const afterRaw = $('#afterInput')?.value || '';
  const beforeRaw = $('#beforeInput')?.value || '';
  const afterIso = afterRaw ? new Date(afterRaw).toISOString() : '';
  const beforeIso = beforeRaw ? new Date(beforeRaw).toISOString() : '';

  const params = new URLSearchParams({
    q: query,
    object: activeFilter,
    event: eventVal,
    after: afterIso,
    before: beforeIso,
    session_id: activeSession,
    limit: '60',
  });
  const frames = await getJson(`/api/frames?${params}`);
  $('#resultCount').textContent = `${frames.length} result${frames.length === 1 ? '' : 's'}`;
  const list = $('#frameList');
  if (!frames.length) {
    list.innerHTML = '<div class="event-empty">No matching frame evidence. Try another object, time range, or search term.</div>';
    $('#frameFoot').textContent = 'Search uses SQLite FTS5 descriptions, zones, and object labels';
    return;
  }
  list.innerHTML = frames.slice(0, 12).map(frame => {
    const objectNames = frame.objects || 'No object labels';
    const icon = /person/i.test(objectNames) ? 'i-person' : /car|truck|motorcycle|bus/i.test(objectNames) ? 'i-car' : 'i-frames';
    const thumb = frame.image_path
      ? `<img loading="lazy" src="/api/frames/${encodeURIComponent(frame.id)}/image" alt="Sampled video frame ${esc(frame.id)}">`
      : `<svg class="icon" aria-hidden="true"><use href="#${icon}"/></svg>`;
    return `<button class="frame-row" type="button" data-frame-id="${esc(frame.id)}" aria-label="Open frame ${esc(frame.id)}, ${esc(objectNames)}, ${esc(formattedTime(frame.timestamp))}">
      <span class="frame-thumb">${thumb}</span>
      <span class="frame-main"><b>${esc(objectNames)}</b><span>${esc(frame.description)}</span><span class="source">${esc(frame.source || 'unknown')}${frame.zone ? ` · ${esc(frame.zone)}` : ''}</span></span>
      <span class="frame-meta">${esc(formattedTime(frame.timestamp))}<br>${esc(frame.id.slice(-10))}</span>
    </button>`;
  }).join('');
  $('#frameFoot').textContent = `Showing ${Math.min(frames.length, 12)} of ${frames.length} indexed observations`;
}

function drawFrameWithBoxes(canvas, imageUrl, objectsDetail = []) {
  const ctx = canvas.getContext('2d');
  const img = new Image();
  img.onload = () => {
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    ctx.drawImage(img, 0, 0);
    objectsDetail.forEach(obj => {
      if (!Array.isArray(obj.bbox) || obj.bbox.length !== 4) return;
      const [x1, y1, x2, y2] = obj.bbox;
      ctx.strokeStyle = obj.label.toLowerCase() === 'person' ? '#ef4444' : '#315eea';
      ctx.lineWidth = Math.max(2, img.naturalWidth / 240);
      ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
      const caption = `${obj.label} ${Math.round((obj.confidence || 0) * 100)}%`;
      ctx.font = `bold ${Math.max(12, img.naturalWidth / 45)}px sans-serif`;
      const tw = ctx.measureText(caption).width + 8;
      ctx.fillStyle = ctx.strokeStyle;
      ctx.fillRect(x1, Math.max(0, y1 - 22), tw, 22);
      ctx.fillStyle = '#fff';
      ctx.fillText(caption, x1 + 4, Math.max(15, y1 - 6));
    });
  };
  img.src = imageUrl;
}

async function openFrame(id) {
  try {
    const frame = await getJson(`/api/frames/${encodeURIComponent(id)}`);
    const media = frame.has_image
      ? `<div class="dialog-canvas-wrap"><canvas id="bboxCanvas"></canvas></div>`
      : '<div class="no-frame-media">No image is stored for this observation. Simulated sample records contain text evidence only.</div>';
    const objBadges = (frame.objects_detail || [])
      .map(o => `${esc(o.label)} (${Math.round((o.confidence || 0) * 100)}%${o.track_id ? `, ${esc(o.track_id)}` : ''})`)
      .join(' · ');
    $('#dialogTitle').textContent = frame.objects || 'Unclassified frame';
    $('#dialogContent').innerHTML = `${media}<div class="dialog-meta">
      <div><span>FRAME ID</span><b>${esc(frame.id)}</b></div>
      <div><span>OBSERVED</span><b>${esc(formattedTime(frame.timestamp))}</b></div>
      <div><span>DETECTIONS</span><b>${objBadges || 'None'}</b></div>
      <div><span>SOURCE / ZONE</span><b>${esc(frame.source)}${frame.zone ? ` · ${esc(frame.zone)}` : ''}</b></div>
      <div style="grid-column: 1 / -1;"><span>DESCRIPTION</span><b>${esc(frame.description)}</b></div>
      ${frame.latitude != null ? `<div style="grid-column: 1 / -1;"><span>GPS CONTEXT</span><b>${Number(frame.latitude).toFixed(5)}, ${Number(frame.longitude).toFixed(5)} · Alt ${frame.altitude ?? '—'} m · Speed ${frame.speed ?? '—'} m/s</b></div>` : ''}
    </div>`;
    $('#frameDialog').showModal();
    if (frame.has_image) {
      drawFrameWithBoxes($('#bboxCanvas'), `/api/frames/${encodeURIComponent(id)}/image`, frame.objects_detail || []);
    }
  } catch (error) {
    toast(`Could not open frame: ${error.message}`);
  }
}

async function sendQuestion(question) {
  const clean = question.trim();
  if (!clean) return;
  const messages = $('#chatMessages');
  messages.insertAdjacentHTML('beforeend', `<div class="chat-entry user-entry"><div class="chat-content"><p>${esc(clean)}</p></div></div>`);
  const pendingId = `pending-${Date.now()}`;
  messages.insertAdjacentHTML('beforeend', `<div class="chat-entry assistant-entry" id="${pendingId}"><span class="chat-avatar"><svg class="icon" aria-hidden="true"><use href="#i-spark"/></svg></span><div class="chat-content"><b>Aegis analyst</b><p>Searching stored evidence…</p></div></div>`);
  $('#chatInput').value = '';
  messages.scrollTop = messages.scrollHeight;
  try {
    const result = await getJson('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: clean }),
    });
    const evidence = (result.evidence || []).slice(0, 6);
    const refs = evidence.length
      ? `<div class="evidence-links">Evidence ${evidence.map(item => `<button type="button" class="evidence-ref" data-frame-id="${esc(item.frame_id)}">${esc(item.frame_id)} · ${esc(formattedTime(item.timestamp, false))}</button>`).join('')}</div>`
      : '';
    $(`#${pendingId}`).innerHTML = `<span class="chat-avatar"><svg class="icon" aria-hidden="true"><use href="#i-spark"/></svg></span><div class="chat-content"><b>Aegis analyst</b><p>${esc(result.answer)}</p>${refs}</div>`;
  } catch (error) {
    $(`#${pendingId}`).innerHTML = `<span class="chat-avatar"><svg class="icon" aria-hidden="true"><use href="#i-spark"/></svg></span><div class="chat-content"><b>Aegis analyst</b><p>Could not search evidence: ${esc(error.message)}</p></div>`;
  }
  messages.scrollTop = messages.scrollHeight;
}

async function generateReport(button) {
  setButtonBusy(button, true, 'Preparing…');
  try {
    const report = await getJson('/api/report');
    $('#reportBody').innerHTML = `<p class="report-summary">${esc(report.one_sentence_summary || report.summary)}</p>
      <div class="report-stats">
        <div><b>${Number(report.session_count) || 0}</b><span>SESSIONS</span></div>
        <div><b>${Number(report.frames) || 0}</b><span>FRAMES</span></div>
        <div><b>${Number(report.objects) || 0}</b><span>OBJECTS</span></div>
        <div><b>${(report.events || []).length}</b><span>REVIEW EVENTS</span></div>
      </div>
      <p><strong>Object sightings</strong> ${report.object_counts?.length ? report.object_counts.map(item => `${esc(item.label)} ${Number(item.count)}`).join(' · ') : 'None recorded'}</p>
      <p class="report-actions"><strong>Suggested review</strong> ${(report.recommendations || []).map(esc).join(' · ')}</p>
      <p>Generated ${esc(formattedTime(report.generated_at))} · Confirm findings against source footage.</p>`;
    toast('Security report updated');
  } catch (error) {
    toast(`Report failed: ${error.message}`);
  } finally {
    setButtonBusy(button, false);
  }
}

$('#refresh').addEventListener('click', loadDashboard);
$('#sessionSelect')?.addEventListener('change', event => {
  activeSession = event.target.value;
  loadDashboard();
});
$('#searchInput').addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadFrames().catch(error => toast(`Search failed: ${error.message}`)), 180);
});
$('#eventFilter')?.addEventListener('change', () => loadFrames().catch(error => toast(`Filter failed: ${error.message}`)));
$('#afterInput')?.addEventListener('change', () => loadFrames().catch(error => toast(`Filter failed: ${error.message}`)));
$('#beforeInput')?.addEventListener('change', () => loadFrames().catch(error => toast(`Filter failed: ${error.message}`)));
$('#clearTimeFilter')?.addEventListener('click', () => {
  $('#afterInput').value = '';
  $('#beforeInput').value = '';
  $('#eventFilter').value = '';
  loadFrames().catch(error => toast(`Filter failed: ${error.message}`));
});

$$('.filter-chip[data-filter]').forEach(button => button.addEventListener('click', () => {
  $$('.filter-chip[data-filter]').forEach(chip => { chip.classList.remove('selected'); chip.setAttribute('aria-pressed', 'false'); });
  button.classList.add('selected');
  button.setAttribute('aria-pressed', 'true');
  activeFilter = button.dataset.filter || '';
  loadFrames().catch(error => toast(`Search failed: ${error.message}`));
}));

$('#frameList').addEventListener('click', event => {
  const button = event.target.closest('[data-frame-id]');
  if (button) openFrame(button.dataset.frameId);
});
$('#eventList').addEventListener('click', async event => {
  const frameBtn = event.target.closest('[data-frame-id]');
  if (frameBtn) {
    openFrame(frameBtn.dataset.frameId);
    return;
  }
  const statusBtn = event.target.closest('[data-event-id]');
  if (statusBtn) {
    try {
      await getJson(`/api/events/${encodeURIComponent(statusBtn.dataset.eventId)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: statusBtn.dataset.status }),
      });
      await loadDashboard();
      toast(`Alert marked as ${statusBtn.dataset.status}`);
    } catch (error) {
      toast(`Failed to update alert: ${error.message}`);
    }
  }
});
$('#chatMessages').addEventListener('click', event => {
  const button = event.target.closest('[data-frame-id]');
  if (button) openFrame(button.dataset.frameId);
});
$('#chatForm').addEventListener('submit', event => { event.preventDefault(); sendQuestion($('#chatInput').value); });
$$('.prompt-suggestions button').forEach(button => button.addEventListener('click', () => sendQuestion(button.textContent)));
$('#generateReport').addEventListener('click', event => generateReport(event.currentTarget));
$('#closeDialog').addEventListener('click', () => $('#frameDialog').close());
$('#frameDialog').addEventListener('click', event => { if (event.target === $('#frameDialog')) $('#frameDialog').close(); });

$('#simulate').addEventListener('click', async event => {
  const button = event.currentTarget;
  setButtonBusy(button, true, 'Adding frame…');
  try {
    await getJson('/api/simulate', { method: 'POST' });
    await loadDashboard();
    toast('Simulated patrol observation recorded');
  } catch (error) {
    toast(`Simulation failed: ${error.message}`);
  } finally {
    setButtonBusy(button, false);
  }
});
$('#simulateMidnight').addEventListener('click', async event => {
  const button = event.currentTarget;
  setButtonBusy(button, true, 'Triggering…');
  try {
    const res = await getJson('/api/simulate?scenario=midnight_person', { method: 'POST' });
    await loadDashboard();
    toast(`Midnight test recorded (${(res.events_created || []).length} new alert(s))`);
  } catch (error) {
    toast(`Midnight test failed: ${error.message}`);
  } finally {
    setButtonBusy(button, false);
  }
});
$('#videoFile').addEventListener('change', async event => {
  const input = event.currentTarget;
  const file = input.files?.[0];
  if (!file) return;
  const label = $('.upload-button span');
  const original = label.textContent;
  label.textContent = 'Uploading…';
  $('.upload-button').setAttribute('aria-busy', 'true');
  try {
    const body = new FormData();
    body.append('file', file);
    const result = await getJson('/api/upload', { method: 'POST', body });
    activeSession = result.session_id || '';
    await loadDashboard();
    toast(`Indexed ${result.sampled_frames} frames from ${file.name}`);
  } catch (error) {
    toast(`Upload failed: ${error.message}`);
  } finally {
    label.textContent = original;
    $('.upload-button').removeAttribute('aria-busy');
    input.value = '';
  }
});

document.addEventListener('keydown', event => {
  const target = event.target;
  const typing = target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target?.isContentEditable;
  if (event.key === '/' && !typing && !event.ctrlKey && !event.metaKey) {
    event.preventDefault();
    $('#searchInput').focus();
  }
});

$('#today').textContent = new Date().toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' });
loadDashboard();
window.setInterval(() => loadDashboard(), 15000);
