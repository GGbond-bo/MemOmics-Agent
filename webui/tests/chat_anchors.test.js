// Offline checks. Model only the DOM methods that the selector consumes.
'use strict';
const assert = require('node:assert/strict');
const { capture, locateAll } = require('../assets/chat_anchors.js');

const doc = {
  defaultView: { getComputedStyle: el => el.style || {} },
  createRange: () => ({
    setStart(node, offset) { this.startContainer = node; this.startOffset = offset; },
    setEnd(node, offset) { this.endContainer = node; this.endOffset = offset; }
  })
};

function el(selector, ...children) {
  const [tag, ...classes] = selector.split('.');
  const element = {
    nodeType: 1, ownerDocument: doc, tagName: tag.toUpperCase(), turn: '2',
    classList: { contains: c => classes.includes(c) },
    getAttribute: name => name === 'data-turn' ? element.turn : null,
    matches(selectors) {
      return selectors.split(',').some(s => {
        const [t, ...cs] = s.trim().split('.');
        return (!t || t === tag) && cs.every(c => classes.includes(c));
      });
    },
    closest(s) { return this.matches(s) ? this : this.parentElement?.closest(s); },
    contains(node) { return node === this || !!node.parentElement && this.contains(node.parentElement); },
    querySelectorAll() { return this.childNodes.map(m => m.childNodes[0]); }
  };
  element.childNodes = children.map(c => {
    const node = typeof c === 'string' ? { nodeType: 3, data: c, length: c.length, ownerDocument: doc } : c;
    node.parentElement = element;
    return node;
  });
  element.childNodes.forEach((node, i) => { node.nextElementSibling = element.childNodes[i + 1]; });
  return element;
}
function select(startContainer, startOffset, endContainer, endOffset) {
  return { startContainer, startOffset, endContainer, endOffset };
}
function message(...children) {
  return el('div.message.assistant', el('div.bubble', ...children));
}
function locate(anchor, root, current) {
  return locateAll([{ id: 'a', anchor }], root, current).get('a');
}

const hidden = el('span', '隐藏');
hidden.style = { display: 'none' };
const msg = message(el('details.proc-block', '过程'), '开头 🧬', el('strong', '变化'), el('br'),
  '  下一行。', el('div.msg-meta', '用时'), hidden, el('button.copy-btn', '复制'));
const root = el('main', msg);
const bubble = msg.childNodes[0];
const [proc, first, strong, , last, footer] = bubble.childNodes;
const range = select(first, 3, last, 5);
const a = capture(range, root);
assert.equal(a.quote, '🧬变化\n  下一行');
assert.equal(a.prefix, '开头 ');
assert.equal(a.suffix, '。');
assert.equal(a.role, 'assistant');
assert.equal(a.turn, 2);
assert.equal(a.end - a.start, a.quote.length);
assert.equal(capture(range, root, bubble), null);
assert.equal(locate(a, root, bubble), undefined);
assert.equal(capture(select(first, 4, last, 2), root), null, 'split surrogate');
assert.equal(capture(select(proc.childNodes[0], 0, last, 5), root), null);
assert.equal(capture(select(first, 0, footer.childNodes[0], 1), root), null);
assert.equal(capture(select(hidden.childNodes[0], 0, hidden.childNodes[0], 2), root), null);
assert.equal(capture(select(bubble, 2, bubble, 3), root).quote, '变化');
assert.equal(capture(select(strong, 0, strong, 1), root).quote, '变化');
assert.equal(capture(select(last, 0, last, 2), root), null);
msg.turn = '700';
const restored = locate(a, root);
assert.equal(restored.startContainer, first);
assert.equal(restored.startOffset, 3);
assert.equal(restored.endContainer, last);
assert.equal(restored.endOffset, 5);

const repeated = message('同一词和同一词');
const twice = repeated.childNodes[0].childNodes[0];
const same = el('main', repeated, message('同一词和同一词'));
const b = capture(select(twice, 4, twice, 7), same);
assert.equal(locate(b, same), undefined, 'ambiguous duplicate messages');
assert.equal(locate(b, el('main', repeated)).startOffset, 4);
assert.equal(locate(b, el('main', message('新增。同一词和同一词'))).startOffset, 7);
assert.equal(locate(b, el('main', message('另一同一词'))), undefined);
assert.equal(locate(b, el('main', el('div.message.user', el('div.bubble', '同一词和同一词')))), undefined);
assert.equal(capture(select(first, 0, twice, 2), root), null);

const row = el('tr', el('td', '分组'), el('td', '样本量'));
const sample = message(el('table', row),
  el('div.code-block', el('div.code-head', 'Python 复制'), el('pre', el('code', 'print(1)'))));
const samples = el('main', sample);
const box = sample.childNodes[0];
const c = capture(select(box, 0, box, 2), samples);
assert.equal(c.quote, '分组\t样本量\nprint(1)');
assert.equal(locate(c, samples).endContainer.data, 'print(1)');
assert.equal(locateAll([], samples).size, 0);
const welcome = el('div.message.assistant.workspace-welcome', el('div.bubble', '欢迎使用'));
const welcomeText = welcome.childNodes[0].childNodes[0];
assert.equal(capture(select(welcomeText, 0, welcomeText, 2), el('main', welcome)), null);
console.log('chat_anchors: passed');
