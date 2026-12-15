// Synthetic DOM/API test; no browser, hardware or publication is involved.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const app = fs.readFileSync(path.join(__dirname, '../uarm/static/app.js'), 'utf8');
const code = app.slice(app.indexOf('async function discMapping('), app.indexOf('function cycleRelease('));

async function check(orderBasis, live) {
  const nodes = [];
  let rendered;
  const ready = new Promise(resolve => { rendered = resolve; });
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
    if (tag === 'button') rendered();
    return node;
  }
  const numbers = orderBasis === 'reference_map' ? [3, 1, 4, 2] : [1, 2, 3, 4];
  const proposal = live ? await (await fetch(`${live.base}/api/disc-mapping?cycle=${live.cycle}`)).json() : {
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
      if (live) {
        const response = await fetch(live.base + url, options);
        const result = await response.json();
        assert(response.ok, JSON.stringify(result));
        if (options) posts.push(JSON.parse(options.body));
        return result;
      }
      if (options) { posts.push(JSON.parse(options.body)); return {}; }
      return proposal;
    },
    detail: async () => {}, refresh() {}, notice() {}, editing: false,
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  await context.discMapping({
    id: live?.cycle || 'synthetic', evidence: {simulated: false, video_metadata_observations: {}},
  }, element('section'));
  // load() is event-driven; wait for its actual GET rather than using a delay.
  if (live) {
    await ready;
    const source = nodes.find(n => n.tag === 'select' && n.title === 'Source for Special');
    assert(source);
    assert.equal(source.value, live.expected);
    if (live.select) source.value = live.select;
  }
  const warnings = nodes.filter(n => n.tag === 'strong' && n.text.includes('Guessed episode order'));
  assert.equal(warnings.length, proposal.order_basis === 'positional_guess' ? proposal.rows.length : 0);
  for (const warning of warnings) {
    assert.equal(warning.className, 'bad');
    assert(nodes.some(n => n.children.includes(warning) && n.children.some(c => c.tag === 'input')));
  }
  await nodes.find(n => n.tag === 'form').events.submit({preventDefault() {}});
  assert.equal(posts.length, 1); // No extra confirmation step.
  if (live) {
    console.log(JSON.stringify(posts[0]));
  } else assert.deepEqual(posts[0].assignments.map(a => a.number), numbers);
}

(async () => {
  if (process.argv[2] === '--api') {
    await check(null, {base: process.argv[3], cycle: process.argv[4],
      expected: process.argv[5], select: process.argv[6]});
    return;
  }
  await check('positional_guess');
  await check('reference_map');
  console.log('disc mapping UI: fallback row warnings and one-click mapping confirmation pass');
})().catch(error => { console.error(error); process.exitCode = 1; });
