'use strict';
const $ = id => document.getElementById(id);
let activeCycle = null, offset = 0, activeTab = 'dashboard', editing = false;
let pendingSnapshot = null;
let benchmarkEnabled = false, inventoryRun = null, inventoryEditing = false;
let cameraSince = 0;
let cameraPauseUntil = 0;
function stopCamera(pauseMs = 0) {
  const live = $('benchmark-live-preview'); live.removeAttribute('src');
  cameraSince = 0;
  if (pauseMs) cameraPauseUntil = Date.now() + pauseMs;
}
function cameraPreview(status) {
  const live = $('benchmark-live-preview');
  if (document.hidden || status.physical_active || Date.now() < cameraPauseUntil) {
    stopCamera(); live.hidden = true; return;
  }
  if (status.benchmark_enabled) {
    stopCamera(); live.hidden = !status.benchmark_preview_available;
    if (!live.hidden) live.src = `/api/benchmark/preview.jpg?t=${Date.now()}`;
    $('camera-tile-status').textContent = 'Recent benchmark tray sample (not live).';
    return;
  }
  if (!status.camera_stream_available) {
    stopCamera(); live.hidden = true;
    $('camera-tile-status').textContent = 'Host camera preview unavailable; no camera device is mounted in Web.';
    return;
  }
  live.hidden = false;
  $('camera-tile-status').textContent = 'Host-owned live preview; pauses for physical camera capture.';
  if (!cameraSince || Date.now() - cameraSince > 24000) {
    live.src = `/api/camera/live?t=${Date.now()}`; cameraSince = Date.now();
  }
}
document.addEventListener('visibilitychange', () => { if (document.hidden) stopCamera(); else refresh(); });
const notice = (text, bad = false) => { $('message').textContent = text; $('message').className = bad ? 'bad' : 'good'; };
async function api(path, options) {
  const r = await fetch(path, options);
  const data = await r.json();
  if (!r.ok) throw Error(data.error || `HTTP ${r.status}`);
  return data;
}
function element(tag, text, parent) {
  const node = document.createElement(tag);
  node.textContent = String(text ?? '—');
  parent.appendChild(node);
  return node;
}
function cycleList(rows, node, append = false) {
  if (!append) node.replaceChildren();
  if (!rows.length && !append) element('p', 'No cycles yet.', node);
  for (const row of rows) {
    const button = element('button', `${row.created_at} · ${row.category} · ${row.state} · ${row.id.slice(0, 8)}`, node);
    button.type = 'button';
    button.addEventListener('click', () => detail(row.id));
    node.appendChild(document.createTextNode(' '));
  }
}
async function refresh() {
  try {
    const status = await api('/api/status');
    for (const id of ['mode', 'drive', 'camera', 'makemkv', 'audio', 'vision', 'engram']) $(id).textContent = status[id];
    $('benchmark-mode').textContent = status.benchmark_enabled ? 'enabled' : 'disabled';
    benchmarkEnabled = status.benchmark_enabled;
    $('benchmark-toggle').checked = benchmarkEnabled;
    $('benchmark-toggle').disabled = ['recognizing', 'awaiting_operator', 'auto_continuing',
      'disc_detected_settling', 'disc_photo_captured', 'tray_closing'].includes(status.benchmark_monitor);
    $('web-hardware').textContent = 'isolated; no directly mounted drive or camera';
    $('supervisor').textContent = `${status.host_supervisor.state} (last report: ${status.host_supervisor.last_reported_at ? new Date(status.host_supervisor.last_reported_at * 1000).toLocaleString() : 'unknown'})`;
    $('physical-benchmark').textContent = status.benchmark_enabled ? status.host_supervisor.state.replaceAll('_', ' ') : 'disabled';
    $('benchmark-count').textContent = status.benchmark_runs;
    $('benchmark-monitor').textContent = status.benchmark_monitor;
    $('benchmark-error').textContent = status.benchmark_error || '';
    $('benchmark-calibration').textContent = status.benchmark_calibration || '';
    $('benchmark-action').textContent = status.benchmark_operator_action || '';
    $('benchmark-tray-status').textContent = JSON.stringify(status.benchmark_tray || {});
    cameraPreview(status);
    const checkpoint = $('benchmark-checkpoint');
    checkpoint.hidden = !status.benchmark_run_id;
    if (status.benchmark_run_id) {
      const pending = await api(`/api/benchmark/pending/${status.benchmark_run_id}`);
      checkpoint.dataset.runId = pending.run_id;
      $('benchmark-disc-ready').textContent = `${pending.run_id} · ${pending.disc_readiness || 'disc status unverified'}`;
      if ($('benchmark-photo').getAttribute('src') !== pending.photo_url) {
        $('benchmark-photo').src = pending.photo_url;
        $('benchmark-attest').checked = false;
      }
      $('benchmark-full-link').href = pending.full_photo_url;
      $('benchmark-vision').textContent = JSON.stringify(pending.vision, null, 2);
      $('benchmark-masterlist').textContent = JSON.stringify(pending.masterlist_candidates, null, 2);
    }
    if (status.benchmark_live_run_id && !inventoryEditing) {
      const liveRun = status.benchmark_live_run_id;
      const inventory = await api(`/api/benchmark/live/${liveRun}`);
      if (!inventoryEditing && liveRun === status.benchmark_live_run_id) {
        renderBenchmark(inventory);
        try {
          const pending = await api(`/api/benchmark/pending/${liveRun}`);
          element('p', `Vision 1: ${JSON.stringify(pending.vision?.[0]?.fields || pending.vision?.[0]?.error || 'pending')}`, $('benchmark-inventory'));
          element('p', `Vision 2: ${JSON.stringify(pending.vision?.[1]?.fields || pending.vision?.[1]?.error || 'pending')}`, $('benchmark-inventory'));
          element('p', `Masterlist candidates: ${pending.masterlist_candidates?.length ?? 0}`, $('benchmark-inventory'));
          element('p', `Preliminary trusted reference: ${pending.masterlist_preview?.id || pending.masterlist_preview?.status || 'none'} (photo/scan ownership still required)`, $('benchmark-inventory'));
          const photo = element('a', 'Inspect retained disc crop', $('benchmark-inventory')); photo.href = pending.photo_url;
          const full = element('a', ' · Inspect full frame (if available)', $('benchmark-inventory')); full.href = pending.full_photo_url;
        } catch (_) { /* A terminal report remains inspectable in history. */ }
      }
    } else if (!status.benchmark_live_run_id && !inventoryEditing) {
      $('benchmark-inventory').replaceChildren(); inventoryRun = null;
    }
    const benchmarks = await api('/api/benchmark/history');
    $('benchmark-history').replaceChildren();
    const latest = benchmarks.items.at(-1);
    if (latest?.summary) {
      const s = latest.summary;
      const panel = element('div', '', $('benchmark-history')); panel.className = 'source';
      element('h3', `Latest completed run ${s.run_id} · ${s.media_type} (${s.physical_format})`, panel);
      element('p', `Sources detected ${s.detected_sources}, selected ${s.selected_sources}, verified ${s.extracted_sources}; deferred ${JSON.stringify(s.deferred_sources)}`, panel);
      element('p', `Vision: ${s.vision.map(o => `${o.model}: ${JSON.stringify(o.fields || o.error)}`).join(' · ')} · trusted references: ${JSON.stringify(s.trusted_masterlists)}`, panel);
      element('p', `Engram: ${JSON.stringify(s.engram)} · publication: ${JSON.stringify(s.policy)} · detention: ${JSON.stringify(s.detention_reason)}`, panel);
      element('p', `Extracted bytes: ${JSON.stringify(s.file_sizes)} · extraction seconds: ${s.extraction_seconds} · verification: ${JSON.stringify(s.verification)}`, panel);
      element('p', `Camera: ${s.camera} · close: ${s.tray_close} · open: ${s.tray_open} · problems: ${JSON.stringify(s.device_errors)}`, panel);
      element('p', `Deleted: ${s.cleanup.removed.length} · residual: ${s.cleanup.residual.length + s.cleanup.organized_residuals.length} · blocked: ${JSON.stringify(s.cleanup.blocked)}`, panel);
    }
    for (const run of benchmarks.items.slice(-10).reverse()) {
      const button = element('button', `${run.run_id.slice(0, 10)} · ${run.category || 'incomplete'} · ${(run.classification || []).join(', ') || run.state || 'pending'} · cleanup: ${run.cleanup?.blocked?.length ? 'blocked' : run.cleanup?.state || 'recorded'}`, $('benchmark-history'));
      button.type = 'button';
      button.addEventListener('click', async () => {
        try {
          const result = await api(`/api/benchmark/runs/${run.run_id}`);
          const panel = $('detail'); panel.replaceChildren();
          element('h2', `Benchmark ${run.run_id}`, panel);
          if (run.summary) element('pre', JSON.stringify(run.summary, null, 2), panel);
          for (const source of result.report.results || []) {
            element('p', `Source ${source?.source_id ?? '?'}: ${source?.classification || 'unresolved'} · ${source?.blockers?.join('; ') || 'no policy blockers'}`, panel);
            element('p', `Vision 1: ${JSON.stringify(source?.vision_model_1?.fields || source?.vision_model_1?.error || 'missing')} · Vision 2: ${JSON.stringify(source?.vision_model_2?.fields || source?.vision_model_2?.error || 'missing')}`, panel);
            element('p', `Trusted masterlist: ${source?.trusted_masterlist?.id || source?.trusted_masterlist?.status || 'unresolved'} · source assignment: ${JSON.stringify(source?.masterlist_match?.sources?.[String(source?.source_id)] || 'not established')} · Engram job: ${source?.engram?.job_id ?? 'none'} · ${source?.engram?.status || 'not used'} · TMDB: ${source?.engram?.tmdb_configured === true ? 'configured' : 'unconfigured/unknown'} · source mapping: ${JSON.stringify(source?.engram?.sources || {})}`, panel);
          }
          element('p', `Cleanup: ${JSON.stringify(result.cleanup)}`, panel);
        } catch (error) { notice(error.message, true); }
      });
    }
    $('activity').textContent = status.simulations_active ? 'Synthetic cycle running…' : 'No simulation running';
    $('physical-controls').hidden = !status.hardware_armed;
    $('physical-start').disabled = !!status.physical_active;
    $('physical-cancel').disabled = !status.physical_active;
    $('physical-error').textContent = status.physical_error || (status.physical_active ? 'Physical job in progress' : '');
    cycleList(status.recent, $('recent'));
    if (activeCycle && activeTab === 'dashboard' && !editing) await detail(activeCycle, true);
  } catch (err) { notice(`Cannot reach UARM: ${err.message}`, true); }
}
function renderBenchmark(data) {
  inventoryRun = data.run_id;
  const panel = $('benchmark-inventory'); panel.replaceChildren();
  element('h3', `Live benchmark ${data.run_id.slice(0, 12)} · ${data.state}`, panel);
  element('p', `${data.reason || 'Scan pending'} · Suggested names do not rename files or affect publication.`, panel);
  for (const row of data.sources) {
    const wrap = element('div', '', panel); wrap.className = 'source';
    element('h4', `Source ${row.source_id} · ${row.selection} · ${row.state}`, wrap);
    element('p', `${row.duration_seconds ?? '—'} s · extraction ${row.progress_percent ?? '—'}% · proposed detention: ${row.detained_filename}`, wrap);
    if (row.review) element('p', `Review suggestion: ${row.review.suggested_filename} (not applied)`, wrap);
    const button = element('button', 'Suggest metadata (review only)', wrap); button.type = 'button';
    button.addEventListener('click', () => benchmarkReview(data, row, wrap));
  }
}
function benchmarkReview(data, row, wrap) {
  inventoryEditing = true;
  const previous = wrap.querySelector('form'); if (previous) previous.remove();
  const form = document.createElement('form'); wrap.appendChild(form);
  element('p', 'Operator suggestion only. Does not modify identity evidence, filename, extraction, Engram or publication.', form);
  const names = {tv:['series','season','episode','version'], movie:['title','version'],
    music:['artist','album','disc','track','track_title'], audiobook:['author','narrator','performer','book','part','disc','track','track_title']}[data.category] || [];
  for (const name of names) {
    const label = element('label', name.replaceAll('_',' '), form);
    const input = document.createElement('input'); input.name = name;
    input.autocomplete = 'off'; input.value = String(row.review?.facts?.[name] ?? '');
    label.appendChild(input);
  }
  const message = element('p', '', form);
  const save = element('button', 'Save review suggestion', form); save.type = 'submit';
  const cancel = element('button', 'Cancel', form); cancel.type = 'button';
  cancel.addEventListener('click', () => {inventoryEditing = false; refresh();});
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const facts = {};
    for (const input of form.querySelectorAll('input')) {
      const value = input.value.trim(); if (value) facts[input.name] = ['season','episode','track','part','disc','disc_total','year'].includes(input.name) ? Number(value) : value;
    }
    try {
      const result = await api('/api/benchmark/review', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({run_id:data.run_id,source_id:row.source_id,facts})});
      inventoryEditing = false; notice(`Review-only suggestion saved: ${result.suggested_filename}`); refresh();
    } catch (error) {message.textContent = error.message;}
  });
}
async function detail(id, quiet = false) {
  try {
    if (!quiet) editing = false;
    const job = await api(`/api/cycles/${encodeURIComponent(id)}`);
    if (quiet && (editing || activeCycle !== id)) return;
    activeCycle = id;
    const panel = $('detail'); panel.replaceChildren();
    element('h2', `Cycle ${id.slice(0, 12)} · ${job.category} · ${job.state}`, panel);
    const facts = job.evidence || {};
    element('p', `Source plan: ${facts.source_plan?.reason ?? 'unavailable'}`, panel);
    if (facts.source_plan) element('p', `Selected: ${facts.source_plan.selected.join(', ') || 'none'} · Deferred: ${facts.source_plan.deferred.join(', ') || 'none'} · Skipped: ${facts.source_plan.skipped.join(', ') || 'none'}`, panel);
    if (facts.scan_reference) element('p', `Scan evidence: ${facts.scan_reference}`, panel);
    if (facts.audio_metadata) {
      element('p', 'Audio TOC and candidate metadata (review before release):', panel);
      element('pre', JSON.stringify(facts.audio_metadata, null, 2), panel);
    }
    if (facts.simulated) element('p', 'Synthetic cycle: no physical media or camera photographs', panel);
    for (const row of job.sources) {
      const wrap = element('div', '', panel); wrap.className = 'source';
      element('h3', `Source ${row.source_id} · ${row.state}`, wrap);
      element('p', `Detention: ${row.path}`, wrap);
      if (row.released_path) element('p', `Released: ${row.released_path}`, wrap);
      if (row.evidence.error) element('p', `Error: ${row.evidence.error}`, wrap);
      if (facts[`progress_source_${row.source_id}`]) element('p', `Extraction: ${facts[`progress_source_${row.source_id}`].percent}%`, wrap);
      if (row.state !== 'complete') continue;
      const button = element('button', 'Review / assign this source', wrap);
      button.type = 'button'; button.addEventListener('click', () => review(job, row, wrap));
    }
    if (!quiet) panel.scrollIntoView({behavior:'smooth'});
  } catch (err) { notice(err.message, true); }
}
function review(job, row, wrap) {
  editing = true;
  const old = wrap.querySelector('form'); if (old) old.remove();
  const form = document.createElement('form'); wrap.appendChild(form);
  element('p', 'Manual correction · only a technically complete output may be released', form);
  const select = document.createElement('select');
  for (const category of ['movie','tv','music','audiobook']) {
    const option = element('option', category, select); option.value = category;
  }
  select.value = job.category === 'unknown' ? 'movie' : job.category;
  form.appendChild(select);
  const fields = document.createElement('div'); form.appendChild(fields);
  const message = element('p', '', form);
  const preview = element('button', 'Preview filename', form); preview.type = 'button';
  const submit = element('button', 'Release selected source', form); submit.type = 'submit';
  let previewToken = null;
  function render() {
    previewToken = null;
    fields.replaceChildren();
    const names = {movie:['title','version'], tv:['series','season','episode','version'],
      music:['artist','album','disc','track','track_title'], audiobook:['author','narrator','performer','book','part','disc','track','track_title']}[select.value];
    for (const name of names) {
      const label = element('label', name.replaceAll('_', ' '), fields);
      const input = document.createElement('input'); input.name = name; input.autocomplete = 'off';
      if (['music','audiobook'].includes(select.value)) {
        const suggested = job.evidence?.audio_metadata?.facts || {};
        input.value = String(name === 'track' ? row.source_id :
          name === 'track_title' ? suggested.track_titles?.[String(row.source_id)] || '' :
          suggested[name] ?? '');
      }
      input.addEventListener('input', () => { previewToken = null; }); label.appendChild(input);
    }
    message.textContent = '';
  }
  select.addEventListener('change', render); render();
  function payload() {
    const facts = {source_id: row.source_id};
    for (const input of fields.querySelectorAll('input')) {
      const value = input.value.trim(); if (!value) continue;
      facts[input.name] = ['season','episode','track','part','disc','disc_total','year'].includes(input.name) ? Number(value) : value;
    }
    return {cycle:job.id, source_id:row.source_id, category:select.value, facts};
  }
  async function send(path) {
    try {
      if (path === '/api/release' && !previewToken) throw Error('Preview the current filename first.');
      const request = payload();
      if (path === '/api/release') request.preview_token = previewToken;
      const result = await api(path, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(request)});
      message.textContent = result.filename;
      if (path === '/api/preview') previewToken = result.preview_token;
      if (path === '/api/release') { editing = false; await detail(job.id, true); }
    } catch (err) { message.textContent = err.message; }
  }
  preview.addEventListener('click', () => send('/api/preview'));
  form.addEventListener('submit', e => {e.preventDefault(); send('/api/release');});
}
async function history(append = false) {
  try { const data = await api(`/api/history?limit=20&offset=${offset}`);
    cycleList(data.items, $('history-items'), append); offset += data.items.length;
    $('more').disabled = data.items.length < 20;
  } catch (err) {notice(err.message, true);}
}
for (const button of document.querySelectorAll('[data-tab]')) button.addEventListener('click', () => {
  activeTab = button.dataset.tab;
  for (const id of ['dashboard','history','settings']) $(id).hidden = id !== activeTab;
  if (activeTab === 'history') {offset = 0; history();}
});
$('more').addEventListener('click', () => history(true));
let masterlistRows = [];
function renderMasterlists() {
  const list = $('masterlist-list'), selector = $('masterlist-select');
  const selected = selector.value, query = $('masterlist-search').value.trim().toLowerCase();
  list.replaceChildren(); selector.replaceChildren();
  const all = element('option', 'All references (TheDiscDB handoff)', selector); all.value = 'all';
  for (const ref of masterlistRows) {
    const option = element('option', `${ref.id} · ${ref.trusted ? 'trusted' : 'unverified'}`, selector);
    option.value = ref.id;
    const summary = `${ref.id} ${ref.facts?.series || ref.facts?.title || ''} ${ref.facts?.season ?? ''} ${ref.facts?.disc ?? ''}`;
    if (query && !summary.toLowerCase().includes(query)) continue;
    const row = element('div', '', list); row.className = 'source';
    element('h4', `${ref.id} · ${ref.trusted ? 'trusted Recognition Helper' : 'unverified'} · ${ref.file}`, row);
    element('p', `${ref.facts?.series || ref.facts?.title || 'identity unresolved'} · season ${ref.facts?.season ?? '—'} · disc ${ref.facts?.disc ?? '—'} · ${ref.expected_count ?? ref.facts?.episodes?.length ?? '—'} episodes`, row);
    element('p', `Aliases: ${JSON.stringify(ref.aliases || [])} · explicit sources: ${JSON.stringify(ref.sources || {})}`, row);
    element('p', `Provenance: ${JSON.stringify(ref.provenance || [])}`, row);
  }
  selector.value = [...selector.options].some(o => o.value === selected) ? selected : 'all';
}
async function masterlists() {
  try {
    const data = await api('/api/benchmark/masterlists');
    masterlistRows = data.items; renderMasterlists();
  } catch (error) {notice(error.message, true);}
}
$('masterlist-refresh').addEventListener('click', masterlists);
$('masterlist-search').addEventListener('input', renderMasterlists);
for (const fmt of ['json','yaml']) $('masterlist-export-' + fmt).addEventListener('click', () => {
  const id = $('masterlist-select').value;
  if (!id || id === 'all') {notice('Select one reference for individual export.', true); return;}
  window.location.assign(`/api/benchmark/masterlists/export?id=${encodeURIComponent(id)}&format=${fmt}`);
});
$('masterlist-discdb').addEventListener('click', async () => {
  try {
    const result = await api('/api/benchmark/masterlists/discdb-export', {method:'POST',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({id:$('masterlist-select').value || 'all'})});
    const status = $('masterlist-discdb-status'); status.replaceChildren();
    element('span', `${result.compatible}/${result.records} compatible; ${JSON.stringify(result.errors)} · local handoff only, never submitted. `, status);
    const link = element('a', 'Download handoff/report', status); link.href = result.url; link.download = 'uarm-discdb-handoff.json';
  } catch (error) {notice(error.message, true);}
});
$('masterlist-import').addEventListener('click', async () => {
  try {
    const result = await api('/api/benchmark/masterlists/import', {method:'POST',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({text:$('masterlist-json').value,format:$('masterlist-format').value})});
    notice(`Imported ${result.file}: ${result.publication_status}`); masterlists();
  } catch (error) {notice(error.message, true);}
});
$('benchmark-toggle').addEventListener('change', async () => {
  const enabled = $('benchmark-toggle').checked;
  if (!confirm(`${enabled ? 'Enable' : 'Disable'} persistent benchmark mode? This does not start or stop the host supervisor.`)) {
    $('benchmark-toggle').checked = benchmarkEnabled; return;
  }
  try {
    const result = await api('/api/benchmark/mode', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({enabled})});
    notice(`Benchmark mode ${result.enabled ? 'enabled' : 'disabled'}. ${result.monitor}`); refresh();
  } catch (error) {$('benchmark-toggle').checked = benchmarkEnabled; notice(error.message, true); refresh();}
});
for (const action of ['open','close']) $('benchmark-tray-' + action).addEventListener('click', async () => {
  if (!confirm(`Request ${action} on the designated UARM tray? The host supervisor will recheck ownership and readiness.`)) return;
  try {
    const result = await api('/api/benchmark/tray', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action})}); notice(`Tray ${action} queued (${result.requested}); not yet executed.`); refresh();
  } catch (error) {notice(error.message, true);}
});
$('benchmark-continue').addEventListener('click', async () => {
  if (!$('benchmark-attest').checked) { notice('Inspect the photographed disc before continuing.', true); return; }
  try {
    const run_id = $('benchmark-checkpoint').dataset.runId;
    await api('/api/benchmark/continue', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({run_id})});
    $('benchmark-attest').checked = false;
    notice(`Operator approved benchmark ${run_id}. Physical scan may now begin.`);
  } catch (error) { notice(error.message, true); }
});
$('simulate').addEventListener('click', async () => {
  try {await api('/api/simulate', {method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({category:$('category').value})}); notice('Synthetic cycle started.'); refresh();}
  catch (err) {notice(err.message,true);}
});
$('physical-start').addEventListener('click', async () => {
  try {stopCamera(30000); await api('/api/physical/start', {method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({category:$('physical-category').value, ...(pendingSnapshot ? {snapshot:pendingSnapshot} : {})})});
    pendingSnapshot = null; notice('Physical rip requested; outputs remain detained unless fully qualified.'); refresh();}
  catch (err) {notice(err.message,true);}
});
$('physical-photo').addEventListener('click', async () => {
  try {stopCamera(30000); await new Promise(resolve => setTimeout(resolve, 1200));
    const result = await api('/api/physical/photo', {method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    pendingSnapshot = result.snapshot;
    $('photo-message').textContent = `Retained photo ${result.snapshot}; confirm it shows the intended disc before closing the tray.`;
    const image = document.createElement('img'); image.src = result.url; image.alt = 'Captured disc photograph';
    image.className = 'photo'; $('photo-preview').replaceChildren(image);
  } catch (err) {notice(err.message,true);}
});
$('physical-cancel').addEventListener('click', async () => {
  try {await api('/api/physical/cancel', {method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    notice('Cancellation requested; incomplete outputs remain detained.'); refresh();}
  catch (err) {notice(err.message,true);}
});
refresh(); setInterval(refresh, 3000);
