// No server or real storage. Exercise the same delete entry points as the UI.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
function section(from, to) {
  const start = html.indexOf(from);
  const end = html.indexOf(to, start);
  assert.ok(start >= 0 && end > start);
  return html.slice(start, end);
}
const source = section('var _sessionDeleteRequests = {};', 'var _lastSessionFingerprint =') +
  section('function deleteSession(sid)', 'function renameSession(sid)');
const response = (status, body) => ({ status, ok: status === 200, json: async () => body });
const caches = ['_composerBySid', '_askForms', '_p8BySid', '_sessionProgressCache'];

function setup() {
  const messages = { innerHTML: 'original messages' };
  const events = [];
  const c = {
    messages, events, currentSid: 'a', _allSessions: [{ id: 'a' }, { id: 'b' }],
    _selectedSessions: { a: true, b: true }, _batchMode: true, _askForm: { sid: 'a' },
    _p8: {}, _lastSessionFingerprint: 'original', confirm: () => true, alerts: [],
    alert: text => c.alerts.push(text),
    document: { getElementById: id => id === 'messages' ? messages : null },
    localStorage: { removeItem: () => events.push('remove-last') },
    ChatNotes: { sync: () => events.push('notes:' + c.currentSid) },
    _dropViewSnapshot: id => events.push('drop:' + id),
    switchSession: sid => { c.currentSid = sid; events.push('switch:' + sid); }
  };
  c.window = c;
  for (const key of caches) c[key] = { a: 'saved a', b: 'saved b' };
  for (const fn of ['renderSessionList', 'updateBatchCount', 'loadSessions', 'toggleBatchMode',
    '_syncForkCurrentButton', '_syncLineageBadge', '_mmSessionListMutated', 'showNewSessionWelcome',
    'renderSkillChips', 'hideAskForm', '_restoreComposerStateFor']) c[fn] = () => events.push(fn);
  vm.runInNewContext(source, c);
  return c;
}

(async () => {
  for (const reply of [response(503, { detail: 'store unavailable' }), response(200, { ok: false }),
    response(200, {}), { ok: true, json: async () => { throw Error('invalid'); } }, null]) {
    const c = setup();
    c.fetch = async () => { if (!reply) throw Error('network'); return reply; };
    await c.deleteSession('a');
    assert.deepEqual(c.events, []);
    assert.equal(c.currentSid, 'a');
    assert.equal(c.messages.innerHTML, 'original messages');
    assert.deepEqual(c._selectedSessions, { a: true, b: true });
    assert.equal(c._askForm.sid, 'a');
    assert.ok(c.alerts[0].includes('删除会话失败'));
    for (const key of caches) assert.equal(c[key].a, 'saved a');
  }

  const c = setup();
  let finish;
  let count = 0;
  c.fetch = (url, options) => {
    assert.equal(options.method, 'DELETE');
    count++;
    return url.endsWith('/a') ? new Promise(resolve => { finish = resolve; })
      : Promise.resolve(response(200, { ok: true }));
  };
  const pending = c.batchDeleteSelected();
  await new Promise(resolve => setImmediate(resolve));
  c.batchDeleteSelected();
  c.deleteSession('a');
  c.deleteSession('b');
  assert.equal(count, 2, 'no duplicate requests during a batch');
  finish(response(503, { detail: 'unavailable' }));
  await pending;
  assert.equal(c.currentSid, 'a');
  assert.equal(c.messages.innerHTML, 'original messages');
  assert.deepEqual(c._selectedSessions, { a: true });
  assert.deepEqual(c.events.filter(e => e.startsWith('drop:') || e.startsWith('notes:')), ['drop:b']);
  for (const key of caches) {
    assert.equal(c[key].a, 'saved a');
    assert.ok(!('b' in c[key]));
  }
  c.fetch = async () => response(200, { ok: true });
  await c.batchDeleteSelected();
  assert.equal(c.currentSid, null);
  assert.equal(c._askForm, null);
  assert.equal(c.messages.innerHTML, '');
  assert.deepEqual(c._selectedSessions, {});
  for (const key of caches) assert.deepEqual(c[key], {});
  for (const event of ['notes:null', 'drop:a', 'hideAskForm', '_syncForkCurrentButton',
    '_syncLineageBadge', 'toggleBatchMode', 'showNewSessionWelcome', '_restoreComposerStateFor']) {
    assert.equal(c.events.filter(e => e === event).length, 1, event);
  }
  console.log('chat_annotation_deletion: passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
