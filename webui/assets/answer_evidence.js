// Evidence is loaded on demand from the rendered answer and the session ledger.
// No inference from turn numbers or co-location of files in a results directory.
(() => {
  'use strict';
  const tr = (zh, en) => document.documentElement.lang === 'en' ? en : zh;
  const app = document.querySelector('.app');
  const messages = document.getElementById('messages');
  const results = document.getElementById('results-evidence-toggle');
  // The legacy overlay is nested in #info-panel, hidden while sidebars are open.
  document.body.append(document.getElementById('cite-overlay'));
  const make = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  function button(action, label, handler, cls) {
    const btn = make('button',cls,label);
    btn.type = 'button';
    btn.dataset.evidence = action;
    btn.onclick = handler;
    return btn;
  }
  const panel = make('aside');
  panel.id = 'answer-evidence';
  panel.hidden = true;
  panel.setAttribute('aria-labelledby','ev-title');
  app.append(panel);
  let active = null;
  const current = v => active === v && v.sid === currentSid;
  const text = value => String(value || '').replace(/\s+/g,' ').trim();
  function extract(bubble) {
    const body = bubble.cloneNode(true);
    body.querySelectorAll('.proc-block,.proc-fold,.msg-meta,.copy-btn,.msg-process,.progress-timeline,pre,button,script,style').forEach(el => el.remove());
    for (const code of body.querySelectorAll('code')) {
      const id = text(code.textContent);
      code.replaceWith(/^c-\d{4,}$/i.test(id) ? ' ' + id + ' ' : ' ');
    }
    const refs = new Map();
    let truncated = false;
    for (const tag of body.querySelectorAll('.cite[data-cite]')) {
      const raw = tag.getAttribute('data-cite');
      if (!raw || refs.has(raw)) continue;
      if (refs.size >= 40 || raw.length > 360) { truncated = true; continue; }
      const prefix = document.createRange();
      prefix.selectNodeContents(tag.closest('p,li,td,blockquote') || body);
      prefix.setEndBefore(tag);
      const nearby = prefix.toString().trim().split(/[\n。！？]/).filter(s => s.trim()).pop();
      refs.set(raw,text(nearby).slice(-100));
    }
    body.querySelectorAll('.cite').forEach(el => el.remove());
    return {refs, truncated, content:text(body.textContent)};
  }
  function association(content,c) {
    if (!content) return '';
    const statement = text(c.statement);
    if (/^c-\d{4,}$/i.test(c.id) && new RegExp('(?:^|[^\\w-])' + c.id + '(?![\\w-])','i').test(content)) {
      return tr('编号匹配','ID match');
    }
    if (statement.length >= 10 && content.includes(statement)) return tr('文字匹配，需核对','Text match, check manually');
    return '';
  }
  const pairList = obj => Object.entries(obj || {}).map(([k,v]) => k + ' ' + v).join(' · ');
  function record(v,c,match) {
    const card = make('article');
    const info = make('dl','ev-detail');
    function pair(key,value) {
      if (value) info.append(make('dt','',key),make('dd','',value));
    }
    if (c.id) {
      const statuses = {
        draft:tr('草稿','Draft'), confirmed:tr('登记为已确认','Marked confirmed'),
        refuted:tr('已否定','Refuted'), needs_more_evidence:tr('待补证据','More evidence needed'),
        superseded:tr('已被替代','Superseded')
      };
      const header = [c.id, c.level, statuses[c.status], match].filter(Boolean).join(' · ');
      card.append(make('p','ev-kicker',header),make('strong','',c.statement));
    } else {
      card.append(make('strong','',tr('分析清单','Analysis manifest')));
      pair(tr('清单版本','Version'),c.version);
      pair('Git',[c.git?.commit?.slice(0,12), c.git?.dirty === true ? tr('有未提交修改','Uncommitted changes') :
        c.git?.dirty === false ? tr('无未提交修改','Clean tree') : ''].filter(Boolean).join(' · '));
      pair(tr('软件包','Packages'),pairList(c.packages));
    }
    pair(tr('方法','Method'),c.method);
    pair(tr('样本单位','Sample unit'),c.sample_unit);
    pair(tr('参数','Parameters'),pairList(c.params));
    if (info.childElementCount) card.append(info);
    const kinds = {table:tr('表格','Table'),figure:tr('图形','Figure'),script:tr('脚本','Script'),other:tr('数据','Data')};
    for (const f of c.files || []) {
      const line = make('div','ev-file');
      line.append(make('span','',kinds[f.kind]));
      if (f.exists && f.path) {
        const open = button('file',f.rel,() => {
          if (!current(v)) return;
          switchView('results');
          openFileViewer(f.path,f.rel.split('/').pop(),'results');
        });
        open.title = tr('在分析结果中预览','Preview in Results');
        line.append(open);
      } else {
        line.append(make('span','ev-caption',f.rel + (f.exists ? '' : tr(' · 未找到',' · Missing'))));
      }
      card.append(line);
    }
    return card;
  }
  function citation(v,it) {
    const card = make('article');
    const states = {resolved:tr('找到摘录','Excerpt found'), missing:tr('未找到原文','Source unavailable'),
      external:tr('外部链接，未核实','External, not verified'),note:tr('作者备注','Author note')};
    const unsure = it.approx || it.alternatives?.length;
    card.append(make('p',unsure || it.status === 'missing' ? 'ev-warning' : 'ev-kicker',
      unsure ? tr('近似匹配或存在多个候选，请核对','Approximate or ambiguous match') : states[it.status]));
    const context = v.answer.refs.get(it.raw);
    if (context) card.append(make('p','ev-caption',context));
    const open = button('citation',it.raw,() => {
      if (!current(v)) return;
      closeCitation();
      renderCitation(it,it.raw,'');
      document.getElementById('cite-overlay').classList.add('visible');
    });
    open.title = tr('打开引用详情','Inspect citation');
    card.append(open);
    if (it.rel) card.append(make('p','ev-caption',it.rel + (it.hit_line ? ' · L' + it.hit_line : '')));
    return card;
  }

  // Review only visible metadata. Do not treat missing fields as failed analyses,
  // or copy untrusted prose, paths and sample identifiers into the main composer.
  function review(v,claims,refs) {
    const gaps = [];
    function flag(list,zh,en) {
      if (!list.length) return;
      const ids = list.map(c => c.id).filter(id => /^c-\d{4,}$/i.test(id));
      const suffix = ids.length ? ' · ' + ids.slice(0,4).join(', ') + (ids.length > 4 ? ' …' : '') : '';
      gaps.push(tr(zh,en) + ' × ' + list.length + suffix);
    }
    flag(claims.filter(c => !c.sample_unit),'未记录样本或观测单位','Unit of observation not recorded');
    flag(claims.filter(c => !c.method),'未记录分析方法','Method not recorded');
    flag(claims.filter(c => !c.files?.some(f => f.kind === 'script')),'未关联脚本','No script linked');
    flag(claims.filter(c => c.files?.some(f => !f.exists)),'登记的文件未找到','Listed file unavailable');
    flag(claims.filter(c => c.files?.some(f => f.kind === 'figure') && !c.files?.some(f => f.kind === 'table' && f.exists)),
      '有图，未见可用源表','Figure without an available source table');
    flag(claims.filter(c => !c.files?.length),'未见关联文件','No files listed');
    flag(refs.filter(c => c.status === 'missing'),'引用原文未找到','Unresolved reference');
    flag(refs.filter(c => c.approx || c.alternatives?.length),'引用存在多个候选或近似匹配','Ambiguous citation');
    flag(refs.filter(c => c.status === 'external'),'外部引用尚未核实','Unverified external reference');
    if (!gaps.length) return null;
    const details = make('details','ev-review');
    const summary = make('summary','',tr('自动复核 · ' + gaps.length + ' 类待核对项','Review · ' + gaps.length + ' checks'));
    const list = make('ul');
    for (const msg of gaps) list.append(make('li','',msg));
    const note = make('p','ev-caption',tr('只检查当前可见记录。缺项可能来自过滤或未登记。','Only visible metadata is checked. Some fields may be filtered or unrecorded.'));
    const add = button('draft',tr('加入复核草稿','Add to draft'),() => {
      if (!current(v)) return;
      const input = document.getElementById('input');
      const prompt = [
        tr('请只读核对本会话以下待确认项，列出每项的来源与限制。','Review these items in this chat without changing files. List sources and limitations.'),
        ...gaps.map(g => '- ' + g),
        tr('请把图中的组别、单位、点数和汇总值逐项与制图源表核对。区分未记录和未执行，无法确认的内容请保留为未知。先不要重跑或改写文件。',
          'Cross-check groups, units, point counts and summaries against the plotting table. Distinguish missing records from missing work. Leave uncertain items unknown. Do not rerun or edit files.')
      ].join('\n');
      if (!input.value.includes(prompt)) {
        input.value += (input.value ? '\n\n' : '') + prompt;
        input.dispatchEvent(new Event('input',{bubbles:true}));
      }
      if (matchMedia('(max-width:960px)').matches) close();
      input.focus();
      input.setSelectionRange(input.value.length,input.value.length);
      input.scrollTop = input.scrollHeight;
      add.textContent = tr('已加入，尚未发送','Added, not sent');
    });
    details.append(summary,list,note,add);
    return details;
  }
  function render(v) {
    if (!current(v)) return;
    const header = make('header','note-head');
    const title = make('h2','',tr('证据与来源','Evidence and sources'));
    title.id = 'ev-title';
    const exit = button('close','×',() => close(true),'note-x');
    exit.setAttribute('aria-label',tr('关闭证据','Close evidence'));
    header.append(title,exit);
    const body = make('div','ev-body');
    body.setAttribute('aria-live','polite');
    panel.replaceChildren(header);
    if (v.answer) {
      const tabs = make('div','ev-tabs');
      for (const [key,label] of [['answer',tr('本条回答','This answer')],['session',tr('会话记录','Session records')]]) {
        const tab = button(key,label,() => {
          v.tab = key;
          render(v);
          panel.querySelector('[aria-pressed=true]')?.focus({preventScroll:true});
        });
        tab.setAttribute('aria-pressed',String(v.tab === key));
        tabs.append(tab);
      }
      panel.append(tabs);
    }
    panel.append(body);
    const hint = (msg,warning) => body.append(make('p',warning ? 'ev-warning' : 'ev-caption',msg));
    const section = label => body.append(make('h3','',label));
    const answer = v.tab === 'answer';
    const citations = answer && v.answer.refs.size > 0;
    if (citations) {
      section(tr('正文引用','Citations') + ' · ' + v.answer.refs.size);
      if (v.answer.truncated) hint(tr('最多核对 40 条，超长引用已略过。','Up to 40 references. Oversized items omitted.'),true);
      if (!v.cites) hint(tr('正在查找原文…','Looking up sources…'));
      else if (v.cites.error) hint(tr('暂时无法解析引用。','Could not resolve references.'),true);
      else {
        for (const ref of v.cites.items) body.append(citation(v,ref));
        if (v.cites.items.length < v.answer.refs.size) hint(tr('部分标签重复或无法解析。','Some tags are duplicates or unrecognized.'));
      }
    }
    if (!v.data) hint(tr('正在读取本会话的记录…','Reading session records…'));
    else if (v.data.error) hint(tr('无法读取记录，请检查会话和连接。','Could not load records. Check the session and connection.'),true);
    else {
      for (const warning of v.data.warnings || []) hint(tr(warning,'Some records were skipped or may be out of date.'),true);
      if (v.data.truncated) hint(tr('仅显示部分记录或文件。','Some records or files have been omitted.'),true);
      const records = [], visible = [];
      for (const claim of v.data.claims) {
        const match = answer ? association(v.answer.content,claim) : '';
        if (!answer || match) {
          visible.push(claim);
          records.push(record(v,claim,match));
        }
      }
      if (!citations || v.cites) {
        const checks = review(v,visible,citations ? v.cites.items || [] : []);
        if (checks) body.prepend(checks);
      }
      if (records.length) {
        section(tr('登记结论','Recorded claims') + ' · ' + records.length);
        hint(tr('台账可能自动收集文件。请核对原表及统计设计，判断它们能否支持结论。','Ledger files may be collected automatically. Check the source data and design before drawing conclusions.'));
        body.append(...records);
      } else if (answer) {
        hint(tr('没有匹配到登记结论。可在“会话记录”中核对其他分析。','No matching recorded claim. Check Session records for other analyses.'));
      }
      if (!answer) {
        if (v.data.manifest) {
          section(tr('会话级记录','Session details'));
          hint(tr('以下信息适用于本会话，未逐条关联到回答。','Session-wide details are not linked to individual answers.'));
          body.append(record(v,v.data.manifest));
        } else hint(tr('本会话暂未找到分析清单。','No analysis manifest for this session.'));
        if (!records.length) hint(tr('当前没有可显示的登记结论。','No recorded claims to display.'));
      }
    }
    if (v.data?.error || (citations && v.cites?.error)) {
      body.append(button('retry',tr('重试','Retry'),() => show(v.trigger,v.bubble,v.tab)));
    }
  }
  async function load(v,key,url,options) {
    try {
      const res = await fetch(url,{cache:'no-store',signal:v.controller.signal,...options});
      if (!res.ok) throw new Error(String(res.status));
      const data = await res.json();
      if (!Array.isArray(key === 'data' ? data.claims : data.items)) throw new Error('Bad response');
      v[key] = data;
    } catch {
      v[key] = {error:true};
    }
    if (!current(v) || (key === 'cites' && v.tab !== 'answer')) return;
    const focused = panel.contains(document.activeElement) && document.activeElement.dataset.evidence;
    const top = panel.querySelector('.ev-body').scrollTop;
    render(v);
    panel.querySelector('.ev-body').scrollTop = top;
    if (focused) panel.querySelector('[data-evidence="' + focused + '"]')?.focus({preventScroll:true});
  }
  function show(trigger,bubble,tab) {
    if (!currentSid || !trigger.isConnected || (bubble && !messages.contains(bubble))) return;
    window.ChatNotes?.close();
    close();
    const v = active = {sid:currentSid,trigger,bubble,tab,controller:new AbortController(),
      answer:bubble ? extract(bubble) : null};
    trigger.setAttribute('aria-expanded','true');
    panel.hidden = false;
    app.classList.add('evidence-open');
    render(v);
    panel.querySelector('[data-evidence=close]').focus({preventScroll:true});
    load(v,'data','/api/sessions/' + encodeURIComponent(v.sid) + '/result-evidence');
    if (v.answer?.refs.size) {
      const raw = Array.from(v.answer.refs.keys()).join('\n');
      load(v,'cites','/api/citations/resolve',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({session_id:v.sid,text:raw})});
    }
  }
  function close(returnFocus = false) {
    if (!active) return;
    const {controller,trigger} = active;
    active = null;
    controller.abort();
    panel.hidden = true;
    panel.replaceChildren();
    app.classList.remove('evidence-open');
    trigger.setAttribute('aria-expanded','false');
    if (returnFocus) trigger.focus({preventScroll:true});
    window._fitInfoPanelWidth?.();
  }
  function refresh() {
    if (active && (!current(active) || !active.trigger.isConnected)) close();
    results.textContent = tr('查看会话证据','Session evidence');
    results.disabled = !currentSid;
    const busy = _turnPopoverIsStreaming(currentSid) ? currentBubble : null;
    for (const msg of messages.querySelectorAll('.message.assistant:not(.thinking)')) {
      const bubble = msg.querySelector(':scope > .bubble');
      const role = msg.querySelector(':scope > .role');
      if (!bubble || !role || !bubble.querySelector('.copy-btn')) continue;
      let btn = role.querySelector('.answer-evidence-toggle');
      if (!btn) {
        btn = make('button','answer-evidence-toggle');
        btn.type = 'button';
        btn.setAttribute('aria-controls',panel.id);
        role.append(btn);
      }
      btn.hidden = bubble === busy || !currentSid;
      btn.textContent = tr('查看依据','Evidence');
      btn.title = tr('核对这条回答的引用和登记结论','Check citations and recorded claims for this answer');
      btn.setAttribute('aria-expanded',String(active?.trigger === btn));
    }
  }
  results.onclick = () => show(results,null,'session');
  messages.addEventListener('click',e => {
    const trigger = e.target.closest('.message.assistant > .role > .answer-evidence-toggle');
    if (!trigger) return;
    const bubble = trigger.closest('.message').querySelector(':scope > .bubble');
    if (!bubble || (bubble === currentBubble && _turnPopoverIsStreaming(currentSid))) return;
    if (trigger === active?.trigger) close(true);
    else show(trigger,bubble,'answer');
  });
  document.addEventListener('keydown',e => {
    if (e.key === 'Escape' && active && panel.contains(e.target)
        && !document.querySelector('#cite-overlay.visible,dialog[open]')) close(true);
  },true);
  new MutationObserver(refresh).observe(messages,{childList:true});
  new MutationObserver(() => { if (app.classList.contains('notes-open')) close(); })
    .observe(app,{attributeFilter:['class']});
  new MutationObserver(() => { refresh(); if (active) render(active); })
    .observe(document.documentElement,{attributeFilter:['lang']});
  window.AnswerEvidence = {close,refresh,reset() {
    close();
    closeCitation();
    if (_rvState.path && _rvState.host === 'results') closeFileViewer();
    refresh();
  }};
  refresh();
})();
