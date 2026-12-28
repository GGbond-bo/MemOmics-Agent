// Text selectors for chat annotations. Never wrap or replace message nodes:
// the renderer, copy action and session snapshots all own the same DOM.
(function () {
  'use strict';

  const excluded = [
    'button', 'input', 'textarea', 'select', 'script', 'style', 'svg', 'canvas',
    '[hidden]', '[aria-hidden="true"]', '[role="button"]', '[contenteditable="true"]',
    '.proc-block', '.proc-fold', '.msg-meta', '.msg-image', '.code-head',
    '.code-streaming', '.mermaid', '.genui-root', '.copy-btn', '.msg-process', '.workspace-welcome'
  ].join(',');

  function hidden(el) {
    if (el.matches(excluded)) return true;
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse';
  }

  // A non-security hint for matching an unchanged body, never an identifier.
  function fingerprint(text) {
    let hash = 2166136261;
    for (let i = 0; i < text.length; i++) {
      hash = Math.imul(hash ^ text.charCodeAt(i), 16777619);
    }
    return text.length + '-' + (hash >>> 0).toString(16);
  }

  function owner(node) {
    const el = node.nodeType === 1 ? node : node.parentElement;
    return el && el.closest('.bubble');
  }

  // Store UTF-16 offsets as used by DOM Range. Structural separators are
  // virtual: the two ends of a restored selection always land in text nodes.
  function indexBubble(bubble, currentBubble, selection) {
    const msg = bubble.parentElement;
    if (!msg || !msg.matches('.message.user, .message.assistant') ||
        bubble === currentBubble || hidden(msg) || hidden(bubble)) return null;
    const spans = [];
    let text = '', start, end;
    function boundary(node, offset) {
      if (!selection) return;
      if (node === selection.startContainer && offset === selection.startOffset) start = text.length;
      if (node === selection.endContainer && offset === selection.endOffset) end = text.length;
    }
    function visit(node) {
      if (node.nodeType === 3) {
        if (selection && node === selection.startContainer) start = text.length + selection.startOffset;
        if (selection && node === selection.endContainer) end = text.length + selection.endOffset;
        if (node.data) spans.push({ node, offset: text.length });
        text += node.data;
        return;
      }
      if (node.nodeType !== 1 || (node !== bubble && hidden(node))) return;
      if (node.tagName === 'BR') text += '\n';
      let i = 0;
      for (const child of node.childNodes) {
        boundary(node, i++);
        visit(child);
      }
      boundary(node, i);
      if (node.tagName === 'TR') text += '\n';
      if ((node.tagName === 'TD' || node.tagName === 'TH') && node.nextElementSibling) text += '\t';
    }
    visit(bubble);
    const turn = Number(msg.getAttribute('data-turn'));
    return {
      text, start, end, spans, fingerprint: fingerprint(text),
      role: msg.classList.contains('user') ? 'user' : 'assistant',
      turn: Number.isSafeInteger(turn) && turn > 0 ? turn : 0
    };
  }

  function capture(range, messagesRoot, currentBubble) {
    if (!range || range.collapsed || !messagesRoot) return null;
    const bubble = owner(range.startContainer);
    if (!bubble || bubble !== owner(range.endContainer) || !messagesRoot.contains(bubble)) return null;
    const body = indexBubble(bubble, currentBubble, range);
    if (!body || body.start == null || body.end == null) return null;
    const { text, role, turn, fingerprint } = body;
    const selected = text.slice(body.start, body.end);
    const quote = selected.trim();
    if (!quote || /[\uD800-\uDFFF]/u.test(quote)) return null;
    const start = body.start + selected.length - selected.trimStart().length;
    const end = start + quote.length;
    // Context slices must not split surrogate pairs at their outer edges.
    const prefix = text.slice(Math.max(0, start - 64), start).replace(/^[\uDC00-\uDFFF]/, '');
    const suffix = text.slice(end, end + 64).replace(/[\uD800-\uDBFF]$/, '');
    return { role, turn, fingerprint, start, end, quote, prefix, suffix };
  }

  function toRange(body, start, end) {
    const first = body.spans.find(s => s.offset <= start && start < s.offset + s.node.length);
    const last = body.spans.find(s => s.offset < end && end <= s.offset + s.node.length);
    if (!first || !last) return null;
    const range = first.node.ownerDocument.createRange();
    range.setStart(first.node, start - first.offset);
    range.setEnd(last.node, end - last.offset);
    return range;
  }

  function locateAll(items, messagesRoot, currentBubble) {
    const result = new Map();
    if (!messagesRoot || !items || !items.length) return result;
    const bodies = [];
    for (const bubble of messagesRoot.querySelectorAll('.message.user > .bubble, .message.assistant > .bubble')) {
      const body = indexBubble(bubble, currentBubble);
      if (body && body.text) bodies.push(body);
    }
    // Turn numbers change after loading older pages. Prefer the original
    // offsets in a matching body, otherwise require unique quote + context.
    for (const item of items) {
      const a = item.anchor;
      if (!a || typeof a.quote !== 'string' || !a.quote) continue;
      const exact = bodies.filter(b => b.role === a.role && b.fingerprint === a.fingerprint &&
        b.text.slice(a.start, a.end) === a.quote);
      if (exact.length > 1) continue;
      let body = exact[0], start = a.start;
      if (!body) {
        const prefix = a.prefix || '', suffix = a.suffix || '';
        if (!prefix && !suffix) continue;
        const needle = prefix + a.quote + suffix;
        for (const candidate of bodies) {
          if (candidate.role !== a.role) continue;
          const pos = candidate.text.indexOf(needle);
          if (pos < 0) continue;
          if (body || candidate.text.indexOf(needle, pos + 1) >= 0) {
            body = null;
            break;
          }
          body = candidate;
          start = pos + prefix.length;
        }
      }
      if (body) {
        const range = toRange(body, start, start + a.quote.length);
        if (range) result.set(item.id, range);
      }
    }
    return result;
  }

  const api = { capture, locateAll };
  if (typeof window !== 'undefined') window.ChatAnchors = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();
