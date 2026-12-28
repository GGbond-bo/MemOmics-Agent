// Offline browser regression. Run with Playwright installed and Chrome available:
// node webui/tests/chat_annotations.browser.cjs
// CHROME_PATH overrides Chrome; MEMOMICS_SCREENSHOTS selects an optional output directory.
'use strict';

const assert = require('node:assert/strict');
const { withWorkspace } = require('./workspace_fixture.cjs');

const quote = '以供者为独立重复';
const question = '同一位供者有两次采样，应该怎么处理？';
const answer = '两次采样来自同一位供者。可在设计中纳入供者效应，并核对配对是否完整。';
const followup = '如果缺少配对样本呢？';
const followupAnswer = '先列出完整配对和缺失的样本，再根据缺失原因评估是否适合配对分析。';
const draft = '请先列出每组的供者数和有效样本数。';
const chats = {
  'demo-a': [
    { role: 'user', turn: 1, content: '比较两组单细胞样本的表达差异，应该先做什么？' },
    { role: 'assistant', turn: 1, content: '先检查样本表，确认每个样本对应的供者、组别和批次。\n\n**以供者为独立重复**，在每种细胞类型内按样本汇总原始计数，再比较组间差异。\n\n如果批次与组别完全重合，现有数据无法区分这两种效应。' },
  ],
  'demo-b': [],
};
const sessions = [
  { id: 'demo-a', title: '单细胞差异分析设计', msg_count: 2, is_running: false },
  { id: 'demo-b', title: '质控与样本检查', msg_count: 0, is_running: false },
];

async function main() {
  const db = new Map(sessions.map(s => [s.id, []]));
  const requests = [];
  const custom = {provider_id:'paper-demo',model:'demo-reason',effort:'high'};
  const keywords = 'paired design';
  let catalogDown = false;
  let nextId = 0, failNext = false, holdReply;
  async function api({ p, request, method, url, errors }) {
    if (method === 'POST' && /^\/api\/models?(\/|$)/.test(p)) errors.push('Global model mutation');
    const match = p.match(/^\/api\/sessions\/([^/]+)\/annotations(?:\/([^/]+)(?:\/([^/]+))?)?$/);
    if (match) {
      const [, sid, id, op] = match;
      const items = db.get(sid);
      const body = request.postDataJSON() || {};
      requests.push({ method, sid, id, op, body, scope:url.searchParams.get('scope') });
      if (!items) return 404;
      if (method === 'GET' && url.searchParams.get('scope') === 'options') {
        if (catalogDown) return 503;
        return {models:[{provider_id:custom.provider_id,provider_name:'Paper demo',id:custom.model,name:'Reason'}],
          current:{id:'main-demo',provider_id:'main'}};
      }
      if (!id && method === 'GET') return { items };
      const turn = () => ({ question: body.question, answer: null, status: 'saved', error: null, options:body.options });
      if (!id && method === 'POST') {
        const now = new Date().toISOString();
        const item = { id: String(++nextId), sid, anchor: body.anchor, resolved: false,
          created_at: now, updated_at: now, turns: [turn()] };
        items.unshift(item);
        return { item };
      }
      const item = items.find(x => x.id === id);
      if (!item) return 404;
      if (op === 'questions' || op === 'ask') {
        if (body.expected_turn !== item.turns.length) {
          errors.push('Missing or stale expected_turn on ' + op);
          return 409;
        }
      }
      if ((method === 'PATCH' && body.expected_updated_at !== item.updated_at) ||
          (method === 'DELETE' && url.searchParams.get('expected_updated_at') !== item.updated_at)) {
        errors.push('Missing or stale expected_updated_at on ' + method);
        return 409;
      }
      if (method === 'DELETE') {
        items.splice(items.indexOf(item), 1);
        return { ok: true };
      }
      if (method === 'PATCH') item.resolved = body.resolved;
      else if (method === 'POST' && op === 'questions') item.turns.push(turn());
      else if (method === 'POST' && op === 'ask') {
        if (holdReply) await holdReply;
        Object.assign(item.turns.at(-1), {options:body.options,used:body.options.model ? body.options :
          {provider_id:'main',model:'main-demo',effort:body.options.effort}});
        if (body.literature_query) Object.assign(item.turns.at(-1), {
          literature_query:body.literature_query, sources:[
            {url:'https://europepmc.org/article/MED/123',title:'<b>Sample</b>',year:'2026',journal:'Demo'},
            {url:'https://europepmc.org.example.org/',title:'Spoofed domain'},
            {url:'javascript:alert(1)',title:'Unsafe URL'}
          ]});
        Object.assign(item.turns.at(-1), failNext
          ? { status: 'failed', error: '模拟模型暂时不可用' }
          : { status: 'answered', answer: item.turns.length > 1 ? followupAnswer : answer, error: null });
        failNext = false;
      } else return 405;
      item.updated_at = new Date(Date.parse(item.updated_at) + 1000).toISOString();
      return { item };
    }
  }
  await withWorkspace({ sessions, chats, api }, async ({ page, screenshot, errors, sent, origin }) => {
    const notes = page.locator('#chat-notes');
    const act = key => notes.locator('[data-act="' + key + '"]');
    const toggle = page.locator('#annotations-toggle');
    const mainText = () => page.locator('#messages .message .bubble').allTextContents();
    const gotoChat = async sid => {
      await page.evaluate(id => switchSession(id), sid);
      await page.waitForFunction(id => currentSid === id, sid);
      if (sid === 'demo-a') await page.locator('#messages .assistant strong').first().waitFor();
      else await page.locator('#messages > *').first().waitFor();
    };
    const openList = async () => {
      if (!await notes.isVisible()) await toggle.click();
      if (await act('back').isVisible()) await act('back').click();
    };
    try {
      await page.goto(origin + '/', { waitUntil: 'load' });
      const target = page.locator('#messages .assistant strong').first();
      await target.waitFor();
      // The workspace stylesheet changes sidebar width during first paint.
      // Wait for layout before computing pixel coordinates for a real drag.
      await page.evaluate(async () => {
        await document.fonts.ready;
        await Promise.allSettled(document.getAnimations()
          .filter(a => a instanceof CSSTransition).map(a => a.finished));
      });
      assert.equal(await target.innerText(), quote);
      await screenshot('chat');
      const original = await mainText();
      const drag = async () => {
        await target.scrollIntoViewIfNeeded();
        const box = await target.boundingBox();
        await page.mouse.move(box.x + 1, box.y + box.height / 2);
        await page.mouse.down();
        await page.mouse.move(box.x + box.width - 1, box.y + box.height / 2, { steps: 10 });
        await page.mouse.up();
      };
      const input = page.locator('#input');
      await input.fill(draft);
      // Finishing a real-time answer can leave currentBubble pointing at it.
      // Suppress selection only while it is still being streamed.
      await target.evaluate(el => {
        currentBubble = el.closest('.bubble');
        agentRunning = true;
        _turnRailStreaming = false;
      });
      await drag();
      await page.evaluate(() => new Promise(requestAnimationFrame));
      assert.equal(await page.evaluate(() => getSelection().toString()), quote);
      assert.equal(await page.locator('#note-ask-selection').isVisible(), false);
      await page.evaluate(() => { agentRunning = false; getSelection().removeAllRanges(); });
      await drag();
      await page.locator('#note-ask-selection').waitFor();
      await screenshot('selection');
      assert.equal(requests.some(r => r.scope === 'options'), false);
      await page.locator('#note-ask-selection').click();
      await notes.locator('textarea').waitFor();
      assert.ok((await notes.innerText()).includes(quote));
      await act('prompt').first().click();
      assert.ok(await notes.locator('textarea').inputValue());
      assert.equal(requests.filter(r => r.method === 'POST').length, 0);
      await notes.locator('textarea').fill(question);
      const model = notes.locator('.note-model'), effort = notes.locator('.note-effort');
      const lookup = notes.locator('.note-lookup input'), query = notes.locator('.note-keywords');
      await model.selectOption({label:'Paper demo · Reason'});
      await effort.selectOption('high');
      await lookup.check();
      await query.fill('do not send this draft');
      await screenshot('options');
      await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/annotations') && r.request().method() === 'POST'),
        act('save').click(),
      ]);
      assert.equal(db.get('demo-a')[0].anchor.quote, quote);
      assert.deepEqual(db.get('demo-a')[0].turns[0].options,custom);
      assert.ok(!JSON.stringify(requests).includes('do not send this draft'));
      assert.equal(requests.filter(r => r.op === 'ask').length, 0);
      await act('close').click();
      await openList();
      await act('open').first().click();
      await notes.getByText(question, { exact: false }).first().waitFor();
      await model.locator('option').filter({hasText:'Paper demo · Reason'}).waitFor({state:'attached'});
      assert.equal(await model.inputValue(),'0');
      assert.equal(await effort.inputValue(),'high');
      assert.equal(await lookup.isChecked(),false);
      failNext = true;
      await act('ask').click();
      await notes.getByText(/模拟模型暂时不可用|失败|重试/).first().waitFor();
      assert.deepEqual(requests.find(r => r.op === 'ask').body.options,custom);
      await effort.selectOption('max');
      await lookup.check();
      await act('ask').click();
      await notes.getByRole('status').filter({hasText:'请输入公开检索词'}).waitFor();
      assert.equal(requests.filter(r => r.op === 'ask').length,1);
      await query.fill(keywords);
      await act('ask').click();
      await notes.getByText(answer, { exact: false }).first().waitFor();
      const retry = requests.filter(r => r.op === 'ask').at(-1).body;
      assert.deepEqual(retry, {expected_turn:1,options:{...custom,effort:'max'},literature_query:keywords});
      assert.equal(await effort.inputValue(),'max');
      assert.equal(await lookup.isChecked(),false);
      await notes.locator('.note-papers summary').click();
      assert.equal(await notes.locator('.note-papers a').count(),1);
      assert.equal(await notes.locator('.note-papers a').innerText(),'<b>Sample</b>');
      assert.equal(await notes.locator('.note-papers a b').count(),0);
      assert.ok((await notes.locator('.note-used').innerText()).includes('demo-reason'));
      await screenshot('answer');
      await page.evaluate(() => setTheme('dark'));
      await screenshot('dark');
      await page.evaluate(() => setTheme('light'));
      // Force the selection above the scrollport before testing "locate".
      await page.locator('#messages').evaluate(messages => {
        messages.style.paddingBottom = '150vh';
        messages.scrollTop = messages.scrollHeight;
      });
      assert.ok(await target.evaluate(el => el.getBoundingClientRect().bottom < 0));
      await act('locate').click();
      await page.waitForFunction(el => {
        const r = el.getBoundingClientRect(), box = document.querySelector('#messages').getBoundingClientRect();
        return r.top >= box.top && r.bottom <= box.bottom;
      }, await target.elementHandle());
      await page.locator('#messages').evaluate(messages => { messages.style.paddingBottom = ''; });
      // The visible window contains a unique match. Only fetching the earlier
      // page reveals an identical answer, so "locate" must decline to guess.
      const recent = chats['demo-a'];
      chats['demo-a'] = [...recent, ...recent.map(m => ({ ...m, turn: 2 }))];
      await page.evaluate(() => _insertMoreMsgsHint(currentSid, 4, 2));
      await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/demo-a/messages?limit=0')),
        act('locate').click(),
      ]);
      await notes.getByRole('status').filter({ hasText: /唯一|多处|重复/ }).waitFor();
      assert.equal(await page.locator('#messages .assistant strong').count(), 2);
      assert.ok((await notes.innerText()).includes(quote));
      chats['demo-a'] = recent;
      await page.evaluate(() => loadAllMessages(currentSid));
      await act('locate').click();
      assert.equal(await notes.getByRole('status').innerText(), '');
      if (!await notes.isVisible()) await toggle.click();
      if (await act('open').first().isVisible()) await act('open').first().click();
      await notes.locator('textarea').fill(followup);
      await model.selectOption('');
      await effort.selectOption('low');
      let release;
      holdReply = new Promise(resolve => { release = resolve; });
      const [followRequest] = await Promise.all([page.waitForRequest(r => r.url().endsWith('/ask')), act('ask').click()]);
      const next = followRequest.postDataJSON();
      assert.deepEqual(next, {expected_turn:2,options:{provider_id:'',model:'',effort:'low'}});
      await gotoChat('demo-b');
      await Promise.all([page.waitForResponse(r => r.url().endsWith('/ask')), Promise.resolve().then(release)]);
      await openList();
      assert.ok(!(await notes.innerText()).includes(question), 'late answer leaked to another session');
      await act('close').click();
      await screenshot('empty');
      assert.equal(await page.locator('#cur-session').innerText(), sessions[1].title);
      const welcome = page.locator('.workspace-welcome');
      await input.fill('试验设计初稿');
      // All three entry points append editable text without dispatching chat.
      for (const [host, index] of [['.workspace-welcome', 1], ['#ws-starters', 3], ['#workspace-guide', 4]]) {
        if (host === '#workspace-guide') await welcome.locator('.ws-guide-link').click();
        const button = page.locator(host + ' [data-template="' + index + '"]');
        const before = await input.inputValue();
        const text = await button.getAttribute('title');
        assert.ok(text);
        await button.click();
        assert.equal(await input.inputValue(), before + '\n\n' + text);
        assert.ok(await input.evaluate(el => el.selectionEnd > el.selectionStart));
        assert.ok(!sent.some(frame => JSON.stringify(frame).includes(text)));
      }
      assert.equal(await welcome.count(), 1);
      assert.equal(await page.locator('#messages .message.user').count(), 0);
      await gotoChat('demo-a');
      await openList();
      await act('open').first().click();
      await notes.getByText(followup, { exact: false }).first().waitFor();
      assert.equal(db.get('demo-a')[0].turns.length, 2);
      assert.equal(await effort.inputValue(),'low');
      assert.equal(await model.inputValue(),'');
      assert.ok((await notes.locator('.note-papers summary').innerText()).includes(keywords));
      assert.equal(db.get('demo-b').length, 0);
      assert.deepEqual(await mainText(), original);
      assert.equal(await input.inputValue(), draft);
      assert.ok(!sent.some(frame => JSON.stringify(frame).includes(question) || JSON.stringify(frame).includes(followup)));
      await Promise.all([page.waitForResponse(r => r.request().method() === 'PATCH'), act('resolve').click()]);
      await page.reload();
      await target.waitFor();
      await openList();
      const search = notes.locator('input[type=search]');
      await search.fill('no matching content');
      assert.equal(await act('open').count(), 0);
      await search.fill('缺少配对');
      await notes.locator('[data-act=filter][data-id=open]').click();
      assert.equal(await act('open').count(), 0);
      await notes.locator('[data-act=filter][data-id=done]').click();
      await act('open').first().waitFor();
      await screenshot('list');
      await act('open').first().click();
      await notes.getByText(followup, { exact: false }).first().waitFor();
      assert.equal(db.get('demo-a')[0].resolved, true);
      await page.setViewportSize({ width: 390, height: 844 });
      await screenshot('narrow');
      await act('close').click();
      await toggle.click({ trial: true });
      await screenshot('narrow-chat');
      await page.setViewportSize({ width: 1440, height: 900 });
      // Keyboard route, save-and-ask in one action, and cancel/confirm on the
      // throwaway in-memory record. Literal markup must never become an element.
      await target.evaluate(el => {
        const range = document.createRange();
        range.selectNodeContents(el);
        getSelection().removeAllRanges();
        getSelection().addRange(range);
      });
      catalogDown = true;
      await page.keyboard.press('Alt+Shift+q');
      await notes.getByText(/无法加载模型列表/).waitFor();
      assert.equal(await effort.inputValue(),'off');
      assert.equal(await model.inputValue(),'');
      assert.equal(await lookup.isChecked(),false);
      await page.setViewportSize({width:390,height:844});
      assert.ok(await notes.locator('.note-body').evaluate(el => el.scrollWidth <= el.clientWidth));
      await screenshot('narrow-options');
      await page.setViewportSize({width:1440,height:900});
      catalogDown = false;
      const literal = '<em id="note-markup">检查假设</em>';
      await notes.locator('textarea').fill(literal);
      await act('ask').click();
      await notes.getByText(answer, { exact: false }).first().waitFor();
      assert.equal(db.get('demo-a').length, 2);
      assert.equal(db.get('demo-a')[0].turns[0].question, literal);
      assert.equal(await notes.locator('#note-markup').count(), 0);
      assert.ok((await notes.innerText()).includes(literal));
      page.once('dialog', dialog => dialog.dismiss());
      await act('delete').click();
      assert.equal(requests.filter(r => r.method === 'DELETE').length, 0);
      page.once('dialog', dialog => dialog.accept());
      await Promise.all([
        page.waitForResponse(r => r.request().method() === 'DELETE'), act('delete').click(),
      ]);
      assert.equal(db.get('demo-a').length, 1);
      await act('close').click();
      assert.deepEqual(await mainText(), original);
      await page.locator('#guide-toggle').click();
      await page.locator('#workspace-guide').waitFor();
      await screenshot('guide');
      await page.keyboard.press('Escape');
      await page.locator('#workspace-guide').waitFor({ state: 'hidden' });
      await page.locator('#lang-toggle').click();
      await page.locator('#guide-toggle').click();
      assert.equal(await page.locator('#workspace-guide-title').innerText(), 'Workspace guide');
      assert.equal(await page.locator('#workspace-guide .ws-prompt').count(), 9);
      await page.keyboard.press('Escape');
      await openList();
      await notes.getByRole('searchbox', { name: /Search/ }).waitFor();
      await act('open').first().click();
      await notes.getByText(followupAnswer, { exact: false }).first().waitFor();
      assert.deepEqual(errors, []);
      console.log('chat_annotations.browser.cjs: PASS');
    } catch (error) {
      await screenshot('failure');
      console.error('Mock request order:', requests.map(r => [r.sid, r.method, r.op || r.id || 'list']));
      throw error;
    }
  });
}
main().catch(error => { console.error(error); process.exitCode = 1; });
