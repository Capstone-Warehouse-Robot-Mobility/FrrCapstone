/* Exercise the topology event consumer, including reconnect/reset behavior. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const elements = new Map(), handlers = {}, frames = new Map();
let frameId = 0;
function element() {
    return {style: {}, children: [], textContent: '', value: '1', checked: true,
        appendChild(child) { this.children.push(child); }, insertBefore(child) { this.children.push(child); },
        addEventListener() {}, remove() { this.removed = true; }};
}
class DataSet {
    constructor() { this.values = new Map(); }
    get(id) { return this.values.get(id); }
    add(value) { this.values.set(value.id, value); }
    update(value) { this.values.set(value.id, {...this.get(value.id), ...value}); }
    clear() { this.values.clear(); }
    remove(ids) { (Array.isArray(ids) ? ids : [ids]).forEach(id => this.values.delete(id)); }
}
const context = {
    document: {getElementById(id) { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); },
        createElement: element, body: {classList: {add() {}}}},
    vis: {DataSet, Network: class {on() {} fit() {} getScale() { return 1; }
        getConnectedEdges() { return []; } getPositions() { return {}; } canvasToDOM(pos) { return pos; }}},
    io: {connect: () => ({on(name, handler) { handlers[name] = handler; }})},
    location: {search: ''}, URLSearchParams, performance: {now: () => 0},
    requestAnimationFrame(fn) { frames.set(++frameId, fn); return frameId; },
    cancelAnimationFrame(id) { frames.delete(id); }, console
};
const html = fs.readFileSync(path.join(__dirname, '../templates/index.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1].replace(/{{\s*max_added_hosts\s*}}/g, '14');
vm.createContext(context);
vm.runInContext(script, context);
const send = handlers.network_event;
send({action: 'RESET', run_id: 'run', experiment: {robots: 1, leaves: 6}});
for (const [id, type] of [['spine1', 'spine'], ['leaf1', 'vtep'], ['leaf6', 'vtep'], ['robot1', 'host']]) {
    send({action: 'ADD_NODE', id, type});
}
send({action: 'ADD_LINK', source: 'leaf1', target: 'robot1'});
send({action: 'HOST_COUNTS', counts: {leaf1: 0, leaf2: 0}});
assert.equal(context.leafControls.size, 0);
assert.equal(elements.has('move-hosts'), false);
send({action: 'DEL_LINK', source: 'leaf1', target: 'robot1'});
send({action: 'ADD_LINK', source: 'leaf6', target: 'robot1'});
assert.equal(context.hostLeaf.get('robot1'), 'leaf6');
assert.equal(context.edges.get('leaf1-robot1'), undefined);
assert.ok(context.edges.get('leaf6-robot1'));
send({action: 'TOPOLOGY_RUN', run_id: 'run', experiment: {robots: 1, leaves: 6}, phase: 'ended'});
assert.match(elements.get('topology-run').textContent, /last attachment shown/);
assert.equal(elements.has('mobility-status'), false);
send({action: 'RESET', run_id: 'manual', experiment: {}});
assert.equal(frames.size, 0, 'old animations cannot resurrect previous-run nodes');
assert.equal(context.nodes.values.size, 0);
assert.equal(context.hostLeaf.size, 0);
send({action: 'ADD_NODE', id: 'leaf1', type: 'vtep'});
send({action: 'HOST_COUNTS', counts: {leaf1: 0, leaf2: 0}});
assert.equal(context.leafControls.size, 1, 'only present manual leaves get controls');
console.log('PASS: experiment attachment, manual controls, final status, and reset cleanup');
