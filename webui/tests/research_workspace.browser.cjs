// Real UI with isolated projects, model-free draft checks and mock evidence.
// Run with Playwright installed: node webui/tests/research_workspace.browser.cjs
// CHROME_PATH and MEMOMICS_SCREENSHOTS are optional; see workspace_fixture.cjs.
'use strict';

const assert = require('node:assert/strict');
const { withWorkspace } = require('./workspace_fixture.cjs');

const projects = [{ id: 'p1', name: '单细胞表达研究' }, { id: 'p2', name: '独立验证' }];
const sessions = [
  { id: 'diff', title: '差异表达分析', project_id: 'p1' },
  { id: 'qc', title: '样本质量检查', project_id: 'p1' },
  { id: 'other', title: '验证集比较', project_id: 'p2' },
  { id: 'loose', title: '未归类会话', project_id: null },
].map(s => ({ ...s, msg_count: 2, is_running: false }));
const statement = '我们以供者为独立重复，按细胞类型汇总原始计数后进行组间比较。';
const table = 'tables/deg.tsv';
const script = 'scripts/compare.R';
const unrelated = 'figures/batch_qc.png';
const excerpt = 'GENE_A    0.42    0.032';
const dialogue = (q, a) => [
  { role: 'user', turn: 1, content: q }, { role: 'assistant', turn: 1, content: a },
];
const chats = {
  diff: dialogue('这次分析如何处理单细胞数据中的重复？',
    statement + '\n\n差异分析表见 [数据:tables/deg.tsv]。另一个引用 [数据:missing.tsv] 暂时没有找到原始文件。'),
  qc: dialogue('如何检查样本信息？', '先检查供者编号和批次，确认每组的独立样本数。'),
  other: dialogue('如何检查验证集？', '请单独记录外部验证队列的来源。'),
  loose: dialogue('今天的工作是什么？', '先确认要分析的对象。'),
};
const makeNote = (sid, quote, question, answer, resolved = false) => {
  const content = chats[sid][1].content, start = content.indexOf(quote);
  assert.ok(start >= 0);
  return {
    sid, id: 'note-' + sid, session_title: sessions.find(s => s.id === sid).title, resolved,
    updated_at: '2026-12-10T06:15:00Z',
    anchor: { role: 'assistant', turn: 1, start, end: start + quote.length, quote,
      prefix: content.slice(0, start), suffix: content.slice(start + quote.length, start + quote.length + 10) },
    turns: [{ question, answer, status: answer ? 'answered' : 'saved', error: null }],
  };
};
const items = [
  makeNote('diff', '以供者为独立重复', '同一供者的细胞能算多个重复吗？', '不能，应考虑供者内相关性。'),
  makeNote('qc', '供者编号和批次', '如何排查批次混杂？', '先按组别列出各批次的样本数量。', true),
  makeNote('other', '外部验证队列', '这个问题只属于验证项目。', null),
  makeNote('loose', '分析的对象', '未归类问题不应出现在项目中。', null),
];
const files = [
  { kind: 'table', rel: table, exists: true }, { kind: 'script', rel: script, exists: true },
  { kind: 'figure', rel: unrelated, exists: true },
].map(file => ({ ...file, path: '/mock/results/diff/' + file.rel }));
const evidence = {
  claims: [
    { id: 'deg', statement, level: 'C2', status: 'confirmed', method: 'edgeR QL',
      sample_unit: '供者', params: { fdr: 0.05, n_donors: 12 }, files: files.slice(0, 2) },
    { id: 'qc', statement: '样本的批次分布已在独立的质控步骤中汇总。', level: 'C1',
      status: 'draft', method: 'PCA', sample_unit: '文库', params: {}, files: files.slice(2) },
  ],
  manifest: { version: 1, git: { commit: '1234567', dirty: false }, packages: { edgeR: '4.4.0' },
    method: 'edgeR QL', sample_unit: '供者', params: { fdr: 0.05, n_donors: 12 }, files },
  warnings: [], truncated: false,
};
const citations = [
  { raw: '[数据:tables/deg.tsv]', status: 'resolved', kind: '数据', value: table, rel: table,
    approx: false, hit_line: 2, lines: [{ n: 1, text: 'gene    logFC    FDR' }, { n: 2, text: excerpt }] },
  { raw: '[数据:missing.tsv]', status: 'missing', kind: '数据', value: 'missing.tsv', reason: '未找到对应的表格。' },
];

async function main() {
  let projectReads = 0, gate, citationReads = 0, evidenceMode = 'normal';
  let previewGate;
  const seenBodies = [];
  async function api({ request, url, p, method, errors }) {
    if (request.postData()) seenBodies.push(request.postData());
    const notes = p.match(/^\/api\/sessions\/([^/]+)\/annotations$/);
    if (notes) {
      if (method !== 'GET') { errors.push('Unexpected write: ' + p); return 405; }
      const sid = notes[1];
      if (url.searchParams.get('scope') !== 'project') return { items: items.filter(n => n.sid === sid) };
      const project = projects.find(x => x.id === sessions.find(s => s.id === sid)?.project_id);
      if (!project || url.searchParams.get('project_id') !== project.id) {
        errors.push('Project request outside current membership: ' + url.href);
        return 409;
      }
      projectReads++;
      const group = sessions.filter(s => s.project_id === project.id);
      if (gate) await gate;
      return { project, items: items.filter(n => group.some(s => s.id === n.sid)) };
    }
    if (p.endsWith('/result-evidence')) {
      if (method !== 'GET' || p !== '/api/sessions/diff/result-evidence') errors.push('Unexpected evidence query: ' + p);
      if (evidenceMode === 'error') return 503;
      if (evidenceMode === 'empty') return { claims: [], manifest: null, warnings: [], truncated: false };
      if (gate) await gate;
      return structuredClone(evidence);
    }
    if (p === '/api/citations/resolve') {
      const body = request.postDataJSON();
      if (method !== 'POST' || body.session_id !== 'diff') errors.push('Invalid citation request');
      citationReads++;
      return { items: citations.filter(c => body.text.includes(c.raw)) };
    }
    if (p === '/api/file/preview') {
      const path = url.searchParams.get('path');
      if (path === files[0].path) {
        await previewGate;
        return { kind: 'text', text: excerpt, total_lines: 1 };
      }
      if (path === files[1].path) return { kind: 'code', text: '# grouped_counts\nsummary(grouped_counts)', total_lines: 2 };
      errors.push('Unexpected preview: ' + path);
      return 404;
    }
  }
  await withWorkspace({ sessions, chats, projects, api }, async ({ page, origin, screenshot, sent, errors }) => {
    const notes = page.locator('#chat-notes');
    const act = (key, id) => notes.locator('[data-act="' + key + '"]' + (id ? '[data-id="' + id + '"]' : ''));
    const input = page.locator('#input');
    const review = page.locator('#draft-review-panel');
    const selected = () => input.evaluate(el => el.value.slice(el.selectionStart, el.selectionEnd));
    const draft = '请帮我做差异表达分析';
    const switchTo = async id => {
      await page.evaluate(sid => switchSession(sid), id);
      await page.waitForFunction(sid => currentSid === sid, id);
      await page.locator('#messages .assistant .bubble').first().waitFor();
    };
    const list = async () => {
      if (!await notes.isVisible()) await page.locator('#annotations-toggle').click();
      if (await act('back').isVisible()) await act('back').click();
    };
    const reviewDraft = async text => {
      await input.fill(text);
      await page.locator('#draft-review-toggle').click();
      await review.waitFor();
    };
    try {
      await page.goto(origin + '/', { waitUntil: 'load' });
      await page.locator('#messages .assistant').getByText(statement, { exact: false }).first().waitFor();
      const mainBefore = await page.locator('#messages .bubble').allTextContents();
      await reviewDraft(draft);
      for (const key of ['input', 'groups', 'replicates', 'design', 'output']) {
        await review.locator('[data-review-key="' + key + '"]').waitFor();
      }
      await screenshot('draft-review');
      await page.locator('#send').click({ trial: true });
      await page.setViewportSize({ width: 390, height: 844 });
      await screenshot('draft-narrow');
      await page.locator('#send').click({ trial: true });
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.evaluate(() => { setSidebarMini(false); setPanelMini(false); });
      await review.locator('[data-review-key=replicates] [data-review-action=append]').click();
      assert.ok((await input.inputValue()).startsWith(draft + '\n'));
      assert.match(await selected(), /重复/);
      await reviewDraft('请解释差异表达分析是什么');
      assert.equal(await review.locator('[data-review-key]').count(), 0);
      await reviewDraft('比较［实验组］与［对照组］的表达量');
      await review.locator('[data-review-key=placeholder] [data-review-action=select]').click();
      assert.equal(await selected(), '［实验组］');
      assert.ok(![...seenBodies, ...sent.map(x => JSON.stringify(x))].some(v => v.includes(draft)));
      assert.deepEqual(await page.locator('#messages .bubble').allTextContents(), mainBefore);
      await input.fill('');
      await page.locator('.draft-review-count').waitFor({ state: 'hidden' });

      await list();
      await act('open').first().waitFor();
      assert.equal(await act('open').count(), 1);
      await act('scope', 'project').click();
      const qcRow = notes.locator('[data-act=open][data-sid=qc][data-id=note-qc]');
      await qcRow.waitFor();
      assert.equal(await act('open').count(), 2);
      assert.ok(!(await notes.innerText()).includes(items[2].turns[0].question));
      await screenshot('project-notes');
      await act('filter', 'open').click();
      assert.equal(await qcRow.count(), 0);
      await act('filter', 'done').click();
      await qcRow.waitFor();
      await act('filter', 'all').click();
      const search = notes.locator('.note-search');
      await search.fill('供者内相关性');
      assert.equal(await act('open').count(), 1);
      assert.equal(await qcRow.count(), 0);
      await search.fill('');
      await notes.locator('select.note-source').selectOption('qc');
      assert.equal(await act('open').count(), 1);
      await qcRow.waitFor();
      const downloads = [];
      page.on('download', download => downloads.push(download));
      page.once('dialog', dialog => dialog.dismiss());
      await act('export').click();
      assert.equal(downloads.length, 0);
      // The confirmation must not authorize freshly changed content. The next
      // explicit export must quote unsafe Markdown and redact token-like text.
      const originalAnswer = items[1].turns[0].answer;
      const sentinel = 'sk-' + 'simulatedtoken123';
      items[1].turns[0].answer += '\n![tracker](https://example.invalid/)\n' + sentinel;
      items[1].updated_at = '2026-12-10T06:16:00Z';
      page.once('dialog', dialog => dialog.accept());
      await act('export').click();
      await notes.getByRole('status').filter({ hasText: /变化/ }).waitFor();
      assert.equal(downloads.length, 0);
      const reads = projectReads;
      page.once('dialog', dialog => dialog.accept());
      const [download] = await Promise.all([page.waitForEvent('download'), act('export').click()]);
      assert.ok(projectReads > reads, 'export must recheck scope after confirmation');
      const chunks = [];
      for await (const chunk of await download.createReadStream()) chunks.push(chunk);
      const exported = Buffer.concat(chunks).toString('utf8');
      assert.ok(exported.includes(items[1].turns[0].question));
      assert.ok(exported.includes('\n    ![tracker](https://example.invalid/)'));
      assert.ok(!exported.includes(sentinel));
      assert.ok(exported.includes('[redacted]'));
      items[1].turns[0].answer = originalAnswer;
      items[1].updated_at = '2026-12-10T06:17:00Z';
      for (const i of [0, 2, 3]) assert.ok(!exported.includes(items[i].turns[0].question));
      await qcRow.click();
      await notes.getByRole('status').filter({ hasText: /变化/ }).waitFor();
      assert.equal(await page.evaluate(() => currentSid), 'diff', 'opening stale project entry must be refused');
      await qcRow.click();
      await page.waitForFunction(() => currentSid === 'qc');
      await notes.getByText(items[1].turns[0].answer, { exact: false }).first().waitFor();
      assert.ok(!(await notes.innerText()).includes(items[0].turns[0].question));
      await screenshot('note-source');

      // Delay an earlier project's response until after moving to another project.
      await switchTo('diff');
      await list();
      await act('scope', 'session').click();
      let release;
      gate = new Promise(resolve => { release = resolve; });
      await Promise.all([page.waitForRequest(r => r.url().includes('scope=project')), act('scope', 'project').click()]);
      await switchTo('other');
      release();
      gate = null;
      await list();
      await notes.getByText(items[2].turns[0].question, { exact: false }).first().waitFor();
      await act('scope', 'project').click();
      await page.waitForFunction(() => document.querySelector('#chat-notes [data-sid="other"]'));
      assert.equal(await act('open').count(), 1);
      await switchTo('loose');
      await list();
      await act('open').first().waitFor();
      assert.equal(await act('open').count(), 1);
      assert.ok(!await act('scope', 'project').isVisible() || !await act('scope', 'project').isEnabled());
      await act('close').click();

      await switchTo('diff');
      const panel = page.locator('#answer-evidence');
      const tab = key => panel.locator('[data-evidence="' + key + '"]');
      const openEvidence = page.locator('#messages .assistant .answer-evidence-toggle').first();
      evidenceMode = 'error';
      await openEvidence.click();
      await tab('retry').waitFor();
      evidenceMode = 'normal';
      await tab('retry').click();
      await panel.getByText(script, { exact: false }).first().waitFor();
      await tab('citation').filter({ hasText: 'missing.tsv' }).waitFor();
      const direct = await panel.innerText();
      for (const value of [table, 'edgeR QL', '供者', 'missing.tsv']) assert.ok(direct.includes(value), value);
      assert.ok(!direct.includes(unrelated), 'unrelated output leaked into answer evidence');
      await screenshot('answer-evidence');
      await input.fill('保留原草稿');
      await panel.locator('.ev-review summary').click();
      assert.ok((await panel.locator('.ev-review').innerText()).includes('引用原文未找到'));
      await tab('draft').click();
      const appended = await input.inputValue();
      assert.ok(appended.startsWith('保留原草稿\n\n'));
      assert.ok(appended.includes('引用原文未找到') && !appended.includes('missing.tsv'));
      await tab('draft').click();
      assert.equal(await input.inputValue(), appended);
      assert.ok(![...seenBodies, ...sent.map(x => JSON.stringify(x))].some(v => v.includes('保留原草稿')));
      await screenshot('auto-review');
      await input.fill('');
      await panel.locator('.ev-review summary').click();
      await tab('citation').first().click();
      await page.locator('#cite-overlay.visible .cite-code').waitFor();
      assert.ok((await page.locator('#cite-ov-body').innerText()).includes('GENE_A'));
      await screenshot('original-citation');
      await page.locator('#cite-overlay .cite-actions .primary').click();
      assert.ok(citationReads > 0);
      await tab('session').click();
      await panel.getByText(unrelated, { exact: false }).first().waitFor();
      await screenshot('session-evidence');
      await tab('answer').click();
      await panel.getByText(script, { exact: false }).first().waitFor();
      assert.ok(!(await panel.innerText()).includes(unrelated));
      // A late file preview cannot overwrite a more recent selection.
      let unblockPreview;
      previewGate = new Promise(resolve => { unblockPreview = resolve; });
      const isTable = event => new URL(event.url()).searchParams.get('path') === files[0].path
        && event.url().includes('/api/file/preview');
      await Promise.all([
        page.waitForRequest(isTable), tab('file').filter({ hasText: table }).first().click(),
      ]);
      await panel.waitFor({ state: 'hidden' });
      await openEvidence.click();
      await tab('file').filter({ hasText: script }).first().click();
      const viewer = page.locator('#rv-viewer #rv-body');
      await viewer.getByText(/grouped_counts/).first().waitFor();
      const oldPreview = page.waitForResponse(isTable);
      unblockPreview();
      await (await oldPreview).finished();
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
      assert.ok((await viewer.innerText()).includes('grouped_counts'));
      assert.ok(!(await viewer.innerText()).includes('GENE_A'));
      await screenshot('script-preview');
      await page.locator('#nav-chat').click();
      await page.locator('#nav-results').click();
      await page.locator('#results-evidence-toggle').click();
      await panel.getByText(unrelated, { exact: false }).first().waitFor();
      await tab('close').click();
      evidenceMode = 'empty';
      await page.locator('#results-evidence-toggle').click();
      await panel.getByText(/暂未找到分析清单/).waitFor();
      assert.equal(await tab('file').count(), 0);
      await tab('close').click();
      evidenceMode = 'normal';
      gate = new Promise(resolve => { release = resolve; });
      await Promise.all([page.waitForRequest(r => r.url().endsWith('/result-evidence')), openEvidence.click()]);
      await switchTo('other');
      release();
      await panel.waitFor({ state: 'hidden' });
      assert.equal(await panel.innerHTML(), '');
      assert.deepEqual(errors, []);
      console.log('research_workspace.browser.cjs: PASS');
    } catch (error) {
      await screenshot('research-failure');
      throw error;
    }
  });
}
main().catch(error => { console.error(error); process.exitCode = 1; });
