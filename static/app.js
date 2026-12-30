const $ = (selector, root=document) => root.querySelector(selector);
const $$ = (selector, root=document) => [...root.querySelectorAll(selector)];
let activeFilter = '';
let searchTimer;
let toastTimer;

function esc(value='') {
  return String(value).replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
}
function formattedTime(value, includeDate=true) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString([], includeDate
    ? {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'}
    : {hour:'2-digit', minute:'2-digit'});
}
function toast(message) {
  const node = $('#toast');
  node.textContent = message;
  node.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.classList.remove('show'), 2800);
}
function setButtonBusy(button, busy, busyText='Working…') {
  if (busy) {
    button.dataset.originalText = button.innerHTML;
    button.innerHTML = `<span class="spinner" aria-hidden="true"></span>${esc(busyText)}`;
    button.disabled = true;
    button.setAttribute('aria-busy','true');
  } else {
    button.innerHTML = button.dataset.originalText || button.innerHTML;
    button.disabled = false;
    button.removeAttribute('aria-busy');
  }
}

async function getJson(url, options={}) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

async function loadDashboard() {
  const refresh = $('#refresh');
  refresh.disabled = true;
  try {
    const data = await getJson('/api/overview');
    $('#mFrames').textContent = data.frames;
    $('#mObjects').textContent = data.objects;
    $('#mEvents').textContent = data.events.length;
    $('#frameNav').textContent = data.frames;
    $('#eventNav').textContent = data.events.length;
    $('#contextCount').textContent = `${data.frames} indexed frames`;
    renderDetector(data.detector);
    renderSummary(data.summary, data.assistant);
    renderTelemetry(data.telemetry);
    renderEvents(data.events);
    renderObjectBreakdown(data.labels || []);
    await loadFrames();
  } catch (error) {
    toast(`Dashboard refresh failed: ${error.message}`);
  } finally {
    refresh.disabled = false;
  }
}

function renderDetector(detector={}) {
  const strip = $('#modelStrip');
  const configured = Boolean(detector.available && detector.mode === 'yolo');
  const modelName = detector.model ? String(detector.model).replace(/^yolo/i,'YOLO') : 'YOLO';
  strip.classList.toggle('is-unavailable', !configured);
  $('#detectorTitle').textContent = configured ? `${modelName} object detection ready` : 'YOLO model not configured';
  $('#detectorMessage').textContent = detector.message || 'Video frames are indexed without claiming object detections.';
  $('#modelChip').textContent = configured ? `${modelName} · ${detector.device || 'READY'}` : 'NO MODEL';
}

function renderSummary(summaryText='', assistant={}) {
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
  $('#mapCoord').textContent = hasGps ? `${lat.toFixed(5)}° · ${lon.toFixed(5)}°` : 'GPS position unavailable';
  $('#feedState').textContent = status.toUpperCase();
  $('#altitude').innerHTML = `${item.altitude ?? '—'} <small>m</small>`;
  $('#speed').innerHTML = `${item.speed ?? '—'} <small>m/s</small>`;
  $('#flightStatus').textContent = status;
  $('#telemetrySource').textContent = item.source || '—';
}

function renderEvents(events=[]) {
  const list = $('#eventList');
  if (!events.length) {
    list.innerHTML = '<div class="event-empty">No review events recorded. Rule matches will appear here with their supporting evidence.</div>';
    return;
  }
  list.innerHTML = events.slice(0,5).map(event => {
    const severity = ['low','medium','high'].includes(String(event.severity).toLowerCase()) ? String(event.severity).toLowerCase() : 'medium';
    const frames = Array.isArray(event.frame_ids) ? event.frame_ids : safeJsonArray(event.frame_ids);
    return `<article class="event-row">
      <span class="event-symbol" aria-hidden="true"><svg class="icon"><use href="#i-alert"/></svg></span>
      <div class="event-copy"><div class="event-title">${esc(event.title)}</div>
      <div class="event-detail">${esc(event.detail)}</div>
      <div class="event-time"><svg class="icon" aria-hidden="true"><use href="#i-clock"/></svg>${esc(formattedTime(event.created_at))}<span>·</span>Risk ${Number(event.risk_score)||0}/100${frames.length ? `<span>·</span>${frames.length} evidence frame${frames.length === 1 ? '' : 's'}` : ''}</div>
      ${frames.length ? `<div class="evidence-links">${frames.slice(0,4).map(fid => `<button type="button" class="evidence-ref" data-frame-id="${esc(fid)}">${esc(fid)}</button>`).join('')}</div>` : ''}</div>
      <span class="severity ${severity}">${esc(severity)}</span>
    </article>`;
  }).join('') + '<div class="event-foot">Risk scores are rule-based prompts for human review.</div>';
}
function safeJsonArray(value) {
  try { const parsed = JSON.parse(value || '[]'); return Array.isArray(parsed) ? parsed : []; }
  catch { return []; }
}

function renderObjectBreakdown(labels=[]) {
  const total = labels.reduce((sum,item) => sum + (Number(item.count)||0),0);
  $('#breakdownTotal').textContent = `${total} frame sighting${total === 1 ? '' : 's'}`;
  if (!labels.length) {
    $('#objectBreakdown').innerHTML = '<p class="breakdown-empty">Object labels will appear after model detections are indexed.</p>';
    return;
  }
  const max = Math.max(...labels.map(item => Number(item.count)||0),1);
  $('#objectBreakdown').innerHTML = labels.slice(0,6).map(item => {
    const count = Number(item.count)||0;
    const percent = Math.max(5,Math.round(count/max*100));
    return `<div class="breakdown-item"><div class="breakdown-top"><span>${esc(item.label)}</span><b>${count}</b></div><div class="breakdown-track" role="progressbar" aria-label="${esc(item.label)} frame sightings" aria-valuemin="0" aria-valuemax="${max}" aria-valuenow="${count}"><i style="width:${percent}%"></i></div></div>`;
  }).join('');
}

async function loadFrames() {
  const query = $('#searchInput').value.trim();
  const params = new URLSearchParams({q:query, object:activeFilter, limit:'60'});
  const frames = await getJson(`/api/frames?${params}`);
  $('#resultCount').textContent = `${frames.length} result${frames.length === 1 ? '' : 's'}`;
  const list = $('#frameList');
  if (!frames.length) {
    list.innerHTML = '<div class="event-empty">No matching frame evidence. Try another object or search term.</div>';
    $('#frameFoot').textContent = 'Search uses indexed descriptions and object labels';
    return;
  }
  list.innerHTML = frames.slice(0,10).map(frame => {
    const objectNames = frame.objects || 'No object labels';
    const icon = /person/i.test(objectNames) ? 'i-person' : /car|truck|motorcycle|bus/i.test(objectNames) ? 'i-car' : 'i-frames';
    const thumb = frame.image_path
      ? `<img loading="lazy" src="/api/frames/${encodeURIComponent(frame.id)}/image" alt="Sampled video frame ${esc(frame.id)}">`
      : `<svg class="icon" aria-hidden="true"><use href="#${icon}"/></svg>`;
    return `<button class="frame-row" type="button" data-frame-id="${esc(frame.id)}" aria-label="Open frame ${esc(frame.id)}, ${esc(objectNames)}, ${esc(formattedTime(frame.timestamp))}">
      <span class="frame-thumb">${thumb}</span><span class="frame-main"><b>${esc(objectNames)}</b><span>${esc(frame.description)}</span><span class="source">${esc(frame.source || 'unknown')}</span></span>
      <span class="frame-meta">${esc(formattedTime(frame.timestamp))}<br>${esc(frame.id.slice(-10))}</span>
    </button>`;
  }).join('');
  $('#frameFoot').textContent = `Showing ${Math.min(frames.length,10)} of ${frames.length} indexed observations`;
}

async function openFrame(id) {
  try {
    const frame = await getJson(`/api/frames/${encodeURIComponent(id)}`);
    const media = frame.has_image
      ? `<img class="dialog-image" src="/api/frames/${encodeURIComponent(id)}/image" alt="Stored sampled video frame at ${esc(formattedTime(frame.timestamp))}">`
      : '<div class="no-frame-media">No image is stored for this observation. Simulated sample records contain text evidence only.</div>';
    $('#dialogTitle').textContent = frame.objects || 'Unclassified frame';
    $('#dialogContent').innerHTML = `${media}<div class="dialog-meta"><div><span>FRAME ID</span><b>${esc(frame.id)}</b></div><div><span>OBSERVED</span><b>${esc(formattedTime(frame.timestamp))}</b></div><div><span>DESCRIPTION</span><b>${esc(frame.description)}</b></div><div><span>SOURCE</span><b>${esc(frame.source)}</b></div>${frame.latitude != null ? `<div><span>GPS CONTEXT</span><b>${Number(frame.latitude).toFixed(5)}, ${Number(frame.longitude).toFixed(5)}</b></div>` : ''}</div>`;
    $('#frameDialog').showModal();
  } catch (error) { toast(`Could not open frame: ${error.message}`); }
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
    const result = await getJson('/api/chat', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:clean})});
    const evidence = (result.evidence || []).slice(0,6);
    const refs = evidence.length ? `<div class="evidence-links">Evidence ${evidence.map(item => `<button type="button" class="evidence-ref" data-frame-id="${esc(item.frame_id)}">${esc(item.frame_id)} · ${esc(formattedTime(item.timestamp,false))}</button>`).join('')}</div>` : '';
    $(`#${pendingId}`).innerHTML = `<span class="chat-avatar"><svg class="icon" aria-hidden="true"><use href="#i-spark"/></svg></span><div class="chat-content"><b>Aegis analyst</b><p>${esc(result.answer)}</p>${refs}</div>`;
  } catch (error) {
    $(`#${pendingId}`).innerHTML = `<span class="chat-avatar"><svg class="icon" aria-hidden="true"><use href="#i-spark"/></svg></span><div class="chat-content"><b>Aegis analyst</b><p>Could not search evidence: ${esc(error.message)}</p></div>`;
  }
  messages.scrollTop = messages.scrollHeight;
}

async function generateReport(button) {
  setButtonBusy(button,true,'Preparing…');
  try {
    const report = await getJson('/api/report');
    $('#reportBody').innerHTML = `<p class="report-summary">${esc(report.summary)}</p><div class="report-stats"><div><b>${Number(report.session_count)||0}</b><span>SESSIONS</span></div><div><b>${Number(report.frames)||0}</b><span>FRAMES</span></div><div><b>${Number(report.objects)||0}</b><span>OBJECTS</span></div><div><b>${(report.events||[]).length}</b><span>REVIEW EVENTS</span></div></div><p><strong>Object sightings</strong> ${report.object_counts?.length ? report.object_counts.map(item => `${esc(item.label)} ${Number(item.count)}`).join(' · ') : 'None recorded'}</p><p class="report-actions"><strong>Suggested review</strong> ${(report.recommendations||[]).map(esc).join(' · ')}</p><p>Generated ${esc(formattedTime(report.generated_at))} · Confirm findings against source footage.</p>`;
    toast('Security report updated');
  } catch (error) { toast(`Report failed: ${error.message}`); }
  finally { setButtonBusy(button,false); }
}

$('#refresh').addEventListener('click',loadDashboard);
$('#searchInput').addEventListener('input',() => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadFrames().catch(error => toast(`Search failed: ${error.message}`)),180);
});
$$('.filter-chip').forEach(button => button.addEventListener('click',() => {
  $$('.filter-chip').forEach(chip => { chip.classList.remove('selected'); chip.setAttribute('aria-pressed','false'); });
  button.classList.add('selected'); button.setAttribute('aria-pressed','true'); activeFilter = button.dataset.filter || '';
  loadFrames().catch(error => toast(`Search failed: ${error.message}`));
}));
$('#frameList').addEventListener('click',event => {
  const button = event.target.closest('[data-frame-id]');
  if (button) openFrame(button.dataset.frameId);
});
$('#eventList').addEventListener('click',event => {
  const button = event.target.closest('[data-frame-id]');
  if (button) openFrame(button.dataset.frameId);
});
$('#chatMessages').addEventListener('click',event => {
  const button = event.target.closest('[data-frame-id]');
  if (button) openFrame(button.dataset.frameId);
});
$('#chatForm').addEventListener('submit',event => { event.preventDefault(); sendQuestion($('#chatInput').value); });
$$('.prompt-suggestions button').forEach(button => button.addEventListener('click',() => sendQuestion(button.textContent)));
$('#generateReport').addEventListener('click',event => generateReport(event.currentTarget));
$('#closeDialog').addEventListener('click',() => $('#frameDialog').close());
$('#frameDialog').addEventListener('click',event => { if (event.target === $('#frameDialog')) $('#frameDialog').close(); });

$('#simulate').addEventListener('click',async event => {
  const button = event.currentTarget;
  setButtonBusy(button,true,'Adding frame…');
  try { await getJson('/api/simulate',{method:'POST'}); await loadDashboard(); toast('Simulated patrol observation recorded'); }
  catch (error) { toast(`Simulation failed: ${error.message}`); }
  finally { setButtonBusy(button,false); }
});
$('#simulateMidnight').addEventListener('click',async event => {
  const button = event.currentTarget;
  setButtonBusy(button,true,'Triggering…');
  try {
    const res = await getJson('/api/simulate?scenario=midnight_person',{method:'POST'});
    await loadDashboard();
    toast(`Midnight test recorded (${(res.events_created||[]).length} new alert(s))`);
  } catch (error) { toast(`Midnight test failed: ${error.message}`); }
  finally { setButtonBusy(button,false); }
});
$('#videoFile').addEventListener('change',async event => {
  const input = event.currentTarget;
  const file = input.files?.[0];
  if (!file) return;
  const label = $('.upload-button span');
  const original = label.textContent;
  label.textContent = 'Uploading…';
  $('.upload-button').setAttribute('aria-busy','true');
  try {
    const body = new FormData(); body.append('file',file);
    const result = await getJson('/api/upload',{method:'POST',body});
    await loadDashboard();
    toast(`Indexed ${result.sampled_frames} frames from ${file.name}`);
  } catch (error) { toast(`Upload failed: ${error.message}`); }
  finally { label.textContent = original; $('.upload-button').removeAttribute('aria-busy'); input.value = ''; }
});

document.addEventListener('keydown',event => {
  const target = event.target;
  const typing = target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target?.isContentEditable;
  if (event.key === '/' && !typing && !event.ctrlKey && !event.metaKey) { event.preventDefault(); $('#searchInput').focus(); }
});

const sections = $$('main .page-wrap > section[id], main [id="telemetry"], main [id="investigations"], main [id="evidence"], main [id="assistant"]');
if ('IntersectionObserver' in window) {
  const observer = new IntersectionObserver(entries => {
    const visible = entries.filter(entry => entry.isIntersecting).sort((a,b) => b.intersectionRatio-a.intersectionRatio)[0];
    if (!visible) return;
    const target = visible.target.id;
    $$('.mobile-link').forEach(link => { const active = link.getAttribute('href') === `#${target}` || target === 'telemetry' && link.getAttribute('href') === '#overview'; link.classList.toggle('active',active); if(active) link.setAttribute('aria-current','location'); else link.removeAttribute('aria-current'); });
    $$('.nav-link').forEach(link => { const active = link.getAttribute('href') === `#${target}` || target === 'telemetry' && link.getAttribute('href') === '#overview'; link.classList.toggle('active',active); if(active) link.setAttribute('aria-current','page'); else link.removeAttribute('aria-current'); });
  },{rootMargin:'-15% 0px -65% 0px',threshold:[0,.2,.5]});
  sections.forEach(section => observer.observe(section));
}

$('#today').textContent = new Date().toLocaleDateString(undefined,{weekday:'long',month:'long',day:'numeric'});
loadDashboard();
window.setInterval(() => loadDashboard(),30000);
