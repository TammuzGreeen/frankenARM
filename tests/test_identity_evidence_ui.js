// AILA-396: synthetic DOM test of the identity-evidence view; no browser or hardware.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const app = fs.readFileSync(path.join(__dirname, '../uarm/static/app.js'), 'utf8');
const helpers = app.slice(app.indexOf('const findingNames ='), app.indexOf('function cardSummary('));
const view = app.slice(app.indexOf('const primaryEngines ='), app.indexOf('function findings(job, parent) {'));

const nodes = [];
function element(tag, text = '', parent) {
  const node = {tag, text: String(text), children: [], className: '',
    appendChild(child) { this.children.push(child); }, replaceChildren() { this.children = []; },
    addEventListener() {}, setAttribute() {},
    set textContent(value) { this.text = value; }, get textContent() { return this.text; }};
  nodes.push(node);
  if (parent) parent.appendChild(node);
  return node;
}
const context = {element, document: {createElement: tag => element(tag)}};
vm.createContext(context);
vm.runInContext(helpers + view, context);

const stageA = {fields: {category: 'tv', series: 'Star Trek', season: 6, disc: 2}};
const stageB = {fields: {category: 'tv', series: 'Star Trek', season: 1, disc: 6}};
const facts = {
  third_source_0: {status: 'resolved', model: 'claude-test', fields: {season: 1}},
  policy_source_0: {field_evidence: {
    fields: {category: 'tv', series: 'Star Trek', season: 1, disc: 6},
    support: {season: {strength: 'supported', sources: ['drive_metadata', 'engram']}},
    conflicts: {}, unresolved: [], insufficient: [],
    overruled: {season: [{value: 6, engine: 'primary'}]},
    engram: {role: 'both', strength: 'strong', confidence: 0.91, mapping: 16, competitors: [],
             details: {vote_count: 9, target_votes: 10}, reasons: [],
             identity: {season: {value: 1, tier: 2}, series: {value: 'Star Trek', tier: 2}}}}},
};
const engines = [
  {engine: 'primary', model: 'qwen3.5:9b-q4_K_M', fields: stageB.fields, stages: {A: stageA, B: stageB},
   ocr: [{raw_text: 'STAR TREK SEASON 1 DISC 6', ocr: 'glm-ocr:q8_0'}],
   workflow_e: {thinking: true, stage_b: 'complete', corrected: [{field: 'season', stage_a: 6, stage_b: 1}]}},
  {engine: 'engine_2', model: 'minicpm-v:8b', fields: {series: 'Old pair'}},
];
const section = element('section');
context.evidenceView(facts, engines, section);
const texts = nodes.map(n => n.text);
const has = fragment => assert(texts.some(t => t.includes(fragment)), `missing: ${fragment}\n${texts.join('\n')}`);
has('Stage A · qwen3.5 (photo only)');
has('Stage B · with OCR');
has('Engram (content)');
has('Fallback · claude-test');
has('Accepted by UARM');
has('1 (strong)');                       // Engram's season in its own column
has('supported (drive_metadata, engram)');
has('Workflow E (thinking on): stage B complete · corrected: season 6→1 · one model, one vote');
has('STAR TREK SEASON 1 DISC 6');
has('Engram: identity and mapping evidence · strong · confidence 0.91 · chunk votes 9/10 · no competing episode');
has('Season: 6 (primary) overruled by stronger evidence');
has('Historical Engine 2 results (audit only; no longer used for decisions)');
has('minicpm-v: Series Old pair');
assert(!texts.some(t => t === 'minicpm-v:8b'), 'Engine 2 must not be a live column');
console.log('identity evidence UI: stages, Engram, fallback, accepted support and Engine 2 audit pass');
