'use strict';
const $ = id => document.getElementById(id);
let activeCycle = null, offset = 0, activeTab = 'dashboard', editing = false;
let pendingSnapshot = null;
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
    $('benchmark-count').textContent = status.benchmark_runs;
    $('benchmark-monitor').textContent = status.benchmark_monitor;
    $('benchmark-error').textContent = status.benchmark_error || '';
    $('benchmark-calibration').textContent = status.benchmark_calibration || '';
    $('benchmark-action').textContent = status.benchmark_operator_action || '';
    const live = $('benchmark-live-preview');
    live.hidden = !status.benchmark_preview_available;
    $('camera-tile-status').textContent = live.hidden ? 'Waiting for a fresh open-tray image.' : 'Live open-tray sample; inspect the retained checkpoint photo before continuing.';
    if (!live.hidden) live.src = `/api/benchmark/preview.jpg?t=${Date.now()}`;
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
      $('benchmark-vision').textContent = JSON.stringify(pending.vision, null, 2);
      $('benchmark-masterlist').textContent = JSON.stringify(pending.masterlist_candidates, null, 2);
    }
    const benchmarks = await api('/api/benchmark/history');
    $('benchmark-history').replaceChildren();
    for (const run of benchmarks.items.slice(-10).reverse()) {
      const button = element('button', `${run.run_id.slice(0, 10)} · ${run.category || 'incomplete'} · ${(run.classification || []).join(', ') || run.state || 'pending'} · cleanup: ${run.cleanup?.blocked?.length ? 'blocked' : run.cleanup?.state || 'recorded'}`, $('benchmark-history'));
      button.type = 'button';
      button.addEventListener('click', async () => {
        try {
          const result = await api(`/api/benchmark/runs/${run.run_id}`);
          const panel = $('detail'); panel.replaceChildren();
          element('h2', `Benchmark ${run.run_id}`, panel);
          for (const source of result.report.results || []) {
            element('p', `Source ${source?.source_id ?? '?'}: ${source?.classification || 'unresolved'} · ${source?.blockers?.join('; ') || 'no policy blockers'}`, panel);
          }
          element('p', `Cleanup: ${JSON.stringify(result.cleanup)}`, panel);
        } catch (error) { notice(error.message, true); }
      });
    }
    $('activity').textContent = status.simulations_active ? 'Synthetic cycle running…' : 'Idle';
    $('physical-controls').hidden = !status.hardware_armed;
    $('physical-start').disabled = !!status.physical_active;
    $('physical-cancel').disabled = !status.physical_active;
    $('physical-error').textContent = status.physical_error || (status.physical_active ? 'Physical job in progress' : '');
    cycleList(status.recent, $('recent'));
    if (activeCycle && activeTab === 'dashboard' && !editing) await detail(activeCycle, true);
  } catch (err) { notice(`Cannot reach UARM: ${err.message}`, true); }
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
      music:['artist','album','track','track_title'], audiobook:['author','book','part','track','track_title']}[select.value];
    for (const name of names) {
      const label = element('label', name.replaceAll('_', ' '), fields);
      const input = document.createElement('input'); input.name = name; input.autocomplete = 'off';
      input.addEventListener('input', () => { previewToken = null; }); label.appendChild(input);
    }
    message.textContent = '';
  }
  select.addEventListener('change', render); render();
  function payload() {
    const facts = {source_id: row.source_id};
    for (const input of fields.querySelectorAll('input')) {
      const value = input.value.trim(); if (!value) continue;
      facts[input.name] = ['season','episode','track','part'].includes(input.name) ? Number(value) : value;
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
  try {await api('/api/physical/start', {method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({category:$('physical-category').value, ...(pendingSnapshot ? {snapshot:pendingSnapshot} : {})})});
    pendingSnapshot = null; notice('Physical rip requested; outputs remain detained unless fully qualified.'); refresh();}
  catch (err) {notice(err.message,true);}
});
$('physical-photo').addEventListener('click', async () => {
  try {const result = await api('/api/physical/photo', {method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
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
