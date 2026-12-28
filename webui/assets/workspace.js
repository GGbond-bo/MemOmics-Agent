// First steps, editable examples and the in-app reference. No tool runs until
// the user reviews the draft and sends it through the existing chat controls.
(() => {
  'use strict';
  const style = document.getElementById('reply-style');
  if (style) {
    try {
      const saved = localStorage.getItem('memomics.replyStyle');
      if (['plain','brief','technical'].includes(saved)) style.value = saved;
    } catch {}
    style.addEventListener('change', () => {
      try { localStorage.setItem('memomics.replyStyle', style.value); } catch {}
    });
  }
  const byId = id => document.getElementById(id);
  const tr = (zh, en) => document.documentElement.lang === 'en' ? en : zh;
  const make = (tag, cls, label) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (label) el.textContent = label;
    return el;
  };
  const guide = make('dialog');
  guide.id = 'workspace-guide';
  guide.setAttribute('aria-labelledby','workspace-guide-title');
  document.body.append(guide);
  const icons = {
    data:'M3 6c0-4 18-4 18 0s-18 4-18 0v12c0 4 18 4 18 0V6M3 12c0 4 18 4 18 0',
    chart:'M4 3v17h17M9 15V9m5 6V5m5 10v-4',
    check:'M12 3 4 6v6q0 6 8 9 8-3 8-9V6Z M9 12l2 2 4-5',
    book:'M12 6q-5-4-10-2v15q6-2 10 2 4-4 10-2V4q-5-2-10 2v15',
    lab:'M9 3h6m-5 0v7l-6 9q-1 2 2 2h12q3 0 2-2l-6-9V3M8 14h8',
    report:'M5 3h10l4 4v14H5ZM9 10h6m-6 4h6m-6 4h4'
  };
  function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 24 24');
    svg.setAttribute('aria-hidden','true');
    const path = document.createElementNS(svg.namespaceURI,'path');
    path.setAttribute('d',icons[name]);
    svg.append(path);
    return svg;
  }
  function prompts() {
    return [
      ['data',tr('检查数据','Inspect data'),tr('文件、样本表与缺失值','Files, samples and missing values'),
        tr('请先只读检查我提供的数据，列出文件类型、样本数、缺失值和样本 ID 不匹配的地方。标明无法确认的内容，先不要改动文件。','Inspect the supplied data without modifying files. Report formats, sample counts, missing values and unmatched sample IDs. Flag anything you cannot verify.')],
      ['chart',tr('设计组间比较','Plan a comparison'),tr('重复、分组与混杂因素','Replicates, groups and confounders'),
        tr('我想比较［实验组］与［对照组］的［指标］。请先确认独立重复、配对关系和批次混杂，列出各组有效样本量。提出统计设计，注明已发布包的版本、公开函数、关键参数和文档出处。缺包或函数无法核实就停止，等我确认后再运行。','Compare [outcome] between [group] and [control]. Check independent replicates, pairing and batch confounding. Report eligible sample sizes and propose a design with public package APIs, versions, parameters and references. Stop if dependencies cannot be verified. Wait for confirmation before running it.')],
      ['check',tr('复核结果','Review findings'),tr('证据、局限与复现步骤','Evidence and limitations'),
        tr('请逐条核对当前结果，列出每个结论对应的源文件、样本量、效应量和校正后的显著性。区分直接证据与推测，缺项注明未提供，最后给出复现步骤。','For each finding, identify its source file, sample size, effect size and adjusted significance. Separate observations from hypotheses, flag missing information and give reproducible steps.')],
      ['book',tr('查找文献','Find papers'),tr('检索方法与可核实的出处','Search methods and sources'),
        tr('请围绕［研究问题］检索近三年的原始研究。给出检索式、可核实的 DOI 或 PMID、样本来源及主要局限。无法检索或核实时请明确说明。','Find primary studies from the last three years on [research question]. Give the search query, verified DOI or PMID, sample source and main limitations. State what could not be checked.')],
      ['lab',tr('检查分析环境','Check the environment'),tr('确认依赖和运行位置','Dependencies and runtime'),
        tr('请只读核对［分析流程］使用的运行位置、软件和包版本。区分本机和集群，列出缺失依赖与可能的版本冲突，先不要安装或更新。','Check where [workflow] runs, software and package versions. Distinguish local and remote environments. List missing dependencies and conflicts without installing or updating anything.')],
      ['report',tr('整理交付清单','Summarize outputs'),tr('结果路径与复现信息','Result paths and provenance'),
        tr('请按分析步骤整理当前会话的输出清单，列出图表、数据、脚本的实际路径和用途。把尚未生成或未验证的文件单列，避免覆盖已有结果。','List actual figure, data and script paths for this chat by analysis step. Explain what each file contains and separate missing or unverified outputs. Do not overwrite results.')],
      ['chart',tr('从源表制图','Plot from source data'),tr('逐点核对、可编辑矢量图','Traceable marks and editable graphics'),
        tr('我要用［源表］回答［研究问题］。先说明每个点代表什么、比较方向、单位、缺失值和独立重复，推荐两种图型并解释取舍。确认后用代码绘制，保留源表、脚本、可编辑 SVG 和图注。逐组回算点数和汇总值，按最终版宽检查文字与遮挡。不要补造数据或显著性。','Use [source table] to answer [research question]. Define each mark, contrast, units, missingness and independent replicates. Compare two chart options. After approval, use code and retain the table, script, editable SVG and caption. Recheck counts and summaries per group and legibility at final width. Invent no data or significance.')],
      ['lab',tr('规划机制示意图','Plan a schematic'),tr('先核对要素与箭头含义','Review elements and relationships first'),
        tr('根据［资料］为［核心观点］设计机制示意图。先列出节点、方向、每条连线的证据出处和不确定性，区分直接证据、相关性和假设。给出两个布局草案与图例，等我确认后再制作可分层编辑的图。未经确认不要上传任何材料。','Plan a schematic about [claim] based on [sources]. List nodes, directions, evidence and uncertainty for each edge. Separate observations, associations and hypotheses. Suggest two layouts and a legend. Wait for approval before creating editable layers. Never upload material without approval.')],
      ['check',tr('规划稳健性检查','Plan robustness checks'),tr('基线、对照、停止条件','Baseline, controls and stopping rule'),
        tr('围绕［研究问题］拟定可复核的分析流程。先列可用证据、基线、对照、可能推翻假设的结果与停止条件。为每个步骤注明输入、输出、检查方法和计算预算。主分析与探索性分析分开，保留阴性和失败结果。先给方案，等我确认后再执行。','Plan an auditable workflow for [research question]. State evidence, baseline, controls, falsification criteria and stopping rules. Give inputs, outputs, checks and compute budget per step. Separate primary and exploratory work. Keep negative and failed results. Wait for approval before execution.')]
    ];
  }
  function insert(text) {
    const input = byId('input');
    if (guide.open) guide.close();
    if (compact.matches) setPanelMini(true);
    const before = input.value;
    const start = before.length + (before ? 2 : 0);
    input.value = before + (before ? '\n\n' : '') + text;
    input.dispatchEvent(new Event('input',{bubbles:true}));
    input.focus();
    const slot = /［[^］]+］|\[[^\]]+\]/.exec(text);
    if (slot) input.setSelectionRange(start + slot.index,start + slot.index + slot[0].length);
    else input.setSelectionRange(input.value.length,input.value.length);
  }
  function examples(start, end) {
    const wrap = make('div','ws-prompts');
    prompts().slice(start,end).forEach(([glyph,title,desc,text],i) => {
      const btn = make('button','ws-prompt');
      btn.type = 'button';
      btn.title = text;
      btn.dataset.template = start + i;
      const label = make('span');
      label.append(make('strong','',title), make('small','',desc));
      btn.append(icon(glyph),label);
      wrap.append(btn);
    });
    return wrap;
  }
  function guideLink() {
    const btn = make('button','ws-guide-link',tr('操作指引与提问示例','Guide and examples'));
    btn.prepend(icon('book'));
    btn.type = 'button';
    return btn;
  }
  function openGuide() {
    const header = make('header','note-head');
    const title = make('h2','',tr('操作指引','Workspace guide'));
    title.id = 'workspace-guide-title';
    const close = make('button','note-x','×');
    close.setAttribute('aria-label',tr('关闭指引','Close guide'));
    close.onclick = () => guide.close();
    header.append(title,close);
    const body = make('div','ws-guide-body');
    if (window.StudyReview && byId('study-review-toggle')) {
      const shortcut = make('button','ws-guide-link',tr('打开比较复核 · 可用合成示例','Open group review with examples'));
      shortcut.id = 'guide-study-review';
      shortcut.type = 'button';
      shortcut.prepend(icon('chart'));
      shortcut.onclick = event => {
        event.stopPropagation();
        guide.close();
        byId('study-review-toggle').click();
      };
      body.append(shortcut);
    }
    for (const [heading,content] of [
      [tr('发送前检查','Review before sending'),tr('写好需求后点“检查需求”。可定位待替换的模板文字，或追加分组、重复和输出等字段。检查只在浏览器内进行，无法判断设计是否正确。','Click Review draft to locate placeholders or add groups, replicates and outputs. Local text checks cannot validate the study design.')],
      [tr('开始一次分析','Start an analysis'),tr('选择项目并新建会话。用输入框旁的 + 添加文件或文件夹路径，说明样本分组和想得到的图表。先检查数据，再确认统计设计。','Create a chat in a project. Use + to add a file or folder path. Describe sample groups and desired outputs. Inspect the data before choosing a statistical design.')],
      [tr('选择模型与技能','Choose a model and skills'),tr('在输入框下方选择模型和思考强度。技能可指定优先参考的流程，未选择时自动匹配。用 Enter 发送，Shift + Enter 换行。','Choose a model and reasoning effort below the composer. Pin a preferred workflow under Skills or leave selection automatic. Enter sends. Shift + Enter adds a line.')],
      [tr('选择回答方式','Response style'),tr('输入框下方默认选“通俗”，先讲结果和含义。赶时间选“精简”，核对方法和统计细节选“专业”。浏览器会记住选择，从下一条主消息生效。','Plain explains the finding. Brief keeps key points. Technical gives methods and assumptions. This browser remembers the choice for future messages.')],
      [tr('中途插话与回看','Steer and review'),tr('任务运行时，输入文字后按 Enter 或点插话。已开始的工具会先完成，再优先处理新消息，随后继续原任务。左侧只常驻最近 10 问，点三点查看完整列表。','While running, send text with Enter or Steer. Started tools finish safely before the new instruction takes priority. Use the dots above the last ten questions for the full list.')],
      [tr('批注模型与文献','Note models and papers'),tr('每条批注可单独选模型和思考强度。启用文献检索时只把本次手填的关键词交给 Europe PMC。检索结果会连同批注上下文发给所选模型。请勿输入敏感信息。','Pick a model and effort per note. Optional Europe PMC search sends only the terms you type. Results and note context go to the selected model. Avoid sensitive terms.')],
      [tr('只问其中一句','Ask about one passage'),tr('在一条已完成的消息里选中文字，点“划线提问”或按 Alt + Shift + Q。“仅保存”会把问题留在本机。“询问模型”会发送选文、问题和本批注最近 3 轮问答，可能产生费用。批注不会启动分析任务。','Select text in a completed message and choose “Ask about selection” or press Alt + Shift + Q. Save locally, or send the quote, question and up to 3 prior turns of this note to the model. Charges may apply. Notes cannot run analysis tasks.')],
      [tr('回看与继续','Find notes and continue'),tr('在原会话顶部点“批注”，可搜索、定位原文和追问。切换会话前请保存草稿。删除会话也会删除批注。需要继承上下文另做分析时，用“分叉”。','Open Notes in the original chat to search, locate a passage or ask a follow-up. Save drafts before switching. Deleting a chat also deletes its notes. Fork the chat for a separate analysis with context.')],
      [tr('查看任务与结果','Check progress and results'),tr('顶部“后台任务”显示运行和排队状态。点左侧“分析结果”查看文件。左右两栏都可收起，右侧分隔线可以拖动。','Open Tasks to check running or queued work and Results to inspect output files. Collapse either sidebar or drag the right divider.')],
      [tr('跨会话整理问题','Review a project'),tr('已归入项目的会话可在“批注”里切换到“本项目”。按来源会话和解决状态筛选，点记录回到原会话。导出只包含当前筛选结果，请在分享前检查敏感内容。','In Notes choose This project to filter by chat and status. Click a note to return to its source. Check filtered exports for sensitive data before sharing.')],
      [tr('核对结论','Check evidence'),tr('点回答旁的“查看依据”核对引用和匹配的结论。切换到“会话记录”看其他结论和分析清单。展开“自动复核”可把待核对项加入草稿，仍需自行发送。','Use Evidence beside an answer to inspect references and matching claims. Session records shows the wider ledger. Expand Review to append checks to an unsent draft.')],
      [tr('先复核两组比较','Check a two-group comparison'),tr('分析结果 → 比较复核。选一个连续指标、真实独立对象 ID 和参照组，按实际设计选择独立或配对。先试重复供者示例，再试配对示例。输入只在本机处理。统计结果含未校正均值差和区间，不用于原始计数、多指标筛选或复杂重复测量。','Results → Study review. Choose one continuous outcome, independent unit ID and reference. Try both examples. Processing stays local. This unadjusted mean contrast is unsuitable for raw counts, multiple outcomes or complex repeated measures.')],
      [tr('制作数据图','Plot data'),tr('打开“分析结果 → 科研制图”，粘贴带列名的表格，选择分组和数值列，按需指定配对 ID。核对原始点后导出 SVG。用下方示例规划更复杂的数据图或机制图。','In Results open the figure studio. Paste a table with headers, select group and value columns, optionally pair by ID, check points and export SVG. Use the prompts below for more complex figures.')],
      [tr('核对算法来源','Verify methods'),tr('展开分析工具的输出，找 [MemOmics] 记录。它列出环境中的包版本和计划调用的函数。再核对成功状态、实际参数和结果文件。遇到缺包或未登记函数，可点“检查分析环境”查明原因。科研制图的版本和函数也随 SVG 保存。','Expand a tool result and look for [MemOmics] to find installed versions and planned APIs. Verify success, parameters and output files separately. Use Check the environment if an API is missing or unlisted. The studio also saves the D3 version and functions in SVG.')],
      [tr('试用提问示例','Try an example'),tr('点击后追加到主输入框。请补全括号里的内容，确认后自行发送。','An example is appended to the main draft. Replace the brackets, review, then send.')]
    ]) body.append(make('h3','',heading), make('p','',content));
    body.append(examples(0,9));
    guide.replaceChildren(header,body);
    guide.showModal();
    guide.scrollTop = 0;
  }
  function welcome(root) {
    const logo = make('img');
    logo.src = '/assets/penguin.png';
    logo.alt = '';
    root.replaceChildren(logo,
      make('h2','',tr('这次想分析什么？','What would you like to analyze?')),
      make('p','',tr('用 + 添加数据路径，或从下面的示例开始。点击后可编辑。','Use + to add data paths, or pick an example to edit.')),
      examples(0,3),guideLink());
  }
  function currentTitle() {
    const session = typeof _allSessions === 'undefined' ? null : _allSessions?.find(s => s.id === currentSid);
    const name = !currentSid ? tr('尚未选择会话','No chat selected') : (session?.title || byId('chat-title').textContent);
    if (byId('cur-session').textContent !== name) byId('cur-session').textContent = name;
  }
  function language() {
    const hint = tr('操作指引与提问示例','Guide and examples');
    byId('guide-toggle').title = hint;
    byId('guide-toggle').setAttribute('aria-label',hint);
    byId('fork-current-btn').title = tr('保留原会话，从已保存的上下文开始另一条分析。仅想问一句时，可选中文字添加批注。','Start a separate analysis with saved context. For a quick clarification, select text and add a note.');
    byId('turn-nav-menu-toggle').title = tr('按顺序查看提问，点击跳到原消息','Browse your questions and jump to a message');
    byId('ws-starters').replaceChildren(make('h3','',tr('常用提问','Prompt examples')),
      examples(3,6), make('p','ws-hint',tr('点击后追加到输入框，编辑好再发送。','Click to append to your draft, then review and send.')), guideLink());
    document.querySelectorAll('.workspace-welcome').forEach(welcome);
    currentTitle();
  }
  // Delegate events so restoring a saved chat view also restores the buttons.
  function useExample(e) {
    if (e.target.closest('.ws-guide-link')) openGuide();
    const btn = e.target.closest('.ws-prompt[data-template]');
    if (btn) insert(prompts()[Number(btn.dataset.template)][3]);
  }
  for (const host of [byId('ws-starters'),guide,byId('messages')]) host.addEventListener('click',useExample);
  byId('guide-toggle').addEventListener('click', openGuide);
  const compact = matchMedia('(max-width: 960px)');
  function adapt() {
    if (compact.matches) {
      setSidebarMini(true);
      setPanelMini(true);
    }
  }
  compact.addEventListener('change',adapt);
  adapt();
  document.querySelector('.sidebar').addEventListener('click', e => {
    if (compact.matches && e.target.closest('.nav-item,.session-item,.new-session-btn')) setSidebarMini(true);
  });
  const observer = new MutationObserver(currentTitle);
  for (const id of ['chat-title','session-list']) observer.observe(byId(id),{childList:true,subtree:true,characterData:true});
  new MutationObserver(language).observe(document.documentElement,{attributeFilter:['lang']});
  window.MemWorkspace = {welcome};
  language();
})();
