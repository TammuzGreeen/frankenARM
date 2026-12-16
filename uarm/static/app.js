'use strict';
const $ = id => document.getElementById(id);
let activeCycle = null, offset = 0, activeTab = 'dashboard', editing = false;
let detailPanel = null, detailShown = '';
let pendingSnapshot = null;
let cameraSince = 0;
let cameraPauseUntil = 0;
let latestCameraStatus = null;
let refreshInProgress = false;
let backgroundWarning = false;
function stopCamera(pauseMs = 0) {
  const live = $('live-preview'); live.removeAttribute('src');
  cameraSince = 0;
  if (pauseMs) cameraPauseUntil = Date.now() + pauseMs;
}
function cameraPreview(status) {
  const live = $('live-preview');
  if (document.hidden || status.physical_active || Date.now() < cameraPauseUntil) {
    stopCamera(); live.hidden = true; return;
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
const findingNames = {category:'Category', title:'Title', series:'Series', season:'Season', disc:'Disc',
  episodes:'Episodes', year:'Year', edition:'Edition', artist:'Artist', album:'Album', author:'Author',
  book:'Book', narrator:'Narrator', performer:'Performer', part:'Part', ambiguous:'Marked ambiguous'};
const editableFields = {movie:['title','year','edition'], tv:['series','season','disc','episodes','edition'],
  music:['artist','album','disc','year'], audiobook:['author','book','narrator','performer','part','disc']};
const shown = value => Array.isArray(value) ? value.join(', ') : String(value);
// Models fill unread fields with placeholders; those are not findings.
const informative = value => value !== undefined && value !== false &&
  !(typeof value === 'string' && ['', 'n/a', 'unknown', 'null'].includes(value.trim().toLowerCase()));
function engineLine(engine) {
  const name = engine.model.split(':')[0];
  if (engine.error) return `${name}: no result (${engine.error})`;
  const values = Object.entries(engine.fields).filter(([, value]) => informative(value))
    .map(([key, value]) => `${findingNames[key] || key} ${shown(value)}`);
  return `${name}: ${values.join(' · ') || 'nothing identified'}`;
}
function cardSummary(row, node) {
  node.replaceChildren();
  if (row.photo) {
    const image = document.createElement('img'); image.className = 'thumb'; image.loading = 'lazy';
    image.src = `/api/snapshots/${encodeURIComponent(row.photo)}`; image.alt = 'Retained disc photograph';
    node.appendChild(image);
  } else element('span', 'no photograph', node).className = 'thumb muted';
  const text = element('div', '', node);
  const counts = Object.entries(row.sources || {}).map(([state, count]) => `${count} ${state}`).join(', ');
  element('strong', `${row.created_at.slice(0, 16)} · ${row.corrected?.category || (row.category_pending ? 'pending recognition' : row.category)} · ${row.state} · ${counts || 'no files'}`, text);
  if (row.corrected) element('p', `Your correction: ${Object.entries(row.corrected.facts).map(([key, value]) => `${findingNames[key] || key} ${shown(value)}`).join(' · ') || row.corrected.category}`, text).className = 'good';
  if (row.catalogue) element('p', `MusicBrainz (authoritative): ${[row.catalogue.artist, row.catalogue.album, row.catalogue.year].filter(Boolean).join(' · ')}`, text).className = 'good';
  for (const engine of row.engines || []) element('p', engineLine(engine), text);
  if (row.catalogue_search) element('p', `Catalogue search (not identity): ${row.catalogue_search.status} · ${row.catalogue_search.candidate_count} local leads`, text).className = 'muted';
  if (!(row.engines || []).length && !row.catalogue) element('p', row.simulated ? 'Synthetic cycle' : row.recognition_error || 'No engine findings recorded.', text).className = 'muted';
  if (row.problem) element('p', row.problem, text).className = 'bad';
}
function cycleList(rows, node, append = false) {
  // Reuse cards so a refresh never closes an open entry or discards edits.
  const cards = new Map([...node.querySelectorAll(':scope > details')].map(card => [card.dataset.id, card]));
  if (!append) for (const child of [...node.children]) {
    if (child.tagName !== 'DETAILS' || !rows.some(row => row.id === child.dataset.id)) child.remove();
  }
  node.querySelector(':scope > p')?.remove();
  for (const child of [...node.childNodes]) if (child.nodeType === Node.TEXT_NODE) child.remove();
  if (!rows.length && !append) element('p', 'No cycles yet.', node);
  rows.forEach((row, index) => {
    let card = cards.get(row.id);
    if (!card) {
      card = document.createElement('details'); card.className = 'cycle-card'; card.dataset.id = row.id;
      const head = element('summary', '', card); head.textContent = '';
      element('div', '', head).className = 'card-summary';
      element('div', '', card).className = 'card-body';
      head.firstChild.textContent = '';
      card.addEventListener('toggle', () => {
        const body = card.querySelector('.card-body');
        if (!card.open) {
          if (detailPanel === body) { activeCycle = null; detailPanel = null; editing = false; }
          body.replaceChildren(); return;
        }
        for (const other of document.querySelectorAll('.cycle-card[open]')) if (other !== card) other.open = false;
        $('detail').replaceChildren(); detailPanel = body; detail(row.id);
      });
      if (append) node.appendChild(card);
    }
    const signature = JSON.stringify(row);
    if (card.dataset.signature !== signature) {
      cardSummary(row, card.querySelector('.card-summary')); card.dataset.signature = signature;
    }
    if (!append && node.children[index] !== card) node.insertBefore(card, node.children[index] || null);
  });
}
function syncCards(job) {
  // History is not polled: bring its entry up to date with the job just read.
  for (const card of document.querySelectorAll('.cycle-card')) {
    if (card.dataset.id !== job.id || !card.dataset.signature) continue;
    const sources = {};
    for (const source of job.sources) sources[source.state] = (sources[source.state] || 0) + 1;
    const row = {...JSON.parse(card.dataset.signature), state: job.state, category: job.category,
      category_pending: job.evidence?.category_pending === true,
      sources, corrected: job.evidence?.operator_findings || null};
    cardSummary(row, card.querySelector('.card-summary')); card.dataset.signature = JSON.stringify(row);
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
function lastDiscSummary(disc) {
  if (!disc) return 'No finished disc to report.';
  const title = {extracted: 'Extracted', nothing_extracted: 'NOTHING WAS EXTRACTED',
    extraction_failed: 'EXTRACTION FAILED', failed: 'DISC CYCLE FAILED'}[disc.outcome] || disc.outcome;
  const counts = disc.verified === undefined ? '' :
    ` · ${disc.verified} verified, ${disc.failed} failed, ${disc.published} published`;
  const when = disc.at ? ` (${new Date(disc.at * 1000).toLocaleString()})` : '';
  return `${title}${counts}${when}${disc.reason ? ` — ${disc.reason}` : ''}`;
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
    $('web-hardware').textContent = 'isolated; no directly mounted drive or camera';
    const host = status.host_supervisor;
    const hostLabel = host.state === 'waiting_for_optical_drive' ? 'Waiting for optical drive' :
      host.state === 'ready_for_disc' && !host.drive_ready ? 'waiting for a current drive-readiness check' : host.state;
    $('supervisor').textContent = `${hostLabel} (last report: ${host.last_reported_at ? new Date(host.last_reported_at * 1000).toLocaleString() : 'unknown'})` +
      (host.activity ? ` · ${host.activity}; drive readiness not confirmed during this operation` : '') +
      (status.production_blockers?.length ? ` · Production blocked: ${status.production_blockers.join('; ')}` : '');
    $('release').textContent = releaseSummary(status.deployment);
    const free = status.host_supervisor.free_bytes || {};
    const gb = v => v == null ? 'unknown' : (v / 1e9).toFixed(1) + ' GB';
    $('storage').textContent = `detention ${gb(free.detention)} free · release ${gb(free.release)} free · state ${gb(free.state)} free`;
    $('monitor').textContent = hostLabel;
    $('monitor-error').textContent = status.monitor_error || '';
    $('last-disc').textContent = lastDiscSummary(status.last_disc);
    $('last-disc').className = status.last_disc && status.last_disc.outcome !== 'extracted' ? 'bad' : '';
    $('calibration').textContent = status.calibration || '';
    $('operator-action').textContent = status.operator_action || '';
    $('tray-status').textContent = JSON.stringify(status.tray || {});
    cameraPreview(status);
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
async function detail(id, quiet = false) {
  try {
    if (!quiet) editing = false;
    const job = await api(`/api/cycles/${encodeURIComponent(id)}`);
    if (quiet && (editing || activeCycle !== id)) return;
    const panel = detailPanel?.isConnected ? detailPanel : $('detail');
    // An unchanged job is left alone, so opened disclosures stay open.
    const signature = JSON.stringify(job);
    if (quiet && signature === detailShown && panel.childElementCount) return;
    detailShown = signature;
    activeCycle = id;
    syncCards(job);
    panel.replaceChildren();
    element('h2', `Cycle ${id.slice(0, 12)} · ${job.evidence?.category_pending ? 'pending recognition' : job.category} · ${job.state}`, panel);
    const facts = job.evidence || {};
    cycleRelease(job, panel);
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
    findings(job, reviewPanel);
    const evidence = element('details', '', photograph);
    element('summary', 'Raw recognition, OCR, drive identifiers and audit evidence', evidence);
    element('pre', JSON.stringify(facts, null, 2), evidence);
    if (facts.no_extraction_reason) element('p', facts.no_extraction_reason, panel).className = 'bad';
    else for (const problem of facts.scan_problems || []) element('p', problem, panel).className = 'bad';
    element('p', `Source plan: ${facts.source_plan?.reason ?? 'unavailable'}`, panel);
    if (facts.source_plan) element('p', `Selected: ${facts.source_plan.selected.join(', ') || 'none'} · Deferred: ${facts.source_plan.deferred.join(', ') || 'none'} · Skipped: ${facts.source_plan.skipped.join(', ') || 'none'}`, panel);
    if (facts.scan_reference) element('p', `Scan evidence: ${facts.scan_reference}`, panel);
    if (facts.audio_metadata) {
      element('p', 'Audio TOC and candidate metadata (review before release):', panel);
      element('pre', JSON.stringify(facts.audio_metadata, null, 2), panel);
    }
    if (facts.manual_history) {
      const past = element('details', '', panel);
      element('summary', `Manual history (${facts.manual_history.length})`, past);
      element('pre', JSON.stringify(facts.manual_history, null, 2), past);
    }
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
        const engram = decision.field_evidence?.engram;
        if (engram && (engram.mapping != null || engram.proposal != null))
          element('p', engram.mapping != null && decision.engram_mapping_accepted != null
            ? `Engram mapping accepted: episode ${engram.mapping} (confidence ${engram.confidence})`
            : `Engram proposal: episode ${engram.mapping ?? engram.proposal} — needs your review (${(engram.reasons || []).join('; ') || 'not accepted'})`, wrap);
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
    if (!quiet) (panel.closest('.cycle-card') || panel).scrollIntoView({behavior:'smooth', block:'start'});
  } catch (err) { notice(err.message, true); }
}
// AILA-396: one primary engine (Workflow E stages), Engram in place of Engine 2,
// the on-demand fallback, and what UARM accepted with its support.
const primaryEngines = ['primary', 'engine_1', undefined];
function firstPolicy(facts) {
  const key = Object.keys(facts).filter(k => k.startsWith('policy_source_')).sort()[0];
  return key ? facts[key] : null;
}
function engramCell(item) {
  if (!item) return '—';
  return `${shown(item.value)} (${item.tier >= 2 ? 'strong' : 'weak suggestion'})`;
}
function evidenceView(facts, engines, section) {
  const primary = engines.find(e => primaryEngines.includes(e.engine)) || null;
  const history = engines.filter(e => e !== primary);
  const policy = firstPolicy(facts);
  const decision = policy?.field_evidence || {};
  const engram = decision.engram || null;
  const fallback = Object.keys(facts).filter(k => k.startsWith('third_source_')).map(k => facts[k])
    .find(f => f && f.status !== 'unavailable') || null;
  if (primary?.error) element('p', `${primary.model}: ${primary.error}`, section).className = 'bad';
  const stages = primary?.stages || (primary ? {A: primary} : {});
  const columns = [];
  if (stages.A) columns.push([`Stage A · ${String(primary.model || 'primary').split(':')[0]} (photo only)`, k => stages.A.fields?.[k]]);
  if (stages.B) columns.push(['Stage B · with OCR', k => stages.B.fields?.[k]]);
  columns.push(['Engram (content)', k => engramCell(engram?.identity?.[k])]);
  if (fallback) columns.push([`Fallback · ${fallback.model || ''}`, k => fallback.fields?.[k] ?? fallback.blind?.fields?.[k]]);
  columns.push(['Accepted by UARM', k => {
    const value = decision.fields?.[k]; const support = decision.support?.[k];
    if (decision.conflicts?.[k]) return 'CONTRADICTED';
    return informative(value) ? `${shown(value)}${support ? ` · ${support.strength} (${support.sources.join(', ')})` : ''}` : '—';
  }]);
  const keys = Object.keys(findingNames).filter(k => columns.some(([, get]) => {
    const v = get(k); return informative(v) && v !== '—';
  }));
  if (keys.length) {
    const scroll = element('div', '', section); scroll.className = 'table-scroll';
    const table = element('table', '', scroll); table.textContent = '';
    const head = element('tr', '', table); head.textContent = '';
    element('th', 'Field', head);
    for (const [name] of columns) element('th', name, head);
    for (const key of keys) {
      const line = element('tr', '', table); line.textContent = '';
      element('th', findingNames[key], line);
      for (const [, get] of columns) { const v = get(key); element('td', informative(v) ? shown(v) : '—', line); }
    }
  }
  const workflow = primary?.workflow_e;
  if (workflow) {
    const diff = ['confirmed', 'added', 'corrected', 'contradicted'].map(name => {
      const items = (workflow[name] || []).map(x => typeof x === 'string' ? x : `${x.field} ${x.stage_a}→${x.stage_b}`);
      return items.length ? `${name}: ${items.join(', ')}` : null;
    }).filter(Boolean);
    element('p', `Workflow E${workflow.thinking ? ' (thinking on)' : ''}: stage B ${workflow.stage_b || 'not run'}` +
      (diff.length ? ` · ${diff.join(' · ')}` : '') + ' · one model, one vote', section);
  }
  if (primary?.ocr?.length) {
    const box = element('details', '', section);
    element('summary', `OCR transcription (${primary.ocr[0].ocr || 'OCR'}) — independent support for literal fields`, box);
    element('pre', primary.ocr.map(r => r.raw_text).join('\n'), box);
  }
  if (engram) {
    const role = {both: 'identity and mapping evidence', identity: 'identity evidence only'}[engram.role] || 'no usable evidence';
    const details = engram.details || {};
    element('p', `Engram: ${role} · ${engram.strength} · confidence ${engram.confidence ?? '—'} · chunk votes ` +
      `${details.vote_count ?? '—'}/${details.target_votes ?? '—'}` +
      (engram.competitors?.length ? ` · competing ${engram.competitors.join(', ')}` : ' · no competing episode') +
      (engram.reasons?.length ? ` · ${engram.reasons.join('; ')}` : ''), section);
  }
  const unresolved = decision.unresolved || [];
  if (unresolved.length) element('p', `Remaining contradictions: ${unresolved.join(', ')}`, section).className = 'bad';
  for (const [field, losers] of Object.entries(decision.overruled || {}))
    element('p', `${findingNames[field] || field}: ${losers.map(r => `${shown(r.value)} (${r.engine})`).join(', ')} overruled by stronger evidence`, section);
  if (decision.insufficient?.length) element('p', `Not yet sufficient: ${decision.insufficient.join('; ')}`, section);
  if (history.length) {
    const audit = element('details', '', section);
    element('summary', 'Historical Engine 2 results (audit only; no longer used for decisions)', audit);
    for (const engine of history) element('p', engine.model ? engineLine({fields: {}, ...engine}) : JSON.stringify(engine), audit);
  }
}
function findings(job, parent) {
  const facts = job.evidence || {};
  const engines = (facts.recognition || []).filter(row => row && typeof row === 'object');
  const corrected = facts.operator_findings;
  const section = element('div', '', parent); section.className = 'findings';
  element('h3', 'Identity evidence', section);
  const search = facts.video_catalogue_search;
  if (search) {
    const panel = element('details', '', section);
    element('summary', `Disc-label catalogue search: ${search.status} (not confirmed identity)`, panel);
    element('p', `${search.coverage} ${search.decision_effect}`, panel);
    element('p', `Cycle ${search.cycle_id}; scan ${search.scan_reference || 'unavailable'}; snapshot ${search.snapshot_reference || 'unavailable'}. One disc evidence source.`, panel);
    for (const label of search.labels || []) element('p', `CINFO:${label.attribute_code}: ${label.text || 'absent'} — ${JSON.stringify(label.fields)} — ${label.uncertainty}`, panel);
    element('p', `Local references ${search.before_count} → label leads ${search.label_count} → independently scoped ${search.candidate_count}. Filters: ${JSON.stringify(search.filters)}`, panel);
    element('p', `Independent scoping (not additional label support): ${JSON.stringify(search.independent_filters)}`, panel);
    if (search.status === 'missing_reference') element('p', 'No matching local reference; not evidence against the independently observed identity.', panel);
    for (const row of search.disagreements || []) element('p', `Unresolved search disagreement: ${JSON.stringify(row)}`, panel);
    for (const lead of search.label_leads || []) element('p', `Label-only lead (may be wrong): ${lead.canonical_name || lead.identity} · ${lead.id} · ${lead.edition || 'edition unknown'} · ${lead.file}`, panel);
    for (const lead of search.candidates || []) {
      element('p', `Scoped search lead, not confirmed identity: ${lead.canonical_name || lead.identity} · ${lead.id}`, panel);
      for (const name of lead.naming_preview || []) element('p', `Catalogue naming preview only (no scanned source assigned): ${name.kind} · ${name.preview_name}`, panel);
    }
    for (const support of search.review_support || []) element('p', `Catalogue field comparison: ${support.reference_id} · ${support.observation_source} · ${JSON.stringify(support.fields)} · ${support.source_url || 'no external source'} · ${support.reason} No new observation or decision authority.`, panel);
  }
  const catalogue = facts.audio_metadata?.authoritative ? facts.audio_metadata.facts : null;
  if (catalogue) element('p', `MusicBrainz identifies this disc: ${[catalogue.artist, catalogue.album, catalogue.year].filter(Boolean).join(' · ')}. It outranks the vision engines.`, section).className = 'good';
  if (!engines.length) element('p', catalogue ? 'Vision engines were not needed.' : facts.recognition_error || 'No engine findings recorded.', section);
  evidenceView(facts, engines, section);
  if (['captured','scanning','extracting','recognizing'].includes(job.state)) return;
  element('h3', 'Your correction', section);
  const form = element('form', '', section); form.textContent = '';
  const select = document.createElement('select'); select.setAttribute('aria-label', 'Corrected category');
  for (const category of Object.keys(editableFields)) element('option', category, select).value = category;
  const first = engines.map(engine => engine.fields?.category).find(Boolean);
  select.value = corrected?.category || catalogue?.category || (editableFields[first] ? first : editableFields[job.category] ? job.category : 'movie');
  form.appendChild(select);
  const fields = element('div', '', form);
  const draft = {};
  function render() {
    fields.replaceChildren();
    for (const name of editableFields[select.value]) {
      const label = element('label', findingNames[name], fields);
      const input = document.createElement('input'); input.name = 'finding-' + name; input.autocomplete = 'off';
      const read = engines.map(engine => engine.fields?.[name]).find(informative);
      const value = draft[name] ?? (corrected ? corrected.facts[name] : catalogue?.[name] ?? read);
      input.value = value === undefined ? '' : shown(value);
      if (name === 'episodes') input.placeholder = 'for example 1-4 or 1, 2, 5';
      if (['season','disc','year','part'].includes(name)) { input.type = 'number'; input.min = '0'; }
      input.addEventListener('input', () => { editing = true; form.dataset.unsaved = 'true'; draft[name] = input.value; });
      label.appendChild(input);
    }
  }
  select.addEventListener('change', () => { editing = true; form.dataset.unsaved = 'true'; render(); }); render();
  element('button', 'Save correction', form).type = 'submit';
  const waiting = job.sources.filter(source => source.state === 'complete').length;
  const all = element('button', `Publish all ${waiting} tracks`, form); all.type = 'button';
  const showAll = () => { all.hidden = !waiting || facts.simulated || !['music','audiobook'].includes(select.value); };
  select.addEventListener('change', showAll); showAll();
  const message = element('p', corrected ? `Saved ${new Date(corrected.at).toLocaleString()}.` : 'Prefilled from the engines; check against the photograph. Saving does not publish anything.', form);
  message.setAttribute('role', 'status');
  function collect() {
      const values = {};
      for (const input of fields.querySelectorAll('input')) {
        const name = input.name.slice('finding-'.length), value = input.value.trim();
        if (!value) continue;
        if (name === 'episodes') values[name] = episodeList(value);
        else values[name] = ['season','disc','year','part'].includes(name) ? Number(value) : value;
      }
      return values;
  }
  all.addEventListener('click', async () => {
    try {
      const values = collect();
      if (!window.confirm(`Publish all ${waiting} tracks as ${[values.artist || values.author, values.album || values.book].filter(Boolean).join(' · ')}? Each file is verified and tagged by the host.`)) return;
      all.disabled = true;
      const result = await api('/api/manual/publish-all', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({cycle:job.id, category:select.value, facts:values})});
      editing = false; await detail(job.id, true); refresh();
      // The page-level notice survives the entry redrawing as tracks publish.
      notice(`${result.queued.length} tracks queued for the host to verify and publish.` +
        result.refused.map(item => ` Track ${item.source_id}: ${item.reason}.`).join(''), result.refused.length > 0);
    } catch (error) { message.textContent = error.message; all.disabled = false; }
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    try {
      const values = collect();
      await api('/api/findings', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({cycle:job.id, category:select.value, facts:values})});
      editing = false; await detail(job.id, true); refresh();
      notice('Correction saved. Publish each title from its review form.');
    } catch (error) { message.textContent = error.message; }
  });
  discMapping(job, section);
}
// Proposal from the catalogue's episode order; nothing is saved until one confirmation.
async function discMapping(job, parent) {
  if (job.evidence?.simulated !== false || !job.evidence?.video_metadata_observations) return;
  const box = element('details', '', parent);
  element('summary', job.evidence.operator_mapping ? 'Disc contents (confirmed by you)' : 'Disc contents: confirm episodes', box);
  const body = element('div', '', box);
  const typed = {series: '', season: '', disc: ''};
  async function load() {
    body.replaceChildren();
    const query = new URLSearchParams({cycle: job.id});
    for (const [key, value] of Object.entries(typed)) if (value) query.set(key, value);
    let proposal;
    try { proposal = await api('/api/disc-mapping?' + query); }
    catch (error) { element('p', error.message, body).className = 'bad'; return; }
    const form = element('form', '', body);
    const disc = proposal.disc || {};
    const inputs = {};
    for (const [key, label] of [['series', 'Series'], ['season', 'Season'], ['disc', 'Disc']]) {
      const item = element('label', label, form); const input = document.createElement('input');
      input.autocomplete = 'off'; input.value = typed[key] || (disc[key] ?? ''); if (key !== 'series') { input.type = 'number'; input.min = '1'; }
      input.addEventListener('change', () => { typed[key] = input.value.trim(); load(); });
      inputs[key] = input; item.appendChild(input);
    }
    element('p', proposal.note || '', form).className = proposal.status === 'proposed' ? 'muted' : 'bad';
    if (proposal.source) element('p', `Proposal from ${proposal.source.kind} ${proposal.source.reference_id}${proposal.source.url ? ' · ' + proposal.source.url : ''}. Not verified against this disc.`, form).className = 'muted';
    const confirmed = proposal.confirmed || job.evidence.operator_mapping;
    engramStatus(job, proposal, form, load);
    const rows = proposal.rows.length ? proposal.rows : (confirmed?.assignments?.filter(a => a.kind !== 'extra') || proposal.playlists.map(p => ({...p, title: '', number: null, versions: {}})));
    const lines = [];
    for (const row of rows) {
      const line = element('div', '', form);
      element('span', `${row.playlist} · sources ${row.sources.join('/')} · ${Math.round((row.duration_seconds || 0) / 60)} min  `, line);
      if (proposal.order_basis === 'positional_guess') {
        element('strong', 'Guessed episode order — check this playlist against the disc before confirming.', line).className = 'bad';
      }
      engramVerdict(row.engram, line);
      const title = document.createElement('input'); title.placeholder = 'Episode title'; title.value = row.title || ''; line.appendChild(title);
      const number = document.createElement('input'); number.type = 'number'; number.min = '1'; number.placeholder = 'Episode no.'; number.value = row.number ?? ''; line.appendChild(number);
      const versions = {};
      for (const source of row.sources) {
        const version = document.createElement('select'); version.title = `Angle ${source}`;
        for (const value of proposal.versions) element('option', value, version).value = value;
        version.value = row.versions?.[String(source)] || 'unverified'; line.appendChild(version); versions[source] = version;
      }
      lines.push({row, title, number, versions});
    }
    const extras = [];
    for (const row of (confirmed?.assignments?.filter(a => a.kind === 'extra') || proposal.extra_rows || [])) {
      const line = element('label', `Special / extra: ${row.title}`, form);
      const source = document.createElement('select'); source.title = `Source for ${row.title}`;
      element('option', 'Unassigned — select a scanned source', source).value = '';
      for (const scanned of proposal.scanned_playlists || []) {
        element('option', `${scanned.playlist} · sources ${scanned.sources.join('/')} · ${Math.round(scanned.duration_seconds / 60)} min`, source).value = JSON.stringify(scanned.sources);
      }
      source.value = row.sources.length ? JSON.stringify(row.sources) : '';
      line.appendChild(source);
      extras.push({row, source});
    }
    if (extras.length) element('p', 'Unassigned specials are not saved. Select their source to include them in this confirmation.', form).className = 'muted';
    let override = null;
    if (rows.some(row => row.engram?.verdict === 'disagree')) {
      const label = element('label', ' Confirm despite Engram disagreement (I checked these playlists myself)', form);
      override = document.createElement('input'); override.type = 'checkbox'; label.appendChild(override);
    }
    const button = element('button', confirmed ? 'Confirm again' : 'Confirm episodes', form); button.type = 'submit';
    const message = element('p', confirmed ? `Confirmed ${new Date(confirmed.at).toLocaleString()}. Episode numbers are needed before a title can be published.` : 'Confirming saves each finished title\'s identity (series, season, episode, version). It does not publish; Release and publish does.', form);
    message.setAttribute('role', 'status');
    form.addEventListener('submit', async event => {
      event.preventDefault();
      try {
        const assignments = lines.filter(l => l.title.value.trim()).map(l => ({sources: l.row.sources,
          title: l.title.value.trim(), number: l.number.value ? Number(l.number.value) : null,
          versions: Object.fromEntries(Object.entries(l.versions).map(([source, select]) => [source, select.value]))}));
        for (const {row, source} of extras) if (source.value) assignments.push({
          kind: 'extra', sources: JSON.parse(source.value), title: row.title, number: null, versions: {},
        });
        const saved = await api('/api/disc-mapping/confirm', {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({cycle: job.id, series: inputs.series.value.trim(), season: Number(inputs.season.value),
            disc: Number(inputs.disc.value), assignments, ...(override?.checked ? {override_engram: true} : {})})});
        editing = false; await detail(job.id, true); refresh();
        const ids = saved?.identities || {saved: [], skipped: []};
        notice(`Disc contents confirmed. Saved the identity of ${ids.saved.length} title(s)` +
          (ids.skipped.length ? `; ${ids.skipped.length} not saved (${ids.skipped.map(s => `source ${s.source_id}: ${s.reason}`).join('; ')})` : '') +
          '. Nothing is published until you click Release and publish.');
      } catch (error) { message.textContent = error.message; message.className = 'bad'; }
    });
  }
  let started = false;
  const start = () => { if (!started) { started = true; load(); } };
  box.addEventListener('toggle', () => { if (box.open) start(); });
  if (!job.evidence.operator_mapping) { box.open = true; start(); }
}
// AILA-378: Engram's independent episode check, shown beside the proposal; it never publishes.
function engramVerdict(verdict, line) {
  if (!verdict) return;
  const confidence = typeof verdict.confidence === 'number' ? ` ${Math.round(verdict.confidence * 100)}%` : '';
  const text = verdict.verdict === 'agree' ? `Engram agrees (${verdict.code}${confidence})` :
    verdict.verdict === 'disagree' ? `Engram disagrees: ${verdict.code}${confidence}` :
    `Engram: no match${verdict.reason ? ' — ' + verdict.reason : ''}`;
  element('strong', ' ' + text + ' ', line).className = verdict.verdict === 'agree' ? 'good' : verdict.verdict === 'disagree' ? 'bad' : 'muted';
}
function engramStatus(job, proposal, form, reload) {
  const state = proposal.engram?.state;
  const labels = {requested: 'queued', running: 'running — one playlist at a time', completed: 'finished',
    failed: 'failed', interrupted: 'interrupted'};
  const line = element('p', state ? `Engram verification ${labels[state] || state}` +
    (proposal.engram.finished_at ? ` ${new Date(proposal.engram.finished_at).toLocaleString()}` : '') +
    (proposal.engram.error ? ` — ${proposal.engram.error}` : '') + '. ' : '', form);
  line.className = state === 'failed' || state === 'interrupted' ? 'bad' : 'muted';
  if (!proposal.engram_verify_available) {
    if (!state) element('span', 'Engram verification is not enabled on the host.', line);
    return;
  }
  if (state === 'requested' || state === 'running') return;
  const button = element('button', state ? 'Verify with Engram again' : 'Verify with Engram', line); button.type = 'button';
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      await api('/api/engram/verify', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({cycle: job.id})});
      notice('Engram verification queued. It copies one angle per playlist and can take a while; nothing is published.');
      reload();
    } catch (error) { button.disabled = false; line.append(' ' + error.message); }
  });
}
function cycleRelease(job, panel) {
  if (job.evidence?.simulated !== false || job.evidence?.execution_mode === 'benchmark' ||
      !['review', 'done'].includes(job.state)) return;
  const section = element('section', '', panel);
  const button = element('button', 'Release and publish', section); button.type = 'button';
  element('p', 'Publish completed files using saved human source corrections. Human episode/version assignments take precedence over recognition. Technical file checks still apply; deferred files are left untouched.', section);
  const message = element('p', '', section); message.setAttribute('role', 'status');
  const results = element('ul', '', section); results.setAttribute('aria-live', 'polite');
  const latest = new Map();
  for (const entry of job.evidence?.manual_history || []) latest.set(entry.source_id, entry);
  let items = [...latest.values()].filter(entry => entry.intent === 'release_corrected').map(entry => ({
    source_id: entry.source_id, id: entry.facts.request_id, state: 'requested'
  }));
  const check = element('button', 'Check publication results', section); check.type = 'button';
  function show() {
    results.replaceChildren();
    for (const item of items) {
      const state = item.state === 'completed' ? 'published' : item.state;
      element('li', `Source ${item.source_id}: ${state}${item.reason || item.path ? ` — ${item.reason || item.path}` : ''}`, results);
    }
    check.hidden = !items.some(item => item.id);
  }
  async function update() {
    check.disabled = true;
    try {
      items = await Promise.all(items.map(async item => {
        if (!item.id) return item;
        try {
          const result = await api(`/api/manual/requests/${item.id}`);
          return {...item, ...result};
        } catch (error) { return {...item, state: 'status unavailable', reason: error.message}; }
      }));
      show();
    } finally { check.disabled = false; }
  }
  button.addEventListener('click', async () => {
    if (panel.querySelector('form[data-unsaved="true"]')) {
      message.textContent = 'Save your corrections before releasing; unsaved form edits are not used.'; return;
    }
    button.disabled = true;
    try {
      const result = await api('/api/manual/release-corrected', {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({cycle: job.id})});
      items = result.items; show();
      message.textContent = 'Host requests recorded. Queued is not published: check publication results for each file. To retry a failed file, save its corrected source assignment first.';
    } catch (error) { message.textContent = error.message; }
    finally { button.disabled = false; }
  });
  check.addEventListener('click', update);
  show();
  if (items.length) update();
}
function episodeList(text) {
  const result = [];
  for (const part of text.split(',')) {
    const match = part.trim().match(/^(\d{1,4})(?:\s*-\s*(\d{1,4}))?$/);
    const start = Number(match?.[1]), end = Number(match?.[2] ?? match?.[1]);
    if (!match || end < start || end - start > 199) throw Error('Episodes: use numbers or ranges such as 1-4.');
    for (let value = start; value <= end; value++) result.push(value);
  }
  return result;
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
  const corrected = job.evidence?.operator_findings;
  select.value = corrected?.category || (job.category === 'unknown' ? 'movie' : job.category);
  form.appendChild(select);
  const fields = document.createElement('div'); form.appendChild(fields);
  const draft = {};
  const decision = job.evidence?.[`policy_source_${row.source_id}`] || {};
  const suggested = {...job.evidence?.audio_metadata?.facts,
    ...Object.assign({}, ...(job.evidence?.recognition || []).slice().reverse().map(o => o.fields || {})),
    ...(decision.fields || {})};
  const history = (job.evidence?.manual_history || []).filter(h => h.source_id === row.source_id);
  // The newer statement wins: this title's last action or the disc correction.
  const last = history.at(-1);
  const newer = corrected && (!last || corrected.at > last.at);
  Object.assign(suggested, newer ? {} : corrected?.facts, last?.facts?.facts, newer ? corrected.facts : {});
  const assigned = (job.evidence?.operator_mapping?.assignments || []).find(item => item.sources.includes(row.source_id));
  if (assigned && !last) {
    suggested.series ??= job.evidence.operator_mapping.disc.series; suggested.season ??= job.evidence.operator_mapping.disc.season;
    if (assigned.number) suggested.episode = assigned.number;
    const label = assigned.versions?.[String(row.source_id)];
    if (label && label !== 'unverified') suggested.version = label;
  }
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
      input.addEventListener('input', () => { previewToken = null; form.dataset.unsaved = 'true'; draft[name] = input.value; }); label.appendChild(input);
    }
    message.textContent = '';
  }
  select.addEventListener('change', () => { form.dataset.unsaved = 'true'; render(); }); render();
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
      if (['correct', 'publish'].includes(action)) form.dataset.unsaved = 'false';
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
  for (const card of document.querySelectorAll('.cycle-card[open]')) card.open = false;
  activeCycle = null; detailPanel = null; editing = false; $('detail').replaceChildren();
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
    const data = await api('/api/masterlists');
    masterlistRows = data.items; renderMasterlists();
  } catch (error) {notice(error.message, true);}
}
$('masterlist-refresh').addEventListener('click', masterlists);
$('masterlist-search').addEventListener('input', renderMasterlists);
for (const fmt of ['json','yaml']) $('masterlist-export-' + fmt).addEventListener('click', () => {
  const id = $('masterlist-select').value;
  if (!id || id === 'all') {notice('Select one reference for individual export.', true); return;}
  window.location.assign(`/api/masterlists/export?id=${encodeURIComponent(id)}&format=${fmt}`);
});
$('masterlist-discdb').addEventListener('click', async () => {
  try {
    const result = await api('/api/masterlists/discdb-export', {method:'POST',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({id:$('masterlist-select').value || 'all'})});
    const status = $('masterlist-discdb-status'); status.replaceChildren();
    element('span', `${result.compatible}/${result.records} compatible; ${JSON.stringify(result.errors)} · local handoff only, never submitted. `, status);
    const link = element('a', 'Download handoff/report', status); link.href = result.url; link.download = 'uarm-discdb-handoff.json';
  } catch (error) {notice(error.message, true);}
});
$('masterlist-import').addEventListener('click', async () => {
  try {
    const result = await api('/api/masterlists/import', {method:'POST',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({text:$('masterlist-json').value,format:$('masterlist-format').value})});
    notice(`Imported ${result.file}: ${result.publication_status}`); masterlists();
  } catch (error) {notice(error.message, true);}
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
