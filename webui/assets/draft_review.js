// A local writing aid. This code has no access to session history, file contents
// or the send path. The existing server-side clarification and review still run.
(function () {
  'use strict';

  const fields = {
    input: ['数据来源', 'Data source', '文件路径或已有结果', 'path or existing result',
      '用 + 添加路径，或说明要沿用哪份数据。', 'Use + to add a path, or name an existing input.'],
    goal: ['分析目标', 'Goal', '分析目标', 'analysis goal',
      '希望回答什么问题？例如比较表达量或检查缺失值。', 'Name the question, such as comparing expression or checking missing values.'],
    groups: ['比较分组', 'Groups', '分组及参照组', 'groups and reference',
      '写出组名、比较方向和参照组。', 'Name the groups, comparison direction and reference.'],
    replicates: ['独立重复', 'Replicates', '重复单位及配对情况', 'replicate unit and pairing',
      '说明独立样本单位、每组数量和是否配对。', 'Specify the independent unit, group sizes and pairing.'],
    design: ['统计设计', 'Design', '批次或其他协变量', 'batch or other covariates',
      '注明要考虑的批次、采样部位或其他混杂因素。', 'Mention batches, sampling sites or other potential confounders.'],
    output: ['预期输出', 'Output', '交付内容', 'expected output',
      '希望得到表格、图、分析方案，还是可复现的脚本？', 'Would you like a table, figure, plan or reproducible script?']
  };
  // Only recognize template language. Leave citations, Markdown links, indexing
  // expressions and scientific notation such as [Ca2+] alone.
  const slots = new Map([
    ['实验组','groups'], ['对照组','groups'], ['组别','groups'], ['group','groups'], ['control','groups'],
    ['指标','goal'], ['outcome','goal'], ['研究问题','goal'], ['research question','goal'],
    ['分析流程','goal'], ['workflow','goal'], ['数据路径','input'], ['input path','input'],
    ['分组','groups'], ['样本量','replicates'], ['输出','output'], ['output','output']
  ]);
  for (const [key, labels] of Object.entries(fields)) {
    slots.set(labels[2], key);
    slots.set(labels[3], key);
  }

  function placeholders(text) {
    const found = [];
    const re = /［([^［］\n]{1,60})］|\[([^[\]\n]{1,60})\](?!\()/gu;
    for (const match of text.matchAll(re)) {
      const name = (match[1] || match[2]).trim().toLowerCase();
      const key = slots.get(name);
      if (!key || (match[2] && /[\w.]/.test(text[match.index - 1] || ''))) continue;
      found.push({ key, start:match.index, end:match.index + match[0].length });
    }
    return found;
  }

  function inspect(text, {paths = 0, images = 0} = {}) {
    const missing = placeholders(text);
    const issues = missing.length ? ['placeholder'] : [];
    const hasField = key => {
      const [zh, en] = fields[key];
      return new RegExp('^(?:' + zh + '|' + en + ')[：:][ \\t]*\\S', 'im').test(text);
    };
    const add = key => {
      if (!hasField(key) && !missing.some(slot => slot.key === key)) issues.push(key);
    };
    const result = { issues, missing, kind:'other' };
    const value = text.trim();
    if (!value && !images && !paths) return { ...result, kind:'empty' };

    const question = /解释|什么是|是什么意思|是什么|如何|怎么|为什么|请问|举例|写法|区别|原理|翻译|是否需要|应该先做什么|不要(?:执行|分析|运行)|\b(?:explain|define|why|how (?:can|do|to|would|should)|what (?:is|are|does)|difference between|translate|do not run)\b/i;
    const execute = /(?:请|帮我|帮忙|麻烦|然后|再)(?:直接|先)?(?:跑|做|执行|进行|比较|分析|绘制|生成|计算|检查)|\b(?:please |then )(?:run|perform|analyze|analyse|plot|compare|calculate)\b/i;
    if (question.test(value) && !execute.test(value)) return result;
    if (/检索|文献|查论文|依赖|安装|分析环境|软件版本|(?:交付|输出)清单|复核结果|逐条核对|\b(?:literature|papers|package versions|dependencies|review findings|list actual figure)\b/i.test(value) &&
        !/差异分析|差异表达分析|\bperform differential\b/i.test(value)) return result;

    const comparison = /差异(?:表达|分析|检测|检验|基因|峰)|表达差异|组间|两组|多组比较|对照组|配对检验|方差分析|\b(?:differential (?:analysis|expression|accessibility)|DEGs?|ANOVA|t-test|group comparison|(?:use|run|with) (?:DESeq2|edgeR))\b/i.test(value);
    const tasks = /归一化|标准化|富集|降维|聚类|注释细胞|细胞注释|质控|缺失值|可视化|画图|绘制|热图|火山图|相关性|回归|生存分析|统计检验|整合数据|轨迹推断|\b(?:plot|chart|heatmap|qc|cluster(?:ing)?|annotate|regression|correlation|enrichment|missing values|normalize)\b/i;
    const requested = /分析|计算|统计|画一?张|检查.{0,15}(?:文件|数据|样本)|\b(?:analy[sz]e|analysis|compute|calculate|inspect|process (?:the |my )?data)\b/i;
    const hasSource = paths > 0 || /(?:\b[a-z]:[\\/]|(?:^|[\s，。])(?:\.{0,2}\/|~\/|\\\\))\S+|\.(?:csv|[tx]sv|xlsx?|rds|h5[a-z0-9]*|mtx|txt|parquet|gz|bam|vcf)\b|(?:上(?:一[步轮次]|述)|刚才|之前|当前|已有|已上传|已提供|附件中|这份附件).{0,8}(?:数据|文件|结果|表|矩阵|对象)|\b(?:attached|uploaded|previous|existing|current|provided)\s+(?:data(?:set)?|file|matrix|table|results?)\b/im.test(value);
    const comparing = comparison || /(?:比较|对比).{0,42}(?:与|和|跟|及|vs\.?).{0,32}(?:表达|样本|水平|细胞|组|丰度|含量)|\b(?:compare|between|vs\.?).{0,55}\b(?:groups?|controls?|cases?|expression|patients?|samples?|abundance)\b|\bcompare\s+[A-Z0-9]\s+(?:and|to|with)\s+[A-Z0-9]\b/i.test(value);
    if (!comparing && !tasks.test(value) && !requested.test(value) && !hasSource && !images) return result;
    if (!comparing && !requested.test(value) && !tasks.test(value) && (value.length > 0 && images && !hasSource)) return result;
    result.kind = comparing ? 'comparison' : 'analysis';
    if (!hasSource && !(images && !comparing && !requested.test(value))) add('input');
    if (!comparing && !tasks.test(value) && !/比较|对比|检测|筛选|识别|预测|汇总|\b(?:compare|predict|identify|summari[sz]e|classify)\b/i.test(value)) add('goal');
    if (comparing) {
      const groups = /(?:分组|组别|参照组|比较组)[：:为]|(?:组|病例|患者|治疗|实验|病人|病变|对照|健康|处理|正常|疾病|[a-z0-9])\s*(?:与|和|及|对比|相比|vs\.?|相对)\s*(?:[\p{L}\p{N}])|(?:两组|各组|多组)[：:]|\b(?:between|compare)\s+[\w-]+\s+(?:and|to|with)\s+[\w-]+|\b[\w-]+\s+vs\.?\s+[\w-]+/iu;
      if (!groups.test(value)) add('groups');
      if (!/独立重复|独立样本|生物学重复|供者|供体|受试者|配对|每组\s*\d+|\bn\s*=\s*\d+|\b(?:donors?|subjects?|patients?|replicates?|pairing|paired|unpaired|independent samples?)\b/i.test(value)) add('replicates');
      if (!/批次|混杂|协变量|采样部位|取样部位|校正年龄|统计设计|模型公式|设计矩阵|控制年龄|\b(?:batches|batch|confound\w*|covariates?|design matrix|statistical design|adjust for)\b/i.test(value)) add('design');
    }
    if (!/输出|给出|绘制|画(?:一?[个张])?.{0,6}图|导出|返回|结果表|清单|报告|列出|脚本|方案|火山图|热图|可视化|\b(?:outputs?|plots?|charts?|reports?|tables?|figures?|scripts?|export|return|list|provide|plan|heatmap)\b/i.test(value)) add('output');
    return result;
  }

  function edit(text, key, english) {
    const slot = placeholders(text).find(s => key === 'placeholder' || s.key === key);
    if (slot) return {text, start:slot.start, end:slot.end};
    const field = fields[key];
    if (!field) return null;
    const prefix = text + (text && !text.endsWith('\n') ? '\n' : '') + (english ? field[1] + ': ' : field[0] + '：');
    const next = prefix + (english ? '[' + field[3] + ']' : '［' + field[2] + '］');
    return {text:next, start:prefix.length, end:next.length};
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = {inspect,edit};
  if (typeof document === 'undefined') return;
  const input = document.getElementById('input');
  const bar = document.getElementById('chat-skill-bar');
  if (!input || !bar || document.getElementById('draft-review-toggle')) return;
  const paths = document.getElementById('attach-chips');
  const images = document.getElementById('image-preview-area');
  const en = () => document.documentElement.lang.startsWith('en');
  const tr = (zh,english) => en() ? english : zh;
  function make(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    if (tag === 'button') el.type = 'button';
    return el;
  }
  const host = make('div','draft-review');
  const toggle = make('button');
  toggle.id = 'draft-review-toggle';
  const badge = make('span','draft-review-count');
  const label = make('span');
  toggle.append(label,badge);
  const panel = make('section');
  panel.id = 'draft-review-panel';
  panel.hidden = true;
  toggle.setAttribute('aria-controls', panel.id);
  toggle.setAttribute('aria-expanded','false');
  const header = make('header');
  const title = make('strong');
  title.id = 'draft-review-title';
  const close = make('button', 'draft-review-close', '×');
  header.append(title,close);
  const intro = make('p', 'draft-review-hint');
  const list = make('div','draft-review-list');
  panel.setAttribute('aria-labelledby',title.id);
  panel.append(header,intro,list);
  host.append(toggle,panel);
  bar.append(host);

  let timer;
  function evaluate() {
    return inspect(input.value, {paths:paths?.childElementCount || 0, images:images?.childElementCount || 0});
  }
  function refresh() {
    clearTimeout(timer);
    const result = evaluate();
    const n = result.issues.length;
    label.textContent = tr('检查需求','Review draft');
    toggle.title = n ? tr('有 ' + n + ' 项可核对，点击查看','Review ' + n + ' suggestions') :
      tr('在浏览器内检查草稿，不会发送消息','Check your draft locally without sending it');
    badge.hidden = !n;
    badge.textContent = n ? String(n) : '';
    if (panel.hidden) return;
    title.textContent = tr('发送前检查','Before sending');
    close.setAttribute('aria-label',tr('关闭检查','Close review'));
    intro.textContent = tr('只检查当前草稿，不读取文件。可直接发送，也可先补充信息。','Local text checks only. No files are read. You can still send this draft.');
    list.replaceChildren();
    if (result.missing.length) {
      const row = make('div','draft-review-row');
      row.dataset.reviewKey = 'placeholder';
      const count = result.missing.length;
      row.append(make('span','',tr('有 ' + count + ' 处模板文字待替换。',count === 1 ? '1 template field to fill.' : count + ' template fields to fill.')));
      const btn = make('button','',tr('定位填写','Locate'));
      btn.dataset.reviewAction = 'select';
      row.append(btn);
      list.append(row);
    }
    for (const key of result.issues) {
      if (key === 'placeholder') continue;
      const copy = fields[key];
      const row = make('div','draft-review-row');
      row.dataset.reviewKey = key;
      const body = make('div');
      const hint = key === 'input' && images?.childElementCount ?
        tr('已添加图片。如需计算，请补充数据路径。','Image attached. For calculations, specify the input data.') : tr(copy[4],copy[5]);
      body.append(make('strong','',tr(copy[0],copy[1])),make('p','',hint));
      const btn = make('button','',tr('补充','Add'));
      btn.setAttribute('aria-label',tr('补充'+copy[0],'Add '+copy[1]));
      btn.dataset.reviewAction = 'append';
      row.append(body,btn);
      list.append(row);
    }
    if (!n) {
      const message = result.kind === 'empty' ? tr('输入分析需求后，可检查数据来源、分组和期望的结果。','Enter a request to review inputs, groups and outputs.') :
        result.kind === 'other' ? tr('普通提问无需补全分析信息。','General questions need no analysis details.') :
          tr('暂未发现明显缺项。仍需核实数据和统计设计。','No obvious omissions. Verify your inputs and statistical design.');
      list.append(make('p','draft-review-status',message));
    }
  }
  function reset() {
    panel.hidden = true;
    toggle.setAttribute('aria-expanded','false');
    list.replaceChildren();
    refresh();
  }
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(refresh,160);
  }
  // Keep the compose row (including Send and Stop) directly usable while the
  // list is open, even when the textarea has been resized by hand.
  const row = input.closest('.input-row');
  function placePanel() {
    if (panel.hidden || !row) return;
    const rect = row.getBoundingClientRect();
    const top = rect.top >= 130 ? rect.top : Math.max(rect.top, rect.bottom - 54);
    panel.style.bottom = (host.getBoundingClientRect().bottom - top + 8) + 'px';
    panel.style.maxHeight = Math.max(80, Math.min(410,top - 20)) + 'px';
  }
  if (row && typeof ResizeObserver !== 'undefined') {
    const resize = new ResizeObserver(placePanel);
    resize.observe(row);
    resize.observe(bar);
  }
  window.addEventListener('resize',placePanel);
  toggle.onclick = () => {
    if (!panel.hidden) return reset();
    panel.hidden = false;
    toggle.setAttribute('aria-expanded','true');
    refresh();
    placePanel();
    panel.scrollTop = 0;
  };
  close.onclick = () => { reset(); toggle.focus(); };
  list.addEventListener('click', event => {
    const btn = event.target.closest('button[data-review-action]');
    if (!btn) return;
    const key = btn.closest('[data-review-key]').dataset.reviewKey;
    // Re-evaluate at the moment of editing. Never apply ranges to an older
    // draft after a paste, language switch or asynchronous session change.
    if (!evaluate().issues.includes(key)) return refresh();
    const selection = edit(input.value,key,en());
    if (!selection) return;
    if (selection.text !== input.value) {
      input.setRangeText(selection.text.slice(input.value.length), input.value.length, input.value.length, 'end');
      input.dispatchEvent(new Event('input',{bubbles:true}));
    }
    reset();
    input.focus();
    input.setSelectionRange(selection.start,selection.end);
  });
  input.addEventListener('input',schedule);
  input.addEventListener('focus',reset);
  document.addEventListener('pointerdown', event => {
    if (!panel.hidden && !host.contains(event.target)) reset();
  });
  host.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !panel.hidden) { event.stopPropagation(); close.onclick(); }
  });
  const attachments = new MutationObserver(schedule);
  for (const node of [paths,images]) if (node) attachments.observe(node,{childList:true});
  new MutationObserver(refresh).observe(document.documentElement,{attributeFilter:['lang']});
  window.DraftReview = {reset};
  reset();
})();
