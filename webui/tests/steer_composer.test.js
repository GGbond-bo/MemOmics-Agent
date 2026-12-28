/* Offline regression for the delivered composer, Enter handler and WebSocket receipts. */
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const html = fs.readFileSync(path.join(__dirname, '../index.html'), 'utf8');
function section(start, end) {
  const a = html.indexOf(start);
  const b = html.indexOf(end, a);
  assert.ok(a >= 0 && b > a, 'missing source ' + start);
  return html.slice(a, b);
}

const elements = {};
let keydown;
const input = elements.input = {value:'', style:{}, addEventListener(type, fn) { keydown = fn; }};
const send = elements.send = {setAttribute(name, value) { this[name] = value; }};
const note = elements['steer-receipt'] = {style:{}};
const recoveryText = {};
elements['steer-recovery'] = {querySelector: () => recoveryText};
elements['steer-hint'] = {style:{}};
elements.stop = {classList:{add(){}, remove(){}}};
const emitted = [], confirmed = [], timers = new Map();
let seq = 0;
const ctx = {
  document:{getElementById:id => elements[id]},
  t:key => key,
  ws:{readyState:1, send:data => emitted.push(JSON.parse(data))},
  currentSid:'A', _currentRunningSid:'A', agentRunning:true, _sessionTransitioning:false,
  _composerBySid:{}, pendingImages:[], _attachChips:[], currentBubble:null,
  setTimeout(fn, ms) { timers.set(++seq,{fn,ms}); return seq; },
  clearTimeout(id) { timers.delete(id); },
  addUserMsg(text, images) { assert.equal(images.length,0); confirmed.push(text); },
  hideLiveStatus(){}, _stopLiveStatusTicker(){}, setFloatBar(){},
  _allSessions:[{id:'A',is_running:true,running_request_id:'turn-1'}], addProgressItem(){}, _nowTs(){},
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext([
  section('var _chatRequestSeq = 0;', '// === 停止 agent ==='),
  section('function handleMessage(msg) {', '// === 图片粘贴'),
  section('function stopAgent() {', '// === 输入框拖拽'),
  section('function _reconcileRunningState(sid) {', '// 服务器历史是否'),
  section("document.getElementById('input').addEventListener('keydown', function(e)", "document.getElementById('input').addEventListener('input', function()")
].join('\n'), ctx);
const click = html.match(/<button id="send" onclick="([^"]+)"/)[1];
const submit = () => vm.runInContext(click, ctx);
function enter(extra = {}) { keydown({key:'Enter', preventDefault(){}, ...extra}); }
function receipt(msg, success, overrides = {}) {
  ctx.handleMessage({type:'steer_ack', sid:msg.sid, steer_id:msg.steer_id, target_request_id:msg.target_request_id, success, ...overrides});
}
(async () => {
  ctx._syncSteerComposer();
  input.value = 'wait for a turn';
  await submit();
  assert.equal(emitted.length, 0);
  assert.equal(input.value, 'wait for a turn');
  ctx._reconcileRunningState('A');
  assert.equal(send.disabled, false);
  assert.equal(send.textContent, 'steer_send');
  input.value = '  <img src=x onerror=alert(1)>  ';
  enter({shiftKey:true}); enter({isComposing:true}); enter({repeat:true}); enter({keyCode:229});
  assert.equal(emitted.length, 0);
  enter();
  const first = emitted[0];
  assert.equal(first.type, 'steer');
  assert.equal(first.session_id, 'A');
  assert.equal(first.sid, 'A');
  assert.ok(first.steer_id);
  assert.equal(first.target_request_id, 'turn-1');
  receipt(first, true, {target_request_id:'turn-2'});
  assert.equal(first.content, input.value.trim());
  assert.equal('images' in first, false);
  assert.ok(input.readOnly && send.disabled);
  await submit(); enter();
  assert.equal(emitted.length, 1);
  assert.equal(confirmed.length, 0);
  receipt(first, true, {sid:'B'});
  receipt(first, true, {steer_id:'wrong'});
  receipt(first, true, {session_id:'B'});
  receipt(first, 'true');
  assert.equal(confirmed.length, 0);
  receipt(first, false, {error:'<b>rejected</b>'});
  assert.equal(note.innerHTML, undefined);
  assert.ok(note.textContent.includes('<b>rejected</b>'));
  assert.ok(input.value.includes('<img'));
  assert.ok(!input.readOnly && !send.disabled && ctx.agentRunning);
  await submit();
  const second = emitted[1];
  assert.notEqual(second.steer_id, first.steer_id);
  receipt(first, true);
  receipt(second, true); receipt(second, true);
  assert.deepEqual(confirmed,[first.content]);
  assert.equal(input.value, '');
  assert.equal(note.textContent,'steer_queued');
  input.value = 'keep this';
  ctx.pendingImages = [{}]; await submit(); ctx.pendingImages = [];
  ctx._attachChips = ['file.txt']; await submit(); ctx._attachChips = [];
  input.value = 'z'.repeat(16001); await submit();
  assert.equal(input.value.length, 16001);
  assert.equal(emitted.length,2);
  input.value = 'wait';
  await submit();
  const third = emitted[2];
  ctx._composerBySid.A = {text:input.value};
  ctx.currentSid = 'B'; input.value = 'B draft';
  ctx._syncSteerComposer();
  assert.ok(!input.readOnly);
  assert.equal(send.textContent,'send');
  receipt(third, false);
  assert.equal(ctx._composerBySid.A.text,'wait');
  assert.equal(input.value,'B draft');
  ctx.currentSid = 'A'; input.value = ctx._composerBySid.A.text;
  ctx._syncSteerComposer();
  await submit();
  const fourth = emitted[3];
  ctx.currentSid = 'B'; input.value = 'B draft'; ctx._syncSteerComposer();
  receipt(fourth, true);
  assert.equal(ctx._composerBySid.A.text, '');
  assert.equal(input.value,'B draft');
  assert.equal(confirmed.length,1);
  ctx.currentSid = 'A'; input.value = 'retry';
  ctx._syncSteerComposer();
  await submit();
  const timeout = [...timers.values()].find(t => t.ms === 12000);
  timeout.fn();
  assert.equal(input.value,'retry');
  assert.equal(note.textContent,'steer_unknown');
  assert.equal(input.readOnly,false);
  ctx._steerTargets.set('A', 'turn-2');
  await submit();
  assert.equal(emitted.at(-1).steer_id, emitted.at(-2).steer_id);
  assert.equal(emitted.at(-1).target_request_id, 'turn-1');
  input.value = 'newer draft';
  ctx._steerDisconnected(ctx.ws);
  assert.equal(input.value,'newer draft');
  assert.equal(recoveryText.textContent,'retry');
  assert.ok(ctx.agentRunning);
  const connected = ctx.ws;
  ctx.ws = {readyState:1,send(){throw new Error('disconnected');}};
  await submit();
  assert.equal(input.value,'newer draft');
  assert.equal(input.readOnly,false);
  ctx.ws = connected;
  await submit();
  const last = emitted.at(-1);
  assert.equal(last.target_request_id, 'turn-2');
  ctx.stopAgent();
  assert.equal(emitted.at(-1).type,'cancel');
  assert.equal(ctx.agentRunning,false);
  assert.equal(send.disabled,true);
  receipt(last,false);
  assert.equal(ctx.agentRunning,false);
  assert.equal(send.textContent,'send');
  assert.equal(input.value,'newer draft');
  ctx._reconcileRunningState('A');
  assert.equal(send.textContent,'steer_send');
  assert.equal(send.disabled,false);
  ctx._allSessions[0].is_running = false;
  ctx._reconcileRunningState('A');
  assert.equal(send.textContent,'send');
  assert.ok(!emitted.some(row => row.type === 'chat'));

  // Both kinds of confirmation use the real submit handlers. A pending receipt
  // must keep the form open and must not clear the backend confirmation gate.
  const reports = [];
  Object.assign(ctx, {
    T:text => text, tf:(_key,text) => text,
    async fetch(url, opts) {
      assert.equal(url, '/api/ask_form/answer');
      reports.push(JSON.parse(opts.body));
      return {ok:true};
    },
    clearPendingImages(){}, _dropComposerImages(){}, _ensureSessionRenderCache(){ return {}; },
    updateLiveStatus(){}, _startLiveStatusTicker(){}, _clearAttachChips(){}, _dropComposerChips(){},
  });
  ctx.document.querySelectorAll = selector => selector.includes('af-q0') ? [{value:'pick-A'}] : [];
  ctx.document.querySelector = selector => selector.includes('data-qi="1"') ? {value:'note-B'} : null;
  elements['askform-err'] = {style:{}};
  function openForm(multi, id) {
    elements['askform-submit'] = {disabled:false};
    ctx._askForm = ctx._askForms.A = {
      sid:'A', form_id:id, multi_q:multi, selected:['pick-A'], question:'choose',
      questions:[{qid:'q1',question:'choose'},{qid:'q2',question:'note'}],
    };
    return () => multi ? ctx._submitAskFormMulti() : ctx._submitAskForm();
  }
  for (const multi of [false, true]) {
    ctx.agentRunning = true;
    ctx._currentRunningSid = 'A';
    ctx._steerTargets.set('A', 'turn-3');
    const bubble = ctx.currentBubble = {};
    input.value = 'pending instruction';
    await submit();
    const waiting = emitted.at(-1);
    const before = reports.length;
    const id = multi ? 'multi' : 'single';
    const answer = openForm(multi, id);
    await answer();
    assert.equal(ctx._askForm.form_id, id);
    assert.equal(elements['askform-submit'].disabled, false);
    assert.equal(elements['askform-err'].textContent, 'steer_pending');
    assert.equal(reports.length, before);
    assert.equal(input.value, 'pending instruction');
    assert.equal(emitted.at(-1), waiting);
    receipt(waiting, true);
    const posting = answer();
    await answer(); // duplicate Ctrl+Enter during the HTTP submission
    await posting;
    assert.equal(ctx._askForm, null);
    assert.equal(reports.length, before+1);
    assert.deepEqual(reports.at(-1).selected, ['pick-A']);
    assert.equal(reports.at(-1).other, multi ? 'note-B' : '');
    const running = emitted.at(-1);
    assert.equal(running.type, 'steer');
    assert.equal(running.target_request_id, 'turn-3');
    assert.equal(ctx._steerTargets.get('A'), 'turn-3');
    assert.ok(running.content.includes('qid='+id));
    if (multi) assert.match(running.content, /qid=q1.*pick-A.*qid=q2.*note-B/);
    assert.equal(ctx.currentBubble, bubble);
    receipt(running, true);
    assert.equal(input.value, '');

    ctx.agentRunning = false;
    const idleAnswer = openForm(multi, 'idle-'+id);
    await idleAnswer();
    const idle = emitted.at(-1);
    assert.equal(idle.type, 'chat');
    assert.equal(idle.session_id, 'A');
    assert.ok(idle.message.includes('qid=idle-'+id));
    assert.equal(ctx.currentBubble, bubble);
    assert.equal(ctx._segBreak, true);
    assert.ok(ctx._pendingChatRequests[idle.request_id]);
    ctx._forgetPendingChat(idle.request_id, true);
  }
  console.log('steer_composer.test.js: PASS');
})().catch(error => { console.error(error); process.exitCode = 1; });
