/* 文献库「体检去重」弹窗（2026-12-25）：只读扫描 → 勾选预览 → 执行（可回滚）→ 撤销批次。
 * 纯前端 UI 壳：所有判定与文件安全规则由服务端 literature_dedup.py 决定。
 */
(function (root) {
  'use strict';

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function fmtSize(n) {
    n = Number(n || 0);
    if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
    if (n >= 1024) return (n / 1024).toFixed(0) + ' KB';
    return n + ' B';
  }

  function createState() {
    return {
      scan: null,
      checkedDup: {},
      dupTargets: {},
      checkedSuspect: {},
      suspectTargets: {},
      orphanAction: {},
      checkedSuspectMeta: {},
      busy: false,
      lastResult: null,
      statusText: '',
    };
  }

  function initDefaults(st) {
    var s = st.scan || {};
    (s.duplicate_groups || []).forEach(function (g) {
      if (!(g.gid in st.checkedDup)) st.checkedDup[g.gid] = true;
      if (!st.dupTargets[g.gid]) st.dupTargets[g.gid] = g.recommended_target;
    });
    // 安全默认：疑似同题（DOI 可能不同，可能是预印本 vs 正式版）默认不勾选
    (s.suspect_groups || []).forEach(function (g) {
      if (!(g.gid in st.checkedSuspect)) st.checkedSuspect[g.gid] = false;
      if (!st.suspectTargets[g.gid]) st.suspectTargets[g.gid] = g.recommended_target;
    });
    (s.orphans || []).forEach(function (o) {
      if (!st.orphanAction[o.file]) st.orphanAction[o.file] = o.suggested_action || 'skip';
    });
    (s.suspect_metadata || []).forEach(function (m) {
      if (!(m.file in st.checkedSuspectMeta)) st.checkedSuspectMeta[m.file] = true;
    });
  }

  /* 纯函数：从当前勾选状态构造提交给后端的 actions 列表 */
  function buildSelectedActions(st) {
    var s = st.scan || {};
    var actions = [];
    (s.duplicate_groups || []).forEach(function (g) {
      if (!st.checkedDup[g.gid]) return;
      var members = (g.members || []).map(function (m) { return m.file; });
      var tgt = st.dupTargets[g.gid];
      if (members.indexOf(tgt) < 0) tgt = g.recommended_target || members[0];
      var srcs = members.filter(function (f) { return f !== tgt; });
      if (tgt && srcs.length) actions.push({ op: 'merge', target: tgt, sources: srcs });
    });
    (s.suspect_groups || []).forEach(function (g) {
      if (!st.checkedSuspect[g.gid]) return;
      var members = (g.members || []).map(function (m) { return m.file; });
      var tgt = st.suspectTargets[g.gid];
      if (members.indexOf(tgt) < 0) tgt = g.recommended_target || members[0];
      var srcs = members.filter(function (f) { return f !== tgt; });
      if (tgt && srcs.length) actions.push({ op: 'merge', target: tgt, sources: srcs });
    });
    var adopt = [], archive = [];
    (s.orphans || []).forEach(function (o) {
      var act = st.orphanAction[o.file] || 'skip';
      if (act === 'adopt') adopt.push(o.file);
      else if (act === 'archive') archive.push(o.file);
    });
    if (archive.length) actions.push({ op: 'archive_orphans', files: archive });
    if (adopt.length) actions.push({ op: 'adopt_orphans', files: adopt });
    (s.suspect_metadata || []).forEach(function (m) {
      if (st.checkedSuspectMeta[m.file] && m.fields) {
        actions.push({ op: 'clean_metadata', file: m.file, fields: m.fields });
      }
    });
    return actions;
  }

  function actionStats(actions) {
    var c = { merge: 0, mergeSources: 0, adopt: 0, archive: 0, clean: 0 };
    (actions || []).forEach(function (a) {
      if (a.op === 'merge') { c.merge += 1; c.mergeSources += (a.sources || []).length; }
      else if (a.op === 'adopt_orphans') c.adopt += (a.files || []).length;
      else if (a.op === 'archive_orphans') c.archive += (a.files || []).length;
      else if (a.op === 'clean_metadata') c.clean += 1;
    });
    return c;
  }

  function renderMemberBadges(m) {
    var bits = [];
    if (m.knowledge_done) bits.push('知识✅');
    if (m.summary_done) bits.push('摘要✅');
    if (m.translated) bits.push('翻译✅');
    if (m.marks_count) bits.push('批注' + m.marks_count);
    return bits.length ? ' <span style="color:#2e7d32;font-size:10px;">[' + bits.join(' · ') + ']</span>' : '';
  }

  function renderGroupList(st, groups, isSuspect) {
    if (!groups || !groups.length) {
      return '<div style="color:var(--text-light);font-size:12px;padding:4px 0;">无</div>';
    }
    return groups.map(function (g) {
      var tgt = isSuspect ? (st.suspectTargets[g.gid] || g.recommended_target)
                          : (st.dupTargets[g.gid] || g.recommended_target);
      var chkMap = isSuspect ? st.checkedSuspect : st.checkedDup;
      var checked = !!chkMap[g.gid];
      var opts = (g.members || []).map(function (m) {
        return '<option value="' + esc(m.file) + '"' + (m.file === tgt ? ' selected' : '') + '>'
          + esc(m.file) + '</option>';
      }).join('');
      var rows = (g.members || []).map(function (m) {
        return '<div style="font-size:11px;color:var(--text);padding:2px 0 2px 22px;line-height:1.5;">'
          + (m.file === tgt ? '<b style="color:var(--primary);">保留</b> ' : '<span style="color:var(--text-light);">并入回收站</span> ')
          + '<span>' + esc(m.title || m.file) + '</span>'
          + ' <span style="color:var(--text-light);">(' + esc(m.file) + (m.doi ? ' · DOI ' + esc(m.doi) : '') + ')</span>'
          + renderMemberBadges(m) + '</div>';
      }).join('');
      var hint = isSuspect
        ? '<div style="color:#b26a00;font-size:11px;margin:2px 0 4px;">⚠️ ' + esc(g.hint || '') + '</div>'
        : '<div style="color:var(--text-light);font-size:11px;margin:2px 0 4px;">原因：' + esc((g.reasons || []).join(' + ')) + (g.mixed_dois ? ' · 注意组内包含多个 DOI（同哈希文件）' : '') + '</div>';
      return '<div style="border:1px solid var(--border);border-radius:6px;padding:6px 8px;margin-bottom:6px;background:var(--bg);">'
        + '<label style="font-size:12px;font-weight:600;cursor:pointer;">'
        + '<input type="checkbox" data-kind="' + (isSuspect ? 'suspect' : 'dup') + '" data-gid="' + esc(g.gid) + '"'
        + (checked ? ' checked' : '') + ' onchange="LitDedup.onToggleGroup(this)"> '
        + (isSuspect ? '同题疑似组' : '确定重复组') + '（' + (g.members || []).length + ' 篇）'
        + '</label>'
        + '<div style="float:right;font-size:11px;color:var(--text-light);">保留：'
        + '<select data-gid="' + esc(g.gid) + '" data-kind="' + (isSuspect ? 'suspect-t' : 'dup-t') + '" onchange="LitDedup.onChangeTarget(this)" style="font-size:11px;max-width:260px;">'
        + opts + '</select></div><div style="clear:both;"></div>'
        + hint + rows + '</div>';
    }).join('');
  }

  function renderScanHtml(st) {
    var s = st.scan || {};
    var sum = s.summary || {};
    if (!s.ok) {
      return '<div style="color:var(--danger);padding:12px;">扫描失败：' + esc(s.error || '未知错误') + '</div>';
    }
    var cards = [
      ['索引文献', s.index_count], ['磁盘PDF', s.disk_pdf_count],
      ['确定重复组', sum.duplicate_groups], ['疑似同题', sum.suspect_groups],
      ['孤儿PDF', sum.orphans], ['疑似错配DOI', sum.suspect_metadata],
    ].map(function (c) {
      return '<div style="flex:1;min-width:90px;border:1px solid var(--border);border-radius:6px;padding:6px 8px;text-align:center;background:var(--bg);">'
        + '<div style="font-size:16px;font-weight:700;">' + esc(c[1]) + '</div>'
        + '<div style="font-size:11px;color:var(--text-light);">' + esc(c[0]) + '</div></div>';
    }).join('');

    var orphanHtml = (s.orphans || []).length ? (s.orphans || []).map(function (o) {
      var cur = st.orphanAction[o.file] || 'skip';
      var label = o.kind === 'duplicate_copy'
        ? '<span style="color:#b26a00;">与库内文件字节相同（多余副本' + (o.duplicate_of ? '，同 ' + esc(o.duplicate_of) : '') + '）</span>'
        : '<span style="color:var(--primary);">库里没有的独立 PDF（可登记入索引）</span>';
      function opt(v, t) {
        return '<option value="' + v + '"' + (cur === v ? ' selected' : '') + '>' + t + '</option>';
      }
      return '<div style="font-size:11px;padding:4px 0;border-bottom:1px dashed var(--border);line-height:1.6;">'
        + '<b>' + esc(o.file) + '</b> <span style="color:var(--text-light);">(' + fmtSize(o.size) + ')</span> · '
        + label + '<div style="margin-top:2px;">处理：<select data-file="' + esc(o.file) + '" onchange="LitDedup.onChangeOrphan(this)" style="font-size:11px;">'
        + opt('adopt', '登记入索引（收养原文件，不复制副本）')
        + opt('archive', '移入回收站备份（可撤销）')
        + opt('skip', '暂不处理') + '</select></div></div>';
    }).join('') : '<div style="color:var(--text-light);font-size:12px;">无未入索引的孤儿 PDF</div>';

    var metaHtml = (s.suspect_metadata || []).length ? (s.suspect_metadata || []).map(function (m) {
      return '<div style="border:1px solid var(--border);border-radius:6px;padding:6px 8px;margin-bottom:6px;background:var(--bg);font-size:11px;">'
        + '<label style="cursor:pointer;font-weight:600;"><input type="checkbox" data-file="' + esc(m.file) + '"'
        + (st.checkedSuspectMeta[m.file] ? ' checked' : '') + ' onchange="LitDedup.onToggleMeta(this)"> ' + esc(m.file) + '</label>'
        + '<div style="color:#b26a00;margin-top:2px;">当前：标题「' + esc(m.current.title) + '」 / DOI「' + esc(m.current.doi) + '」</div>'
        + '<div style="color:#2e7d32;margin-top:2px;">修正为：标题「' + esc(m.fields.title) + '」/ 清除错误 DOI / 期刊待定 / 标记补充材料（PDF 保留）</div>'
        + '</div>';
    }).join('') : '<div style="color:var(--text-light);font-size:12px;">无疑似错配的 DOI</div>';

    var missingHtml = (s.missing_files || []).length
      ? '<div style="margin-top:10px;padding:8px;border:1px solid #e67e22;border-radius:6px;font-size:11px;color:#b26a00;">'
        + '⚠️ 有 ' + s.missing_files.length + ' 条索引对应的 PDF 磁盘文件不存在（本次不会自动删除索引）：<br>'
        + (s.missing_files || []).map(function (m) { return esc(m.file); }).join('、') + '</div>'
      : '';

    return '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px;">' + cards + '</div>'
      + '<div style="font-weight:700;font-size:13px;margin:8px 0 4px;">① 确定重复（同文件哈希或同主文 DOI，建议合并）</div>'
      + renderGroupList(st, s.duplicate_groups, false)
      + '<div style="font-weight:700;font-size:13px;margin:12px 0 4px;">② 疑似同题（默认不勾选：可能为预印本与正式版）</div>'
      + renderGroupList(st, s.suspect_groups, true)
      + '<div style="font-weight:700;font-size:13px;margin:12px 0 4px;">③ 未入索引的孤儿 PDF</div>' + orphanHtml
      + '<div style="font-weight:700;font-size:13px;margin:12px 0 4px;">④ 疑似错配的元数据 / 补充材料 DOI</div>' + metaHtml
      + missingHtml;
  }

  function createApi(env) {
    var e = env || {};
    var doc = e.document || (typeof document !== 'undefined' ? document : null);
    var fetchFn = e.fetch || (typeof fetch !== 'undefined' ? fetch.bind(globalThis) : null);
    var win = e.window || (typeof window !== 'undefined' ? window : root);
    var st = createState();
    var modalEl = null, bodyEl = null, footEl = null;

    async function apiJson(url, opts) {
      var r = await fetchFn(url, opts);
      return r.json();
    }

    function ensureModal() {
      if (!doc) return null;
      if (modalEl && modalEl.parentNode) return modalEl;
      modalEl = doc.createElement('div');
      modalEl.id = 'lit-dedup-modal';
      modalEl.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.42);z-index:120000;display:flex;align-items:center;justify-content:center;';
      modalEl.innerHTML =
        '<div style="width:min(960px,94vw);max-height:88vh;background:var(--panel,#fff);color:var(--text,#222);border-radius:10px;box-shadow:0 12px 40px rgba(0,0,0,.25);display:flex;flex-direction:column;overflow:hidden;">'
        + '<div style="display:flex;align-items:center;padding:10px 14px;border-bottom:1px solid var(--border);">'
        + '<b style="font-size:14px;">🧹 文献库体检去重</b>'
        + '<span style="font-size:11px;color:var(--text-light);margin-left:10px;">只动重复与孤儿；所有原件移入 .trash 备份，可随时撤销</span>'
        + '<span style="margin-left:auto;display:flex;gap:8px;">'
        + '<button id="lit-dedup-refresh" onclick="LitDedup.rescan()" style="font-size:11px;padding:3px 10px;border-radius:4px;border:1px solid var(--border);background:var(--bg);cursor:pointer;">刷新扫描</button>'
        + '<button onclick="LitDedup.close()" style="font-size:12px;padding:2px 9px;border-radius:4px;border:1px solid var(--border);background:var(--bg);cursor:pointer;">✕</button>'
        + '</span></div>'
        + '<div id="lit-dedup-body" style="flex:1;overflow-y:auto;padding:10px 14px;"></div>'
        + '<div id="lit-dedup-foot" style="border-top:1px solid var(--border);padding:8px 14px;font-size:11px;"></div>'
        + '</div>';
      modalEl.onclick = function (ev) { if (ev.target === modalEl && !st.busy) api.close(); };
      doc.body.appendChild(modalEl);
      bodyEl = modalEl.querySelector('#lit-dedup-body');
      footEl = modalEl.querySelector('#lit-dedup-foot');
      return modalEl;
    }

    function renderAll() {
      ensureModal();
      if (!bodyEl || !footEl) return;
      if (!st.scan) {
        bodyEl.innerHTML = '<div style="padding:24px;color:var(--text-light);">正在扫描文献库（重复、孤儿、错配 DOI）…</div>';
      } else {
        bodyEl.innerHTML = renderScanHtml(st);
      }
      var actions = buildSelectedActions(st);
      var c = actionStats(actions);
      footEl.innerHTML =
        '<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">'
        + '<button ' + (st.busy ? 'disabled ' : '') + 'onclick="LitDedup.applySelected()" style="font-size:12px;padding:5px 14px;border-radius:5px;background:var(--primary,#2563eb);color:#fff;border:none;cursor:pointer;">'
        + (st.busy ? '正在处理…' : '执行勾选修复（' + actions.length + ' 项）') + '</button>'
        + '<span style="color:var(--text-light);">将：合并 ' + c.merge + ' 组（移除 ' + c.mergeSources + ' 条冗余记录） · 归档孤儿 ' + c.archive + ' 个 · 收养孤儿 ' + c.adopt + ' 个 · 修正元数据 ' + c.clean + ' 项</span>'
        + '</div>'
        + (st.statusText ? '<div style="margin-top:5px;color:var(--text);line-height:1.5;">' + esc(st.statusText) + '</div>' : '')
        + '<div id="lit-dedup-batches" style="margin-top:6px;color:var(--text-light);"></div>';
      loadBatchesInto(doc);
    }

    async function loadBatchesInto(d) {
      try {
        var b = await apiJson('/api/literature/dedup/batches?limit=8');
        var el = d.getElementById('lit-dedup-batches');
        if (!el || !b.ok || !(b.batches || []).length) return;
        el.innerHTML = '可撤销批次：' + b.batches.map(function (x) {
          if (x.restored) return '<span style="margin-right:8px;">' + esc(x.batch_id) + '(已撤销)</span>';
          return '<button onclick="LitDedup.restoreBatch(\'' + esc(x.batch_id) + '\')" style="font-size:10px;margin-right:6px;padding:1px 6px;border:1px solid var(--border);border-radius:3px;background:var(--bg);cursor:pointer;">撤销 ' + esc(x.batch_id) + '</button>';
        }).join('');
      } catch (err) { /* 非关键路径 */ }
    }

    async function scan() {
      st.scan = await apiJson('/api/literature/dedup/scan');
      initDefaults(st);
      renderAll();
      return st.scan;
    }

    async function pollJob(jobId) {
      var deadline = Date.now() + 600000;
      while (Date.now() < deadline) {
        await new Promise(function (res) { setTimeout(res, 900); });
        var d = await apiJson('/api/literature/import/' + encodeURIComponent(jobId));
        st.statusText = '后台修复中：' + (d.current || d.phase || '') + (d.total ? ' (' + (d.done || 0) + '/' + d.total + ')' : '');
        renderAll();
        if (d.status === 'done') return d.result || { ok: true };
        if (d.status === 'error' || d.status === 'unknown') throw new Error(d.error || d.current || '后台修复失败');
      }
      throw new Error('后台修复超时（仍在服务端执行，可稍后刷新扫描查看）');
    }

    async function open() {
      ensureModal();
      renderAll();
      try {
        await scan();
      } catch (err) {
        st.scan = { ok: false, error: String(err && err.message || err) };
        renderAll();
      }
    }

    async function applySelected() {
      if (st.busy) return null;
      var actions = buildSelectedActions(st);
      if (!actions.length) { st.statusText = '当前没有勾选任何修复操作。'; renderAll(); return null; }
      var c = actionStats(actions);
      var msg = '确认执行以下修复？\n'
        + '· 合并 ' + c.merge + ' 组重复（移除 ' + c.mergeSources + ' 条冗余索引，源 PDF/旁路移入 .trash）\n'
        + '· 归档孤儿 ' + c.archive + ' 个、登记孤儿 ' + c.adopt + ' 个、修正元数据 ' + c.clean + ' 项\n\n'
        + '所有被移动或替换的文件都会完整备份到 papers/.trash/<批次号>/，可在弹窗底部一键撤销，不会物理删除。';
      var confirmFn = (win && win.confirm) ? win.confirm.bind(win) : function () { return true; };
      if (!confirmFn(msg)) return null;

      st.busy = true;
      st.statusText = '正在服务端预演校验…';
      renderAll();
      try {
        var pre = await apiJson('/api/literature/dedup/apply', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ actions: actions, dry_run: true }),
        });
        if (!pre.ok) {
          st.statusText = '预演校验未通过，未做任何修改：' + JSON.stringify(pre.validation_errors || pre.actions || pre).slice(0, 300);
          return null;
        }
        st.statusText = '预演通过，正在执行…';
        renderAll();
        var res = await apiJson('/api/literature/dedup/apply', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ actions: actions, dry_run: false }),
        });
        if (res.job_id) {
          res = await pollJob(res.job_id);
        }
        st.lastResult = res;
        if (res.ok === false && !res.batch_id) {
          st.statusText = '执行失败：' + (res.error || JSON.stringify(res).slice(0, 200));
        } else {
          st.statusText = '✅ 完成（批次 ' + (res.batch_id || '') + '）：当前索引 '
            + res.index_count_after + ' 篇，磁盘 PDF ' + res.disk_pdf_count_after + ' 个。如需撤销可点下方「撤销 ' + (res.batch_id || '') + '」。';
        }
        if (win && typeof win.loadLiteratureLibrary === 'function') {
          try { await win.loadLiteratureLibrary(); } catch (e0) { /* 忽略列表刷新异常 */ }
        }
        // 重新拉取扫描结果，但保留刚生成的批次结果提示
        var keepMsg = st.statusText;
        st.scan = null;
        await scan();
        st.statusText = keepMsg;
        renderAll();
        return res;
      } catch (err) {
        st.statusText = '执行出错：' + String(err && err.message || err);
        renderAll();
        return null;
      } finally {
        st.busy = false;
        renderAll();
      }
    }

    async function restoreBatch(batchId) {
      if (st.busy || !batchId) return null;
      var confirmFn = (win && win.confirm) ? win.confirm.bind(win) : function () { return true; };
      if (!confirmFn('确认撤销批次 ' + batchId + '？\n会把当时移走的源 PDF 与源条目、源旁路恢复到库中，不会覆盖同名新文件。')) return null;
      st.busy = true;
      st.statusText = '正在撤销批次 ' + batchId + '…';
      renderAll();
      try {
        var res = await apiJson('/api/literature/dedup/restore', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ batch_id: batchId }),
        });
        if (!res.ok) throw new Error(res.error || '撤销失败');
        if (win && typeof win.loadLiteratureLibrary === 'function') {
          try { await win.loadLiteratureLibrary(); } catch (e1) { /* ignore */ }
        }
        await scan();
        st.statusText = '✅ 已撤销批次 ' + batchId + '：当前索引 ' + res.index_count_after + ' 篇，磁盘 PDF ' + res.disk_pdf_count_after + ' 个。';
        renderAll();
        return res;
      } catch (err) {
        st.statusText = '撤销失败：' + String(err && err.message || err);
        renderAll();
        return null;
      } finally {
        st.busy = false;
        renderAll();
      }
    }

    var api = {
      state: st,
      open: open,
      close: function () { if (modalEl && modalEl.parentNode) modalEl.parentNode.removeChild(modalEl); modalEl = null; },
      rescan: scan,
      applySelected: applySelected,
      restoreBatch: restoreBatch,
      onToggleGroup: function (el) {
        var gid = el.getAttribute('data-gid');
        if (el.getAttribute('data-kind') === 'suspect') st.checkedSuspect[gid] = !!el.checked;
        else st.checkedDup[gid] = !!el.checked;
        renderAll();
      },
      onChangeTarget: function (el) {
        var gid = el.getAttribute('data-gid');
        if (el.getAttribute('data-kind') === 'suspect-t') st.suspectTargets[gid] = el.value;
        else st.dupTargets[gid] = el.value;
        renderAll();
      },
      onChangeOrphan: function (el) {
        st.orphanAction[el.getAttribute('data-file')] = el.value;
        renderAll();
      },
      onToggleMeta: function (el) {
        st.checkedSuspectMeta[el.getAttribute('data-file')] = !!el.checked;
        renderAll();
      },
      _renderScanHtml: function () { return renderScanHtml(st); },
    };
    return api;
  }

  // 把全局按钮回调代理到默认实例，同时暴露纯函数工厂供 Node 测试注入独立实例
  var exposed = {
    createState: createState,
    initDefaults: initDefaults,
    buildSelectedActions: buildSelectedActions,
    actionStats: actionStats,
    createApi: createApi,
  };
  var globalApi = createApi();
  root.LitDedup = exposed;
  Object.keys(globalApi).forEach(function (k) { root.LitDedup[k] = globalApi[k]; });
  root.litOpenDedup = function () { return globalApi.open(); };
  if (typeof module !== 'undefined' && module.exports) module.exports = exposed;
})(typeof window !== 'undefined' ? window : globalThis);
