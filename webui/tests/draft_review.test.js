'use strict';

const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {inspect, edit} = require('../assets/draft_review.js');

function check(text, expected, attachments) {
  assert.deepEqual(inspect(text, attachments).issues, expected, JSON.stringify(text));
}

assert.equal(inspect('   ').kind, 'empty');
for (const text of [
  '', '你好', '帮我做一个自我介绍', '如何进行差异表达分析？', '请解释差异表达分析是什么。',
  '请比较 DESeq2 和 edgeR 的优缺点', '请先不要分析，说明为什么要校正批次。',
  '请逐条核对当前结果，列出证据。', '请按分析步骤整理当前会话的输出清单，列出图表和代码。',
  'Please explain differential analysis.', 'How do I run DEG analysis?', 'What is ANOVA?',
  'Please compare two software packages.', 'Where are the controls?', 'List my working groups.',
  'Read [1] and [Ca2+].', 'Use [control](https://example.org) and row[group].',
  'Check where this workflow runs, software and package versions.'
]) check(text, []);

check('', ['goal','output'], {paths:1});
check('', ['goal','output'], {images:1});
check('请解释这张图。', [], {images:1});
check('分析一下', ['input','goal','output']);
check('Analyze the data', ['input','goal','output']);
check('请对当前数据做质控', ['output']);
check('请绘制热图。', [], {paths:2});
check('请绘制热图，使用 D:\\local folder\\data.h5ad。', []);
check('Plot a heatmap using /project/inputs', []);
check('检查样本表中的缺失值，列出问题', ['input']);
check('Check samples.tsv for missing values and report results.', []);

const comparison = ['input','groups','replicates','design','output'];
check('请做差异表达分析', comparison);
check('Run differential expression', comparison);
check('Run differential expression', comparison, {images:1});
check('Run differential expression', comparison.slice(1), {paths:1});
check('请比较 A 组和 B 组的细胞丰度', ['input','replicates','design','output']);
check('Compare A and B', ['input','replicates','design','output']);
check('比较病例与对照组的表达差异，每组 10 名独立供者，按批次校正，导出结果表。', [], {paths:1});
check('Run differential expression on counts.csv between treatment and control, paired donors. Adjust for batch. Return a table.', []);

const template = '🧪 比较［实验组］与［对照组］的［指标］。请先确认独立重复、配对关系和批次混杂，列出各组有效样本量。';
check(template, ['placeholder','input']);
check('Compare [outcome] between [group] and [control]. Check replicates and batch. Report counts.', ['placeholder','input']);
check('请围绕［研究问题］检索论文。', ['placeholder']);
check('Check [workflow] dependencies.', ['placeholder']);
assert.equal(inspect(template).missing.length, 3);
const first = edit(template, 'placeholder');
assert.equal(first.text, template);
assert.equal(first.text.slice(first.start, first.end), '［实验组］');
const nextText = template.replace('［实验组］', '治疗组');
const second = edit(nextText, 'placeholder');
assert.equal(second.start, nextText.indexOf('［对照组］'));
assert.equal(edit('No fields left', 'placeholder'), null);

for (const english of [true, false]) {
  let draft = english ? 'Analyze' : '分析一下\n';
  for (const key of ['input','goal','output']) {
    const appended = edit(draft,key,english);
    assert.ok(appended.text.startsWith(draft));
    assert.ok(!appended.text.includes('\n\n'));
    assert.ok(appended.text.slice(appended.start,appended.end).match(english ? /^\[.+\]$/ : /^［.+］$/));
    assert.deepEqual(edit(appended.text,key,english), appended);
    const {issues} = inspect(appended.text);
    assert.ok(issues.includes('placeholder'));
    assert.ok(!issues.includes(key));
    draft = appended.text.slice(0,appended.start) + (english ? 'my answer' : '自行填写的值');
    assert.ok(!inspect(draft).issues.includes(key));
  }
  check(draft, []);
}

// The optional helper should never submit a draft, inspect file contents or
// retain its own copy in persistent storage.
const source = readFileSync(require.resolve('../assets/draft_review.js'), 'utf8');
assert.doesNotMatch(source, /\b(?:fetch|XMLHttpRequest|WebSocket|sendBeacon|localStorage|sessionStorage|indexedDB|FileReader|innerHTML|requestSubmit)\b|\bsend\s*\(/);
console.log('Draft review tests passed.');
