// Synthetic DOM/API test; no browser, hardware or publication is involved.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const app = fs.readFileSync(path.join(__dirname, '../uarm/static/app.js'), 'utf8');
const code = app.slice(app.indexOf('async function discMapping('), app.indexOf('function cycleRelease('));

async function check(orderBasis) {
  const nodes = [];
  function element(tag, text = '', parent) {
    const node = {
      tag, text, children: [], events: {}, value: '',
      appendChild(child) { this.children.push(child); },
      replaceChildren() { this.children = []; },
      addEventListener(event, callback) { this.events[event] = callback; },
      setAttribute() {},
    };
    nodes.push(node);
    if (parent) parent.appendChild(node);
    return node;
  }
  const numbers = orderBasis === 'reference_map' ? [3, 1, 4, 2] : [1, 2, 3, 4];
  const proposal = {
    disc: {series: 'Star Trek', season: 1, disc: 1},
    status: 'proposed', order_basis: orderBasis, versions: ['unverified'],
    rows: numbers.map((number, i) => ({
      playlist: `0000${i}.mpls`, sources: [2 * i, 2 * i + 1],
      title: `Episode ${number}`, number, versions: {},
    })),
  };
  const posts = [];
  const context = {
    element, document: {createElement: tag => element(tag)}, URLSearchParams,
    api: async (url, options) => {
      if (options) { posts.push(JSON.parse(options.body)); return {}; }
      return proposal;
    },
    detail: async () => {}, refresh() {}, notice() {}, editing: false,
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  await context.discMapping({
    id: 'synthetic', evidence: {simulated: false, video_metadata_observations: {}},
  }, element('section'));
  const warnings = nodes.filter(n => n.tag === 'strong' && n.text.includes('Guessed episode order'));
  assert.equal(warnings.length, orderBasis === 'positional_guess' ? 4 : 0);
  for (const warning of warnings) {
    assert.equal(warning.className, 'bad');
    assert(nodes.some(n => n.children.includes(warning) && n.children.some(c => c.tag === 'input')));
  }
  await nodes.find(n => n.tag === 'form').events.submit({preventDefault() {}});
  assert.equal(posts.length, 1); // No extra confirmation step.
  assert.deepEqual(posts[0].assignments.map(a => a.number), numbers);
}

(async () => {
  await check('positional_guess');
  await check('reference_map');
  console.log('disc mapping UI: fallback row warnings and one-click mapping confirmation pass');
})().catch(error => { console.error(error); process.exitCode = 1; });
