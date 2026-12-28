// Side conversations never share the main composer, socket, history or snapshots.
(() => {
  'use strict';
  const messages = document.getElementById('messages');
  const toggle = document.getElementById('annotations-toggle');
  const panel = document.createElement('aside');
  panel.id = 'chat-notes';
  panel.hidden = true;
  document.querySelector('.app').append(panel);
  const style = document.createElement('style');
  style.textContent = `
    #chat-notes .note-options {display:grid;grid-template-columns:minmax(0,1fr) minmax(92px,34%);gap:8px;margin:12px 0 6px}
    #chat-notes .note-options label {min-width:0;display:grid;gap:3px}
    #chat-notes .note-options select {margin:0;min-width:0;width:100%;text-overflow:ellipsis}
    #chat-notes .note-options .note-wide {grid-column:1/-1}
    #chat-notes .note-lookup {display:flex;align-items:center;gap:7px;cursor:pointer;font-size:13px}
    #chat-notes .note-lookup input {margin:0;width:15px;height:15px;padding:0;accent-color:var(--primary)}
    #chat-notes .note-query {margin:7px 0 2px}
    #chat-notes .note-query[hidden] {display:none}
    #chat-notes .note-used {margin:5px 0 8px}
    #chat-notes .note-papers {margin:8px 0;padding:8px 10px;background:var(--ws-tint);border-radius:8px}
    #chat-notes .note-papers summary {cursor:pointer}
    #chat-notes .note-papers ol {margin:6px 0 0;padding-left:20px}
    #chat-notes .note-papers li+li {margin-top:6px}
    #chat-notes .note-papers a {color:var(--primary);text-decoration:underline}
  `;
  document.head.append(style);
  const pop = document.createElement('button');
  pop.type = 'button';
  pop.id = 'note-ask-selection';
  pop.hidden = true;
  document.body.append(pop);
  const tr = (zh, en) => document.documentElement.lang === 'en' ? en : zh;
  const sid = () => String(currentSid || '');
  const currentSession = () => window._allSessions?.find(s => s.id === sid());
  const projectId = () => currentSession()?.project_id || '';
  // The renderer may keep currentBubble set even after a completed response.
  const streaming = () => typeof currentBubble !== 'undefined' &&
    (typeof _turnPopoverIsStreaming === 'function' ? _turnPopoverIsStreaming(sid()) : typeof agentRunning !== 'undefined' && agentRunning)
    ? currentBubble : null;
  const last = item => item.turns[item.turns.length - 1];
  const create = (type, name, text) => {
    const el = document.createElement(type);
    if (name) el.className = name;
    if (text != null) el.textContent = text;
    return el;
  };
  function button(action, label, cls = '') {
    const el = create('button', cls, label);
    el.type = 'button';
    el.dataset.act = action;
    return el;
  }
  const fresh = id => ({
    sid: id, url: '/api/sessions/' + encodeURIComponent(id) + '/annotations',
    items: [], active: '', draft: null, texts: new Map(), q: '', filter: 'all',
    choices: new Map(), queries: new Map(), catalog: null, catalogRequest: 0,
    loading: false, error: '', busy: false, revision: 0, project: null, backToProject: null
  });
  let view = fresh(''), selection = null, ranges = new Map(), repaintTimer, poll;
  const live = v => view === v && v.sid === sid();
  const active = () => view.items.find(i => i.id === view.active);
  function sync() {
    if (view.sid === sid()) return;
    clearTimeout(poll);
    selection = null;
    pop.hidden = true;
    view = fresh(sid());
    knownProject = projectId();
    ranges.clear();
    paint();
    render();
    if (view.sid) refresh(view);
  }
  async function request(v, suffix = '', method = 'GET', body) {
    const response = await fetch(v.url + suffix, {
      method, cache: 'no-store',
      ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {})
    });
    if (!response.ok) throw new Error(String(response.status));
    return response.json();
  }
  function schedule(v) {
    clearTimeout(poll);
    if (!panel.hidden && v.items.some(i => last(i).status === 'asking')) {
      poll = setTimeout(() => { if (live(v) && !v.busy) refresh(v); }, 2500);
    }
  }
  async function refresh(v) {
    if (!v.sid || v.busy || v.loading) return;
    const token = ++v.revision;
    v.loading = true;
    v.error = '';
    if (!v.items.length && !v.active) render();
    try {
      const data = await request(v);
      if (!live(v) || token !== v.revision) return;
      v.items = data.items.filter(i => i.sid === v.sid);
      if (v.active && v.active !== 'new' && !active()) v.active = '';
    } catch {
      if (live(v) && token === v.revision) v.error = tr('暂时无法读取批注。请检查连接后重试。','Could not load notes. Check your connection and retry.');
    } finally {
      if (live(v) && token === v.revision) {
        v.loading = false;
        render();
        locate();
        schedule(v);
      }
    }
  }
  function setOpen(open) {
    panel.hidden = !open;
    document.querySelector('.app').classList.toggle('notes-open', open);
    toggle.setAttribute('aria-expanded', String(open));
    pop.hidden = true;
    if (!open) {
      clearTimeout(poll);
      if (typeof window._fitInfoPanelWidth === 'function') window._fitInfoPanelWidth();
    }
    paint();
  }
  function show(id = '') {
    sync();
    view.project = view.backToProject = null;
    if (view.active !== id) view.queries.delete(view.active);
    view.active = id;
    if (id) view.catalog = null;
    setOpen(true);
    render();
    if (!id) refresh(view);
    else {
      schedule(view);
      loadCatalog(view, id);
    }
    const focus = panel.querySelector(id === 'new' ? 'textarea' : '[data-act="back"], [data-act="close"]');
    if (focus) focus.focus({ preventScroll: true });
  }
  function close() {
    if (panel.hidden) return;
    view.queries.clear();
    discardEmptySelection();
    view.project = view.backToProject = null;
    setOpen(false);
    panel.replaceChildren();
    toggle.focus({ preventScroll: true });
  }
  function discardEmptySelection() {
    if (view.active !== 'new' || view.texts.get('new')?.trim() || view.busy) return;
    view.draft = null;
    view.choices.delete('new');
    view.queries.delete('new');
    view.active = '';
    ranges.delete('new');
  }
  function paint() {
    if (!window.CSS?.highlights || !window.Highlight) return;
    const normal = new Highlight(), selected = new Highlight();
    for (const [id, r] of ranges) {
      if (messages.contains(r.startContainer)) {
        (!panel.hidden && view.active === id ? selected : normal).add(r);
      }
    }
    CSS.highlights.set('mm-note', normal);
    CSS.highlights.set('mm-note-active', selected);
  }
  function locate() {
    if (!live(view)) return;
    // A duplicate of an older, hidden message could be the only visible
    // match. Never silently attach stored quotes to a partial history.
    if (messages.querySelector('.more-msgs-hint')) {
      ranges.clear();
      paint();
      return;
    }
    const items = view.draft ? [...view.items, {id:'new', anchor:view.draft}] : view.items;
    ranges = items.length ? ChatAnchors.locateAll(items, messages, streaming()) : new Map();
    paint();
  }
  async function jump() {
    const v = view, id = v.active;
    locate();
    if (messages.querySelector('.more-msgs-hint') && typeof loadAllMessages === 'function') {
      if (typeof _turnPopoverIsStreaming === 'function' && _turnPopoverIsStreaming(v.sid)) {
        return notice(tr('请等当前回答结束后再定位早期消息。','Wait for the current answer to finish before loading earlier messages.'));
      }
      const result = await loadAllMessages(v.sid);
      if (!live(v) || v.active !== id) return;
      if (!result?.applied) return notice(tr('未能加载早期消息，请稍后重试。','Earlier messages could not be loaded. Retry later.'));
      locate();
    }
    const r = ranges.get(id);
    if (!r) return notice(tr('找不到唯一匹配的原文，已保留引用。','No unique match. The original quote is preserved.'));
    if (matchMedia('(max-width: 960px)').matches) close();
    const rect = r.getBoundingClientRect();
    const box = messages.getBoundingClientRect();
    if (typeof _autoScroll !== 'undefined') _autoScroll = false;
    messages.scrollTop += rect.top - box.top - box.height / 3;
    if (typeof _refreshGotoBottom === 'function') _refreshGotoBottom();
    if (!window.CSS?.highlights) {
      const sel = getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
    }
    notice('');
  }
  function notice(text) {
    const n = panel.querySelector('[role="status"]');
    if (n) n.textContent = text;
  }
  // A project is a read-only projection. Only session items can be located or edited.
  const members = id => JSON.stringify((window._allSessions || [])
    .filter(s => s.project_id === id).map(s => [s.id, s.title]).sort());
  async function loadProject(previous = {}) {
    const v = view, id = projectId();
    if (!id || !live(v) || panel.hidden || v.active) return;
    const p = v.project = {
      id, members: members(id), items: [], loading: true, error: '',
      q: previous.q || '', filter: previous.filter || 'all', source: previous.source || ''
    };
    render();
    try {
      const data = await request(v, '?scope=project&project_id=' + encodeURIComponent(id));
      if (!live(v) || v.project !== p || projectId() !== id) return;
      if (data.project?.id !== id) throw new Error('stale project');
      p.name = data.project.name;
      p.items = data.items;
      if (!p.items.some(i => i.sid === p.source)) p.source = '';
      return p;
    } catch {
      p.error = tr('无法读取项目批注。请检查会话所属项目或刷新后重试。','Could not read project notes. Check the project or refresh.');
    } finally {
      p.loading = false;
      if (live(v) && v.project === p) {
        if (projectId() !== id) v.project = null;
        render();
      }
    }
  }
  let knownProject = '';
  function sessionsChanged() {
    if (!live(view)) return;
    const id = projectId(), changed = knownProject !== id || (view.project && view.project.id !== id);
    knownProject = id;
    if (view.backToProject && view.backToProject.id !== id) view.backToProject = null;
    if (view.project && view.project.id !== id) view.project = null;
    if (panel.hidden || view.active) return;
    if (view.project && view.project.members !== members(id)) loadProject(view.project);
    else if (changed) render();
  }
  async function openSource(source, key) {
    const v = view, p = v.project;
    const original = p.items.find(i => i.sid === source && i.id === key);
    if (!original || p.loading || !live(v)) return;
    if (source !== v.sid && (v.busy || [...v.texts.values()].some(text => text.trim()))) {
      return notice(tr('请先回到本会话，保存批注草稿或等待处理完成。','Return to this chat to save your draft or wait for the current note to finish.'));
    }
    const checked = await loadProject(p);
    if (!checked || !live(v) || v.project !== checked) return;
    const note = checked.items.find(i => i.sid === source && i.id === key);
    if (!note || note.updated_at !== original.updated_at) {
      return notice(tr('批注或来源会话已变化，请在刷新后的列表中重新选择。','The note or its source changed. Select it again.'));
    }
    if (source !== v.sid) window.switchSession(source);
    if (sid() !== source || view.sid !== source || panel.hidden) return;
    show(key);
    view.backToProject = {id:p.id, source:p.source, q:p.q, filter:p.filter};
    if (view === v) refresh(view);
    render();
  }
  // Indent every line, including embedded Markdown/HTML and control-separated lines.
  function literal(value) {
    return String(value).replace(/\r\n?|\u2028|\u2029/g, '\n')
      .replace(/[\u0000-\u0008\u000b-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g, '')
      .replace(/\b(?:sk-|gh[pousr]_|github_pat_)[a-z0-9_-]{8,}/gi, '[redacted]')
      .replace(/\bBearer\s+\S+/gi, 'Bearer [redacted]')
      .replace(/((?:api[_-]?key|password|access[_-]?token|secret|token)["']?\s*[:=]\s*["']?)[^\s"']+/gi, '$1[redacted]')
      .split('\n').map(line => '    ' + line).join('\n');
  }
  function downloadNotes(items, project) {
    const lines = ['# ' + tr('对话批注','Chat notes')];
    if (project) lines.push(tr('项目','Project'),literal(project.name));
    items.forEach((item,index) => {
      lines.push('## ' + (index+1) + ' · ' + status(item), tr('来源会话','Source chat'),
        literal([item.session_title || currentSession()?.title || item.sid, item.sid, item.updated_at].join(' · ')),
        tr('引用原文','Quote'), literal(item.anchor.quote));
      item.turns.forEach((t,n) => {
        lines.push('### ' + tr('问题 ','Question ') + (n+1),literal(t.question));
        if (t.answer) lines.push(tr('回答','Answer'),literal(t.answer));
      });
    });
    const link = create('a');
    link.href = URL.createObjectURL(new Blob([lines.join('\n\n') + '\n'],{type:'text/markdown;charset=utf-8'}));
    link.download = 'memomics-notes-' + new Date().toISOString().slice(0,10) + '.md';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href),30000);
  }
  async function exportNotes() {
    const v = view, p = v.project, list = p || v;
    if (list.loading || !live(v) || list.busy) return;
    const original = visibleItems(list);
    if (!original.length || !confirm(tr(
      '将当前筛选的 ' + original.length + ' 条批注保存为本地 Markdown 文件？包含来源会话、引用和问答。分享前请检查敏感信息。',
      'Save ' + original.length + ' filtered notes as local Markdown? This includes source chats, quotes and Q&A. Check for sensitive details before sharing.'))) return;
    // A membership change or newly matching note must not silently broaden the export.
    const signature = items => JSON.stringify(items.map(i => [i.sid,i.id,i.updated_at,i.session_title,last(i).status]));
    const before = signature(original);
    let checked;
    if (p) checked = await loadProject(p);
    else {
      await refresh(v);
      checked = v;
    }
    if (!checked || !live(v) || panel.hidden || v.active || (v.project || v) !== checked || checked.error || checked.busy) return;
    const now = visibleItems(checked);
    if (before !== signature(now) || p && p.name !== checked.name) {
      return notice(tr('批注内容或范围有变化，请核对后重新导出。','Notes or scope changed. Review the list before exporting again.'));
    }
    downloadNotes(now,v.project);
  }
  function status(item) {
    if (item.resolved) return tr('已解决','Resolved');
    return {
      saved:tr('已保存','Saved'), asking:tr('回答中…','Answering…'),
      failed:tr('待重试','Retry'), answered:tr('已回答','Answered')
    }[last(item).status];
  }
  function visibleItems(list) {
    const q = list.q.trim().toLocaleLowerCase();
    return list.items.filter(item =>
      (!list.source || list.source === item.sid) &&
      (list.filter === 'all' || (list.filter === 'done') === item.resolved) &&
      [item.session_title, item.anchor.quote, ...item.turns.flatMap(t => [t.question, t.answer])]
        .some(s => s && s.toLocaleLowerCase().includes(q)));
  }
  function renderRows(target, count, download) {
    const list = view.project || view, shown = visibleItems(list);
    count.textContent = tr('共 ' + shown.length + ' 条批注', shown.length + ' notes');
    download.disabled = !shown.length || list.loading || !!list.busy;
    target.replaceChildren();
    if (!shown.length) target.append(create('p','note-muted',tr('没有匹配的批注。','No matching notes.')));
    for (const item of shown) {
      const row = button('open', '', 'note-row');
      row.dataset.id = item.id;
      row.dataset.sid = item.sid;
      const meta = create('span','note-meta');
      meta.append(create('span', 'note-state ' + (item.resolved ? 'done' : last(item).status), status(item)),
        create('time','', new Date(item.updated_at).toLocaleString(tr('zh-CN','en'), {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})));
      row.append(meta);
      if (view.project) row.append(create('span','note-origin', item.session_title));
      row.append(create('strong','',item.turns[0].question), create('span','note-excerpt',item.anchor.quote));
      if (item.turns.length > 1) row.append(create('small','note-muted',item.turns.length + tr(' 轮问答',' turns')));
      target.append(row);
    }
  }
  function renderList(body) {
    const list = view.project || view;
    if (projectId()) {
      const scope = create('div','note-scope');
      for (const [id,label] of [['session',tr('本会话','This chat')],['project',tr('本项目','This project')]]) {
        const b = button('scope', label);
        b.dataset.id = id;
        b.setAttribute('aria-pressed',String((id === 'project') === !!view.project));
        scope.append(b);
      }
      body.append(scope);
    }
    if (view.project) {
      if (!list.items.length && (list.loading || list.error)) return;
      const title = create('div', 'note-meta note-project-title');
      title.append(create('strong','',list.name),button('reload',tr('刷新','Refresh'),'note-link'));
      body.append(title);
      if (!list.items.length) {
        body.append(create('p','note-muted',tr('这个项目还没有批注。选中消息中的文字，即可划线提问。','No project notes yet. Select text in a chat to ask a question.')));
        return;
      }
      const source = create('select','note-source');
      source.setAttribute('aria-label', tr('按来源会话筛选','Filter by source chat'));
      source.add(new Option(tr('全部会话','All chats'), ''));
      for (const [id,label] of new Map(list.items.map(i => [i.sid,i.session_title]))) source.add(new Option(label,id));
      source.value = list.source;
      source.onchange = () => { list.source = source.value; render(); };
      body.append(source);
    } else if (view.draft && view.texts.get('new')) {
      const resume = button('open', tr('继续未保存的提问','Resume unsaved question'),'note-link');
      resume.dataset.id = 'new';
      body.append(resume);
    }
    if (!view.sid || !list.items.length) {
      if (view.loading || view.error) return;
      const empty = create('section', 'note-empty');
      empty.append(create('h3','',tr('把疑问留在原文旁','Ask about a passage')),
        create('p','note-muted',view.sid
          ? tr('在一条已完成的消息里选中文字，点击“划线提问”。批注会保存在本会话中。','Select text in a finished message, then click “Ask about selection”. Notes stay with this chat.')
          : tr('先打开一个会话，再选中消息里的文字。','Open a chat, then select text in a message.')));
      body.append(empty);
      return;
    }
    const search = create('input', 'note-search');
    search.type = 'search';
    search.placeholder = view.project ? tr('搜索会话、原文、问题或回答','Search chats, quotes or Q&A') : tr('搜索原文、问题或回答','Search quotes, questions or answers');
    search.setAttribute('aria-label', search.placeholder);
    search.value = list.q;
    const filters = create('div','note-actions note-filters');
    for (const [id,label] of [['all',tr('全部','All')],['open',tr('未解决','Open')],['done',tr('已解决','Resolved')]]) {
      const b = button('filter', label);
      b.dataset.id = id;
      b.setAttribute('aria-pressed',String(list.filter === id));
      filters.append(b);
    }
    const rows = create('div','note-rows');
    const info = create('div','note-meta note-summary');
    const count = create('span');
    count.setAttribute('aria-live','polite');
    const download = button('export',tr('导出 Markdown','Export Markdown'),'note-link');
    info.append(count,download);
    search.oninput = () => { list.q = search.value; renderRows(rows,count,download); };
    body.append(search,filters,info,rows);
    renderRows(rows,count,download);
  }
  async function loadCatalog(v, id) {
    const token = ++v.catalogRequest;
    v.catalog = null;
    let data;
    try {
      data = await request(v, '?scope=options');
      if (!Array.isArray(data.models)) throw new Error('Invalid catalog');
    } catch { data = {models:[], failed:true}; }
    if (!live(v) || v.catalogRequest !== token || v.active !== id || panel.hidden) return;
    v.catalog = data;
    // Leave the question, selection and any ongoing IME input intact.
    const row = panel.querySelector('.note-options');
    if (row) row.replaceWith(modelRow(active()));
  }
  function effortNames() {
    return {off:tr('模型默认','Default'),low:tr('低','Low'),medium:tr('中','Medium'),
      high:tr('高','High'),max:tr('最高','Max')};
  }
  function choice(item) {
    const saved = view.choices.get(view.active) || (item && last(item).options);
    return {provider_id:saved?.provider_id || '', model:saved?.model || '', effort:saved?.effort || 'off'};
  }
  function modelRow(item) {
    const v = view, key = v.active, selected = choice(item);
    const row = create('div','note-options note-muted');
    const label = create('label','',tr('批注模型','Note model'));
    const model = create('select','note-source note-model');
    const catalog = v.catalog, current = catalog?.current?.id;
    model.add(new Option(tr('跟随主对话','Follow chat') + (current ? ' · ' + current : ''), ''));
    const models = catalog?.models || [];
    models.forEach((m, i) => {
      const text = (m.provider_name || m.provider_id) + ' · ' + (m.name || m.id);
      const opt = new Option(text, String(i));
      opt.title = m.provider_id + ' · ' + m.id;
      model.add(opt);
      if (selected.model === m.id && selected.provider_id === m.provider_id) opt.selected = true;
    });
    if (selected.model && !model.value) {
      // Never downgrade a saved explicit route to the main chat automatically.
      const missing = new Option(selected.provider_id + ' · ' + selected.model, 'saved');
      missing.disabled = true;
      model.add(missing);
      missing.selected = true;
      if (catalog && !catalog.failed) row.append(create('span','note-wide note-warning',
        tr('上次的模型已不在列表中，请重新选择。','The previous model is unavailable. Please choose another.')));
    }
    model.title = model.selectedOptions[0].title || model.selectedOptions[0].text;
    model.onchange = () => {
      const m = models[model.value];
      selected.provider_id = m?.provider_id || '';
      selected.model = m?.id || '';
      v.choices.set(key, selected);
      const next = modelRow(item);
      row.replaceWith(next);
      next.querySelector('.note-model').focus({preventScroll:true});
    };
    label.append(model);
    const strength = create('label','',tr('思考强度','Reasoning'));
    const effort = create('select','note-source note-effort');
    for (const [level, name] of Object.entries(effortNames())) effort.add(new Option(name, level));
    effort.value = selected.effort;
    effort.onchange = () => {selected.effort = effort.value; v.choices.set(key, selected);};
    strength.append(effort);
    row.append(label, strength);
    if (catalog?.failed) row.append(create('span','note-wide',
      tr('无法加载模型列表，可跟随主对话或仅保存。','Model list unavailable. Follow the chat or save only.')));
    row.append(create('span','note-wide',tr('仅对本批注生效。默认不指定强度，其他档位需模型支持。','Only for this note. Default omits the effort setting. Other levels require model support.')));
    return row;
  }
  function lookupRow(body, item) {
    const v = view, key = v.active;
    const enabled = create('input');
    enabled.type = 'checkbox';
    enabled.checked = v.queries.has(key);
    const label = create('label','note-lookup');
    label.append(enabled, tr('本轮查文献 · Europe PMC','Search Europe PMC this turn'));
    const box = create('div','note-query');
    box.hidden = !enabled.checked;
    const query = create('input','note-keywords');
    query.type = 'text';
    query.maxLength = 300;
    query.autocomplete = 'off';
    query.placeholder = tr('手填公开检索词，建议用英文','Enter public search terms in English');
    query.setAttribute('aria-label',tr('文献检索词','Literature query'));
    query.value = v.queries.get(key) || '';
    query.oninput = () => v.queries.set(key,query.value);
    enabled.onchange = () => {
      box.hidden = !enabled.checked;
      if (enabled.checked) { v.queries.set(key,query.value); query.focus(); }
      else { v.queries.delete(key); query.value = ''; }
    };
    box.append(query,create('span','note-muted',tr(
      '仅检索词发送给 Europe PMC，请勿输入隐私信息。检索失败或无结果时，本轮不调用模型。仅保存不保留检索词。',
      'Only these terms go to Europe PMC. Avoid sensitive data. No model call if search fails or finds nothing. Save only omits search terms.')));
    body.append(modelRow(item),label,box);
  }
  function turnInfo(body, turn) {
    const used = turn.used;
    if (used?.model) body.append(create('div','note-used note-muted',
      [used.provider_id, used.model, tr('请求强度','Requested effort') + ' · ' + (effortNames()[used.effort] || effortNames().off)]
        .filter(Boolean).join(' · ')));
    if (!turn.literature_query) return;
    const papers = create('details','note-papers note-muted');
    const list = create('ol');
    for (const paper of turn.sources || []) {
      let url;
      try { url = new URL(paper.url); } catch { continue; }
      if (url.origin !== 'https://europepmc.org' || url.username || url.password || url.protocol !== 'https:') continue;
      const link = create('a','',paper.title);
      link.href = url.href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      const li = create('li');
      li.append(link);
      const journal = [paper.journal, paper.year].filter(Boolean).join(' · ');
      if (journal) li.append(create('div','',journal));
      list.append(li);
    }
    papers.append(create('summary','', 'Europe PMC · ' + list.childElementCount + tr(' 篇',' sources') + ' · ' + turn.literature_query),list);
    body.append(papers);
  }
  function editor(body, follow) {
    const field = create('textarea','note-question');
    field.rows = 3;
    field.maxLength = 2000;
    field.placeholder = follow ? tr('继续追问这段原文…','Ask a follow-up…') : tr('对这段话有什么疑问？','What would you like to clarify?');
    field.setAttribute('aria-label',field.placeholder);
    field.value = view.texts.get(view.active) || '';
    field.disabled = view.busy;
    field.oninput = () => view.texts.set(view.active,field.value);
    const tips = create('div','note-actions note-tips');
    for (const [label, prompt] of [
      [tr('解释含义','Explain'),tr('请用通俗的语言解释这段话，并举一个例子。','Explain this passage in plain language with an example.')],
      [tr('核对证据','Evidence'),tr('这段话有哪些直接证据？哪些推论还需要验证？','What is directly supported, and what needs more evidence?')],
      [tr('检查假设','Assumptions'),tr('这个方法依赖哪些假设？如何检查这些假设是否成立？','Which assumptions does this method rely on, and how can I check them?')]
    ]) {
      const b = button('prompt',label);
      b.onclick = () => {
        field.setRangeText(prompt, field.selectionStart, field.selectionEnd, 'end');
        field.oninput();
        field.focus();
      };
      tips.append(b);
    }
    body.append(field, tips);
  }
  function detail(body, item) {
    const anchor = item ? item.anchor : view.draft;
    const meta = create('div','note-meta');
    meta.append(create('span','',anchor.role === 'user' ? tr('我的提问','My message') : tr('MemOmics 回复','MemOmics response')),
      button('locate',tr('定位原文 ↗','Go to quote ↗'),'note-link'));
    body.append(meta,create('blockquote','',anchor.quote));
    if (item) {
      for (const turn of item.turns) {
        body.append(create('strong','note-user',turn.question));
        if (turn.answer) body.append(create('div','note-answer',turn.answer));
        turnInfo(body,turn);
      }
      if (last(item).status === 'failed') body.append(create('p','note-warning',
        last(item).error || tr('回答失败，问题已保存。检查模型设置后可重试。','Question saved. Check the model settings and retry.')));
    }
    const pending = item && last(item).status === 'asking';
    if (!item?.resolved && !pending && !view.busy) {
      const editable = !item || last(item).status === 'answered';
      if (editable) editor(body, !!item);
      lookupRow(body,item);
      body.append(create('p','note-muted note-privacy',tr('仅保存在本机，不调用模型。询问时选文、问题、本批注最近 3 轮问答及本轮检索结果会发给所选模型。切换会话前请保存草稿。','Save only keeps the question locally. Asking sends the quote, question, up to 3 prior exchanges and any search results to your chosen model. Save drafts before switching chats.')));
      const actions = create('div','note-actions note-submit');
      if (editable) actions.append(button('save',tr('仅保存','Save only')));
      actions.append(button('ask',item && last(item).status === 'failed' ? tr('重试回答','Retry') : tr('询问模型','Ask model'),'note-primary'));
      body.append(actions);
    } else if (pending || view.busy) {
      body.append(create('p','note-muted',pending ? tr('正在回答，可关闭侧栏稍后查看。','Answering. You can close this panel.') : tr('正在处理…','Working…')));
    }
    if (item && !pending && !view.busy) {
      const controls = create('div','note-actions note-controls');
      controls.append(button('resolve',item.resolved ? tr('重新打开','Reopen') : tr('标为已解决','Resolve')), button('delete',tr('删除','Delete'),'note-delete'));
      body.append(controls);
    }
  }
  function render() {
    toggle.querySelector('span').textContent = tr('批注','Notes');
    toggle.title = tr('选中消息中的一段文字，单独提问或保存疑问','Select a passage to ask a question outside the chat');
    const count = toggle.querySelector('b');
    count.hidden = !view.items.length;
    count.textContent = String(view.items.length);
    panel.setAttribute('aria-label',tr('对话批注','Chat notes'));
    if (panel.hidden) { panel.replaceChildren(); return; }
    const previous = document.activeElement;
    const editing = panel.contains(previous) && previous.matches('input:not([type=checkbox]),textarea');
    const pos = editing ? [previous.selectionStart,previous.selectionEnd] : null;
    const scroll = panel.querySelector('.note-body')?.scrollTop || 0;
    const head = create('header','note-head');
    if (view.active) head.append(button('back',view.backToProject ? tr('‹ 本项目','‹ Project') : tr('‹ 全部','‹ All'),'note-link'));
    head.append(create('h2','',view.active === 'new' ? tr('划线提问','Ask about selection') : tr('对话批注','Chat notes')));
    const x = button('close','×','note-x');
    x.setAttribute('aria-label',tr('关闭批注','Close notes'));
    head.append(x);
    const body = create('div','note-body');
    const list = view.project || view;
    const alert = create('div','note-alert',list.error || (list.loading && !list.items.length ? tr('加载中…','Loading…') : ''));
    alert.setAttribute('role','status');
    if (list.error) alert.append(button('reload',tr('刷新','Refresh'),'note-link'));
    if (view.active === 'new' || active()) detail(body,active());
    else if (!view.active) renderList(body);
    panel.replaceChildren(head, alert, body);
    if (editing) {
      const field = body.querySelector(previous.classList.contains('note-keywords') ? '.note-keywords' : previous.tagName);
      if (field) { field.focus({preventScroll:true}); field.setSelectionRange(...pos); }
    }
    const page = view.active || view.project?.id || 'session';
    if (panel.dataset.page === page) body.scrollTop = scroll;
    panel.dataset.page = page;
  }
  async function change(action) {
    const v = view, item = active(), key = v.active;
    if (!live(v) || v.busy || !v.sid) return;
    const isQuestion = action === 'save' || action === 'ask';
    const append = isQuestion && (!item || last(item).status === 'answered');
    const question = (v.texts.get(key) || '').trim();
    const options = choice(item);
    const query = (v.queries.get(key) || '').trim();
    if (action === 'ask' && v.queries.has(key) && !query) {
      notice(tr('请输入公开检索词，或取消本轮查文献。','Enter public search terms or turn off literature search.'));
      panel.querySelector('.note-keywords')?.focus();
      return;
    }
    if (append && (!question || question.length > 2000)) {
      notice(tr('请输入 1 至 2000 个字符的问题。','Enter a question of 1–2000 characters.'));
      panel.querySelector('textarea')?.focus();
      return;
    }
    if (action === 'delete' && !confirm(tr('删除这条批注及其全部问答？此操作无法撤销。','Delete this note and all replies? This cannot be undone.'))) return;
    v.busy = true;
    v.loading = false;
    v.revision++;
    v.error = '';
    const path = item ? '/' + encodeURIComponent(item.id) : '';
    const update = row => {
      if (!live(v)) return;
      v.items = [row, ...v.items.filter(i => i.id !== row.id)];
      if (v.active === key) v.active = row.id;
    };
    render();
    try {
      if (action === 'delete') {
        await request(v,path + '?expected_updated_at=' + encodeURIComponent(item.updated_at),'DELETE');
        v.items = v.items.filter(i => i.id !== key);
        v.texts.delete(key);
        v.choices.delete(key);
        v.queries.delete(key);
        if (v.active === key) v.active = '';
      } else if (action === 'resolve') {
        update((await request(v,path,'PATCH',{resolved:!item.resolved,expected_updated_at:item.updated_at})).item);
        v.queries.delete(key);
      } else {
        let saved = item;
        if (append) {
          const payload = item ? {question,expected_turn:item.turns.length} : {anchor:v.draft,question};
          saved = (await request(v,item ? path + '/questions' : '','POST',{...payload,options})).item;
          update(saved);
          v.texts.delete(key);
          v.choices.delete(key);
          v.queries.delete(key);
          if (live(v) && v.active === saved.id && !v.catalog) loadCatalog(v, saved.id);
          if (!item) v.draft = null;
        }
        if (action === 'ask') {
          if (live(v)) {
            last(saved).status = 'asking';
            render();
            locate();
          }
          v.queries.delete(key);
          const payload = {expected_turn:saved.turns.length, options};
          if (query) payload.literature_query = query;
          const result = await request(v,'/' + encodeURIComponent(saved.id) + '/ask','POST',payload);
          update(result.item);
          v.choices.delete(key);
        }
      }
    } catch {
      if (live(v)) {
        v.error = tr('请求未完成。请刷新批注，核对保存状态后再试。','Request interrupted. Refresh notes to check what was saved before retrying.');
      }
    } finally {
      v.busy = false;
      if (live(v)) {
        render();
        locate();
        schedule(v);
        if (append && !v.error && !panel.hidden) panel.querySelector('.note-user:last-of-type')?.scrollIntoView({block:'nearest'});
      } else if (sid() === v.sid) refresh(view);
    }
  }
  panel.addEventListener('click', e => {
    const b = e.target.closest('[data-act]');
    if (!b) return;
    const act = b.dataset.act;
    if (act === 'close') close();
    if (act === 'back') {
      view.queries.delete(view.active);
      discardEmptySelection();
      view.active = '';
      const prior = view.backToProject;
      view.backToProject = null;
      if (prior && prior.id === projectId()) loadProject(prior);
      else render();
      paint();
    }
    if (act === 'scope') {
      if (b.dataset.id === 'project') loadProject(view.project || {});
      else { view.project = null; render(); refresh(view); }
    }
    if (act === 'reload') view.project ? loadProject(view.project) : refresh(view);
    if (act === 'filter') { (view.project || view).filter = b.dataset.id; render(); }
    if (act === 'open') view.project ? openSource(b.dataset.sid,b.dataset.id) : show(b.dataset.id);
    if (act === 'export') exportNotes();
    if (act === 'locate') jump();
    if (['save','ask','delete','resolve'].includes(act)) change(act);
  });
  toggle.addEventListener('click', () => {
    if (!panel.hidden) return close();
    sync();
    show(view.active === 'new' && view.draft ? 'new' : '');
  });
  function readSelection() {
    sync();
    pop.hidden = true;
    selection = null;
    const sel = getSelection();
    if (!sid() || !sel?.rangeCount || sel.isCollapsed || !messages.contains(sel.anchorNode) || !window.ChatAnchors) return;
    const r = sel.getRangeAt(0);
    if (!messages.contains(r.endContainer) || !messages.contains(r.startContainer)) return;
    const anchor = ChatAnchors.capture(r,messages,streaming());
    if (!anchor) return;
    const rect = r.getClientRects()[0];
    if (!rect) return;
    selection = {sid:sid(),anchor};
    pop.disabled = anchor.quote.length > 4000;
    pop.textContent = pop.disabled ? tr('请选取 4000 字以内','Select up to 4000 characters') : tr('划线提问','Ask about selection');
    pop.hidden = false;
    pop.style.left = Math.max(8, Math.min(innerWidth - pop.offsetWidth - 8,rect.left)) + 'px';
    pop.style.top = Math.max(8,rect.top > 50 ? rect.top - pop.offsetHeight - 7 : rect.bottom + 7) + 'px';
  }
  function compose() {
    if (!selection || selection.sid !== sid() || pop.disabled) return;
    sync();
    if (view.busy) { setOpen(true); render(); notice(tr('请等当前批注处理完成。','Wait for the current note to finish.')); return; }
    if (view.texts.get('new') && !confirm(tr('放弃未保存的问题，改为提问新选文？','Discard your unsaved question and use the new passage?'))) return;
    view.draft = selection.anchor;
    view.texts.delete('new');
    view.choices.delete('new');
    view.queries.delete('new');
    view.error = '';
    getSelection().removeAllRanges();
    locate();
    show('new');
  }
  pop.addEventListener('mousedown', e => e.preventDefault());
  pop.addEventListener('click', compose);
  messages.addEventListener('pointerup', () => requestAnimationFrame(readSelection));
  messages.addEventListener('scroll', () => { pop.hidden = true; }, {passive:true});
  messages.addEventListener('click', e => {
    if (!getSelection().isCollapsed || !e.target.closest('.bubble') || e.target.closest('a,button,input,textarea,summary,[onclick]')) return;
    for (const [id,r] of ranges) {
      if (Array.from(r.getClientRects()).some(box => e.clientX >= box.left && e.clientX <= box.right && e.clientY >= box.top && e.clientY <= box.bottom)) {
        show(id);
        break;
      }
    }
  });
  document.addEventListener('pointerdown', e => { if (e.target !== pop) pop.hidden = true; });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !pop.hidden) { pop.hidden = true; return; }
    if (e.key === 'Escape' && !panel.hidden && panel.contains(e.target)) close();
    if (e.altKey && e.shiftKey && e.code === 'KeyQ') { readSelection(); if (!pop.hidden) { e.preventDefault(); compose(); } }
  });
  new MutationObserver(() => {
    sync();
    pop.hidden = true;
    if (!view.items.length && !view.draft) return;
    clearTimeout(repaintTimer);
    repaintTimer = setTimeout(locate,100);
  }).observe(messages,{childList:true});
  new MutationObserver(render).observe(document.documentElement,{attributes:true,attributeFilter:['lang']});
  const sessionList = document.getElementById('session-list');
  if (sessionList) new MutationObserver(sessionsChanged).observe(sessionList,{childList:true});
  window.ChatNotes = {sync,close,sessionsChanged};
  sync();
  render();
})();
