// Local D3 distribution from the locked npm release. No chart data goes into chat or localStorage.
(() => {
  'use strict';
  const en = typeof document !== 'undefined' && document.documentElement.lang.startsWith('en');
  const tr = (zh,english) => en ? english : zh;
  const release = '7.9.0';
  const required = ['dsvFormat','group','index','difference','median','extent','scaleLinear','scalePoint','range'];
  const library = typeof document === 'undefined' ? require('./vendor/d3/d3.min.js') : window.d3;
  // Retain the actual published functions. Neither network fallback nor an
  // approximate reimplementation is allowed when the dependency is unavailable.
  const d3 = library?.version === release && required.every(key => typeof library[key] === 'function')
    ? Object.freeze(Object.fromEntries(['version',...required].map(key => [key,library[key]]))) : null;
  const engine = d3 ? 'D3 ' + d3.version + ' · d3.group / index / difference · d3.median · d3.scaleLinear / scalePoint' :
    tr('无法加载完整的 D3 7.9.0，已停止制图。请检查本地组件。','D3 7.9.0 is missing or incompatible. Plotting is disabled. Check the local assets.');
  function requireEngine() {
    if (!d3) throw Error(engine);
  }
  const palettes = {
    coast:['#2365a5','#cd542e','#008378','#8360a4','#ad7200','#925474','#5b782e','#525968'],
    orchard:['#14796f','#90518e','#497fbd','#bf6426','#9f3d5a','#497032','#866441','#414960'],
    ink:Array(8).fill('#314357')
  };
  const defaults = {version:1,width:120,palette:'coast',radius:2.7};
  function style(raw) {
    const obj = JSON.parse(raw);
    if (!obj || obj.version !== 1 || ![89,120,173].includes(obj.width) ||
        !Object.keys(palettes).includes(obj.palette) || ![2,2.7,3.5].includes(obj.radius) ||
        Object.keys(obj).some(k => !Object.hasOwn(defaults,k))) throw Error(tr('样式格式不正确。','Invalid style.'));
    return obj;
  }
  function parse(raw) {
    requireEngine();
    if (raw.length > 500000) throw Error(tr('表格超过 50 万字符。','Table exceeds 500,000 characters.'));
    const lines = raw.replace(/^\uFEFF/,'').replace(/\r\n?/g,'\n').replace(/\n$/,'').split('\n');
    if (lines.length < 2 || lines.length > 1001) throw Error(tr('请粘贴表头及 1–1000 行数据。','Paste a header and 1–1,000 rows.'));
    const delimiter = lines[0].includes('\t') ? '\t' : ',';
    // D3 intentionally tolerates malformed quotes. Require one full record
    // per line before parsing so every point keeps an unambiguous source line.
    const field = '(?:"(?:[^"]|"")*"|[^"' + delimiter + ']*)';
    const valid = new RegExp('^' + field + '(?:' + delimiter + field + ')*$');
    lines.forEach((line,i) => {
      if (!line || (line.includes('"') && !valid.test(line)))
        throw Error(tr('空行、引号格式有误或含跨行字段，行 ','Blank row, invalid quotes or multiline field on line ') + (i+1));
    });
    const [headers,...rows] = d3.dsvFormat(delimiter).parseRows(lines.join('\n'), cells => cells.map(s => s.trim()));
    if (headers.length < 2 || headers.length > 64 || headers.some(h => !h) || new Set(headers).size !== headers.length)
      throw Error(tr('表头需要 2–64 列，列名不能空白或重复。','Use 2–64 unique, nonempty column names.'));
    rows.forEach((cells,i) => {
      if (cells.length !== headers.length) throw Error(tr('列数与表头不符，行 ','Column count differs from header on line ') + (i+2));
    });
    return {headers,rows};
  }
  function guessColumns(headers) {
    const isId = h => /^(?:id|subject|sample|patient|donor|participant|individual|编号|样本编号|供者编号|患者编号|受试者编号|(?:样本|患者|供者|受试者)[ _-]?id|(?:subject|sample|patient|donor|participant|individual|case|person|replicate|pair)[ _-]?id|.*[ _-]id)$/i.test(h);
    const id = headers.findIndex(isId);
    let group = headers.findIndex(h => /^(?:group|condition|treatment|分组|组别|组)$/i.test(h));
    let value = headers.findIndex(h => /^(?:value|score|measurement|response|outcome|数值|得分|评分|测量值)$/i.test(h));
    if (group < 0) group = headers.findIndex((h,i) => !isId(h) && i !== value);
    if (value < 0) value = headers.findIndex((h,i) => !isId(h) && i !== group);
    return {id,group,value};
  }
  function formatMedians(groups) {
    const rounded = groups.map(g => Number(g.median.toPrecision(15)));
    // Suppress floating arithmetic noise only if no distinct medians collapse.
    return new Set(rounded).size === new Set(groups.map(g => g.median)).size ?
      rounded : groups.map(g => g.median);
  }
  function summarize(table,g,v,id,paired) {
    requireEngine();
    const selected = id < 0 ? [g,v] : [g,v,id];
    if (selected.some(i => !table.headers[i]) || new Set(selected).size !== selected.length)
      throw Error(tr('请为不同字段选择不同列。','Map each field to a different column.'));
    if (paired && id < 0) throw Error(tr('配对连线需要选择 ID 列。','Choose an ID column for pairing.'));
    const observations = table.rows.map((row,index) => {
      const line = index + 2, name = row[g], raw = row[v], value = Number(raw);
      if (!name || /[\x00-\x1f\u007f]/.test(name) || (id >= 0 && !row[id]))
        throw Error(tr('分组或 ID 缺失或无效，行 ','Missing or invalid group or ID on line ') + line);
      if (!/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(raw) || !Number.isFinite(value) ||
          (value === 0 && /[1-9]/.test(raw.split(/e/i)[0])) || Math.abs(value)>1e100 || (value && Math.abs(value)<1e-100))
        throw Error(tr('数值缺失、格式非法或超出范围，行 ','Missing, invalid or out-of-range value on line ') + line);
      return {name,line,value,raw,key:id < 0 ? line : row[id]};
    });
    const groups = d3.group(observations,p => p.name);
    if (groups.size > 8) throw Error(tr('本版支持 1–8 组。','This version supports 1–8 groups.'));
    const list = Array.from(groups,([name,points]) => {
      const key = p => p.key;
      let ids;
      try { ids = d3.index(points,key); }
      catch (error) {
        const duplicates = Array.from(d3.group(points,key).values()).find(bucket => bucket.length > 1);
        if (!duplicates) throw error;
        throw Error(tr('组内 ID 重复，行 ','Duplicate ID within a group on lines ') + duplicates[0].line + ' / ' + duplicates[1].line);
      }
      return {name,points,ids,median:d3.median(points,p => p.value)};
    });
    if (paired && (list.length !== 2 || d3.difference(list[0].ids.keys(),list[1].ids.keys()).size ||
        d3.difference(list[1].ids.keys(),list[0].ids.keys()).size))
      throw Error(tr('配对需恰好两组且 ID 完整对应。请核对原表或关闭连线。','Pairing requires two groups with identical ID sets. Check the table or turn off pairing.'));
    return list;
  }
  function scale(points) {
    requireEngine();
    const [min,max] = d3.extent(points);
    const span = max-min || Math.abs(min)*0.25 || 1;
    if (span < Math.max(Math.abs(min),Math.abs(max))*1e-11)
      throw Error(tr('数值精度过高，请先调整单位。','Rescale the values for greater precision.'));
    const linear = d3.scaleLinear().domain([min-span*.08,max+span*.08]).nice(4);
    const [low,high] = linear.domain();
    return {low,high,ticks:linear.ticks(4),linear};
  }
  // Allocate one horizontal offset per pair. Reserve space at both endpoints
  // so that close follow-up values stay visible even if baselines are far apart.
  function offsetFor(p,prior,radius,pitch) {
    const step = radius*2.25;
    const neighbors = prior.filter(q => Math.abs(p.y-q.y)<step ||
      (p.pairY != null && Math.abs(p.pairY-q.pairY)<step));
    const slots = Math.floor(pitch*.33/step);
    const order = [0];
    for (let j=1;j<=slots;j++) order.push(j,-j);
    const best = order.find(j => neighbors.every(q => Math.abs(q.dx-j*step)>=step*.95));
    return (best ?? order[prior.length%order.length])*step;
  }
  if (typeof document === 'undefined') {
    module.exports = {parse,summarize,style,scale,guessColumns,formatMedians,offsetFor};
    return;
  }

  const dialog = document.createElement('dialog');
  dialog.id = 'figure-studio';
  dialog.setAttribute('aria-labelledby','fs-title');
  document.body.append(dialog);
  const field = (label,id) => '<label>'+label+'<select id="fs-'+id+'"></select></label>';
  // This markup contains only application strings. Data is inserted through DOM methods.
  dialog.innerHTML =
    '<header><div><h2 id="fs-title">'+tr('科研制图','Figure studio')+'</h2><span>'+tr('分组散点 · 中位数 · 可选配对','Grouped points · medians · optional pairs')+'</span></div>'+
    '<button id="fs-close" aria-label="'+tr('关闭','Close')+'">×</button></header>'+
    '<div class="fs-layout"><div class="fs-tools"><div class="fs-row"><strong>'+tr('01　原始数据','01　Source data')+'</strong>'+
    '<div class="fs-row"><button id="fs-clear">'+tr('清空表格','Clear')+'</button>'+
    '<button id="fs-example">'+tr('试用合成示例','Try synthetic data')+'</button></div></div>'+
    '<textarea aria-label="CSV / TSV" id="fs-data" autocomplete="off" spellcheck="false" placeholder="'+tr('粘贴含表头的 CSV 或 Excel 表格，每行一个观测值。','Paste CSV or TSV with headers and one observation per row.')+'"></textarea>'+
    '<small>'+tr('仅在本页处理，切换会话或刷新会清空。','Local only. Changing chat or reloading clears the table.')+'</small>'+
    '<small id="fs-demo" hidden>'+tr('合成示例模式。粘贴真实数据前，请先清空表格，移除图上的示例标记。','Synthetic mode. Clear the table before pasting real data to remove the example label.')+'</small>'+
    '<div class="fs-cols">'+field(tr('分组','Group'),'group')+field(tr('数值','Value'),'value')+field('ID','id')+'</div>'+
    '<label class="fs-check"><input id="fs-paired" type="checkbox">'+tr('按 ID 连接两组配对观测','Connect pairs across two groups by ID')+'</label>'+
    '<strong>'+tr('02　图形样式','02　Appearance')+'</strong><label>'+tr('纵轴标题与单位','Y-axis label and unit')+
    '<input id="fs-axis" type="text" autocomplete="off"></label><div class="fs-cols">'+field(tr('配色','Palette'),'palette')+
    field(tr('宽度','Width'),'width')+field(tr('点半径','Radius'),'radius')+'</div>'+
    '<div class="fs-row">'+field(tr('图内标注','Figure labels'),'language')+
    '<label class="fs-check"><input id="fs-hide-legend" type="checkbox">'+tr('隐藏图内脚注','Hide chart footnote')+'</label></div>'+
    '<details><summary>'+tr('复用样式','Reuse style')+'</summary><small>'+tr('只记录配色、宽度与点大小。粘贴样式 JSON 后点应用。','Only palette, width and point size. Paste style JSON and apply.')+'</small>'+
    '<textarea id="fs-style" aria-label="Style JSON" spellcheck="false" autocomplete="off"></textarea><div class="fs-row"><button id="fs-apply">'+tr('应用样式','Apply style')+
    '</button><button id="fs-save-style">'+tr('导出样式 JSON','Save style JSON')+'</button></div><small id="fs-style-status" role="status"></small></details></div>'+
    '<div class="fs-canvas"><div class="fs-row"><strong>'+tr('矢量预览','Vector preview')+'</strong><span id="fs-size"></span></div>'+
    '<div id="fs-preview"></div><div id="fs-inspect" aria-live="polite"></div><div id="fs-status" role="status"></div><small id="fs-engine"></small>'+
    '<div class="fs-row"><small>'+tr('行数不等于独立样本量。未做统计检验。','Row counts are not independent sample sizes. No significance tests.')+
    '</small><button id="fs-export">'+tr('导出 SVG','Export SVG')+'</button></div></div></div>';
  const by = key => dialog.querySelector('#fs-'+key);
  by('engine').textContent = engine;
  const setOptions = (key,options) => by(key).replaceChildren(...options.map(([value,label]) => new Option(label,value)));
  setOptions('width',[89,120,173].map(x => [x,x+' mm']));
  setOptions('language',[['en','English'],['zh','中文']]);
  setOptions('palette',[['coast',tr('海岸','Coast')],['orchard',tr('果园','Orchard')],['ink',tr('墨色','Ink')]]);
  setOptions('radius',[2,2.7,3.5].map(x => [x,x+' pt']));
  const sample = 'ID\tGroup\tScore\n'+[4.1,5.3,5.6,6.8,5.1,4.5,5.9,6.4].map((x,i) =>
    'D0'+(i+1)+'\tBefore\t'+x+'\nD0'+(i+1)+'\tAfter\t'+[5.7,6.2,7.6,6.1,7.0,5.4,7.1,8.3][i]).join('\n');
  const exampleRows = new Set(d3 ? parse(sample).rows.map(row => JSON.stringify(row)) : []);
  const readStyle = () => ({version:1,width:+by('width').value,palette:by('palette').value,radius:+by('radius').value});
  function applyStyle(s) {
    for (const key of ['width','palette','radius']) by(key).value = s[key];
    by('style').value = JSON.stringify(readStyle());
    by('style-status').textContent = '';
  }
  const context = document.createElement('canvas').getContext('2d');
  const sizeOf = (s,size=8) => { context.font = size+'px Arial, sans-serif'; return context.measureText(s).width; };
  const NS = 'http://www.w3.org/2000/svg';
  function chart(groups,s,axis,paired,demo,zh,hideLegend) {
    const w = s.width*72/25.4, h = Math.min(290,Math.max(216,w*.72));
    const svg = document.createElementNS(NS,'svg');
    svg.setAttribute('viewBox',[0,0,w,h].join(' '));
    svg.setAttribute('width',s.width+'mm');
    svg.setAttribute('height',(h*25.4/72).toFixed(3)+'mm');
    svg.setAttribute('font-family','Arial, sans-serif');
    svg.setAttribute('font-size','8');
    svg.setAttribute('fill','#182630');
    function node(tag,attrs,label) {
      const el = document.createElementNS(NS,tag);
      for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,String(v));
      if (label != null) el.textContent = label;
      svg.append(el);
      return el;
    }
    const line = (x1,y1,x2,y2,stroke='#263744',width=.7) =>
      node('line',{x1,y1,x2,y2,stroke,'stroke-width':width});
    const label = (x,y,caption,attrs={}) => node('text',{x,y,'text-anchor':'middle',...attrs},caption);
    node('metadata',{},engine);
    const {linear,ticks} = scale(groups.flatMap(g => g.points.map(p => p.value)));
    const left = 28+Math.max(...ticks.map(n => sizeOf(String(n)))), right=w-14, top=15;
    const bottom = h-(hideLegend && !demo ? 33 : 52);
    const rowCount = n => n+(zh ? ' 行' : n === 1 ? ' row' : ' rows');
    const X = d3.scalePoint().domain(d3.range(groups.length)).range([left,right]).padding(.5);
    const pitch = X.step();
    if (sizeOf(axis,9)>bottom-top || pitch<27 || groups.some(g => sizeOf(g.name)>pitch-6 || sizeOf(rowCount(g.points.length),7)>pitch-6))
      throw Error(tr('标签过长或组间距不足。请缩短标签、调整单位或增加图宽。','Labels exceed available space. Shorten labels, rescale or increase width.'));
    const Y = linear.range([bottom,top]);
    node('rect',{x:0,y:0,width:w,height:h,fill:'#ffffff'});
    for (const tick of ticks) {
      const y = Y(tick);
      line(left-3,y,left,y);
      label(left-6,y+2.7,tick,{'text-anchor':'end'});
      if (y<bottom) line(left,y,right,y,'#dfe5eb',.4);
    }
    line(left,top,left,bottom);
    line(left,bottom,right,bottom);
    label(0,0,axis,{transform:'translate(12 '+(top+bottom)/2+') rotate(-90)','font-size':9});
    const offsets = new Map();
    let crowded = false;
    for (const [i,group] of groups.entries()) {
      label(X(i),bottom+13,group.name,{'font-weight':600});
      label(X(i),bottom+23,rowCount(group.points.length),{'font-size':7,fill:'#465565'});
      const prior = [];
      for (const p of group.points) {
        p.y = Y(p.value);
        let dx = 0;
        if (paired && i === 1) dx = offsets.get(p.key);
        else {
          if (paired) p.pairY = Y(groups[1].ids.get(p.key).value);
          dx = offsetFor(p,prior,s.radius,pitch);
          offsets.set(p.key,dx);
        }
        p.dx = dx;
        p.x = X(i)+dx;
        if (prior.some(q => Math.hypot(q.dx-dx,q.y-p.y)<2*s.radius)) crowded = true;
        prior.push(p);
      }
    }
    if (paired) for (const p of groups[0].points) {
      const q = groups[1].ids.get(p.key);
      line(p.x,p.y,q.x,q.y,'#9eacbb',.7);
    }
    for (const [i,g] of groups.entries()) {
      const color = palettes[s.palette][i], mid = Y(g.median), arm = Math.min(23,pitch*.35);
      for (const p of g.points) {
        const point = node('circle',{cx:p.x,cy:p.y,r:s.radius,fill:color,stroke:'#ffffff','stroke-width':.55,tabindex:0});
        const caption = tr('原表第 ','Source line ')+p.line+tr(' 行','')+' · '+g.name+' · '+p.raw;
        point.setAttribute('aria-label',caption);
        const inspect = () => { by('inspect').textContent = caption; };
        for (const ev of ['mouseenter','focus','click']) point.addEventListener(ev,inspect);
      }
      line(X(i)-arm,mid,X(i)+arm,mid,'#ffffff',2.7);
      line(X(i)-arm,mid,X(i)+arm,mid,'#19232b',1.55);
    }
    const legend = zh ? (paired ? '配对观测' : '单个观测')+'  ·  横线为中位数' :
      (paired ? 'Paired observations' : 'Individual observations')+'   ·   Bar = median';
    const footnote = [demo && (zh ? '合成示例' : 'SYNTHETIC'), !hideLegend && legend].filter(Boolean).join('  /  ');
    if (footnote) label(w/2,h-9,footnote,{'font-size':7,fill:'#455565'});
    return {svg,crowded};
  }

  let previous = '', synthetic = false;
  function mapHeaders(headers) {
    const signature = JSON.stringify(headers);
    if (signature === previous) return;
    previous = signature;
    const options = headers.map((h,i) => [i,h]);
    const {id,group,value} = guessColumns(headers);
    setOptions('group',[[-1,tr('请选择','Select')],...options]);
    setOptions('value',[[-1,tr('请选择','Select')],...options]);
    setOptions('id',[[-1,tr('未指定','None')],...options]);
    by('id').value = id;
    by('group').value = group;
    by('value').value = value;
    by('axis').value = '';
  }
  function update() {
    const demo = synthetic || by('data').value === sample;
    by('demo').hidden = !demo;
    by('clear').disabled = !by('data').value;
    by('preview').replaceChildren();
    by('status').textContent = by('inspect').textContent = '';
    by('size').textContent = by('width').value+' mm';
    by('export').disabled = true;
    by('status').className = '';
    if (!d3) {
      by('data').disabled = by('example').disabled = true;
      by('preview').textContent = tr('制图组件不可用。','Chart library unavailable.');
      by('engine').className = 'fs-error';
      return;
    }
    if (!by('data').value.trim()) {
      for (const key of ['group','value','id']) setOptions(key,[]);
      previous = '';
      by('preview').textContent = tr('粘贴数据或试用合成示例，即可查看图形。','Paste a table or try synthetic data to preview.');
      return;
    }
    try {
      const table = parse(by('data').value);
      mapHeaders(table.headers);
      const paired = by('paired').checked;
      const id = +by('id').value;
      const v = +by('value').value;
      const groups = summarize(table,+by('group').value,v,id,paired);
      const axis = by('axis').value.trim() || table.headers[v];
      by('axis').placeholder = table.headers[v];
      if (/[\x00-\x1f\u007f]/.test(axis)) throw Error(tr('标题包含无效字符。','Invalid character in axis title.'));
      const {svg,crowded} = chart(groups,readStyle(),axis,paired,demo,by('language').value === 'zh',by('hide-legend').checked);
      by('preview').append(svg);
      const medians = formatMedians(groups);
      by('inspect').textContent = tr('点击数据点，核对原始行与数值。','Select a point to see its source line and value.');
      by('status').textContent = (demo ? tr('合成示例 · ','Synthetic · ') : '')+
        table.rows.length+tr(' 行，全部绘制。中位数　',' rows plotted. Medians　')+
        groups.map((g,i) => g.name+' '+medians[i]).join('  /  ')+
        (crowded ? tr('　部分点重叠，建议减小点或增加图宽。','　Points overlap. Reduce radius or increase width.') : '')+
        (id < 0 ? tr('　未选择 ID，未检查重复。','　No ID selected. Duplicates not checked.') : '');
      by('export').disabled = false;
    } catch (err) {
      by('status').className = 'fs-error';
      by('status').textContent = err.message;
      by('preview').textContent = tr('请检查表格与列映射。','Check data and column mapping.');
    }
  }
  function download(content,type,name) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([content],{type}));
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href),2000);
  }
  by('export').onclick = () => {
    const source = by('preview').querySelector('svg');
    if (!d3 || !source || by('export').disabled) return;
    const svg = source.cloneNode(true);
    svg.querySelectorAll('circle').forEach(c => { c.removeAttribute('tabindex'); c.removeAttribute('aria-label'); });
    download(new XMLSerializer().serializeToString(svg),'image/svg+xml','observations.svg');
  };
  by('save-style').onclick = () => download(JSON.stringify(readStyle(),null,2),'application/json','figure-style.json');
  by('apply').onclick = () => {
    try { applyStyle(style(by('style').value)); update(); by('style-status').textContent = tr('已应用。','Applied.'); }
    catch { by('style-status').textContent = tr('无法应用，请检查样式 JSON。','Invalid style JSON.'); }
  };
  by('example').onclick = () => {
    if (by('data').value.trim() && !confirm(tr('用合成示例替换当前表格？','Replace this table with synthetic data?'))) return;
    by('data').value = sample;
    by('paired').checked = synthetic = true;
    previous = '';
    update();
  };
  // A full replacement is different from changing a few values in the demo.
  // Keep the marker on partial edits and whenever an example row survives.
  let replacingDemo = false;
  by('data').addEventListener('beforeinput',e => {
    const el = e.target;
    replacingDemo = synthetic && e.inputType.startsWith('insert') &&
      el.selectionStart === 0 && el.selectionEnd === el.value.length;
  });
  for (const key of ['data','group','value','id','paired','axis','palette','width','radius','language','hide-legend']) {
    by(key).addEventListener('input',() => {
      if (key === 'data') {
        const value = by('data').value;
        if (!value.trim()) synthetic = false;
        else if (replacingDemo) {
          try { synthetic = parse(value).rows.some(row => exampleRows.has(JSON.stringify(row))); }
          catch { /* Keep the marker while the replacement is invalid. */ }
        }
        replacingDemo = false;
      }
      if (['palette','width','radius'].includes(key)) applyStyle(readStyle());
      update();
    });
  }
  function clearTable() {
    previous = '';
    by('data').value = by('axis').value = by('axis').placeholder = '';
    by('paired').checked = synthetic = false;
    update();
  }
  by('clear').onclick = () => {
    if (by('data').value && !confirm(tr('清空当前表格和列映射？图形样式将保留。','Clear the table and column mapping? Figure styling will remain.'))) return;
    clearTable();
    by('data').focus();
  };
  function reset() {
    if (dialog.open) dialog.close();
    by('language').value = 'en';
    by('hide-legend').checked = false;
    dialog.querySelector('details').open = false;
    applyStyle(defaults);
    clearTable();
  }
  function open() {
    if (!dialog.open) dialog.showModal();
  }
  by('close').onclick = () => dialog.close();
  document.getElementById('figure-studio-toggle')?.addEventListener('click',open);
  window.FigureStudio = {open,reset};
  reset();
})();
