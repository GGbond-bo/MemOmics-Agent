/* 文献视图增强（2026-12-26）：
 * - 点击「🔬 文献」直接展示全部文献并加宽面板（切走时还原原宽度），内嵌「全部文献 / 在线检索」子页签；
 * - 左侧项目目录树：新建项目/子目录、重命名、删除（绝不删文献）、按目录筛选、拖拽文献进目录；
 * - 文献表格：多选批量移动、项目列下拉即改、HTML5 拖拽移动（拖动已勾选行会带上全部勾选行）；
 * - 中文名自动翻译：打开即自动在后台批量补译，原地刷新中文名列（不闪动滚动/勾选/输入框），结果落盘复用。
 */
(function (root) {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function toast(msg) {
    if (typeof root.litToast === 'function') root.litToast(msg);
  }

  function escApi() { return root.escapeHtml || esc; }

  // 全局状态（挂在 window 上供 index.html 的 litRenderRows 读取）
  if (!root._litProjects) root._litProjects = [];
  if (!root._litAssignments) root._litAssignments = {};
  if (!root._litProjectFilter) root._litProjectFilter = 'all';
  if (!root._litSelectedFiles) root._litSelectedFiles = {};
  if (!root._litTitleZh) root._litTitleZh = {};

  var _wideState = { active: false, prevWidth: '', preset: 'wide' };
  var _fullPanelState = { active: false, prevChatDisplay: '' };
  var _zhPollTimer = null;
  var _zhPollTicks = 0;
  var _zhAutoTried = false;
  var _dragFiles = [];
  var _projForm = null;
  var _projFormBusy = false;
  var _zhErrStreak = 0;

  // ── 面板宽度管理 ─────────────────────────────────────────────────
  function computeWideWidth() {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    var vw = (typeof window !== 'undefined' && window.innerWidth) || 1600;
    var sb = doc && doc.querySelector ? doc.querySelector('.sidebar') : null;
    var sbW = sb ? (sb.offsetWidth || 300) : 0;
    // 与 App 自带 #info-panel-resizer 同一安全底线：中间聊天区至少保留 380px，避免顶栏挤压外溢
    var maxAllowed = vw - sbW - 380 - 10;
    var w = Math.min(Math.round(vw * 0.72), 1500, maxAllowed);
    return Math.max(720, w);
  }

  function litSetPanelWide(wide) {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    var panel = doc && doc.getElementById('info-panel');
    if (wide) {
      if (panel && !_wideState.active) {
        _wideState.prevWidth = panel.style.width || '';
      }
      if (typeof root.setPanelMini === 'function') root.setPanelMini(false);
      if (panel) panel.style.width = computeWideWidth() + 'px';
      _wideState.active = true;
      _zhAutoTried = false;
      updateWideButton(true);
      return;
    }
    if (_fullPanelState.active) {
      _restoreFullPanelInternal();
    }
    if (_wideState.active && panel) {
      panel.style.width = _wideState.prevWidth || '';
    }
    _wideState.active = false;
    updateWideButton(false);
    litStopTitleZhPoll();
  }

  function _restoreFullPanelInternal() {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    if (!doc) return;
    var chat = doc.querySelector ? doc.querySelector('.chat-area') : null;
    if (chat) chat.style.display = _fullPanelState.prevChatDisplay || '';
    _fullPanelState.active = false;
    var btn = doc.getElementById('lit-btn-fullpanel');
    if (btn) btn.textContent = '🗖 铺满';
  }

  function litToggleFullPanel() {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    if (!doc) return;
    var panel = doc.getElementById('info-panel');
    var chat = doc.querySelector ? doc.querySelector('.chat-area') : null;
    if (!panel || !chat) return;
    if (_fullPanelState.active) {
      _restoreFullPanelInternal();
      litSetPanelWide(true); // 回到正常加宽视图
      return;
    }
    if (typeof root.setPanelMini === 'function') root.setPanelMini(false);
    if (!_wideState.active) _wideState.prevWidth = panel.style.width || '';
    _fullPanelState.prevChatDisplay = chat.style.display || '';
    chat.style.display = 'none';
    _fullPanelState.active = true;
    _wideState.active = true;
    var sb = doc.querySelector ? doc.querySelector('.sidebar') : null;
    var sbW = sb ? (sb.offsetWidth || 0) : 0;
    var vw = (typeof window !== 'undefined' && window.innerWidth) || 1600;
    panel.style.width = Math.max(800, vw - sbW - 20) + 'px';
    var btn = doc.getElementById('lit-btn-fullpanel');
    if (btn) btn.textContent = '🗗 还原聊天';
    updateWideButton(true);
  }

  function updateWideButton(isWide) {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    var btn = doc && doc.getElementById('lit-btn-wide');
    if (btn) btn.textContent = isWide ? '⤢ 还原栏宽' : '⤢ 加宽面板';
  }

  function litTogglePanelWidth() {
    litSetPanelWide(!_wideState.active);
  }

  // ── 文献视图内子页签（全部文献 / 在线检索） ─────────────────────────
  function litSyncSubTabUi(which) {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    if (!doc) return;
    var papersBtn = doc.getElementById('lit-subtab-papers');
    var onlineBtn = doc.getElementById('lit-subtab-online');
    var onlineBar = doc.getElementById('lit-online-bar');
    var lib = doc.getElementById('lit-library');
    var box = doc.getElementById('science-results');
    var isOnline = which === 'online';
    if (papersBtn) {
      papersBtn.style.background = isOnline ? 'var(--border)' : 'var(--primary)';
      papersBtn.style.color = isOnline ? 'var(--text)' : '#fff';
    }
    if (onlineBtn) {
      onlineBtn.style.background = isOnline ? 'var(--primary)' : 'var(--border)';
      onlineBtn.style.color = isOnline ? '#fff' : 'var(--text)';
    }
    if (onlineBar) onlineBar.style.display = isOnline ? 'flex' : 'none';
    if (lib) lib.style.display = isOnline ? 'none' : 'flex';
    if (box) {
      box.style.display = isOnline ? '' : 'none';
      if (isOnline && !box.innerHTML.trim()) {
        box.innerHTML = '<div style="color:var(--text-light);padding:10px 0;">📌 输入上方关键词检索 arXiv / OpenAlex；点击「📚 全部文献」返回文献列表。</div>';
      }
    }
  }

  function litShowSubTab(which, skipLoad) {
    litSyncSubTabUi(which === 'online' ? 'online' : 'papers');
    if (which !== 'online' && !skipLoad && typeof root.loadLiteratureLibrary === 'function') {
      return root.loadLiteratureLibrary();
    }
    return null;
  }

  // ── 项目目录数据与树渲染 ───────────────────────────────────────────
  async function litLoadProjects() {
    var r = await fetch('/api/literature/projects');
    var d = await r.json();
    if (d && d.ok) {
      root._litProjects = d.projects || [];
      root._litAssignments = d.assignments || {};
      // 如果当前筛选的项目已被删除，自动回到全部文献
      var pf = root._litProjectFilter || 'all';
      if (pf !== 'all' && pf !== '__none__' && !root._litProjects.some(function (p) { return p.id === pf; })) {
        root._litProjectFilter = 'all';
      }
    }
    return d;
  }

  function sortedProjectsTree() {
    var projs = root._litProjects || [];
    var byId = {};
    projs.forEach(function (p) { byId[p.id] = p; });
    var children = { '': [] };
    projs.forEach(function (p) {
      var par = (p.parent_id && byId[p.parent_id] && p.parent_id !== p.id) ? p.parent_id : '';
      if (!children[par]) children[par] = [];
      children[par].push(p);
    });
    var out = [];
    var visited = {};
    function walk(pid, depth) {
      if (visited[pid] || !byId[pid]) return;
      visited[pid] = true;
      out.push({ p: byId[pid], depth: depth });
      (children[pid] || []).forEach(function (ch) { walk(ch.id, depth + 1); });
    }
    (children[''] || []).forEach(function (p) { walk(p.id, 0); });
    // 兜底把因数据环没遍历到的节点也列出来
    projs.forEach(function (p) { if (!visited[p.id]) out.push({ p: p, depth: 0 }); });
    return out;
  }

  function litProjectOptionsHtml(curPid) {
    var ordered = sortedProjectsTree().map(function (x) { return x.p; });
    var html = '<option value=""' + (!curPid ? ' selected' : '') + '>未归档</option>';
    ordered.forEach(function (p) {
      html += '<option value="' + esc(p.id) + '"' + (p.id === curPid ? ' selected' : '') + '>'
        + (p.depth ? new Array(p.depth + 1).join('　') + '└ ' : '') + esc(p.name) + '</option>';
    });
    return html;
  }

  function litProjectSelectHtml(curPid, file) {
    return '<select data-file="' + esc(file) + '" onchange="litMovePaperToProject(this.value, this.getAttribute(\'data-file\'))" '
      + 'style="font-size:11px;padding:2px 3px;border-radius:4px;border:1px solid var(--border);background:var(--bg);color:var(--text);max-width:100%;width:100%;">'
      + litProjectOptionsHtml(curPid || '') + '</select>';
  }

  function litRenderProjectTree() {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    var box = doc && doc.getElementById('lit-proj-tree');
    if (!box) return;
    var items = root._litAllItems || [];
    var assigns = root._litAssignments || {};
    var pf = root._litProjectFilter || 'all';

    // 计数直接按实时 _litAssignments + _litAllItems 现算（杜绝移动后徽标仍是旧值）
    var directMap = {};
    items.forEach(function (e) {
      var pid = assigns[e.file];
      if (pid) directMap[pid] = (directMap[pid] || 0) + 1;
    });
    var kidsMap = {};
    (root._litProjects || []).forEach(function (p) {
      var par = p.parent_id || '';
      if (!kidsMap[par]) kidsMap[par] = [];
      kidsMap[par].push(p.id);
    });
    var totalMap = {}, computing = {};
    function totalOf(pid) {
      if (totalMap[pid] !== undefined) return totalMap[pid];
      if (computing[pid]) return 0;
      computing[pid] = true;
      var s = directMap[pid] || 0;
      (kidsMap[pid] || []).forEach(function (c) { s += totalOf(c); });
      computing[pid] = false;
      totalMap[pid] = s;
      return s;
    }
    (root._litProjects || []).forEach(function (p) { totalOf(p.id); });
    var unassignedCount = items.filter(function (e) { return !assigns[e.file]; }).length;

    function nodeHtml(key, label, count, depth, isVirtual, proj) {
      var active = pf === key;
      var bg = active ? 'rgba(37,99,235,0.16)' : 'transparent';
      var dropAttr = isVirtual && key === 'all'
        ? ''
        : ' ondragover="litProjDragOver(event)" ondragleave="litProjDragLeave(event)" ondrop="litProjDrop(event, \'' + (isVirtual ? '' : key) + '\')"';
      var iconBtns = '';
      if (!isVirtual && proj) {
        iconBtns = '<span style="white-space:nowrap;margin-left:2px;">'
          + '<button title="在此目录下新建子目录" onclick="event.stopPropagation();litCreateProject(\'' + esc(key) + '\')" style="font-size:10px;padding:0 3px;border:none;background:transparent;color:var(--text-light);cursor:pointer;">＋</button>'
          + '<button title="重命名目录" onclick="event.stopPropagation();litRenameProject(\'' + esc(key) + '\')" style="font-size:10px;padding:0 2px;border:none;background:transparent;color:var(--text-light);cursor:pointer;">✎</button>'
          + '<button title="删除目录（文献不删除，上移到父目录或未归档）" onclick="event.stopPropagation();litDeleteProject(\'' + esc(key) + '\')" style="font-size:10px;padding:0 2px;border:none;background:transparent;color:var(--text-light);cursor:pointer;">✕</button>'
          + '</span>';
      }
      return '<div data-proj-key="' + esc(key) + '" data-base-bg="' + bg + '"' + dropAttr
        + ' style="display:flex;align-items:center;padding:4px 4px;padding-left:' + (4 + depth * 13) + 'px;border-radius:5px;margin-bottom:1px;background:' + bg + ';font-size:12px;line-height:1.4;">'
        + '<span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer;" title="' + esc(label) + '" onclick="litSelectProjectFilter(\'' + esc(key) + '\')">'
        + (isVirtual ? '' : '📁 ') + esc(label) + '</span>'
        + '<span style="font-size:10px;color:var(--text-light);margin:0 3px;" title="' + (String(count).indexOf('/') >= 0 ? '直属篇数/含子目录总篇数' : '目录内篇数') + '">' + count + '</span>'
        + iconBtns + '</div>';
    }

    var html = '<div style="display:flex;align-items:center;justify-content:space-between;padding:2px 2px 6px;margin-bottom:4px;border-bottom:1px solid var(--border);">'
      + '<b style="font-size:12px;">项目目录</b>'
      + '<button onclick="litCreateProject(\'\')" title="新建项目目录" style="font-size:11px;padding:2px 8px;border-radius:4px;background:var(--primary);color:#fff;border:none;cursor:pointer;">＋ 新建项目</button></div>'
      + _projFormHtml()
      + '<div style="font-size:10px;color:var(--text-light);padding:2px 2px 6px;line-height:1.5;">按项目自由存放（不影响知识库物种分类）；文献拖进目录即可移动。</div>';

    html += nodeHtml('all', '📚 全部文献', items.length, 0, true, null);
    html += nodeHtml('__none__', '📥 未归档', unassignedCount, 0, true, null);
    var ordered = sortedProjectsTree();
    ordered.forEach(function (x) {
      var cntLabel = (kidsMap[x.p.id] && kidsMap[x.p.id].length)
        ? ((directMap[x.p.id] || 0) + '/' + (totalMap[x.p.id] || 0))
        : String(directMap[x.p.id] || 0);
      html += nodeHtml(x.p.id, x.p.name || x.p.id, cntLabel, x.depth + 1, false, x.p);
    });
    box.innerHTML = html;
    if (_projForm && _projForm.mode !== 'delete') {
      var _inp = doc.getElementById('lit-proj-name-input');
      if (_inp && typeof _inp.focus === 'function') {
        _inp.focus();
        if (_projForm.mode === 'rename' && typeof _inp.select === 'function') _inp.select();
      }
    }

    // 同步「移动到项目」下拉（保留用户当前选择，首次默认当前浏览目录）
    var mv = doc.getElementById('lit-move-select');
    if (mv) {
      var prevVal = mv.value;
      var opts = '<option value="__none__">📥 未归档（移出项目）</option>' + sortedProjectsTree().map(function (x) {
        var p = x.p;
        return '<option value="' + esc(p.id) + '">' + (x.depth ? new Array(x.depth + 1).join('　') + '└ ' : '') + esc(p.name) + '</option>';
      }).join('');
      mv.innerHTML = opts;
      if (prevVal && (prevVal === '__none__' || root._litProjects.some(function (p) { return p.id === prevVal; }))) {
        mv.value = prevVal;
      } else if (pf !== 'all' && pf !== '__none__') {
        mv.value = pf;
      } else {
        mv.value = '__none__';
      }
    }
  }

  function litSelectProjectFilter(key) {
    root._litProjectFilter = key || 'all';
    litRenderProjectTree();
    if (typeof root.litRenderRows === 'function') root.litRenderRows();
  }

  function litSyncCrumbUi() {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    var el = doc && doc.getElementById('lit-crumb');
    if (!el) return;
    var pf = root._litProjectFilter || 'all';
    var label = '全部文献';
    if (pf === '__none__') label = '未归档';
    else if (pf !== 'all') {
      var hit = (root._litProjects || []).find(function (p) { return p.id === pf; });
      label = hit ? hit.name : pf;
    }
    el.textContent = pf === 'all' ? '' : ('｜当前目录：' + label);
  }

  function litToggleProjPane() {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    var pane = doc && doc.getElementById('lit-proj-pane');
    if (!pane) return;
    var hidden = pane.style.display === 'none';
    pane.style.display = hidden ? 'flex' : 'none';
  }

  async function _postJsonSafe(url, body) {
    try {
      var r = await fetch(url, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}),
      });
      var d = null;
      try { d = await r.json(); } catch (je) {
        return { ok: false, status: r.status || 0, error: '服务返回非 JSON（HTTP ' + (r.status || '?') + '），请检查后端是否已重启' };
      }
      var httpOk = (typeof r.ok === 'boolean') ? r.ok : (typeof r.status === 'number' ? (r.status >= 200 && r.status < 300) : true);
      if (r.status === 404) {
        return { ok: false, status: 404, error: '接口不存在（HTTP 404）：后端还是旧进程，请重启 MemOmics 服务后重试' };
      }
      if (!httpOk || !d || d.ok === false) {
        return { ok: false, status: r.status, error: (d && (d.error || d.detail)) || ('HTTP ' + r.status) };
      }
      return d;
    } catch (e) {
      return { ok: false, status: 0, error: '网络请求失败：' + String(e && e.message || e) };
    }
  }

  async function _litProjectsPost(body) {
    return _postJsonSafe('/api/literature/projects', body);
  }

  function litOpMsg(text, isErr) {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    var el = doc && doc.getElementById('lit-op-msg');
    if (el) {
      el.textContent = text || '';
      el.style.color = isErr ? 'var(--danger, #dc2626)' : 'var(--text, #2c3e50)';
    }
  }

  async function _litRefreshProjectsOnly() {
    await litLoadProjects();
    litRenderProjectTree();
    if (typeof root.litRenderRows === 'function') root.litRenderRows();
  }

  function _projFormHtml() {
    if (!_projForm) return '';
    if (_projForm.mode === 'delete') {
      var pname = _projForm.initial || '';
      return '<div style="border:1px solid #f59e0b;background:rgba(245,158,11,0.10);border-radius:6px;padding:6px 7px;margin:4px 0 6px;font-size:11px;">'
        + '<div style="font-weight:600;margin-bottom:3px;">确认删除目录「' + esc(pname) + '」？</div>'
        + '<div style="color:var(--text-light);font-size:10px;line-height:1.4;margin-bottom:5px;">不会删除任何文献或 PDF；目录内文献与子目录自动上移。</div>'
        + '<div style="display:flex;gap:6px;">'
        + '<button onclick="litSubmitProjForm()" style="font-size:11px;padding:2px 8px;border-radius:4px;background:#dc2626;color:#fff;border:none;cursor:pointer;">确认删除</button>'
        + '<button onclick="litCancelProjForm()" style="font-size:11px;padding:2px 8px;border-radius:4px;background:var(--bg);color:var(--text);border:1px solid var(--border);cursor:pointer;">取消</button>'
        + '</div></div>';
    }
    var title = _projForm.mode === 'rename' ? '重命名项目目录' : '新建项目目录';
    if (_projForm.mode === 'create' && _projForm.parentId) {
      var parObj = (root._litProjects || []).find(function (p) { return p.id === _projForm.parentId; });
      if (parObj) title = '新建子目录（上级：' + parObj.name + '）';
    }
    return '<div style="border:1px solid var(--primary);background:rgba(21,101,192,0.07);border-radius:6px;padding:6px 7px;margin:4px 0 6px;font-size:11px;">'
      + '<div style="font-weight:600;margin-bottom:4px;">' + esc(title) + '</div>'
      + '<input id="lit-proj-name-input" type="text" value="' + esc(_projForm.initial || '') + '" placeholder="输入目录名称，回车确认" '
      + 'oninput="LitProjFormCache(this.value)" onkeydown="litProjFormKey(event)" '
      + 'style="width:100%;box-sizing:border-box;font-size:12px;padding:4px 6px;border-radius:4px;border:1px solid var(--border);background:var(--bg);color:var(--text);margin-bottom:5px;">'
      + '<div style="display:flex;gap:6px;">'
      + '<button onclick="litSubmitProjForm()" style="font-size:11px;padding:2px 10px;border-radius:4px;background:var(--primary);color:#fff;border:none;cursor:pointer;">' + (_projForm.mode === 'rename' ? '保存' : '创建') + '</button>'
      + '<button onclick="litCancelProjForm()" style="font-size:11px;padding:2px 8px;border-radius:4px;background:var(--bg);color:var(--text);border:1px solid var(--border);cursor:pointer;">取消</button>'
      + '</div></div>';
  }

  function LitProjFormCache(v) {
    if (_projForm) _projForm.initial = String(v == null ? '' : v);
  }

  function litCancelProjForm() {
    _projForm = null;
    _projFormBusy = false;
    litRenderProjectTree();
  }

  function litProjFormKey(ev) {
    var k = ev && (ev.key || ev.code);
    if (k === 'Enter') {
      if (ev.preventDefault) ev.preventDefault();
      litSubmitProjForm();
    } else if (k === 'Escape') {
      if (ev.preventDefault) ev.preventDefault();
      litCancelProjForm();
    }
  }

  function litCreateProject(parentId) {
    _projForm = { mode: 'create', parentId: parentId || '', id: '', initial: '' };
    litOpMsg('', false);
    litRenderProjectTree();
  }

  function litRenameProject(pid) {
    var proj = (root._litProjects || []).find(function (p) { return p.id === pid; });
    if (!proj) { litOpMsg('未找到要重命名的项目目录', true); return; }
    _projForm = { mode: 'rename', id: pid, parentId: proj.parent_id || '', initial: proj.name || '' };
    litRenderProjectTree();
  }

  function litDeleteProject(pid) {
    var proj = (root._litProjects || []).find(function (p) { return p.id === pid; });
    if (!proj) { litOpMsg('未找到要删除的项目目录', true); return; }
    _projForm = { mode: 'delete', id: pid, parentId: proj.parent_id || '', initial: proj.name || '' };
    litRenderProjectTree();
  }

  async function litSubmitProjForm() {
    if (!_projForm || _projFormBusy) return null;
    var mode = _projForm.mode;
    var body = null, okMsg = '', failPrefix = '';
    if (mode === 'create' || mode === 'rename') {
      var doc = root.document || (typeof document !== 'undefined' ? document : null);
      var inp = doc && doc.getElementById('lit-proj-name-input');
      var name = String(inp ? inp.value : (_projForm.initial || '')).trim();
      _projForm.initial = inp ? inp.value : _projForm.initial;
      if (!name) { litOpMsg('请输入项目目录名称', true); return null; }
      if (mode === 'create') {
        body = { action: 'create', name: name, parent_id: _projForm.parentId || '' };
        okMsg = '✅ 已新建项目目录「' + name + '」（点左侧目录名可查看/拖入文献）';
        failPrefix = '新建目录失败：';
      } else {
        body = { action: 'rename', id: _projForm.id, name: name };
        okMsg = '✅ 已重命名为「' + name + '」';
        failPrefix = '重命名失败：';
      }
    } else {
      body = { action: 'delete', id: _projForm.id };
      okMsg = '✅ 已删除目录「' + (_projForm.initial || '') + '」，目录内文献已保留并上移';
      failPrefix = '删除目录失败：';
    }
    _projFormBusy = true;
    litOpMsg('正在处理…', false);
    var d = await _litProjectsPost(body);
    _projFormBusy = false;
    if (!d || !d.ok) {
      // 表单保留、已输入文字保留，错误常驻显示在 #lit-op-msg
      litRenderProjectTree();
      litOpMsg(failPrefix + ((d && d.error) || '未知错误'), true);
      return d;
    }
    var deletedId = mode === 'delete' ? body.id : '';
    _projForm = null;
    await _litRefreshProjectsOnly();
    if (deletedId && root._litProjectFilter === deletedId) {
      root._litProjectFilter = 'all';
      litRenderProjectTree();
      if (typeof root.litRenderRows === 'function') root.litRenderRows();
    }
    litOpMsg(okMsg, false);
    toast(okMsg);
    return d;
  }

  async function litMovePaperToProject(targetPid, file) {
    if (!file) return;
    var d = await _litProjectsPost({ action: 'move', files: [file], project_id: targetPid || '' });
    if (!d || !d.ok) {
      var em = (d && d.error) || '移动失败';
      litOpMsg('移动失败：' + em, true); toast(em);
      if (typeof root.litRenderRows === 'function') root.litRenderRows();
      return;
    }
    if (targetPid) root._litAssignments[file] = targetPid;
    else delete root._litAssignments[file];
    litRenderProjectTree();
    if (typeof root.litRenderRows === 'function') root.litRenderRows();
    var mvName = '未归档';
    if (targetPid) {
      var hp = (root._litProjects || []).find(function (p) { return p.id === targetPid; });
      if (hp) mvName = hp.name;
    }
    litOpMsg('✅ 已移动 1 篇文献到「' + mvName + '」', false);
  }

  async function _litMoveFilesTo(files, targetPid) {
    if (!files || !files.length) { litOpMsg('请先勾选要移动的文献', true); toast('请先勾选要移动的文献'); return null; }
    var d = await _litProjectsPost({ action: 'move', files: files, project_id: targetPid || '' });
    if (!d || !d.ok) { litOpMsg('移动失败：' + ((d && d.error) || '未知错误'), true); toast((d && d.error) || '移动失败'); return d; }
    files.forEach(function (fn) {
      if (targetPid) root._litAssignments[fn] = targetPid;
      else delete root._litAssignments[fn];
    });
    root._litSelectedFiles = {};
    litRenderProjectTree();
    if (typeof root.litRenderRows === 'function') root.litRenderRows();
    var projName = '未归档';
    if (targetPid) {
      var hit = (root._litProjects || []).find(function (p) { return p.id === targetPid; });
      if (hit) projName = hit.name;
    }
    litOpMsg('✅ 已移动 ' + (d.moved || files.length) + ' 篇文献到「' + projName + '」', false);
    toast('已移动 ' + (d.moved || files.length) + ' 篇文献到「' + projName + '」');
    return d;
  }

  async function litMoveSelectedToProject() {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    var sel = doc && doc.getElementById('lit-move-select');
    var targetPid = sel ? sel.value : '';
    if (targetPid === '__none__') targetPid = '';
    var files = Object.keys(root._litSelectedFiles || {}).filter(function (k) { return root._litSelectedFiles[k]; });
    return _litMoveFilesTo(files, targetPid);
  }

  // ── 勾选与拖拽 ─────────────────────────────────────────────────────
  function litRowCheckChanged(el) {
    var fn = el.getAttribute('data-file') || '';
    if (!fn) return;
    if (el.checked) root._litSelectedFiles[fn] = true;
    else delete root._litSelectedFiles[fn];
    litSyncSelectionUi();
  }

  function litToggleCheckAll(checked) {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    if (!doc) return;
    var boxes = doc.querySelectorAll('.lit-row-check');
    Array.prototype.forEach.call(boxes, function (b) {
      b.checked = !!checked;
      var fn = b.getAttribute('data-file');
      if (fn) {
        if (checked) root._litSelectedFiles[fn] = true;
        else delete root._litSelectedFiles[fn];
      }
    });
    litSyncSelectionUi();
  }

  function litSyncSelectionUi() {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    if (!doc) return;
    var n = Object.keys(root._litSelectedFiles || {}).filter(function (k) { return root._litSelectedFiles[k]; }).length;
    var info = doc.getElementById('lit-sel-info');
    if (info) info.textContent = '已选 ' + n + ' 篇';
  }

  function litRowDragStart(ev, file) {
    var tag = ev && ev.target && ev.target.tagName;
    if (tag === 'SELECT' || tag === 'INPUT' || tag === 'BUTTON') {
      if (ev.preventDefault) ev.preventDefault();
      return;
    }
    if (root._litSelectedFiles[file]) {
      _dragFiles = Object.keys(root._litSelectedFiles).filter(function (k) { return root._litSelectedFiles[k]; });
    } else {
      _dragFiles = [file];
    }
    if (ev && ev.dataTransfer) {
      ev.dataTransfer.effectAllowed = 'move';
      try { ev.dataTransfer.setData('text/plain', _dragFiles.join('\n')); } catch (e0) {}
    }
  }

  function litProjDragOver(ev) {
    if (ev) {
      if (ev.preventDefault) ev.preventDefault();
      if (ev.stopPropagation) ev.stopPropagation();
      if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
      if (ev.currentTarget && ev.currentTarget.style) ev.currentTarget.style.background = 'rgba(37,99,235,0.28)';
    }
  }

  function litProjDragLeave(ev) {
    if (ev && ev.currentTarget && ev.currentTarget.style) {
      ev.currentTarget.style.background = ev.currentTarget.getAttribute('data-base-bg') || 'transparent';
    }
  }

  function litProjDrop(ev, targetPid) {
    if (ev) {
      if (ev.preventDefault) ev.preventDefault();
      if (ev.stopPropagation) ev.stopPropagation();
    }
    if (ev && ev.currentTarget && ev.currentTarget.style) {
      ev.currentTarget.style.background = ev.currentTarget.getAttribute('data-base-bg') || 'transparent';
    }
    var files = _dragFiles.slice();
    if (!files.length && ev && ev.dataTransfer) {
      try {
        files = String(ev.dataTransfer.getData('text/plain') || '').split(/\n+/).filter(Boolean);
      } catch (e1) {}
    }
    _dragFiles = [];
    return _litMoveFilesTo(files, targetPid || '');
  }

  // ── 中文名自动翻译与原地刷新 ───────────────────────────────────────
  function litUpdateZhCells(mode) {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    if (!doc) return;
    var nodes = doc.querySelectorAll('[data-zh-cell]');
    Array.prototype.forEach.call(nodes, function (el) {
      var fn = el.getAttribute('data-zh-cell') || '';
      var zh = root._litTitleZh[fn] || '';
      if (zh) {
        if (el.textContent !== zh) { el.textContent = zh; el.style.color = ''; }
      } else if (mode === 'error') {
        if (el.textContent !== '待翻译') { el.textContent = '待翻译'; el.style.color = '#b45309'; }
      } else {
        var want = (mode === false || mode === 'partial') ? '待翻译' : '⏳ 自动翻译中…';
        if (el.textContent !== want) {
          el.textContent = want;
          el.style.color = '#94a3b8';
        }
      }
    });
  }

  function updateZhBadge(d) {
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    var el = doc && doc.getElementById('lit-zh-badge');
    if (!el || !d) return;
    var job = d.job || {};
    if (job.running) {
      el.textContent = '中文名自动翻译中 ' + (job.done || 0) + '/' + (job.total || 0) + '…';
    } else if ((d.untranslated_count || 0) > 0) {
      el.innerHTML = '<a href="javascript:void(0)" onclick="litRetryTitleZh()" style="color:var(--primary);text-decoration:none;">↻ 重试未译中文名（剩 ' + d.untranslated_count + '）</a>';
    } else {
      el.textContent = '中文名已自动翻译';
    }
  }

  async function _getTitlesZhSafe() {
    try {
      var r = await fetch('/api/literature/titles_zh');
      var d = null;
      try { d = await r.json(); } catch (je) {
        return { ok: false, error: '翻译接口返回非 JSON（HTTP ' + r.status + '）' };
      }
      var httpOk = (typeof r.ok === 'boolean') ? r.ok : (typeof r.status === 'number' ? (r.status >= 200 && r.status < 300) : true);
      if (r.status === 404) {
        return { ok: false, error: '翻译接口 404：后端服务未加载中文名模块，请重启 MemOmics 服务' };
      }
      if (!httpOk || !d || !d.ok) {
        return { ok: false, error: (d && (d.error || d.detail)) || ('HTTP ' + r.status) };
      }
      return { ok: true, d: d };
    } catch (e) {
      return { ok: false, error: '请求翻译接口失败：' + String(e && e.message || e) };
    }
  }

  function litMarkZhError(msg) {
    litStopTitleZhPoll();
    var doc = root.document || (typeof document !== 'undefined' ? document : null);
    var el = doc && doc.getElementById('lit-zh-badge');
    if (el) {
      el.innerHTML = '<a href="javascript:void(0)" onclick="litRetryTitleZh()" style="color:var(--danger,#dc2626);text-decoration:none;" title="' + esc(msg) + '">⚠️ 中文名翻译接口异常（点此重试）</a>';
    }
    litUpdateZhCells('error');
    litOpMsg('中文名翻译异常：' + msg, true);
  }

  async function litFetchTitlesZh(allowAutoStart) {
    var res = await _getTitlesZhSafe();
    if (!res.ok) {
      _zhErrStreak += 1;
      litMarkZhError(res.error);
      return { ok: false, error: res.error };
    }
    _zhErrStreak = 0;
    var d = res.d;
    root._litTitleZh = d.titles || {};
    var running = !!(d.job && d.job.running);
    litUpdateZhCells(running || allowAutoStart);
    updateZhBadge(d);
    if (running) {
      litStartTitleZhPoll();
    } else if (allowAutoStart && (d.untranslated_count || 0) > 0 && !_zhAutoTried) {
      _zhAutoTried = true;
      var sd = await _postJsonSafe('/api/literature/titles_zh', {});
      if (!sd || !sd.ok) {
        litMarkZhError((sd && sd.error) || '启动翻译失败');
        return { ok: false, error: (sd && sd.error) || '启动翻译失败' };
      }
      if (sd.started || sd.already_running || (sd.job && sd.job.running)) {
        litStartTitleZhPoll();
        // 立即拉一次最新状态，让徽标立刻显示「自动翻译中」
        var firstPoll = await _getTitlesZhSafe();
        if (firstPoll.ok) {
          root._litTitleZh = firstPoll.d.titles || root._litTitleZh;
          litUpdateZhCells(true);
          updateZhBadge(firstPoll.d);
        }
      } else {
        var d2Res = await _getTitlesZhSafe();
        if (d2Res.ok) {
          var d2 = d2Res.d;
          root._litTitleZh = d2.titles || root._litTitleZh;
          litUpdateZhCells(false);
          updateZhBadge(d2);
        }
      }
    }
    return d;
  }

  function litStartTitleZhPoll() {
    if (_zhPollTimer) return;
    _zhPollTicks = 0;
    _zhPollTimer = setInterval(async function () {
      _zhPollTicks += 1;
      var doc = root.document || (typeof document !== 'undefined' ? document : null);
      var sci = doc && doc.getElementById('kb-science');
      var lib = doc && doc.getElementById('lit-library');
      if (!sci || sci.style.display === 'none' || (lib && lib.style.display === 'none')) {
        return;
      }
      if (_zhPollTicks > 360) {
        litStopTitleZhPoll();
        return;
      }
      var res = await _getTitlesZhSafe();
      if (!res.ok) {
        _zhErrStreak += 1;
        if (_zhErrStreak >= 3) litMarkZhError(res.error);
        return;
      }
      _zhErrStreak = 0;
      var d = res.d;
      root._litTitleZh = d.titles || root._litTitleZh;
      var running = !!(d.job && d.job.running);
      litUpdateZhCells(running);
      updateZhBadge(d);
      if (!running) {
        litStopTitleZhPoll();
        if ((d.untranslated_count || 0) === 0) litOpMsg('✅ 中文名已全部自动翻译完成', false);
        else litOpMsg('部分标题未译出（剩 ' + d.untranslated_count + ' 个），可点上方「重试未译中文名」' + (d.job && d.job.last_error ? '；原因：' + d.job.last_error : ''), true);
      }
    }, 2000);
  }

  function litStopTitleZhPoll() {
    if (_zhPollTimer) { clearInterval(_zhPollTimer); _zhPollTimer = null; }
  }

  async function litRetryTitleZh() {
    _zhAutoTried = true;
    var sd = await _postJsonSafe('/api/literature/titles_zh', {});
    if (!sd || !sd.ok) {
      litMarkZhError((sd && sd.error) || '启动翻译失败');
      return;
    }
    litStartTitleZhPoll();
    await litFetchTitlesZh(false);
  }

  function litAfterLibraryRendered(items) {
    litRenderProjectTree();
    litSyncCrumbUi();
    litSyncSelectionUi();
    litFetchTitlesZh(true);
  }

  // 浏览器后台标签会节流 setInterval：回到前台/聚焦时立即同步一次缓存译文
  var docForEvents = root.document || (typeof document !== 'undefined' ? document : null);
  if (docForEvents && docForEvents.addEventListener && !docForEvents._litZhEvtBound) {
    docForEvents._litZhEvtBound = true;
    var onWake = function () {
      var sci = docForEvents.getElementById('kb-science');
      if (sci && sci.style.display !== 'none' && root._kbView === 'science') {
        litFetchTitlesZh(false);
      }
    };
    docForEvents.addEventListener('visibilitychange', function () {
      if (!docForEvents.hidden) onWake();
    });
    if (typeof window !== 'undefined' && window.addEventListener) {
      window.addEventListener('focus', onWake);
    }
  }

  var api = {
    litSetPanelWide: litSetPanelWide,
    litTogglePanelWidth: litTogglePanelWidth,
    litToggleFullPanel: litToggleFullPanel,
    litShowSubTab: litShowSubTab,
    litSyncSubTabUi: litSyncSubTabUi,
    litLoadProjects: litLoadProjects,
    litProjectOptionsHtml: litProjectOptionsHtml,
    litProjectSelectHtml: litProjectSelectHtml,
    litRenderProjectTree: litRenderProjectTree,
    litSelectProjectFilter: litSelectProjectFilter,
    litSyncCrumbUi: litSyncCrumbUi,
    litToggleProjPane: litToggleProjPane,
    litCreateProject: litCreateProject,
    litRenameProject: litRenameProject,
    litDeleteProject: litDeleteProject,
    litSubmitProjForm: litSubmitProjForm,
    litCancelProjForm: litCancelProjForm,
    litProjFormKey: litProjFormKey,
    litOpMsg: litOpMsg,
    litMovePaperToProject: litMovePaperToProject,
    litMoveSelectedToProject: litMoveSelectedToProject,
    litRowCheckChanged: litRowCheckChanged,
    litToggleCheckAll: litToggleCheckAll,
    litSyncSelectionUi: litSyncSelectionUi,
    litRowDragStart: litRowDragStart,
    litProjDragOver: litProjDragOver,
    litProjDragLeave: litProjDragLeave,
    litProjDrop: litProjDrop,
    litAfterLibraryRendered: litAfterLibraryRendered,
    litUpdateZhCells: litUpdateZhCells,
    litFetchTitlesZh: litFetchTitlesZh,
    litStartTitleZhPoll: litStartTitleZhPoll,
    litStopTitleZhPoll: litStopTitleZhPoll,
    litRetryTitleZh: litRetryTitleZh,
    _sortedProjectsTree: sortedProjectsTree,
  };
  Object.keys(api).forEach(function (k) { root[k] = api[k]; });
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
