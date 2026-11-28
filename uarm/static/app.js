'use strict';
const $ = id => document.getElementById(id);
let activeCycle = null, offset = 0, activeTab = 'dashboard', editing = false;
let pendingSnapshot = null;
let benchmarkEnabled = false, inventoryRun = null, inventoryEditing = false;
let cameraSince = 0;
let cameraPauseUntil = 0;
let latestCameraStatus = null;
let refreshInProgress = false;
let backgroundWarning = false;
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
function releaseSummary(deployment) {
  if (!deployment) return 'unknown';
  const name = (row) => !row?.commit ? 'unknown' :
    `${row.tag || row.commit.slice(0, 12)}${row.dirty === false ? '' : ' (modified)'}`;
  const engram = {true: 'enabled', false: 'disabled'}[deployment.engram_enabled] || 'unknown';
  return `${deployment.consistent ? 'all services on one commit' : 'SERVICES DIFFER OR UNVERIFIED'}` +
    ` · supervisor ${name(deployment.supervisor)} · camera ${name(deployment.camera)} · web ${name(deployment.web)}` +
    ` · recognition profile ${deployment.recognition_profile || 'unknown'} · Engram ${engram}`;
}
async function refresh() {
  if (refreshInProgress) return;
  // Dataset operations have their own status and success messages. Never let
  // an unrelated dashboard poll obscure a completed dataset save.
  if (activeTab === 'dataset') {
    if (latestCameraStatus) cameraPreview(latestCameraStatus);
    return;
  }
  refreshInProgress = true;
  try {
    const status = await api('/api/status');
    latestCameraStatus = status;
    if (activeTab === 'dataset') { cameraPreview(status); return; }
    if (backgroundWarning) { $('message').textContent = ''; backgroundWarning = false; }
    for (const id of ['mode', 'drive', 'camera', 'makemkv', 'audio', 'vision', 'engram']) $(id).textContent = status[id];
    $('benchmark-mode').textContent = status.benchmark_enabled ? 'enabled' : 'disabled';
    benchmarkEnabled = status.benchmark_enabled;
    $('benchmark-toggle').checked = benchmarkEnabled;
    $('benchmark-toggle').disabled = ['recognizing', 'awaiting_operator', 'auto_continuing',
      'disc_detected_settling', 'disc_photo_captured', 'tray_closing'].includes(status.benchmark_monitor);
    $('web-hardware').textContent = 'isolated; no directly mounted drive or camera';
    $('supervisor').textContent = `${status.host_supervisor.state === 'waiting_for_optical_drive' ? 'Waiting for optical drive' : status.host_supervisor.state} (last report: ${status.host_supervisor.last_reported_at ? new Date(status.host_supervisor.last_reported_at * 1000).toLocaleString() : 'unknown'})` +
      (status.production_blockers?.length ? ` · Production blocked: ${status.production_blockers.join('; ')}` : '');
    $('release').textContent = releaseSummary(status.deployment);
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
  } catch (err) {
    if (activeTab !== 'dataset') {
      backgroundWarning = true;
      notice(`Dashboard refresh temporarily unavailable: ${err.message}. Dataset saves have separate confirmation.`, true);
    }
  } finally { refreshInProgress = false; }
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
    const layout = element('div', '', panel); layout.className = 'detained-editor';
    const photograph = element('aside', '', layout);
    const reviewPanel = element('div', '', layout);
    element('h3', 'Disc photograph and drive facts', photograph);
    if (facts.snapshot_reference) {
      const name = facts.snapshot_reference.split('/').at(-1);
      const link = element('a', '', photograph);
      link.href = `/api/snapshots/${encodeURIComponent(name)}`;
      link.target = '_blank'; link.rel = 'noopener';
      const image = document.createElement('img'); image.src = link.href;
      image.alt = 'Retained original disc photograph; open for full-resolution inspection';
      image.className = 'photo'; link.appendChild(image);
      element('p', 'Open photograph for independent full-resolution zoom.', photograph);
    } else element('p', 'No retained photograph is available.', photograph);
    element('p', `Drive: ${job.drive} · physical format: ${facts.disc_format || 'unknown'} (not editable)`, photograph);
    const evidence = element('details', '', photograph);
    element('summary', 'Raw recognition, OCR, drive identifiers and audit evidence', evidence);
    element('pre', JSON.stringify(facts, null, 2), evidence);
    element('p', `Source plan: ${facts.source_plan?.reason ?? 'unavailable'}`, panel);
    if (facts.source_plan) element('p', `Selected: ${facts.source_plan.selected.join(', ') || 'none'} · Deferred: ${facts.source_plan.deferred.join(', ') || 'none'} · Skipped: ${facts.source_plan.skipped.join(', ') || 'none'}`, panel);
    if (facts.scan_reference) element('p', `Scan evidence: ${facts.scan_reference}`, panel);
    if (facts.audio_metadata) {
      element('p', 'Audio TOC and candidate metadata (review before release):', panel);
      element('pre', JSON.stringify(facts.audio_metadata, null, 2), panel);
    }
    if (facts.manual_history) element('pre', `Manual history: ${JSON.stringify(facts.manual_history, null, 2)}`, panel);
    const pendingId = facts.manual_history?.at(-1)?.facts?.request_id;
    if (pendingId) {
      try {
        const request = await api(`/api/manual/requests/${pendingId}`);
        element('p', `Host action ${request.action}: ${request.state} · ${request.reason || request.path || ''}`, panel);
      } catch (_) { element('p', `Host request ${pendingId} status unavailable; retain detained media.`, panel); }
    }
    if (facts.simulated) element('p', 'Synthetic cycle: no physical media or camera photographs', panel);
    for (const row of job.sources) {
      const wrap = element('div', '', reviewPanel); wrap.className = 'source';
      element('h3', `Source ${row.source_id} · ${row.state}`, wrap);
      element('p', `Detention: ${row.path}`, wrap);
      if (row.released_path) element('p', `Released: ${row.released_path}`, wrap);
      if (row.evidence.error) element('p', `Error: ${row.evidence.error}`, wrap);
      if (facts[`progress_source_${row.source_id}`]) element('p', `Extraction: ${facts[`progress_source_${row.source_id}`].percent}%`, wrap);
      const decision = facts[`policy_source_${row.source_id}`];
      if (decision) {
        element('p', `${decision.confidence || 'unknown'} · ${decision.classification} · ${(decision.blockers || []).join('; ') || 'no blockers'}`, wrap);
        const disclosure = element('details', '', wrap);
        element('summary', 'Per-field predictions, provenance and conflicts', disclosure);
        element('pre', JSON.stringify(decision.field_evidence, null, 2), disclosure);
        if (decision.rerip_of) element('p', `Re-rip of cycle ${decision.rerip_of}; earlier records are retained.`, wrap);
      }
    if (row.state === 'released' || row.state === 'deleted') continue;
    if (!facts.simulated) {
      const detain = element('button', 'Detain (override automatic release)', wrap);
      detain.type = 'button';
      detain.addEventListener('click', async () => {
        try {
          await api('/api/manual/action', {method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({cycle:job.id,source_id:row.source_id,action:'detain'})});
          notice('Manual detention recorded; automatic release blocked.'); detail(job.id);
        } catch (error) {notice(error.message,true);}
      });
    }
    if (!['complete','failed','interrupted'].includes(row.state)) continue;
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
  element('p', 'Human identification is authoritative. Correct publishes automatically if technically complete. Explicit Publish may override incomplete verification; the audit records the problem.', form);
  const select = document.createElement('select');
  for (const category of ['movie','tv','music','audiobook']) {
    const option = element('option', category, select); option.value = category;
  }
  select.value = job.category === 'unknown' ? 'movie' : job.category;
  form.appendChild(select);
  const fields = document.createElement('div'); form.appendChild(fields);
  const draft = {};
  const decision = job.evidence?.[`policy_source_${row.source_id}`] || {};
  const suggested = {...job.evidence?.audio_metadata?.facts,
    ...Object.assign({}, ...(job.evidence?.recognition || []).slice().reverse().map(o => o.fields || {})),
    ...(decision.fields || {})};
  const history = (job.evidence?.manual_history || []).filter(h => h.source_id === row.source_id);
  Object.assign(suggested, history.at(-1)?.facts?.facts || {});
  const message = element('p', '', form);
  const preview = element('button', 'Preview filename', form); preview.type = 'button';
  const submit = element('button', 'Queue verified host release', form); submit.type = 'submit';
  const correct = !job.evidence?.simulated ? element('button', 'Update and Publish (verified)', form) : null;
  if (correct) correct.type = 'button';
  const publish = !job.evidence?.simulated ? element('button', 'Publish despite warnings (manual override)', form) : null;
  if (publish) publish.type = 'button';
  const remove = !job.evidence?.simulated ? element('button', 'Delete detained file (keep history)', form) : null;
  if (remove) remove.type = 'button';
  let previewToken = null;
  function render() {
    previewToken = null;
    fields.replaceChildren();
    const names = {movie:['title','version'], tv:['series','season','episode','version'],
      music:['artist','album','disc','track','track_title'], audiobook:['author','narrator','performer','book','part','disc','track','track_title']}[select.value];
    for (const name of names) {
      const label = element('label', name.replaceAll('_', ' '), fields);
      const input = document.createElement('input'); input.name = name; input.autocomplete = 'off';
        input.value = String(draft[name] ?? (name === 'track' ? row.source_id :
          name === 'track_title' ? suggested.track_titles?.[String(row.source_id)] || '' :
          name === 'episode' ? suggested.episode ?? (suggested.episodes?.length === 1 ? suggested.episodes[0] : '') :
          name === 'version' ? suggested.version ?? suggested.edition ?? '' : suggested[name] ?? ''));
      if (['season','episode','track','part','disc'].includes(name)) {
        input.type = 'number'; input.min = name === 'season' ? '0' : '1'; input.step = '1';
      }
      input.addEventListener('input', () => { previewToken = null; draft[name] = input.value; }); label.appendChild(input);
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
  let pending = false;
  async function manual(action) {
    if (pending) return;
    try {
      const data = payload();
      if (action === 'delete' && !window.confirm('Delete this detained file permanently? Its evidence stays recorded.')) return;
      if (action === 'publish' && !window.confirm('Publish even if this rip is incomplete or technically failed? Missing episodes, versions or streams will NOT be repaired. Your explicit override is audited.')) return;
      pending = true;
      for (const button of form.querySelectorAll('button')) button.disabled = true;
      const response = await api('/api/manual/action', {method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({...data,action})});
      message.textContent = response.id ? `Host request ${response.id} queued; check job history for completion.` : response.state;
      // Keep corrections mounted until the host confirms success; a queue
      // acknowledgement is not a successful media move.
      if (response.id) {
        const check = element('button', 'Check host result', form); check.type = 'button';
        check.addEventListener('click', async () => {
          try {
            const result = await api(`/api/manual/requests/${response.id}`);
            message.textContent = `${result.state}: ${result.reason || result.path || ''}`;
            if (result.state === 'completed') { editing = false; await detail(job.id, true); }
            else if (!['requested','attempted','deletion_pending'].includes(result.state)) {
              pending = false;
              for (const button of form.querySelectorAll('button')) button.disabled = false;
              check.remove();
            }
          } catch (error) {message.textContent = error.message;}
        });
      }
    } catch (error) {
      message.textContent = error.message; pending = false;
      for (const button of form.querySelectorAll('button')) button.disabled = false;
    }
  }
  if (correct) correct.addEventListener('click', () => manual('correct'));
  if (publish) publish.addEventListener('click', () => manual('publish'));
  if (remove) remove.addEventListener('click', () => manual('delete'));
}
async function history(append = false) {
  try { const data = await api(`/api/history?limit=20&offset=${offset}`);
    cycleList(data.items, $('history-items'), append); offset += data.items.length;
    $('more').disabled = data.items.length < 20;
  } catch (err) {notice(err.message, true);}
}
for (const button of document.querySelectorAll('[data-tab]')) button.addEventListener('click', async () => {
  if ((button.dataset.tab === 'dataset') !== (activeTab === 'dataset')) {
    try {await api('/api/diagnostic/mode', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({enabled: button.dataset.tab === 'dataset'})});}
    catch (error) {notice(error.message, true); return;}
  }
  activeTab = button.dataset.tab;
  for (const id of ['dashboard','history','dataset','settings']) $(id).hidden = id !== activeTab;
  if (activeTab === 'history') {offset = 0; history();}
  if (activeTab === 'dataset') {
    if (backgroundWarning) { $('message').textContent = ''; backgroundWarning = false; }
    datasetStatus();
    if (latestCameraStatus) cameraPreview(latestCameraStatus);
  }
});
$('more').addEventListener('click', () => history(true));
let datasetDraft = null, datasetBusy = false;
const truthNames = ['media_type','title','franchise','series','season','disc_number','episode_range','edition'];
const extraNames = ['release_year','artist','album','track_count','track_number','track_title','book_title','author'];
const datasetVisible = {
  tv: ['series','season','disc_number','episode_range'],
  movie: ['title','release_year','disc_number'],
  music: ['artist','album','disc_number','track_count'],
  audiobook: ['book_title','author','disc_number','track_count']
};
function renderDatasetFields() {
  const category = $('dataset-category').value;
  for (const wrap of document.querySelectorAll('#dataset-fields [data-field], #dataset-extra-fields [data-field], #dataset-advanced-fields [data-field]')) {
    const name = wrap.dataset.field;
    wrap.hidden = !datasetVisible[category].includes(name) && name !== 'edition';
  }
}
function fieldControl(name, parent) {
  const wrap = element('div', '', parent); wrap.className = 'source'; wrap.dataset.field = name;
  const labels = {series:'Full series name', title:'Movie title', season:'Season',
    disc_number:'Disc number', episode_range:'First and last episode',
    release_year:'Release year', artist:'Artist', album:'Album title',
    track_count:'Track count', book_title:'Book or audio-drama title',
    author:'Author', edition:'Edition', printed_identifier:'Printed identifier',
    disc_format:'Disc format'};
  element('strong', labels[name] || name.replaceAll('_', ' '), wrap);
  let value;
  if (name === 'disc_format') {
    value = document.createElement('select');
    for (const [v,label] of [['','Unknown'],['dvd','DVD'],['blu-ray','Blu-ray'],['cd','CD']]) {
      const opt = element('option', label, value); opt.value = v;
    }
    wrap.appendChild(value);
  } else if (name === 'episode_range') {
    value = document.createElement('span'); wrap.appendChild(value);
    for (const label of ['start','end']) {
      const input = document.createElement('input'); input.type = 'number'; input.min = '1';
      input.max = '999'; input.placeholder = label === 'start' ? 'First episode' : 'Last episode';
      input.dataset.bound = label; value.appendChild(input);
    }
  } else {
    value = document.createElement('input'); value.autocomplete = 'off';
    if (['season','disc_number','track_count','release_year'].includes(name)) {
      value.type = 'number'; value.min = '1'; value.max = name === 'release_year' ? '9999' : '999';
    }
    if (name === 'edition') value.placeholder = 'Optional / leave unknown';
    wrap.appendChild(value);
  }
  const evidence = document.createElement('details'); evidence.className = 'evidence';
  element('summary', 'Evidence (optional)', evidence);
  const status = document.createElement('select'); status.dataset.role = 'status'; evidence.appendChild(status);
  for (const [key, label] of [['visible','Visible on retained snapshot'],
                               ['independent','Independently confirmed'],['unknown','Not confirmed']]) {
    const option = element('option', label, status); option.value = key;
  }
  const evidenceInputs = document.createElement('span'); evidence.appendChild(evidenceInputs);
  wrap.appendChild(evidence);
  function renderEvidence() {
    const prior = evidenceInputs.querySelector('[data-role=snapshot]')?.value;
    const priorReference = evidenceInputs.querySelector('[data-role=reference]')?.value || '';
    evidenceInputs.replaceChildren();
    if (status.value === 'visible') {
      const images = datasetDraft?.images || [];
      if (images.length > 1) {
        const select = document.createElement('select'); select.dataset.role = 'snapshot';
        for (const row of images) {
          const option = element('option', row.image_id.slice(0, 12), select); option.value = row.image_id;
        }
        if ([...select.options].some(option => option.value === prior)) select.value = prior;
        evidenceInputs.appendChild(select);
      }
    } else if (status.value === 'independent') {
      const input = document.createElement('input'); input.dataset.role = 'reference';
      input.maxLength = 500; input.placeholder = 'Required source/reference and what it confirms';
      input.value = priorReference; evidenceInputs.appendChild(input);
    }
  }
  status.addEventListener('change', renderEvidence); renderEvidence();
  return wrap;
}
function resetDatasetForm() {
  const fields = $('dataset-fields'); fields.replaceChildren();
  const advanced = $('dataset-advanced-fields'); advanced.replaceChildren();
  const extra = $('dataset-extra-fields'); extra.replaceChildren();
  const categoryLabel = element('label', 'Media category ', fields);
  const category = document.createElement('select'); category.id = 'dataset-category';
  for (const [key,label] of [['tv','TV series'],['movie','Movie'],['music','Music'],
                             ['audiobook','Audiobook / audio drama']]) {
    const option = element('option', label, category); option.value = key;
  }
  categoryLabel.appendChild(category);
  category.addEventListener('change', renderDatasetFields);
  for (const name of truthNames.filter(name => !['media_type','franchise'].includes(name)))
    fieldControl(name, name === 'edition' ? advanced : fields);
  for (const name of extraNames.filter(name => datasetVisible.movie.includes(name) ||
    datasetVisible.music.includes(name) || datasetVisible.audiobook.includes(name))) fieldControl(name, extra);
  const identifier = $('dataset-identifier'); identifier.replaceChildren();
  fieldControl('printed_identifier', identifier);
  const format = $('dataset-format-field'); format.replaceChildren(); fieldControl('disc_format', format);
  $('dataset-advanced').open = false;
  renderDatasetFields();
  $('dataset-notes').value = '';
}
function draftFormKey() { return datasetDraft ? `uarm-dataset-form-${datasetDraft.draft_id}` : null; }
function rememberDatasetForm() {
  const key = draftFormKey();
  if (!key) return;
  const values = {};
  for (const wrap of document.querySelectorAll('#dataset-form [data-field]')) {
    values[wrap.dataset.field] = {
      status: wrap.querySelector('[data-role=status]').value,
      value: [...wrap.querySelectorAll('input:not([data-role=reference]), select:not([data-role])')]
        .map(input => input.value),
      reference: wrap.querySelector('[data-role=reference]')?.value || '',
      snapshot: wrap.querySelector('[data-role=snapshot]')?.value || ''
    };
  }
  try { sessionStorage.setItem(key, JSON.stringify({values, category:$('dataset-category').value,
    notes:$('dataset-notes').value})); }
  catch (_) { /* In-memory form remains intact if storage is unavailable. */ }
}
function recoverDatasetForm() {
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(draftFormKey()) || 'null'); }
  catch (_) { return; }
  if (!saved) return;
  const category = saved.category || saved.values?.media_type?.value?.[0];
  if (datasetVisible[category]) $('dataset-category').value = category;
  renderDatasetFields();
  for (const wrap of document.querySelectorAll('#dataset-form [data-field]')) {
    const row = saved.values?.[wrap.dataset.field];
    if (!row) continue;
    const inputs = [...wrap.querySelectorAll('input:not([data-role=reference]), select:not([data-role])')];
    inputs.forEach((input, index) => { if (row.value[index] !== undefined) input.value = row.value[index]; });
    const status = wrap.querySelector('[data-role=status]');
    status.value = row.status === 'validated' ? 'visible' : row.status;
    status.dispatchEvent(new Event('change'));
    const reference = wrap.querySelector('[data-role=reference]');
    if (reference) reference.value = row.reference;
    const snapshot = wrap.querySelector('[data-role=snapshot]');
    if (snapshot && [...snapshot.options].some(o => o.value === row.snapshot)) snapshot.value = row.snapshot;
    if (status.value !== 'visible') wrap.querySelector('details').open = true;
  }
  $('dataset-notes').value = saved.notes || '';
  renderDatasetFields();
}
function validateDatasetForm() {
  let first = null;
  const category = $('dataset-category');
  if (!datasetVisible[category.value]) {
    $('dataset-message').textContent = 'Select a media category.';
    category.focus();
    return false;
  }
  for (const wrap of document.querySelectorAll('#dataset-form [data-field]')) {
    wrap.querySelector('.field-error')?.remove();
    if (wrap.hidden) continue;
    const name = wrap.dataset.field;
    const status = wrap.querySelector('[data-role=status]').value;
    const entry = fieldValue(wrap);
    let error = '';
    if (status === 'unknown' && hasFieldInput(wrap))
      error = 'Choose visible or independently confirmed, or clear this value.';
    else if (status === 'independent' && entry.status === 'validated' && !entry.source.reference)
      error = 'Enter an independent source/reference for this field, or choose Unknown.';
    else if (entry.status === 'validated' && name === 'episode_range' &&
      entry.value.start && entry.value.end && entry.value.start > entry.value.end)
      error = 'First episode must not exceed last episode.';
    else if (entry.status === 'validated' &&
      ['season','disc_number','track_count','release_year'].includes(name) &&
      (!Number.isInteger(entry.value) || entry.value < 1 || entry.value > (name === 'release_year' ? 9999 : 999)))
      error = 'Enter a positive number in the allowed range.';
    if (error) {
      const message = element('p', `${name.replaceAll('_',' ')}: ${error}`, wrap);
      message.className = 'field-error bad';
      wrap.querySelector('details').open = true;
      first ||= wrap;
    }
  }
  if (first) { first.scrollIntoView({block:'center'}); first.querySelector('[data-role=reference],input,select')?.focus(); }
  return !first;
}
function hasFieldInput(wrap) {
  return [...wrap.querySelectorAll('input:not([data-role=reference]), select:not([data-role])')]
    .some(input => input.value.trim() !== '');
}
function fieldValue(wrap) {
  if (wrap.hidden) return {status:'unknown', value:null, source:null};
  const name = wrap.dataset.field, status = wrap.querySelector('[data-role=status]').value;
  if (status === 'unknown' || !hasFieldInput(wrap)) return {status:'unknown', value:null, source:null};
  const value = name === 'episode_range' ? Object.fromEntries([...wrap.querySelectorAll('[data-bound]')]
    .map(input => [input.dataset.bound, input.value ? Number(input.value) : null])) :
    name === 'disc_format' ? wrap.querySelector('select').value :
    ['season','disc_number','track_count','release_year'].includes(name) ? Number(wrap.querySelector('input').value) :
    wrap.querySelector('input').value.trim();
  const source = status === 'visible' ?
    {kind:'visible', image_id:wrap.querySelector('[data-role=snapshot]')?.value || datasetDraft.images[0]?.image_id} :
    {kind:'independent', reference:wrap.querySelector('[data-role=reference]').value.trim()};
  return {status:'validated', value, source};
}
async function datasetStatus() {
  try {
    const status = await api('/api/dataset/status');
    $('dataset-status').textContent = `${status.disc_count} discs · ${status.image_count} snapshots saved · ${status.manifest}` +
      (status.capture_available ? '' : ' · Host camera capture unavailable');
    const id = localStorage.getItem('uarm-dataset-draft');
    if (id && !datasetDraft) {
      try {
        const result = await api(`/api/dataset/save-status?draft_id=${encodeURIComponent(id)}`);
        if (result.state === 'saved') {
          localStorage.removeItem('uarm-dataset-draft');
          try { sessionStorage.removeItem(`uarm-dataset-form-${id}`); } catch (_) {}
          $('dataset-message').textContent = `Saved disc ${id} with ${result.images} snapshots (confirmed after reconnect).`;
        } else if (result.state === 'draft') {
          datasetDraft = await api(`/api/dataset/draft/${encodeURIComponent(id)}`);
          resetDatasetForm(); recoverDatasetForm();
        } else throw Error('Draft status uncertain; do not resubmit until checked.');
      }
      catch (_) {
        $('dataset-message').textContent = 'Unable to verify saved draft status. Existing draft ID and form entries are preserved; do not create a duplicate disc.';
      }
    }
    renderDataset(status.capture_available);
  } catch (err) { $('dataset-message').textContent = err.message; }
}
function renderDataset(available) {
  $('dataset-new').disabled = !!datasetDraft || datasetBusy;
  $('dataset-capture').disabled = !available || !datasetDraft || datasetBusy || datasetDraft.images.length >= 8;
  $('dataset-form').hidden = !datasetDraft || !datasetDraft.images.length;
  const panel = $('dataset-images'); panel.replaceChildren();
  for (const row of datasetDraft?.images || []) {
    const wrap = element('div', '', panel); wrap.className = 'source';
    const qualified = row.capture_metadata.qualification;
    const image = document.createElement('img'); image.className = 'photo';
    image.alt = `Full-resolution rotated inspection of capture ${row.image_id}`;
    const base = `/api/dataset/draft/${datasetDraft.draft_id}/${row.image_id}`;
    // Always display the already-rotated inspection derivative, never the native
    // untouched JPEG (which may appear upside-down in a browser).
    const imageUrl = row.inspection ?
      `${base}-inspection.jpg?v=${encodeURIComponent(row.inspection.sha256)}` : '';
    wrap.appendChild(image);
    const link = element('a', row.inspection ? 'Open upright inspection at full resolution (browser zoom)' :
      'Inspection unavailable; retake this legacy snapshot', wrap);
    if (imageUrl) { link.href = imageUrl; link.target = '_blank'; link.rel = 'noopener'; }
    const original = element('a', ' · Download untouched original', wrap);
    original.href = base + '.jpg'; original.download = `${row.image_id}-original.jpg`;
    if (row.crop) {
      const cropped = element('a', ' · Inspect disc-region crop', wrap);
      cropped.href = base + '-crop.jpg'; cropped.target = '_blank'; cropped.rel = 'noopener';
    }
    const settings = row.capture_metadata.negotiated || {};
    const dimensions = element('p', 'Loading decoded image dimensions…', wrap);
    const showDimensions = () => {
      const width = image.naturalWidth, height = image.naturalHeight;
      dimensions.textContent = `${row.capture_metadata.captured_utc || 'Capture time unavailable'} · ` +
        `${width > 0 && height > 0 ? `${width}×${height} decoded` : 'Decoded dimensions unavailable'} · ` +
        `${settings.pixel_format || 'legacy'} ${settings.fps || '?'} fps · original SHA-256 ${row.sha256}`;
    };
    image.addEventListener('load', showDimensions);
    image.addEventListener('error', () => { dimensions.textContent = 'Image unavailable; cannot verify dimensions.'; });
    if (imageUrl) image.src = imageUrl;
    if (image.complete && image.naturalWidth > 0) showDimensions();
    element('p', qualified ? `${qualified.status}: ${qualified.reason}; sharpness ${qualified.selected_metrics?.sharpness}, peak ${qualified.peak_sharpness}, frames ${qualified.frames_examined}, duration ${qualified.duration_seconds}s` :
      'Legacy snapshot: no quality qualification. Delete / retake before saving.', wrap);
    if (qualified) element('details', '', wrap).appendChild(element('pre', JSON.stringify(row.capture_metadata, null, 2), document.createDocumentFragment()));
    const remove = element('button', 'Delete / retake this snapshot', wrap); remove.type = 'button';
    remove.disabled = datasetBusy;
    remove.addEventListener('click', async () => {
      try {
        datasetBusy = true; const deleted = await api('/api/dataset/delete', {method:'POST',
          headers:{'Content-Type':'application/json'}, body:JSON.stringify({draft_id:datasetDraft.draft_id,image_id:row.image_id})});
        datasetDraft = deleted;
        for (const field of document.querySelectorAll('#dataset-form [data-field]')) {
          const status = field.querySelector('[data-role=status]');
          if (status.value === 'visible') status.dispatchEvent(new Event('change'));
        }
        await datasetStatus();
      } catch (err) { $('dataset-message').textContent = err.message; }
      finally {datasetBusy = false; renderDataset(available);}
    });
  }
}
$('dataset-new').addEventListener('click', async () => {
  try {
    datasetDraft = await api('/api/dataset/new', {method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    localStorage.setItem('uarm-dataset-draft', datasetDraft.draft_id);
    resetDatasetForm(); $('dataset-message').textContent = 'Present one physical disc; capture one or more full-frame snapshots.';
    await datasetStatus();
  } catch (err) {$('dataset-message').textContent = err.message;}
});
$('dataset-capture').addEventListener('click', async () => {
  try {
    datasetBusy = true; stopCamera(30000); renderDataset(false);
    await new Promise(resolve => setTimeout(resolve, 1200));
    const row = await api('/api/dataset/capture', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({draft_id:datasetDraft.draft_id})});
    datasetDraft.images.push(row);
    $('dataset-message').textContent = 'Inspect the full-frame still; delete it to retake before saving.';
    // Rebuild snapshot selectors to include the newly captured view.
    for (const wrap of document.querySelectorAll('#dataset-form [data-field]')) {
      const status = wrap.querySelector('[data-role=status]');
      if (status.value === 'visible') status.dispatchEvent(new Event('change'));
    }
  } catch (err) {$('dataset-message').textContent = err.message;}
  finally {datasetBusy = false; cameraPauseUntil = 0; await datasetStatus(); refresh();}
});
 $('dataset-form').addEventListener('submit', async event => {
   event.preventDefault();
   if (datasetBusy || !datasetDraft) return;
   rememberDatasetForm();
   if (!validateDatasetForm()) {
     $('dataset-message').textContent = 'Save blocked: correct the highlighted fields. Your entries are preserved.';
     return;
   }
   const legacy = datasetDraft.images.filter(row =>
     row.capture_metadata?.qualification?.status !== 'qualified' || !row.inspection);
   if (legacy.length) {
     $('dataset-message').textContent = `Save blocked: ${legacy.length} legacy or unqualified snapshot(s) in this draft. Delete / retake those snapshots; the other images and form entries remain intact.`;
     return;
   }
   datasetBusy = true;
   const button = $('dataset-form').querySelector('[type=submit]');
   button.disabled = true;
   $('dataset-message').textContent = 'Saving disc and ground truth…';
   $('dataset-form').setAttribute('aria-busy', 'true');
   const draftId = datasetDraft.draft_id;
   const controller = new AbortController();
   const timer = setTimeout(() => controller.abort(), 15000);
   let uncertain = false;
   try {
     const category = $('dataset-category').value;
     const fields = Object.fromEntries(truthNames.map(name => [name,
       ['media_type','franchise'].includes(name) ? {status:'unknown',value:null,source:null} :
       fieldValue(document.querySelector(`#dataset-form [data-field=${name}]`))]));
     const additionalFields = Object.fromEntries(extraNames.filter(name =>
       datasetVisible[category].includes(name)).map(name =>
       [name, fieldValue(document.querySelector(`#dataset-extra-fields [data-field=${name}]`))]));
    const identifier = fieldValue(document.querySelector('#dataset-identifier [data-field]'));
    const discFormat = fieldValue(document.querySelector('#dataset-format-field [data-field]'));
     const saved = await api('/api/dataset/save', {method:'POST',headers:{'Content-Type':'application/json'},
       signal:controller.signal,
       body:JSON.stringify({draft_id:datasetDraft.draft_id, fields, media_category:category,
         media_category_source:null, additional_fields:additionalFields, disc_format:discFormat,
        printed_identifier:identifier.status === 'unknown' ? null :
          {value:identifier.value, source:identifier.source}, notes:$('dataset-notes').value})});
     localStorage.removeItem('uarm-dataset-draft');
     try { sessionStorage.removeItem(draftFormKey()); } catch (_) {}
     datasetDraft = null;
    $('dataset-message').textContent = `Saved disc ${saved.physical_disc_id} with ${saved.images} original snapshots. Select New / next disc.`;
    resetDatasetForm(); await datasetStatus();
   } catch (err) {
     if (err.name === 'AbortError' || err instanceof TypeError) {
       try {
         const statusController = new AbortController();
         const statusTimer = setTimeout(() => statusController.abort(), 5000);
         let result;
         try {
           result = await api(`/api/dataset/save-status?draft_id=${encodeURIComponent(draftId)}`,
             {signal:statusController.signal});
         } finally { clearTimeout(statusTimer); }
         if (result.state === 'saved') {
           localStorage.removeItem('uarm-dataset-draft');
           try { sessionStorage.removeItem(draftFormKey()); } catch (_) {}
           datasetDraft = null;
           $('dataset-message').textContent = `Saved disc ${draftId} with ${result.images} snapshots (confirmed after response timeout).`;
           resetDatasetForm(); await datasetStatus();
         } else {
           $('dataset-message').textContent = 'Save timed out; draft and entries preserved. Check save status before retrying.';
         }
       } catch (_) {
         $('dataset-message').textContent = 'Save status uncertain. Draft and entries preserved; do not submit again until status can be checked.';
         uncertain = true;
         return;
       }
     } else $('dataset-message').textContent = `Save failed: ${err.message}. Entries preserved.`;
   } finally {
     clearTimeout(timer);
     datasetBusy = false;
     $('dataset-form').removeAttribute('aria-busy');
     if (datasetDraft) button.disabled = uncertain;
     renderDataset(true);
   }
 });
 $('dataset-form').addEventListener('input', rememberDatasetForm);
 $('dataset-form').addEventListener('change', rememberDatasetForm);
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
$('settings').prepend($('camera-settings-panel'));
$('camera-settings-panel').hidden = false;
let focusEditing = false;
function renderFocus(row) {
  const manual = row.controls?.focus_absolute;
  const auto = row.controls?.focus_automatic_continuous;
  const slider = $('focus-position');
  if (manual) {
    slider.min = manual.min; slider.max = manual.max; slider.step = manual.step;
  }
  if (!focusEditing) {
    $('focus-mode').value = row.config.mode;
    slider.value = row.config.manual_position;
  }
  slider.disabled = !manual || $('focus-mode').value !== 'manual';
  $('focus-value').textContent = slider.value;
  $('focus-readout').textContent = `Readback position: ${row.position ?? manual?.value ?? 'unavailable'} · ROI sharpness: ${row.sharpness ?? 'unavailable'} · autofocus status: ${row.autofocus_status ?? 'unavailable'}`;
  $('focus-support').textContent = `Continuous autofocus: ${auto ? 'supported' : 'unsupported'} · manual: ${manual ? `${manual.min}–${manual.max}, step ${manual.step}` : 'unsupported'} · single-shot / focus lock: ${row.single_shot ? 'supported' : 'unsupported by this webcam'}`;
  $('focus-restore').disabled = !row.previous_available;
}
async function refreshFocus() {
  if (activeTab !== 'settings' || document.hidden) return;
  try { renderFocus(await api('/api/camera/settings')); }
  catch (error) { $('focus-readout').textContent = error.message; }
}
$('focus-mode').addEventListener('change', () => {
  focusEditing = true; $('focus-position').disabled = $('focus-mode').value !== 'manual';
});
$('focus-position').addEventListener('input', () => {
  focusEditing = true; $('focus-value').textContent = $('focus-position').value;
});
for (const action of ['save', 'restore', 'reset']) $('focus-' + action).addEventListener('click', async () => {
  try {
    const data = await api('/api/camera/settings', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify(action === 'save' ?
        {action, mode:$('focus-mode').value, manual_position:Number($('focus-position').value)} : {action})});
    focusEditing = false; renderFocus(data); await refreshFocus();
    notice('Camera focus applied and saved; check the live preview before capture.');
  } catch (error) {notice(error.message, true);}
});
refresh(); setInterval(() => {refresh(); refreshFocus();}, 3000);
