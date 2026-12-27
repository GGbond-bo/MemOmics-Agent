/* 原整篇译文 + 原 PDF 的轻量双栏阅读器（2026-12-27）
 * 不重新调用模型，不解析旧模块缓存，不修改 translations/*.zh.md。
 * 左栏原 PDF，右栏原文 Markdown 译文，仅改变字体与段落排版。
 */
(function (root) {
  'use strict';

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function norm(t) { return String(t || '').replace(/\s+/g, ' ').trim(); }
  function cjkCount(t) { return (String(t || '').match(/[\u3400-\u9fff]/g) || []).length; }

  function isHeaderFooter(text) {
    var t = norm(text);
    return /author manuscript|available in PMC|Dev Cell\.\s*Author manuscript/i.test(t) ||
      /^[A-Za-z ]+et al\.\s*Page\s*\d+$/i.test(t) || /^\d+\s*$/.test(t);
  }

  function isHeading(text, first) {
    var t = norm(text);
    if (first) return true;
    if (/^#{1,6}\s/.test(t)) return true;
    if (/^(摘要|引言|结果|讨论|结论|方法|材料|资源|图形摘要|关键词|作者手稿|作者贡献|利益冲突声明|参考基因组|局限|研究限制|数据与代码可用性|联系方式|资助|致谢|出版商免责声明)$/.test(t)) return true;
    if (/^(SUMMARY|INTRODUCTION|RESULTS|DISCUSSION|STAR★Methods|RESOURCE AVAILABILITY|Lead contact|Materials availability|Data and code availability|References)$/i.test(t)) return true;
    if (/^(Figure|Table)\s+\d+/i.test(t) && t.length < 120) return true;
    return false;
  }

  // 仅按中文句末标点切分，不按英文逗号拆人名或机构名；拼接后文本内容保持原样。
  function splitSentences(text, maxChars) {
    text = norm(text);
    if (!text || text.length <= maxChars) return text ? [text] : [];
    var sentences = [], re = /[^。！？!?；;]+[。！？!?；;]?/g, m;
    while ((m = re.exec(text)) !== null) {
      var s = m[0].trim();
      if (s) sentences.push(s);
    }
    if (!sentences.length) return [text];
    var out = [], cur = '';
    sentences.forEach(function (s) {
      if (cur && cur.length + s.length + 1 > maxChars) { out.push(cur); cur = s; }
      else cur = cur ? cur + ' ' + s : s;
    });
    if (cur) out.push(cur);
    return out;
  }

  function parseMarkdown(md) {
    var nodes = [], firstText = true;
    String(md || '').split(/\n\s*\n/).forEach(function (seg, segIndex) {
      String(seg || '').split('\n').forEach(function (raw) {
        var text = norm(raw);
        if (!text || isHeaderFooter(text)) return;
        if (isHeading(text, firstText)) {
          nodes.push({ kind: 'heading', text: text.replace(/^#{1,6}\s*/, '') });
        } else {
          var cjk = cjkCount(text);
          if (cjk >= 10 && cjk / Math.max(1, text.length) > 0.06) {
            splitSentences(text, 520).forEach(function (piece) {
              nodes.push({ kind: 'paragraph', text: piece });
            });
          } else {
            nodes.push({ kind: 'meta', text: text });
          }
        }
        firstText = false;
      });
    });
    return nodes;
  }

  function ensureStyle(doc) {
    if (doc.getElementById('lit-original-compare-style')) return;
    var s = doc.createElement('style');
    s.id = 'lit-original-compare-style';
    s.textContent = [
      '.lo-root{height:100%;min-height:420px;display:flex;flex-direction:column;background:#f1f4f7;color:#1f2937;font-size:13px;}',
      '.lo-bar{display:flex;align-items:center;gap:8px;padding:6px 10px;border-bottom:1px solid #d8dce3;background:#fff;font-size:11px;flex-wrap:wrap;}',
      '.lo-bar .lo-note{color:#667085;}',
      '.lo-bar button{margin-left:auto;border:1px solid #2d8659;background:#2d8659;color:#fff;border-radius:5px;padding:3px 9px;cursor:pointer;font-size:11px;white-space:nowrap;}',
      '.lo-main{flex:1;display:flex;min-height:0;}',
      '.lo-left,.lo-right{flex:1 1 0;min-width:0;overflow:auto;position:relative;padding:10px 10px 44px;}',
      '.lo-right{background:#fbfcfd;border-left:1px solid #d8dce3;}',
      '.lo-page{margin:0 auto 16px;max-width:100%;}',
      '.lo-page-label{text-align:left;font-size:11px;color:#8a6d3b;margin:0 0 5px;}',
      '.lo-frame{position:relative;background:#fff;box-shadow:0 1px 7px rgba(0,0,0,.15);}',
      '.lo-frame img{display:block;width:100%;height:auto;user-select:none;-webkit-user-drag:none;}',
      '.lo-reader{max-width:920px;margin:0 auto;padding:4px 18px 36px;font-family:"Microsoft YaHei UI","Microsoft YaHei","PingFang SC","Noto Sans CJK SC","Source Han Sans SC",system-ui,-apple-system,"Segoe UI",sans-serif;font-size:14px;line-height:1.86;letter-spacing:.012em;}',
      '.lo-para{margin:0 0 14px;padding:2px 4px;text-align:justify;text-justify:inter-ideograph;overflow-wrap:normal;word-break:normal;}',
      '.lo-heading{margin:21px 0 11px;font-size:16px;font-weight:650;line-height:1.55;color:#17324a;text-align:left;}',
      '.lo-meta{margin:0 0 9px;font-size:12px;line-height:1.68;color:#667085;white-space:pre-wrap;overflow-wrap:anywhere;}',
      '.lo-empty{padding:20px 10px;color:#98a2b3;text-align:center;}'
    ].join('\n');
    doc.head.appendChild(s);
  }

  function render(host, file, markdown, options) {
    options = options || {};
    if (!host) return;
    var doc = host.ownerDocument || document;
    ensureStyle(doc);
    host.innerHTML = '';
    var rootEl = el('div', 'lo-root');
    var bar = el('div', 'lo-bar');
    bar.appendChild(el('span', 'lo-note', '原整篇译文 · 清晰阅读（未重跑模型）'));
    var newBtn = el('button', '', '⇄ 图文对照');
    newBtn.title = '返回原 PDF + 图文翻译 PDF（原图、表格和公式保留）';
    newBtn.onclick = function () {
      if (typeof root.litSetCompareMode === 'function') root.litSetCompareMode('split');
    };
    bar.appendChild(newBtn);
    rootEl.appendChild(bar);
    var main = el('div', 'lo-main');
    var left = el('div', 'lo-left');
    var right = el('div', 'lo-right');
    var pages = Number(options.pageCount || 0);
    if (!pages && root.LitCompare && root.LitCompare._state && root.LitCompare._state.data) {
      pages = (root.LitCompare._state.data.pages || []).length;
    }
    if (!pages && root._litBi && root._litBi.pages) pages = root._litBi.pages;
    // 原 PDF 页数一般由后端 bilingual 提供；如没有，使用 PDF 的第一页占位，右栏照常阅读。
    if (!pages) pages = 1;
    for (var p = 0; p < pages; p++) {
      var wrap = el('div', 'lo-page');
      wrap.appendChild(el('div', 'lo-page-label', '原文 · 第 ' + (p + 1) + ' 页'));
      var frame = el('div', 'lo-frame');
      var img = doc.createElement('img');
      img.loading = 'lazy';
      img.alt = '原文第 ' + (p + 1) + ' 页';
      img.src = '/api/papers/page?path=' + encodeURIComponent(file || '') + '&page=' + p + '&dpi=150';
      frame.appendChild(img);
      wrap.appendChild(frame);
      left.appendChild(wrap);
    }
    var article = el('article', 'lo-reader');
    var nodes = parseMarkdown(markdown);
    nodes.forEach(function (n) {
      article.appendChild(el('div', n.kind === 'heading' ? 'lo-heading' : (n.kind === 'meta' ? 'lo-meta' : 'lo-para'), n.text));
    });
    if (!nodes.length) article.appendChild(el('div', 'lo-empty', '暂无原译文'));
    right.appendChild(article);
    main.appendChild(left);
    main.appendChild(right);
    rootEl.appendChild(main);
    host.appendChild(rootEl);
  }

  root.litRenderOriginalCompare = render;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { render: render, parseMarkdown: parseMarkdown, splitSentences: splitSentences, isHeaderFooter: isHeaderFooter };
  }
})(typeof window !== 'undefined' ? window : globalThis);
