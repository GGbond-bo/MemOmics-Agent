// Explicitly requested, session-bound two-arm review. Only opaque units, arm,
// optional opaque batch and a single numeric column enter the request.
(() => {
  'use strict';
  const opener = document.getElementById('study-review-toggle');
  if (!opener) return;
  const en = document.documentElement.lang.startsWith('en');
  const t = (zh, english) => en ? english : zh;
  const session = () => String(currentSid || '');
  const d3 = window.d3;
  const available = d3?.version === '7.9.0' && ['dsvFormat','scaleLinear','select','axisBottom','format']
    .every(k => typeof d3[k] === 'function');
  const demo = 'donor,group,score\n' + [
    'P01,Before,2.3','P02,Before,4.1','P03,Before,3.2','P04,Before,1.8','P05,Before,2.6','P06,Before,4.0',
    'P04,After,2.5','P06,After,4.9','P05,After,3.9','P02,After,3.7','P03,After,4.3','P01,After,3.4'
  ].join('\n');
  const repeat = 'donor,group,score\nD01,Control,2.2\nD01,Control,2.6\nD02,Control,3.1\nD03,Case,4.1\nD04,Case,3.5\nD05,Case,5.2';
  const synthetic = t('合成示例','Synthetic example');
  const same = t('请为每个角色选择不同的列。','Choose a different column for each field.');
  const dialog = document.createElement('dialog');
  dialog.id = 'study-review';
  dialog.setAttribute('aria-labelledby','sr-heading');
  document.body.append(dialog);
  const by = name => document.getElementById('sr-' + name);
  const node = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = 'sr-' + cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const field = (key, title) => '<label>' + title + '<select id="sr-' + key + '"></select></label>';
  const button = (key,title) => '<button type="button" id="sr-' + key + '">' + title + '</button>';
  // Static locale strings only. Never insert source cells or server strings as HTML.
  opener.textContent = t('比较复核','Compare groups');
  dialog.innerHTML = '<header><div><h2 id="sr-heading">' + t('比较复核','Compare two groups') +
    '</h2><small>' + t('一个连续指标 · 以独立对象计数','One continuous outcome · counts by independent unit') +
    '</small></div>' + button('close','×') + '</header>' +
    '<div class="sr-grid"><section class="sr-source"><div class="sr-bar"><h3>' + t('导入数据','Source table') + '</h3>' +
    button('file-button',t('选择文件','Open file')) + button('clear',t('清空','Clear')) +
    '<input id="sr-file" type="file" accept=".csv,.tsv,.txt" hidden></div>' +
    '<textarea id="sr-data" autocomplete="off" spellcheck="false" aria-label="' + t('原始表格','Table') +
    '" placeholder="' + t('粘贴 CSV 或 TSV，首行为列名&#10;供者,组别,指标&#10;P01,对照,2.3','Paste CSV or TSV with headers&#10;donor,group,score&#10;P01,Before,2.3') + '"></textarea>' +
    '<div class="sr-bar"><small>' + t('合成示例','Try a demo') + '</small>' + button('paired-demo',t('配对前后','Paired')) +
    button('duplicate-demo',t('重复供者','Duplicate ID')) + '</div>' +
    '<div class="sr-bar sr-rule"><h3>' + t('确认设计','Check design') + '</h3><span id="sr-rows"></span></div>' +
    '<div class="sr-fields">' + field('unit',t('独立对象 ID','Independent unit ID')) + field('group',t('分组','Group')) +
    field('value',t('连续指标','Continuous outcome')) + field('batch',t('批次（可选）','Batch (optional)')) +
    field('a',t('A · 参照组','A · Reference')) + field('b',t('B · 比较组','B · Comparison')) +
    '</div><div class="sr-bar"><label class="sr-mode">' + t('比较方式','Design') +
    '<select id="sr-design"><option value="">' + t('请选择','Choose') + '</option><option value="independent">' +
    t('独立两组','Independent') + '</option><option value="paired">' + t('同一对象配对','Paired by ID') +
    '</option></select></label><strong>' + t('均值差 B − A','Mean difference B − A') + '</strong></div>' +
    '<div id="sr-confirm-wrap" hidden><label style="display:block"><input type="checkbox" id="sr-confirm"> ' +
    t('未识别到供者列。我已核对所选 ID 代表独立对象，同一对象多次取样使用同一 ID。','No recognized subject column. I verified the selected ID identifies independent units and repeats use the same ID.') +
    '</label></div><p id="sr-error" role="alert"></p>' + button('run', t('在本机复核','Review locally')) +
    '<small>' + t('只将匿名编号、A/B 分组、批次编码和数值交给本机服务。不会发送给模型或保存原表。','Only coded units, A/B arms, coded batches and values go to the local service. No model calls or table storage.') +
    '</small></section><section class="sr-results"><div id="sr-output" aria-live="polite"></div>' +
    '<div id="sr-actions" hidden><div class="sr-bar">' + button('append',t('摘要加入草稿','Add summary to draft')) +
    button('json',t('复核报告 JSON','Report JSON')) + button('svg',t('导出 SVG','Export SVG')) +
    '</div><small>' + t('草稿和导出仅用 A、B 表示两组。草稿不会自动发送。','Drafts and exports use A and B, without source labels. Drafts are never sent automatically.') +
    '</small></div></section></div>';
  by('close').setAttribute('aria-label', t('关闭','Close'));
  const pick = t('请选择','Choose');
  const noBatch = t('未提供批次','No batch supplied');
  const columns = ['unit','group','value','batch'];
  const setters = [...columns,'a','b','design'];
  const choose = (key, items, idx='') => {
    const select = by(key);
    select.replaceChildren(new Option(key === 'batch' ? noBatch : pick,''),
      ...items.map((item,i) => new Option(item,String(i))));
    select.value = String(idx);
    select.disabled = !items.length;
  };
  const normalized = s => s.normalize('NFKC').trim().toLowerCase();
  const name = s => normalized(s).replace(/[\s_.-]/g,'');
  const isUnit = s => /^(?:donor|patient|subject|participant|individual|person|animal|pair|paired|供者|供体|患者|病人|受试者|个体|参与者|配对|对象)(?:id|no|编号|号)?$/.test(name(s));
  const isSubunit = s => /^(?:row|index|library|barcode|cellbarcode|cell|spot|nucleus|行|细胞|细胞核|文库|条形码)(?:id|no|编号|号)?$/.test(name(s));
  const isBatch = s => /^(?:batch|lane|批次)(?:id|no|编号|号)?$/.test(name(s));
  const invalid = s => !s || /^(?:na|<na>|n\/a|nan|null|none|undefined|missing|n\.a\.|[.-]|未填|缺失|未知)$/i.test(normalized(s)) ||
    /[\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\ufeff]/.test(s);
  const lineError = (i,msg) => Error(t('第 ' + (i+2) + ' 行 · ','Row ' + (i+2) + ' · ') + msg);
  function parse(raw) {
    if (!available) throw Error(t('本地 D3 7.9.0 不可用，请先检查安装。','Local D3 7.9.0 is unavailable.'));
    if (raw.length > 500000) throw Error(t('表格过大，最多 50 万字符。','Maximum 500,000 characters.'));
    const lines = raw.replace(/^\uFEFF/,'').replace(/\r\n?/g,'\n').replace(/\n$/,'').split('\n');
    if (lines.length < 2 || lines.length > 2001) throw Error(t('请输入表头和 1–2000 行数据。','Supply a header and 1–2,000 rows.'));
    const sep = lines[0].includes('\t') ? '\t' : ',';
    const field = '(?:"(?:[^"]|"")*"|[^"' + sep + ']*)';
    const pattern = new RegExp('^' + field + '(?:' + sep + field + ')*$');
    lines.forEach((s,i) => {
      if (!s.trim() || !pattern.test(s)) throw lineError(i-1,t('空行、跨行字段或引号不匹配。','Blank line, multiline field or malformed quotes.'));
    });
    const [headers,...rows] = d3.dsvFormat(sep).parseRows(lines.join('\n'));
    if (headers.length < 3 || headers.length > 64 || headers.some(h => !h.trim() || h.length > 120) ||
        new Set(headers.map(normalized)).size !== headers.length)
      throw Error(t('需要 3–64 个不同的非空列名，每个不超过 120 字符。','Use 3–64 distinct nonempty headers of up to 120 characters.'));
    rows.forEach((r,i) => {
      if (r.length !== headers.length) throw lineError(i,t('列数与表头不符。','Unexpected number of columns.'));
    });
    if (rows.length !== lines.length - 1) throw Error(t('未读取全部数据，请检查格式。','Unable to read every row.'));
    return {headers,rows};
  }
  function labels(rows,col) {
    const seen = new Map();
    rows.forEach((r,i) => {
      const key = r[col];
      if (invalid(key) || key !== key.trim() || key.length > 120)
        throw lineError(i,t('所选标识、组别或批次缺失、超长或含首尾空格。','Missing, long or padded ID, group or batch.'));
      const k = normalized(key);
      if (seen.has(k) && seen.get(k) !== key)
        throw lineError(i,t('出现仅大小写或字符宽度不同的标识，请先统一。','Ambiguous spelling or capitalization. Standardize labels first.'));
      seen.set(k,key);
    });
    return [...seen.values()];
  }
  let table, groups, revision = 0, controller, report, sourceSession = '', example = false;
  function clearResult() {
    revision++;
    controller?.abort();
    report = null;
    by('output').replaceChildren();
    by('actions').hidden = true;
    by('run').disabled = true;
    by('run').textContent = t('在本机复核','Review locally');
    by('error').textContent = '';
  }
  function explain() {
    const out = by('output');
    out.append(node('h3','',t('复核内容','What this checks')));
    [
      [t('独立重复','Independent units'),t('同一供者的多个细胞或样本不能算作多位供者。请选代表独立对象的 ID。','Multiple samples or cells from one person do not represent multiple people. Choose the independent unit ID.')],
      [t('配对与批次','Pairs and batches'),t('配对按 ID 对齐。若组别和批次完全重合，将无法区分两者的影响。','Pairs are matched by ID. A batch that perfectly predicts the group can obscure the effect.')],
      [t('差异有多大','Effect and uncertainty'),t('适用时给出均值差及 95% 置信区间，并检查逐一排除对象后方向是否改变。','Where appropriate, review the mean difference, 95% CI and sensitivity to leaving out one unit at a time.')]
    ].forEach(([title,info],i) => {
      const row=node('div','guide');
      row.append(node('span','number',String(i+1)),node('strong','',title),node('p','muted',info));
      out.append(row);
    });
    out.append(node('p','muted',t('仅限预先指定的单个连续指标。请勿用原始测序计数或逐个筛选多个指标。','For one prespecified continuous outcome. Do not use raw sequencing counts or screen multiple outcomes one at a time.')));
  }
  function bindColumns() {
    const {headers} = table;
    const pickOne = test => {
      const hits = headers.map((h,i) => test(h) ? i : -1).filter(i => i >= 0);
      return hits.length === 1 ? hits[0] : '';
    };
    const map = {
      unit:headers.some(isUnit) ? pickOne(isUnit) : pickOne(h => name(h)==='id'),
      group:pickOne(h => /^(?:arm|group|condition|groupid|分组|组别|条件|组)$/.test(name(h))),
      value:pickOne(h => /^(?:score|value|outcome|指标|得分|评分|数值)$/.test(name(h))),
      batch:pickOne(isBatch)
    };
    for (const k of columns) choose(k,headers,map[k]);
  }
  function payload() {
    if (!table) throw Error(t('请先导入数据。','Please import a table.'));
    const {rows,headers} = table;
    const indexes = columns.map(k => by(k).value === '' ? -1 : +by(k).value);
    const [unit,group,value,batch] = indexes;
    const chosen = indexes.filter(i => i>=0);
    if (headers.filter(isUnit).length>1)
      throw Error(t('存在多个独立对象列。请核对并仅保留一个明确的独立对象 ID 列后重新导入。','Multiple subject columns. Verify and import again with one independent unit column.'));
    if (headers.filter(isBatch).length>1)
      throw Error(t('存在多个批次列。请明确批次定义并仅保留一个批次列后重新导入。','Multiple batch columns. Resolve the batch definition before importing again.'));
    if (!headers.some(isUnit) && headers.some(isSubunit))
      throw Error(t('发现细胞、文库或行编号等非独立列。请提供真实独立对象列（如 donor_id）后重新导入。','Subunit IDs were detected. Include a genuine independent unit column such as donor_id before importing again.'));
    if (unit<0 || group<0 || value<0) throw Error(t('请选择独立对象、分组和指标列。','Select unit, group and outcome columns.'));
    if (new Set(chosen).size !== chosen.length) throw Error(same);
    if ((headers.some(isUnit) && !isUnit(headers[unit])) || isSubunit(headers[unit]) || isBatch(headers[unit]))
      throw Error(t('请选择真正的独立对象 ID，例如供者编号。不能用行号或细胞编号替代。','Choose an independent unit such as donor ID, not row numbers or cells.'));
    if (!headers.some(isUnit)) {
      by('confirm-wrap').hidden=false;
      if (!by('confirm').checked)
        throw Error(t('样本编号未必代表独立对象，请核对后勾选确认。','A sample ID may not represent an independent unit. Check and confirm.'));
    }
    if (headers.some(isBatch) && (batch<0 || !isBatch(headers[batch])))
      throw Error(t('已识别批次列，请指定后再复核。','A batch column was detected. Map it before continuing.'));
    const units = new Map(labels(rows,unit).sort().map((s,i)=>[s,'u'+(i+1)]));
    const batches = batch<0 ? null : new Map(labels(rows,batch).sort().map((s,i)=>[s,'b'+(i+1)]));
    rows.forEach((r,i)=>{
      const v=r[value].trim();
      if (v.length>64 || !/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(v) || !Number.isFinite(Number(v)) ||
          Math.abs(Number(v))>1e100 || (Number(v)!==0 && Math.abs(Number(v))<1e-100) ||
          (Number(v)===0 && /[1-9]/.test(v.split(/e/i)[0])))
        throw lineError(i,t('指标缺失、非数值或超出数值范围。','Missing, invalid or out-of-range outcome.'));
    });
    if (groups.length!==2) throw Error(t('请提供恰好两个组，不会自动删除其他组。','Provide exactly two groups. No rows are excluded automatically.'));
    if (by('a').value==='' || by('b').value==='' || by('a').value===by('b').value)
      throw Error(t('请指定不同的参照组和比较组。','Select distinct reference and comparison groups.'));
    if (!by('design').value) throw Error(t('请确认是独立两组还是同一批对象的配对比较。','Confirm independent or paired design.'));
    return {design:by('design').value,rows:rows.map(r => {
      return {unit:units.get(r[unit]),arm:r[group]===groups[+by('a').value]?'A':'B',value:r[value].trim(),batch:batches?.get(r[batch])||''};
    })};
  }
  function update(key, preset) {
    clearResult();
    by('confirm-wrap').hidden=true;
    if (key==='data' || key==='unit') by('confirm').checked=false;
    explain();
    try {
      if (key==='data') {
        table = null;
        by('rows').textContent = '';
        for (const k of [...columns,'a','b']) choose(k,[]);
        by('design').value = preset || '';
        if (!by('data').value) return;
        table = parse(by('data').value);
        bindColumns();
        by('rows').textContent = (example ? synthetic+' · ':'') + table.rows.length + t(' 行',' rows');
      }
      if (key==='data' || key==='group') {
        groups = [];
        for (const k of ['a','b']) choose(k,[]);
        if (by('group').value!=='') {
          const levels = labels(table.rows,+by('group').value);
          if (levels.length===2) groups = levels;
          choose('a',groups,preset?0:'');
          choose('b',groups,preset?1:'');
        }
      }
      if ((key==='a' || key==='b') && by(key).value!=='' && groups.length===2)
        by(key==='a'?'b':'a').value = by(key).value==='0'?'1':'0';
      if (!sourceSession || sourceSession !== session())
        throw Error(t('请先选择会话，再打开比较复核。','Choose a chat first, then open the review.'));
      payload();
      by('run').disabled = false;
    } catch(e) { by('error').textContent = e.message; }
  }

  const fmt = n => Number.isFinite(n) ? String(+n.toPrecision(5)) : '—';
  const comparison = () => ['a','b'].map(k => groups[+by(k).value]);
  const method = r => r.method==='Welch' ? t('Welch 双侧 t 检验','Welch two-sided t test') : t('双侧配对 t 检验','Paired two-sided t test');
  const counts = c => t('独立对象 ','Units ') + c.units+' · A '+c.A+' / B '+c.B+
    (c.pairs ? t(' · 完整配对 ',' · Complete pairs ')+c.pairs : '')+
    (c.batches ? t(' · 批次 ',' · Batches ')+c.batches : t(' · 未提供批次',' · Batch unknown'));
  function sensitivity(r) {
    const s = r.sensitivity;
    if (!s) return t('未完成逐一排除检查。','Leave-one-out analysis unavailable.');
    return t('逐一排除 '+s.tested+' 个对象后，均值差范围为 ','Leaving out each of '+s.tested+' units in turn, the mean difference ranged from ')+
      fmt(s.min)+t(' 至 ',' to ')+fmt(s.max)+t('。','.') + (s.changed ?
      t('方向发生变化，请复核个别对象的影响。',' Direction changed. Check influential observations.') :
      t('方向未变，仍需独立验证。',' Direction remained unchanged. Independent validation is still needed.'));
  }
  function effectPlot(r) {
    const w=510, h=148, axis=99;
    const x = d3.scaleLinear().domain([Math.min(0,r.ci_low),Math.max(0,r.ci_high)]).nice(5).range([53,457]);
    const svg = d3.select(document.createElementNS('http://www.w3.org/2000/svg','svg'))
      .attr('xmlns','http://www.w3.org/2000/svg').attr('role','img').attr('viewBox','0 0 '+w+' '+h)
      .attr('width',w).attr('height',h).attr('font-family','Arial, sans-serif');
    const title = t('均值差 B − A','Mean difference B − A')+'   '+fmt(r.difference)+'   ·   95% CI ['+fmt(r.ci_low)+', '+fmt(r.ci_high)+']';
    svg.attr('aria-label',title).append('title').text(title);
    svg.append('rect').attr('width',w).attr('height',h).attr('rx',10).attr('fill','#fff');
    const label=(xPos,y,text,size,fill) => svg.append('text').attr('x',xPos).attr('y',y).attr('font-size',size).attr('fill',fill).text(text);
    label(16,23,title,13,'#193854').attr('font-weight',600);
    const line=(x1,x2,y1,y2,color,width) => svg.append('line').attr('x1',x1).attr('x2',x2).attr('y1',y1)
      .attr('y2',y2).attr('stroke',color).attr('stroke-width',width);
    line(x(0),x(0),34,axis,'#708294',1.2).attr('stroke-dasharray','4 3');
    const ink='#176b87';
    line(x(r.ci_low),x(r.ci_high),65,65,ink,3).attr('data-role','ci');
    for (const v of [r.ci_low,r.ci_high]) line(x(v),x(v),57,73,ink,2);
    svg.append('circle').attr('cx',x(r.difference)).attr('cy',65).attr('r',6).attr('fill',ink).attr('stroke','#fff');
    svg.append('g').attr('transform','translate(0,'+axis+')').attr('color','#526c82')
      .call(d3.axisBottom(x).ticks(4,'.3~g').tickSizeOuter(0)).attr('font-size',12);
    label(16,139,method(r)+(example ? '  ·  '+synthetic : ''),12,'#54667a');
    return svg.node();
  }
  function valid(data, body) {
    const c=data?.counts, r=data?.result;
    return ['blocked','review','complete'].includes(data?.status) && data.design===body.design &&
      c?.rows===body.rows.length && ['units','A','B','pairs','batches'].every(k => Number.isInteger(c[k]) && c[k]>=0) &&
      Array.isArray(data.issues) && data.issues.every(i => typeof i.message==='string' && typeof i.english==='string') &&
      typeof data.provenance?.sha256==='string' && Array.isArray(data.provenance.functions) && !!data.provenance.packages &&
      (r===null ? data.status!=='complete' :
        data.status!=='blocked' && ['mean_a','mean_b','difference','ci_low','ci_high','p_value'].every(k => Number.isFinite(r?.[k])) &&
        r.ci_low<=r.difference && r.difference<=r.ci_high && r.p_value>=0 && r.p_value<=1 &&
        (r.sensitivity===null || ['tested','min','max','changed'].every(k=>r.sensitivity[k]!=null)));
  }
  const issue = i => en ? i.english : i.message;
  function show(data) {
    const out=by('output'), {result:r,provenance:prov}=data;
    const [a,b]=comparison();
    out.replaceChildren();
    const header=node('div','bar');
    header.append(node('h3','',t('复核结果','Review')),node('span','badge '+data.status,
      data.status==='blocked' ? t('已停止','Stopped') : data.status==='review' ? t('需复核','Review needed') : t('已计算','Computed')));
    out.append(header,node('p','mapping',(example ? synthetic+' · ':'')+'A = '+a+'   /   B = '+b+'   ·   '+table.headers[+by('value').value]),
      node('p','muted',counts(data.counts)));
    if (r && !en && data.summary) out.append(node('p','summary',data.summary));
    if (r) {
      const stats=node('div','stats');
      for (const [label,v] of [[t('A 组均值','Mean A'),r.mean_a],[t('B 组均值','Mean B'),r.mean_b],['P',r.p_value]]) {
        const metric=node('div','metric');
        metric.append(node('small','',label),node('strong','',fmt(v)));
        stats.append(metric);
      }
      out.append(stats,effectPlot(r),node('p','',sensitivity(r)));
    } else out.append(node('strong','',t('未得到可用的检验结果。请先核对下列问题。','No usable test result. Check the issues below.')));
    for (const i of data.issues) out.append(node('p','issue '+i.level,issue(i)));
    const methods=node('details','proof');
    methods.append(node('summary','',t('复核依据与软件版本','Method and provenance')),
      node('p','',Object.entries(prov.packages).map(([k,v])=>k+' '+v).join(' · ')),
      node('p','',prov.functions.join(' · ')),
      node('small','',t('匿名输入 SHA-256 ','Coded input SHA-256 ')+prov.sha256));
    out.append(methods);
    by('actions').hidden=false;
    by('svg').hidden=!r;
    if (matchMedia('(max-width:780px)').matches) out.scrollIntoView({block:'start'});
  }
  async function review() {
    if (!session() || sourceSession!==session()) return reset();
    clearResult();
    const token=revision;
    const live=()=> token===revision && sourceSession===session() && dialog.open;
    by('run').textContent=t('正在复核…','Reviewing…');
    controller=new AbortController();
    try {
      const body=payload();
      const response=await fetch('/api/sessions/'+encodeURIComponent(sourceSession)+'/study-review',{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),
        cache:'no-store',signal:controller.signal
      });
      if (!response.ok) throw Error();
      const data=await response.json();
      if (!live()) return;
      if (!valid(data,body)) throw Error();
      show(data);
      report=data;
    } catch {
      if (!live()) return;
      by('actions').hidden=true;
      by('output').replaceChildren();
      by('error').textContent=t('未获得完整复核结果。请检查本机连接、当前会话和数据格式后重试。','No complete review received. Check the local connection, current session and data format, then retry.');
    } finally {
      if (live()) {
        by('run').disabled=false;
        by('run').textContent=t('重新复核','Review again');
      }
    }
  }
  function download(text, ext, type) {
    if (!report || sourceSession!==session()) return;
    const link=node('a');
    link.download='group-review'+(example?'-demo':'')+'.'+ext;
    link.href=URL.createObjectURL(new Blob([text],{type}));
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),2000);
  }
  by('json').onclick=()=>{
    if (!report) return;
    download(JSON.stringify({...report,synthetic:example,contrast:'B - A'},null,2),'json','application/json');
  };
  by('svg').onclick=()=>{
    if (report?.result) download(new XMLSerializer().serializeToString(by('output').querySelector('svg')),'svg','image/svg+xml');
  };
  by('append').onclick=()=>{
    if (!report || sourceSession!==session()) return;
    const input=document.getElementById('input'),r=report.result;
    const text=[
      (example?'【'+synthetic+'】':'')+t('本机复核 · ','Local review · ')+(report.design==='paired'?t('配对','Paired'):t('独立两组','Independent'))+' · '+counts(report.counts),
      r ? method(r)+' · B − A = '+fmt(r.difference)+' · 95% CI ['+fmt(r.ci_low)+', '+fmt(r.ci_high)+'] · P = '+fmt(r.p_value) :
        t('未得到可用的检验结果。','No usable test result.'),
      ...(r ? [sensitivity(r)] : []), ...report.issues.map(issue),
      t('请解释以上记录能支持什么、还需核对什么。不要推测 A、B 的实际含义，不要执行分析。','Explain the evidence and remaining checks. Do not infer group identities or run analysis.')
    ].join('\n');
    if (!input.value.includes(text)) {
      input.value+=(input.value?'\n\n':'')+text;
      input.dispatchEvent(new Event('input',{bubbles:true}));
    }
    dialog.close();
    input.focus();
    input.setSelectionRange(input.value.length,input.value.length);
    input.scrollTop=input.scrollHeight;
  };
  const replace=()=>!by('data').value || confirm(t('替换当前表格并清除本次复核结果？','Replace current table and clear its review?'));
  function load(value,preset='') {
    by('data').value=value;
    example=!!preset;
    update('data',preset);
  }
  by('file-button').onclick=()=>by('file').click();
  by('file').onchange=async()=>{
    const file=by('file').files[0];
    by('file').value='';
    if (!file || !replace()) return;
    clearResult();
    const token=revision;
    try {
      if (file.size>500000) throw Error();
      const value=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
      if (token===revision && dialog.open && sourceSession===session()) load(value);
    } catch {
      if (token!==revision) return;
      by('error').textContent=t('请提供 500 KB 以内的 UTF-8 CSV 或 TSV 文件。','Select a UTF-8 CSV or TSV file up to 500 KB.');
    }
  };
  by('paired-demo').onclick=()=>{if(replace()) load(demo,'paired');};
  by('duplicate-demo').onclick=()=>{if(replace()) load(repeat,'independent');};
  by('clear').onclick=()=>{if(replace()) load('');};
  let fullReplacement=false;
  by('data').onbeforeinput=e=>{
    const input=e.target;
    fullReplacement=example && e.inputType?.startsWith('insert') && input.selectionStart===0 && input.selectionEnd===input.value.length;
  };
  by('data').oninput=()=>{
    const value=by('data').value;
    if (!value || (fullReplacement && ![demo,repeat].some(source=>source.split('\n').slice(1).some(row=>value.includes(row))))) example=false;
    fullReplacement=false;
    update('data');
  };
  for (const k of [...setters,'confirm']) by(k).onchange=()=>update(k);
  by('run').onclick=review;
  by('close').onclick=()=>dialog.close();
  dialog.addEventListener('close',()=>{
    if (controller && !report && !dialog.open) update('reopen');
  });
  function reset() {
    if (dialog.open) dialog.close();
    sourceSession='';
    load('');
  }
  opener.onclick=()=>{
    if (session()!==sourceSession) reset();
    sourceSession=session();
    dialog.showModal();
    if (!sourceSession) by('error').textContent=t('请先选择会话。','Select a chat first.');
    if (!available) by('error').textContent=t('本地 D3 7.9.0 不可用，请先检查安装。','Local D3 7.9.0 is unavailable.');
  };
  window.StudyReview={reset};
  reset();
})();
