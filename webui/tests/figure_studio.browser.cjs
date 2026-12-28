// Synthetic data only. Uses a fresh Chrome profile, local assets and mocked I/O.
// With Playwright installed: node webui/tests/figure_studio.browser.cjs
'use strict';
const assert = require('node:assert/strict');
const { withWorkspace } = require('./workspace_fixture.cjs');

const sessions = [
  { id: 'first', title: '配对数据可视化', msg_count: 2 },
  { id: 'second', title: '独立分析', msg_count: 0 },
];
const chats = { first: [
  { role: 'user', turn: 1, content: '怎样展示同一批样本前后的变化？' },
  { role: 'assistant', turn: 1, content: '按编号连接两次观测，保留每个数据点，并标明两组的中位数。' },
], second: [] };

// The follow-up rows are intentionally shuffled so that connecting by row
// order, instead of matching IDs, fails even when counts happen to agree.
const groups = ['治疗前', '治疗后'];
const pairs = [
  ['case-A', 2.2, 3.6], ['case-B', 3.1, 4.6], ['case-C', 1.8, 2.6],
  ['case-D', 4.7, 3.2], ['case-E', 2.6, 4.0], ['case-F', 3.8, 5.1],
];
const rows = [
  ...pairs.map(([id, value]) => [groups[0], value, id]),
  ...[2, 4, 0, 5, 1, 3].map(i => [groups[1], pairs[i][2], pairs[i][0]]),
];
const containsId = text => pairs.some(([id]) => text.includes(id));

async function download(page, button, extension) {
  const [file] = await Promise.all([page.waitForEvent('download'), button.click()]);
  assert.ok(file.suggestedFilename().toLowerCase().endsWith(extension));
  const chunks = [];
  for await (const chunk of await file.createReadStream()) chunks.push(chunk);
  const text = Buffer.concat(chunks).toString('utf8').replace(/^\uFEFF/, '');
  assert.ok(!containsId(text), 'sample IDs must stay out of downloads');
  return text;
}

async function main() {
  await withWorkspace({
    sessions, chats,
    api: ({ p }) => p.endsWith('/annotations') ? { items: [] } : undefined,
  }, async ({ page, origin, sent, errors, screenshot }) => {
    // Simulate an absent or incompatible local component in an isolated page.
    // A broken library must never produce substitute statistics or a download.
    for (const badVersion of [null,'7.8.0']) {
      const isolated = await page.context().newPage();
      try {
        await isolated.setContent('<html lang="zh-CN"><body><button id="figure-studio-toggle">Open</button></body></html>');
        if (badVersion) await isolated.evaluate(version => { window.d3 = {version}; },badVersion);
        await isolated.addScriptTag({path: require.resolve('../assets/figure_studio.js')});
        await isolated.click('#figure-studio-toggle');
        assert.match(await isolated.locator('#fs-engine').innerText(),/D3 7\.9\.0.*停止制图/);
        assert.equal(await isolated.locator('#fs-export').isDisabled(),true);
        assert.equal(await isolated.locator('#fs-example').isDisabled(),true);
        assert.equal(await isolated.locator('#fs-preview svg').count(),0);
      } finally { await isolated.close(); }
    }
    const requests = [];
    page.on('request', request => requests.push(request.url() + ' ' + (request.postData() || '')));
    await page.goto(origin + '/', { waitUntil: 'load' });
    const messages = page.locator('#messages .bubble');
    await messages.nth(1).waitFor();
    const original = await messages.allTextContents();
    const draft = '先检查配对关系，保留原始记录。';
    await page.locator('#input').fill(draft);

    const get = id => page.locator('#fs-' + id);
    const studio = page.locator('#figure-studio');
    const open = async () => {
      if (!await page.locator('#nav-results').isVisible()) await page.locator('.sidebar-mini-bar button').click();
      await page.locator('#nav-results').click();
      await page.locator('#figure-studio-toggle').click();
      await studio.waitFor();
    };
    const points = page.locator('#fs-preview svg circle');
    const links = page.locator('#fs-preview svg line[stroke="#9eacbb"]');
    const medians = page.locator('#fs-preview svg line[stroke="#19232b"]');
    const expected = rows.length;
    const tsv = input => ['ID\tGroup\tScore', ...input.map(([group, value, id]) =>
      [id, group, value].join('\t'))].join('\n');
    const paste = async text => {
      // One input event, as for pasting, without reading or replacing the OS clipboard.
      await get('data').focus();
      await get('data').selectText();
      await page.keyboard.insertText(text);
    };
    const chartReady = async () => {
      await points.nth(expected - 1).waitFor();
      await get('paired').check();
      await links.nth(pairs.length - 1).waitFor();
      assert.equal(await points.count(), expected);
      assert.equal(await links.count(), pairs.length);
      assert.equal(await medians.count(), groups.length);
    };
    try {
      await open();
      assert.match(await get('engine').innerText(),/D3 7\.9\.0.*d3\.median.*scalePoint/);
      const started = requests.length;
      await get('example').click();
      await points.nth(15).waitFor();
      assert.equal(await points.count(), 16);
      assert.equal(await links.count(), 8);
      assert.ok(!(await get('status').innerText()).includes('部分点重叠'));
      assert.ok((await download(page, get('export'), '.svg')).includes('SYNTHETIC'));
      await get('language').selectOption('zh');
      await get('hide-legend').check();
      assert.ok((await download(page, get('export'), '.svg')).includes('合成示例'));
      await get('hide-legend').uncheck();
      await paste(tsv(rows));
      await chartReady();
      assert.ok(!(await get('preview').innerText()).includes('合成示例'));
      await get('axis').fill('表达量（标准化）');
      await get('palette').selectOption('orchard');
      await get('width').selectOption('120');
      await page.locator('#fs-preview svg').getByText('表达量（标准化）', { exact: false }).first().waitFor();
      await chartReady();

      const records = await points.evaluateAll(nodes => nodes.map(el => ({
        label: el.getAttribute('aria-label'), x: +el.getAttribute('cx'), y: +el.getAttribute('cy'),
      })));
      const byRow = new Map(records.map(r => [Number(r.label.match(/第\s*(\d+)\s*行/)[1]) - 2, r]));
      assert.equal(byRow.size, expected, 'each data row must map to exactly one point');
      const y0 = byRow.get(0).y;
      const slope = (byRow.get(1).y - y0) / (rows[1][1] - rows[0][1]);
      assert.ok(slope < 0);
      const predicted = value => y0 + slope * (value - rows[0][1]);
      for (const [i, [group, value]] of rows.entries()) {
        const point = byRow.get(i);
        assert.ok(point.label.includes(group) && point.label.includes(String(value)));
        assert.ok(Math.abs(point.y - predicted(value)) < 0.2, 'wrong coordinate at data row ' + (i + 2));
      }
      const lines = locator => locator.evaluateAll(nodes => nodes.map(el =>
        ['x1', 'y1', 'x2', 'y2'].map(k => Number(el.getAttribute(k)))));
      const segments = await lines(links);
      for (const [id] of pairs) {
        const [a, b] = rows.flatMap((row, i) => row[2] === id ? [byRow.get(i)] : []);
        assert.ok(segments.some(([x1,y1,x2,y2]) => x1 === a.x && x2 === b.x && y1 === a.y && y2 === b.y),
          'paired segment did not follow ID ' + id);
      }
      for (const [index, [, y1, , y2]] of (await lines(medians)).entries()) {
        const sorted = pairs.map(pair => pair[index + 1]).sort((a,b) => a - b);
        assert.ok(y1 === y2 && Math.abs(y1 - predicted((sorted[2] + sorted[3]) / 2)) < 0.2);
      }
      await points.first().focus();
      await get('inspect').getByText(records[0].label, { exact: false }).waitFor();
      await get('data').evaluate(el => { el.scrollTop = 0; });
      await screenshot('studio');
      await page.setViewportSize({ width: 390, height: 844 });
      await screenshot('studio-controls');
      await get('export').click({trial:true});
      await screenshot('studio-narrow');
      await page.setViewportSize({ width: 1440, height: 900 });

      const svg = await download(page, get('export'), '.svg');
      assert.ok(!svg.includes('SYNTHETIC'));
      assert.match(svg,/<metadata>D3 7\.9\.0.*d3\.median.*<\/metadata>/);
      const check = await page.evaluate(xml => {
        const doc = new DOMParser().parseFromString(xml, 'image/svg+xml');
        return {
          unsafe: !!doc.querySelector('parsererror,script,foreignObject,image'),
          count: doc.querySelectorAll('circle').length,
          labels: [...doc.querySelectorAll('text')].map(node => node.textContent),
        };
      }, svg);
      assert.equal(check.unsafe, false);
      assert.equal(check.count, expected);
      for (const label of [...groups, '表达量（标准化）']) assert.ok(check.labels.includes(label));
      await studio.locator('summary').click();
      await screenshot('studio-style');
      const style = await download(page, get('save-style'), '.json');
      assert.deepEqual(Object.keys(JSON.parse(style)).sort(), ['palette', 'radius', 'version', 'width']);
      assert.equal(JSON.parse(style).palette, 'orchard');
      assert.equal(JSON.parse(style).width, 120);
      await get('palette').selectOption('ink');
      await get('style').fill(style);
      await get('apply').click();
      assert.equal(await get('palette').inputValue(), 'orchard');
      await get('style').fill('{"version":1,"width":-1}');
      await get('apply').click();
      assert.equal(await get('width').inputValue(), '120');
      assert.match(await get('style-status').innerText(), /无法|错误|无效/);
      await studio.locator('summary').click();
      await chartReady();
      for (const invalid of [
        rows.slice(1),
        [...rows, rows[0]],
        [...rows.slice(0, -1), [groups[1], 'not-a-number', rows.at(-1)[2]]],
      ]) {
        await paste(tsv(invalid));
        await page.waitForFunction(() => document.querySelector('#fs-export').disabled);
        assert.equal(await points.count(), 0, 'invalid input left an old chart visible');
        assert.ok((await get('status').innerText()).trim());
        if (invalid.length === expected - 1) await screenshot('studio-unpaired');
        await paste(tsv(rows));
        await chartReady();
      }
      assert.deepEqual(await messages.allTextContents(), original);
      assert.equal(await page.locator('#input').inputValue(), draft);
      assert.ok(!requests.slice(started).some(url => containsId(url) || /studio|figure[_-]plot/.test(url)));
      assert.ok(!sent.some(frame => containsId(JSON.stringify(frame))));
      assert.ok(!containsId(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))));
      await page.evaluate(() => switchSession('second'));
      await studio.waitFor({ state:'hidden' });
      await open();
      assert.equal(await get('data').inputValue(), '');
      assert.equal(await get('axis').inputValue(), '');
      assert.equal(await points.count(), 0);
      await get('close').click();
      assert.deepEqual(errors, []);
      console.log('figure_studio.browser.cjs: PASS');
    } catch (error) {
      await screenshot('studio-failure');
      throw error;
    }
  });
}
main().catch(error => { console.error(error); process.exitCode = 1; });
