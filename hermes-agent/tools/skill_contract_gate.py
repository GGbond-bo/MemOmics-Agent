# -*- coding: utf-8 -*-
"""Task-scoped skill lease and pre-code Skill Gate.

The router answers "which skills may fit this text?".  This module answers a
stronger question: "has the CURRENT task actually loaded and used its skill?".
It deliberately lives outside rail_review: this gate guards method provenance,
while rail_review guards runnable code and result quality.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from functools import wraps
from pathlib import Path
from typing import Any, Dict, Optional

_LOCK = threading.RLock()
_SESSIONS: Dict[str, dict] = {}


def _synchronized(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return wrapped
_PHASE_CACHE: Dict[str, tuple] = {}
_META_CACHE: Dict[str, tuple] = {}
_CODE_EXTS = (".r", ".rmd", ".py", ".ipynb", ".sh", ".bash", ".jl", ".m", ".scala")
_EXEC_TOOLS = {"execute_r", "execute_python", "execute_code", "run_script", "terminal", "remote_cluster"}
_ARTIFACT_TOOLS = {"write_file", "patch", "generate_report", "add_figure"}
_INLINE_CODE_TOOLS = {"execute_r", "execute_python", "execute_code", "run_script", "write_file"}
# 真正“跑代码”的内联工具（write_file 的 content 不是执行，别拿它做琐碎豁免）
_INLINE_EXEC_TOOLS = {"execute_r", "execute_python", "execute_code", "run_script"}
_ORDINARY_CMD = re.compile(
    r"(?:^|[;&|]\s*|\s)(?:rm|del|erase|rmdir|move|mv|copy|cp|xcopy|robocopy|rename|ren|mkdir|md|"
    r"remove-item|move-item|copy-item|rename-item|new-item|compress-archive|expand-archive)\b", re.I)
_ORDINARY_CODE = re.compile(
    r"(?:os\.(?:remove|unlink|rename|replace|makedirs|listdir)|path\.(?:unlink|rename|mkdir)|"
    r"(?:pathlib\.)?Path\(.*\)\.(?:unlink|rename|mkdir|rmdir)|"
    r"shutil\.(?:move|copy|copy2|copytree|rmtree)|send2trash|Remove-Item|Move-Item|Copy-Item)", re.I)
_SCIENTIFIC_CODE = re.compile(
    r"(?:cellchat|seurat|scanpy|deseq|edger|limma|monocle|cellbender|soupx|archr|signac|"
    r"statsmodels|scipy|sklearn|lifelines|pingouin|pydeseq|numpy|pandas|matplotlib|seaborn|"
    r"pheatmap|ggplot|umap|anndata|mudata|pytorch|tensorflow|xgboost|lightgbm|randomforest|"
    r"glmnet|survival|lme4|nlme|brms|broom|emmeans|rpy2|harmony|wgcna|scanorama|"
    r"\b(?:lm|glm|aov|anova|t\.test|wilcox\.test|kruskal\.test|chisq\.test|cor\.test|"
    r"lmer|glmer|survfit|coxph|prcomp|kmeans|hclust|train|predict|fit|resid|predict_proba)\s*\()", re.I)
_READONLY_CODE = re.compile(
    r"(?:\.read(?:_text|_csv|_table)?\s*\(|\.readlines?\s*\(|open\s*\([^\n]+\)\s*\.read\s*\(|"
    r"read_csv\s*\(|read_table\s*\(|read\.Lines\s*\(|readRDS\s*\(|fread\s*\()", re.I)
_ENV_ONLY = re.compile(r"(?:pip\s+install|install\.packages|renv::install|conda\s+(?:install|create|list)|"
                       r"--version|sessionInfo\(|packageVersion\(|requireNamespace\(|importlib\.util\.find_spec)", re.I)
_GENERAL_COMPLEX = re.compile(
    r"(?:分析|统计|建模|回归|检验|推[理论断]|预测|训练|拟合|估计|模拟|推断|聚类|分类|注释|降维|轨迹|"
    r"通讯|富集|差异|可视化|绘图|画图|图表|报告|汇报|重建|矢量化|提取流水线|流水线|工作流|"
    r"analysis|analy[sz]e|statistical|regression|model(?:ing|ling)?|train|predict|cluster|trajectory|"
    r"visuali[sz]ation|plot|figure|report|pipeline|workflow|reconstruct|vectori[sz]e)", re.I)
_DOMAIN_RESEARCH = re.compile(
    r"(?:cellchat|seurat|scanpy|deseq2?|edger|limma|monocle|cellbender|soupx|archr|signac|gwas|gsea|"
    r"kegg|scrna|snrna|atac|rna[- ]?seq|single[- ]?cell|multi[- ]?omics|metagenom|proteom|metabolom|"
    r"(?<![a-z0-9])deg(?![a-z0-9])|(?<![a-z0-9])qc(?![a-z0-9])|differential\s+expression|statistics?|regression|model(?:ing|ling)?|"
    r"visuali[sz]ation|plot|figure|report|pipeline|workflow|trajectory|cluster|predict|train|"
    r"pheatmap|ggplot|plotly|cellranger|harmony|wgcna|infercnv|pseudobulk|violin|volcano|heatmap|"
    r"scenic|decoupler|cyto|genom|transcriptom|microbiome|chip[- ]?seq|cut&tag|cuttag|methyl|"
    r"spatial|visium|merfish|slide[- ]?seq|xenium|cosmx|(?<![a-z0-9])10x(?![a-z0-9])|"
    r"h5ad|anndata|mtx|fastq|bam|loom|rds|(?<![a-z0-9])archr(?![a-z0-9])|"
    r"统计|建模|回归|检验|预测|训练|拟合|模拟|聚类|分类|注释|降维|轨迹|通讯|富集|差异|可视化|"
    r"绘图|绘制|画图|图表|热图|火山图|散点图|箱线图|小提琴图|柱状图|报告|汇报|重建|矢量化|流水线|工作流|"
    r"空间转录|空间组|单核|单细胞|质控|批次|去批次|拟时序|亚群|细胞类型|细胞通讯|多组学|"
    r"文献综述|综述|论文|润色|摘要|方法部分|审稿|投稿|基金|标书|翻译|引用|"
    r"临床|队列|病例对照|随机对照|随机分组|倾向性评分|生存|随访|终点|诊断试验|诊断效能|"
    r"曲线下面积|卡方|方差分析|非参数|秩和|多重比较|混杂|多因素|亚组|敏感性分析|meta分析|"
    r"荟萃分析|系统评价|样本量|检验效能|置信区间|假设检验|缺失值|插补|不良事件|依从性|干预组|对照组|"
    r"clinical|cohort|case[- ]?control|randomi[sz]ed|propensity|survival|kaplan|cox|logistic|"
    r"odds ratio|hazard ratio|confidence interval|(?<![a-z])p[- ]?value|hypothesis test|"
    r"sample size|power analysis|(?<![a-z])roc(?![a-z])|(?<![a-z])auc(?![a-z])|diagnostic|"
    r"sensitivity analysis|meta[- ]?analysis|systematic review|subgroup|confound|"
    r"multivariable|imputation|missing data|adverse event|follow[- ]?up|"
    r"化学|化学合成|有机合成|合成路线|催化|电催化|光催化|电化学|电池|电极|电解质|正极|负极|"
    r"聚合物|高分子|纳米材料|纳米颗粒|薄膜|涂层|合金|陶瓷|复合材料|金属材料|二维材料|能源材料|"
    r"晶体结构|晶体学|衍射|光谱|拉曼|红外光谱|核磁|热重|差示扫描|循环伏安|阻抗谱|比表面积|孔径|"
    r"吸附|脱附|分子动力学|密度泛函|第一性原理|量子化学|配位|络合|溶剂|产率|纯度|表征|形貌|粒径|"
    r"力学性能|拉伸强度|屈服强度|杨氏模量|断裂韧性|疲劳寿命|蠕变|热导率|电导率|介电常数|"
    r"材料科学|材料计算|材料表征|材料合成|材料性能|材料设计|"
    r"chemistry|cheminformatics|electrochem|battery|cathode|anode|electrolyte|polymer|"
    r"nanoparticle|nanomaterial|thin film|coating|alloy|ceramic|composite material|"
    r"crystal structure|crystallograph|diffraction|spectroscop|spectra|raman|ftir|xps|xrd|nmr|"
    r"adsorption|desorption|molecular dynamics|density functional|(?<![a-z])dft(?![a-z])|"
    r"catalys|catalyst|reaction yield|morphology|particle size|tensile|young'?s modulus|"
    r"thermal conductivity|dielectric|pubchem|chembl|compound|molecular weight|smiles|inchi|"
    r"化合物|分子式|分子量|晶体结构|晶格)", re.I)

# 2026-12-06：写作类产物也要能触发技能（此前 .md/.docx 一律按普通文件豁免，
# 导致 academic-paper-writing / nature-writing 等技能永远进不了门禁）。
_WRITING_TASK = re.compile(
    r"(写论文|论文写作|写方法|方法部分|润色|改写|摘要|审稿意见|回复信|rebuttal|综述|文献综述|"
    r"基金|标书|开题|投稿|manuscript|paper draft|polish|abstract|cover letter|response to reviewer)", re.I)
_WRITING_EXTS = (".md", ".tex", ".docx", ".qmd", ".rst", ".txt")

# 指代型续轮：不带领域证据的短消息沿用上一轮真实任务文本，避免租约在"继续"里静默失效。
_FOLLOWUP_RE = re.compile(
    r"^(?:继续|接着|然后|下一步|按刚才|按上面|按之前|再来|重跑|重来|再试|开始吧|往下走|"
    r"走下一步|跑下一步|做下一步|go on|continue|next|proceed|resume)", re.I)

# 元技能：只在"技能管理"语境里当候选，避免抢走真实科研任务的候选位。
_META_SKILL_RE = re.compile(
    r"^(?:skill[-_](?:registration|creator|discovery|manager|gate)|find[-_]skill|human[-_]skill|skill[-_]?search)",
    re.I)
# 只有明确的“技能管理”意图才允许元技能进候选。
_META_INTENT = re.compile(
    r"(安装.*技能|技能.*安装|注册.*技能|技能库|有哪些技能|查找技能|搜索技能|技能索引|技能怎么用|"
    r"install.*skill|list.*skills?|find a skill|skill library)", re.I)

# 真正会执行代码的解释器/计算型 CLI（用于 terminal 判定，按命令原文而非 JSON 文本匹配）。
_CODE_BINARIES = {
    "rscript", "r", "python", "python2", "python3", "py", "julia", "bash", "sh", "zsh",
    "pwsh", "powershell", "perl", "nextflow", "snakemake", "cromwell",
    "cellranger", "cellranger-atac", "cellranger-arc", "cellbender", "spaceranger",
    "dnbc4tools", "salmon", "kallisto", "star", "hisat2", "bwa", "bwa-mem2", "bowtie2",
    "minimap2", "samtools", "bcftools", "gatk", "picard", "fastqc", "multiqc",
    "trim_galore", "trimmomatic", "cutadapt", "featurecounts", "htseq-count", "macs2",
    "velocyto", "scvelo", "fasterq-dump", "prefetch", "ascp", "wget", "aria2c",
}
_RUNNER_PREFIXES = {
    "conda": {"run"}, "mamba": {"run"}, "micromamba": {"run"},
    "docker": {"run", "exec"}, "singularity": {"exec", "run"}, "apptainer": {"exec", "run"},
    "quarto": {"render", "preview"}, "jupyter": {"nbconvert", "execute"},
    "papermill": set(),
}

# 纯打印/取值的琐碎代码不算科研执行（之前 execute_r {"code": "print('x')"} 也会被要求加载技能）。
_STAT_SIGNALS = re.compile(
    r"\.(?:describe|groupby|corr|value_counts|agg|pivot_table|merge|apply|fit|predict)\s*\(|"
    r"to_csv|to_excel|savefig|ggsave|write\.csv|write\.table|summary\s*\(", re.I)
_EXEC_SIGNALS = re.compile(
    r"(?:source|sys\.source|system|system2|exec|execfile|do\.call|subprocess|os\.system|"
    r"Popen|eval|parse|requireNamespace|library|import)\s*\(", re.I)
# 强领域证据：只用于“用户没写任务、只给了代码/命令”时的兜底检索，
# 避免通用画图（matplotlib 正弦曲线）被误判成单细胞任务。
_STRONG_DOMAIN = re.compile(
    r"(?:cellchat|seurat|scanpy|deseq2?|edger|limma|monocle|cellbender|soupx|archr|signac|"
    r"scrna|snrna|single[- ]?cell|single[- ]?nucle|h5ad|anndata|(?<![a-z0-9])10x(?![a-z0-9])|"
    r"harmony|wgcna|infercnv|gsea|kegg|pseudobulk|spatial|visium|multi[- ]?omics|cellranger|"
    r"genom|transcriptom|proteom|metabolom|atac|chip[- ]?seq|methyl|velocyto|scvelo|"
    r"survival|kaplan|coxph|logistic|propensity|(?<![a-z])roc(?![a-z])|meta[- ]?analysis|lme4|"
    r"chemistry|polymer|catalys|electrochem|(?<![a-z])dft(?![a-z])|density functional|"
    r"molecular dynamics|vasp|gromacs|lammps|pymatgen|rdkit|(?<![a-z])nmr(?![a-z])|"
    r"(?<![a-z])xrd(?![a-z])|(?<![a-z])xps(?![a-z])|spectroscop)", re.I)
_SCRIPT_PATH = re.compile(r"[\w./\\-]+\.(?:Rmd|rmd|R|r|py|ipynb|sh|jl|scala|m)\b")
# 临床统计：用户口语（"logistic 回归找危险因素"）在技能索引里命中率低，
# 缺临床技能时补一条规范化检索，避免候选全是无关技能。
_CLINICAL_HINT = re.compile(
    r"(临床|队列|病例对照|随机对照|倾向性评分|生存|随访|诊断试验|混杂|亚组|meta分析|荟萃分析|"
    r"系统评价|风险比|比值比|logistic|(?:^|[^a-z])cox(?:[^a-z]|$)|survival|cohort|clinical|"
    r"propensity|odds ratio|hazard ratio)", re.I)
_CLINICAL_SKILLS = {
    "survival-analysis", "survival-analysis-clinical", "statistical-design-review",
    "experimental-design-statistics", "nature-statistics", "clinicaltrials-landscape",
    "query_clinicaltrials", "literature-review",
}
_CLINICAL_QUERY = "clinical cohort survival analysis cox regression statistics"
# 化学/材料：技能库里目前只有 pubchem/chembl 检索、物理化学性质、CD/ITC 等少量技能，
# 用户口语（"算这个正极材料的带隙"）命中率低 → 缺化学技能时补一条规范化检索。
_CHEM_HINT = re.compile(
    r"(化学|材料|催化|电化学|电池|电极|电解质|聚合物|高分子|纳米|薄膜|涂层|合金|陶瓷|复合材料|"
    r"晶体|衍射|光谱|拉曼|核磁|热重|循环伏安|阻抗|吸附|分子动力学|密度泛函|第一性原理|量子化学|"
    r"chemistry|polymer|catalys|electrochem|battery|alloy|ceramic|(?<![a-z])dft(?![a-z])|"
    r"density functional|molecular dynamics|spectroscop|raman|(?<![a-z])xrd(?![a-z])|"
    r"(?<![a-z])xps(?![a-z])|(?<![a-z])nmr(?![a-z])|adsorption|pubchem|chembl|compound|smiles|"
    r"化合物|分子式|分子量)", re.I)
_CHEM_SKILLS = {
    "query_pubchem", "query_chembl", "query_unichem", "calculate_physicochemical_properties",
    "analyze_circular_dichroism_spectra", "analyze_itc_binding_thermodynamics",
    "query_pdb_chemical_component", "chemical-property-prediction",
}
_CHEM_QUERY = "chemistry materials characterization spectroscopy computational chemistry"
# 文献/写作类技能：化学任务里它们不是方法技能，不能拿来顶替。
_LITERATURE_SKILLS = {
    "nature-reader", "paper-summary", "literature-review", "nature-writing", "nature-polishing",
    "academic-paper-reviewer", "nature-paper-card", "professional-paper-interpretation",
    "paper-polish", "literature-full-summary", "pre-submission-reviewer",
    "statistical-design-review", "experimental-design-statistics", "nature-statistics",
}
# 明确的方法/工具别名 → 直接绑定（比“候选不唯一”更贴近用户意图）。
_ALIAS_DIRECT = {
    "survival-analysis": ("cox", "kaplan", "log-rank", "logrank", "km curve"),
    "query_pubchem": ("pubchem",),
    "query_chembl": ("chembl",),
    "query_unichem": ("unichem",),
    "calculate_physicochemical_properties": ("physicochemical", "logp", "分子量", "分子性质"),
    "analyze_circular_dichroism_spectra": ("circular dichroism", "圆二色"),
    "analyze_itc_binding_thermodynamics": ("itc", "等温滴定量热"),
    "cellbender-    "soupx-remove-background": ("soupx",),
    # 2026-12-07：用户明确点名方法/工具 → 直配，不猜
    "archr-atac-analysis": ("archr", "scatac", "sc-atac"),
    "atac-seq": ("atac-seq", "atac seq"),
    "scrnaseq-scanpy-core-analysis": ("scanpy",),
    "scrnaseq-seurat-core-analysis": ("seurat",),
    "functional-enrichment": ("gsea", "ora", "功能富集", "富集分析"),
    "create_harmony_embeddings_scRNA": ("harmony", "去批次", "批次校正"),
    "trajectory-analysis": ("monocle", "拟时序", "轨迹推断"),
    "spatial-transcriptomics": ("visium", "空间转录组", "空间转录"),
    "multi-omics-integration": ("mofa", "多组学整合"),
    "bioinformatics-html-report": ("html报告", "生信报告"),
    "cns-visualization": ("cns级", "nature级", "cell级"),
    "deg-analysis": ("deseq2", "edger", "limma", "pseudobulk"),
}
# 用户明确点名的方法/软件：既然点了名，就不该再用扩展名兜底去换赛道。
_METHOD_DOMAIN = re.compile(
    r"(?:cellchat|seurat|scanpy|deseq2?|edger|limma|monocle|cellbender|soupx|archr|signac|"
    r"harmony|wgcna|infercnv|gsea|kegg|cellranger|pseudobulk|velocyto|scvelo|atac|"
    r"chip[- ]?seq|methyl|multi[- ]?omics|sctour|scvi|mofa|stereoscope|cytospace|"
    r"survival|coxph|kaplan|logistic|propensity|meta[- ]?analysis|"
    r"(?<![a-z])dft(?![a-z])|vasp|gromacs|lammps|pymatgen|rdkit)", re.I)
_QA_TASK = re.compile(
    r"(什么是|是什么|有什么区别|区别在哪|有何区别|区别|原理|怎么理解|如何理解|解释|为什么|是否|"
    r"[？?]\s*$|what is|difference|explain)", re.I)
# 只给了路径/文件时，用扩展名补一条领域提示词再检索（否则 h5ad / Rmd 会检索成噪声）。
_EXT_HINTS = (
    (re.compile(r"\.h5mu\b", re.I), "h5mu 多组学 数据 分析"),
    (re.compile(r"\.h5ad\b", re.I), "h5ad anndata 单细胞 数据 探索"),
    (re.compile(r"\.rds\b", re.I), "seurat rds 单细胞 对象"),
    (re.compile(r"matrix\.mtx|\.mtx\b", re.I), "10x mtx 单细胞 计数矩阵"),
    (re.compile(r"\.(?:fq|fastq)(?:\.gz)?\b", re.I), "fastq 测序 比对 定量"),
    (re.compile(r"\.bam\b", re.I), "bam 比对 定量 测序"),
    (re.compile(r"\.vcf\b", re.I), "vcf 变异 注释"),
    (re.compile(r"\.(?:Rmd|rmd)\b"), "rmarkdown report 报告"),
    (re.compile(r"\.ipynb\b", re.I), "notebook 分析 报告"),
    (re.compile(r"\.loom\b", re.I), "loom 单细胞 数据"),
)


def _extension_hint(text: str) -> str:
    for pattern, hint in _EXT_HINTS:
        if pattern.search(str(text or "")):
            return hint
    return ""


def _has_strong_match(rows: list) -> bool:
    """候选是不是靠“真方法词”命中的（cellchat/scanpy/rds…），而不是 data/sample 这类水词。"""
    for row in (rows or [])[:1]:
        for tok in row.get("matched_on") or []:
            if _STRONG_DOMAIN.search(str(tok).replace("(桥)", "")):
                return True
    return False


def _digest(text: Any, n: int = 12) -> str:
    return hashlib.sha1(str(text or "").encode("utf-8", errors="replace")).hexdigest()[:n]


def _args_dict(args: Any) -> Dict[str, Any]:
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        try:
            value = json.loads(args)
            return value if isinstance(value, dict) else {"value": value}
        except Exception:
            return {"command": args}
    return {}


def _args_text(args: Any, cap: int = 2400) -> str:
    a = _args_dict(args)
    try:
        return json.dumps(a, ensure_ascii=False)[:cap]
    except Exception:
        return str(a)[:cap]


def _home() -> Path:
    env = str(os.environ.get("MEMOMICS_HOME") or "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1].parent / "memomics_home"


def _mode(session: dict) -> str:
    if session.get("_skill_gate_overlap"):
        return "shadow"
    value = str(os.environ.get("MEMOMICS_SKILL_GATE_MODE") or "on").strip().lower()
    return value if value in ("on", "shadow", "off") else "on"


@_synchronized
def configure_session(session: dict) -> None:
    sid = str((session or {}).get("id") or "")
    if sid:
        if len(_SESSIONS) > 200 and sid not in _SESSIONS:
            _SESSIONS.pop(next(iter(_SESSIONS)), None)
        _SESSIONS[sid] = session


def _is_followup(text: str) -> bool:
    """“继续 / 接着做 / 按刚才的来”这类指代句：本身没有任务内容。"""
    t = str(text or "").strip()
    if not t or len(t) > 28:
        return False
    if _DOMAIN_RESEARCH.search(t) or _GENERAL_COMPLEX.search(t):
        return False
    return bool(_FOLLOWUP_RE.match(t))


def _match_choice_answer(text: str, options: list) -> str:
    """用户对“用哪个技能”的答复：技能名 / 序号。认不出就返回空，不硬猜。"""
    t = str(text or "").strip()
    if not t or not options:
        return ""
    low = t.lower()
    for name in options:
        name = str(name or "")
        if len(name) >= 4 and name.lower() in low:
            return name
    m = re.match(r"^\s*(?:第)?\s*([1-9])\s*(?:个|项|号)?\s*[。.!！]?\s*$", t)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < len(options):
            return str(options[idx])
    return ""


@_synchronized
def begin_turn(session: dict, text: str, turn_key: str = "", *, overlap: bool = False,
               resume: bool = False) -> None:
    """Bind the gate to a concrete turn; old leases can never satisfy a new turn.

    2026-12-06：租约按“任务”而不是“轮次”绑定。
      · 指代型续轮（继续/下一步/按刚才的来）沿用上一轮真实任务文本，不再让租约静默失效；
      · 用户回答“用哪个技能”（技能名/序号）→ 沿用原任务并把选择记到会话，不再当成新任务；
      · resume（系统唤醒）同理，且不会把唤醒文案写进任务；
      · 真正的新任务才换 task 签名 → 新租约（要重新加载技能）。
    """
    configure_session(session)
    turns = session.setdefault("_skill_gate_turns", {})
    key = str(turn_key or "turn-%s" % _digest(time_text(), 16))
    raw = str(text or "")[:12000]
    last = str(session.get("_skill_gate_last_user_text") or "")
    inherited = False
    pending = session.get("_skill_gate_choice_pending") or {}
    picked = _match_choice_answer(raw, [str(x) for x in (pending.get("options") or [])])
    if picked and last:
        # 用户选了技能：任务不变，把选择交给 _lease 绑定（这是“选择权在用户”的落点）。
        task_text = last
        inherited = True
        session["_skill_gate_choice"] = picked
        session["_skill_gate_choice_pending"] = {}
    elif resume:
        task_text = str(last or session.get("_skill_gate_task_text") or raw or "")[:12000]
        inherited = True
    elif _is_followup(raw) and last and has_domain_evidence(last):
        task_text = last
        inherited = True
    else:
        task_text = raw
        session["_skill_gate_last_user_text"] = task_text
    turns[key] = {"text": task_text, "raw": raw, "overlap": bool(overlap),
                  "resume": bool(resume), "inherited": inherited, "picked": picked}
    if len(turns) > 60:
        for old in list(turns)[:-40]:
            turns.pop(old, None)
    session["_skill_gate_task_text"] = task_text
    session["_skill_gate_task_sig"] = _digest(" ".join(task_text.split())[:600], 16)
    session["_skill_gate_turn_key"] = key
    # Unknown concurrent callbacks are shadowed; resume never overwrites the last user task.
    session["_skill_gate_overlap"] = bool(overlap)


def time_text() -> str:
    import time
    return repr((time.time(), threading.get_ident()))


def _state(es: Any) -> Dict[str, Any]:
    if not hasattr(es, "skill_gate_leases"):
        es.skill_gate_leases = {}
    if not hasattr(es, "skill_gate_active_key"):
        es.skill_gate_active_key = ""
    if not hasattr(es, "skill_gate_pending_loads"):
        es.skill_gate_pending_loads = {}
    if not hasattr(es, "skill_gate_events"):
        es.skill_gate_events = []
    return es.skill_gate_leases


def _current_phase(results_dir: str) -> str:
    if not results_dir:
        return ""
    path = os.path.join(results_dir, "task_plan.md")
    try:
        stat = os.stat(path)
        cached = _PHASE_CACHE.get(path)
        if cached and cached[0] == (stat.st_mtime_ns, stat.st_size):
            return cached[1]
        text = Path(path).read_text(encoding="utf-8", errors="replace")[:200000]
        match = re.search(r"^##\s+Current Phase\s*$(.*?)(?=^##\s+|\Z)", text, re.M | re.S)
        phase = (match.group(1) if match else "").strip()[:1200]
        if not phase:
            active = re.search(r"^###\s+Phase\s+(.+)$", text, re.M)
            phase = (active.group(1) if active else "").strip()[:300]
        _PHASE_CACHE[path] = ((stat.st_mtime_ns, stat.st_size), phase)
        return phase
    except Exception:
        return ""


def _task_text(es: Any, session: dict) -> str:
    direct = str(session.get("_skill_gate_task_text") or "").strip()
    if direct:
        return direct
    hint = str(getattr(es, "topic_hint", "") or "").strip()
    if hint:
        return hint
    for msg in reversed(session.get("messages") or []):
        if isinstance(msg, dict) and msg.get("role") == "user" and msg.get("content"):
            return str(msg.get("content"))[:12000]
    return ""


def _looks_trivial(code: str) -> bool:
    """只打印/赋值/文件读写的短代码，不算科研执行。"""
    c = str(code or "").strip()
    if not c or len(c) > 600:
        return False
    if _SCIENTIFIC_CODE.search(c) or _STAT_SIGNALS.search(c) or _EXEC_SIGNALS.search(c):
        return False
    body = re.sub(r"'''.*?'''|\"\"\".*?\"\"\"|'[^']*'|\"[^\"]*\"|#.*", "", c, flags=re.S)
    return bool(re.fullmatch(r"[\s\w.,()\[\]{}\-=+:*#/\\|&<>!?%$@`~^;]*", body))


def _seg_head(segment: str) -> str:
    """取一段命令的首个可执行 token（兼容 cmd /c、call、& 前缀与带路径的 .exe）。"""
    seg = str(segment or "").strip()
    seg = re.sub(r"^(?:call|start)\s+", "", seg, flags=re.I)
    seg = re.sub(r"^cmd(?:\.exe)?\s+/[ck]\s+", "", seg, flags=re.I)
    seg = seg.lstrip("(&").strip()
    if not seg:
        return ""
    tok = seg.split()[0].strip("\"'")
    tok = os.path.basename(tok).lower()
    if tok.endswith(".exe"):
        tok = tok[:-4]
    return tok


def _seg_tokens(segment: str) -> list:
    seg = str(segment or "").strip()
    seg = re.sub(r"^(?:call|start)\s+", "", seg, flags=re.I)
    seg = re.sub(r"^cmd(?:\.exe)?\s+/[ck]\s+", "", seg, flags=re.I)
    seg = seg.lstrip("(&").strip()
    return [t.strip("\"'").lower() for t in seg.split()[:3]] if seg else []


def _terminal_runs_code(command: Any) -> bool:
    """terminal 命令是否真的执行代码/计算工具。

    2026-12-06 修复：旧实现拿 json.dumps(args) 去匹配 `^rscript|python`，
    解释器永远被 `{"command": "` 前缀挡掉 → Rscript/python 全部按
    terminal_not_code_execution 免检。这里改成按命令原文、逐段取首个 token 判断。
    """
    c = str(command or "")
    if not c.strip():
        return False
    if re.search(r"\bR\s+CMD\s+(?:BATCH|check|INSTALL)\b", c, re.I):
        return True
    for seg in re.split(r"(?:;|&&|\|\||\|)", c):
        toks = _seg_tokens(seg)
        if not toks:
            continue
        head = os.path.basename(toks[0]).lower()
        if head.endswith(".exe"):
            head = head[:-4]
        if head in _RUNNER_PREFIXES:
            rest = toks[1:]
            if _RUNNER_PREFIXES[head] and any(t in _RUNNER_PREFIXES[head] for t in rest):
                return True
            continue
        if head in _CODE_BINARIES:
            return True
    return False


def _shell_inner(command: str) -> str:
    """把 `bash -c 'rm ...'` / `powershell -Command Remove-Item ...` 剥成内层命令。"""
    c = str(command or "").strip()
    m = re.match(r"^(?:bash|sh|zsh|pwsh|powershell|cmd(?:\.exe)?)(?:\s+-\w+)?\s+(.+)$", c, re.I)
    return m.group(1).strip().strip("\"'") if m else ""


def _ordinary_tool(task_text: str, tool_name: str, args: Any) -> bool:
    """Strong operation-level exemption: a mixed message's delete step stays ordinary."""
    text = _args_text(args)
    d = _args_dict(args)
    if tool_name == "terminal":
        cmd = str(d.get("command") or d.get("cmd") or "")
        if _ENV_ONLY.search(cmd) and not _terminal_runs_code(cmd):
            return True
        if _ORDINARY_CMD.search(cmd) and not _terminal_runs_code(cmd):
            return True
        inner = _shell_inner(cmd)
        if inner and _ORDINARY_CMD.search(inner) and not _terminal_runs_code(inner):
            return True
    if tool_name in _INLINE_CODE_TOOLS:
        # 科学 import / 建模调用会撤销文件/读取豁免。
        if not _SCIENTIFIC_CODE.search(text):
            if _ORDINARY_CODE.search(text) or _READONLY_CODE.search(text):
                return True
    if tool_name == "write_file":
        path = str(d.get("path") or d.get("file_path") or "").lower()
        if path and not path.endswith(_CODE_EXTS):
            # 写作类任务（论文/润色/摘要）写 md/tex/docx 也要走技能门禁。
            if _WRITING_TASK.search(task_text or "") and path.endswith(_WRITING_EXTS):
                return False
            return True
    # A pure file-management request remains ordinary even if words like 图片/目录 match skills.
    if not text and re.match(r"^\s*(删除|移动|复制|重命名|整理|归档|查看|列出|读取|下载|上传)", task_text):
        if not _GENERAL_COMPLEX.search(task_text):
            return True
    return False


def is_ordinary_operation(es: Any, session: dict, tool_name: str, args: Any) -> bool:
    """Shared with legacy gates: ordinary file/env operations never need KB/skill."""
    try:
        return _ordinary_tool(_task_text(es, session), tool_name, args)
    except Exception:
        return False


def has_domain_evidence(text: str) -> bool:
    """任务文本里是否有可识别的科研领域证据（供 KB 门禁判断该不该要求查库）。"""
    try:
        return bool(_DOMAIN_RESEARCH.search(_analysis_focus(str(text or "")) or str(text or "")))
    except Exception:
        return False


def _needs_lease(es: Any, task_text: str, tool_name: str, args: Any) -> tuple:
    if tool_name not in _EXEC_TOOLS and tool_name not in _ARTIFACT_TOOLS:
        return False, "tool_exempt"
    if _ordinary_tool(task_text, tool_name, args):
        return False, "ordinary_file_or_env_operation"
    # 纯问答里顺手 print 一句不算科研执行（但进入 analysis 级别后仍然要过内容契约）。
    if tool_name in _INLINE_EXEC_TOOLS and str(getattr(es, "analysis_level", "chat") or "chat") == "chat":
        if _looks_trivial(_code_only(args)):
            if _QA_TASK.search(task_text or "") or not _DOMAIN_RESEARCH.search(task_text or ""):
                return False, "trivial_code_in_chat"
    text = _args_text(args)
    if tool_name == "terminal":
        d = _args_dict(args)
        if not _terminal_runs_code(str(d.get("command") or d.get("cmd") or "")):
            return False, "terminal_not_code_execution"
    if tool_name == "remote_cluster":
        action = str(_args_dict(args).get("action") or "").lower()
        if action not in ("run", "submit", "exec", "execute", "run_script", "session_exec"):
            return False, "remote_not_execution"
    if tool_name == "write_file":
        d = _args_dict(args)
        path = str(d.get("path") or d.get("file_path") or "").lower()
        if not path.endswith(_CODE_EXTS):
            if not (_WRITING_TASK.search(task_text or "") and path.endswith(_WRITING_EXTS)):
                return False, "ordinary_text_or_data_write"
    level = str(getattr(es, "analysis_level", "chat") or "chat")
    research = level in ("analysis", "statistical")
    phase = _current_phase(str(getattr(es, "results_dir", "") or ""))
    active_lease = (_state(es) or {}).get(getattr(es, "skill_gate_active_key", "")) or {}
    subtask_text = str(active_lease.get("subtask_text") or "") if active_lease.get("subtask") else ""
    complex_text = bool(_DOMAIN_RESEARCH.search(task_text) or _DOMAIN_RESEARCH.search(text)
                        or (phase and _DOMAIN_RESEARCH.search(phase))
                        or (subtask_text and _DOMAIN_RESEARCH.search(subtask_text)))
    if not (research or complex_text):
        return False, "not_complex_or_research"
    return True, "analysis" if research else "complex_task"


def _analysis_focus(text: str) -> str:
    """Remove file-management clauses before semantic routing.

    The code arguments are intentionally excluded: "print(1+1)" and JSON keys
    must not turn a generic request into query_encode/code-writer work.
    """
    text = str(text or "").strip()
    if not text:
        return ""
    parts = re.split(r"(?:\d+\s*[.、]|[，,。；;\n]+)", text)
    focused = [p.strip() for p in parts if _DOMAIN_RESEARCH.search(p or "")]
    if focused:
        return " ".join(focused)[:12000]
    return text[:12000] if _DOMAIN_RESEARCH.search(text) else ""


def _is_meta_skill(name: str, query: str) -> bool:
    """元技能（技能注册/查找/人设）只在“技能管理”语境里当候选。"""
    if not _META_SKILL_RE.search(str(name or "")):
        return False
    q = str(query or "").lower()
    # 用户说“用 scrna-qc 这个技能处理数据”是科研任务，不是技能管理 —— 不能因为出现“技能”就放行。
    return not _META_INTENT.search(q)


_SEARCH_MEMO: Dict[tuple, tuple] = {}
_SEARCH_MEMO_MAX = 256


def _index_stamp() -> tuple:
    try:
        from memomics import skill_router
        p = skill_router.index_path()
        st = os.stat(p)
        return (p, st.st_mtime_ns, st.st_size)
    except Exception:
        return ("", 0, 0)


def _search(text: str) -> tuple:
    text = _analysis_focus(text)
    if not text:
        return [], ""
    key = (_index_stamp(), text)
    cached = _SEARCH_MEMO.get(key)
    if cached is not None:
        return [dict(r) for r in cached[0]], cached[1]
    try:
        from memomics import skill_router
        result = skill_router.search(text, top_k=10)
        if not result.get("success"):
            rows, err = [], "router_unavailable"
        else:
            rows = []
            for row in result.get("results") or []:
                if float(row.get("score") or 0) < 18:
                    continue
                name = str(row.get("name") or "")
                if not name or _is_meta_skill(name, text):
                    continue
                rows.append({"name": name, "score": row.get("score"),
                             "level": row.get("level"), "when_to_use": str(row.get("when_to_use") or "")[:160],
                             "matched_on": row.get("matched_on") or []})
                if len(rows) >= 6:
                    break
            err = ""
    except Exception as exc:
        rows, err = [], "%s: %s" % (exc.__class__.__name__, exc)
    if len(_SEARCH_MEMO) >= _SEARCH_MEMO_MAX:
        for old in list(_SEARCH_MEMO)[:64]:
            _SEARCH_MEMO.pop(old, None)
    _SEARCH_MEMO[key] = (rows, err)
    return [dict(r) for r in rows], err


def _base_context(es: Any, session: dict) -> Dict[str, Any]:
    text = _task_text(es, session)
    results_dir = str(session.get("results_dir") or getattr(es, "results_dir", "") or "")
    phase = _current_phase(results_dir)
    # 2026-12-06：base 不再含 turn_key —— 同一任务的多轮（继续/唤醒）共享租约；
    # 任务文本变（新 sig）或 phase 变（新阶段）才产生新租约。
    sig = str(session.get("_skill_gate_task_sig") or "") or _digest(" ".join(text.split())[:600], 16)
    base = "%s|%s|%s" % (results_dir, sig, _digest(phase, 10) if phase else "nophase")
    return {"text": text, "phase": phase, "results_dir": results_dir, "base": base,
            "turn": str(session.get("_skill_gate_turn_key") or "legacy")}


def _is_non_method_skill(name: str) -> bool:
    """文献/写作/投稿类技能：化学任务里不能拿来当方法技能。"""
    low = str(name or "").lower()
    return (low in _LITERATURE_SKILLS or low.startswith("nature-") or low.endswith("-submission")
            or any(w in low for w in ("paper", "literature", "writing", "polish", "reviewer")))


# 明确的中文方法名（用户说这些词 = 点名方法，可以直配；泛化的"差异表达"不在此列）。
_ZH_METHOD = {
    "细胞通讯": "cellchat",
    "细胞通讯分析": "cellchat",
    "生存分析": "survival",
    "生存曲线": "survival",
    "拟时序": "trajectory",
    "轨迹推断": "trajectory",
    "空间转录组": "spatial",
    "多组学整合": "multi-omics",
    "差异表达分析": None,  # 泛化描述，不直配
    "差异分析": None,
}


def _zh_direct(query: str, candidates: list) -> str:
    """中文方法名直配：只认明确的方法名，泛化描述不直配。"""
    q = str(query or "")
    for zh, en in _ZH_METHOD.items():
        if en and zh in q:
            for c in candidates:
                name = str(c.get("name") or "").lower()
                if en in name:
                    return str(c.get("name") or "")
    return ""


def _choose_candidate(query: str, candidates: list, pinned: list) -> str:
    """Conservative selection: explicit intent > pin > direct family > clear winner.

    2026-12-07（用户口径：歧义不猜，直接问用户）：
      · 名字直配 / 置顶 / 方法别名（_ALIAS_DIRECT）→ 直接选，不问；
      · 只有 1 个候选 → 直接选；
      · 多个候选但**没有**名字直配 → 不猜，留给歧义问询（返回空）。
    """
    q = str(query or "").lower()
    names = [str(c.get("name") or "") for c in candidates if c.get("name")]
    for name in pinned:
        if name in names:
            return name
    # Do not let a special-purpose skill steal an ordinary analysis request.
    special = {
        "cross-species": ("跨物种", "cross-species", "cross species"),
        "conservation": ("保守性", "conservation"),
        "replication": ("复刻", "复现", "replication"),
        "reproduction": ("复现", "reproduction"),
        "audit": ("审计", "audit"),
        "review": ("审查", "review"),
        "paper": ("论文", "paper"),
        "design": ("设计", "design"),
    }
    # 中文方法名直配（"细胞通讯"→cellchat，"生存分析"→survival；泛化词不直配）。
    zh = _zh_direct(query, candidates)
    if zh:
        return zh
    for c in candidates:
        name = str(c.get("name") or "")
        low = name.lower()
        for alias in _ALIAS_DIRECT.get(name, ()):
            probe = re.escape(alias.lower()) if not str(alias).isascii() else \
                r"(?<![a-z0-9])" + re.escape(alias.lower()) + r"(?![a-z0-9])"
            if re.search(probe, q):
                return name
        if any(marker in low and not any(word in q for word in words)
               for marker, words in special.items()):
            continue
        stem = re.split(r"[-_](?:v\d+|analysis|workflow|pipeline)$", low)[0]
        stem = re.sub(r"[-_](?:memomics|clinical|general|seq)$", "", stem)
        short = {"deg", "qc", "atac", "gsea", "umap", "wgcna", "cnv", "scrna", "snrna", "spatial", "cellchat"}
        if low in q or ((len(stem) >= 4 or stem in short)
                        and re.search(r"(?<![a-z0-9])" + re.escape(stem) + r"(?![a-z0-9])", q)):
            return name
    if not candidates:
        return ""
    if len(candidates) == 1:
        return str(candidates[0].get("name") or "")
    # 2026-12-07：多个候选且没有名字直配 → 不猜，交给歧义问询。
    # 旧逻辑 top>=36 且 top-second>=6 就自动选，会把"做差异表达分析"错绑到 bulk-rnaseq。
    return ""


def _take_session_choice(session: dict, candidate_names: list) -> str:
    """用户在答复里点了名（begin_turn 解析）→ 采用；只认候选内的名字。"""
    choice = str(session.pop("_skill_gate_choice", "") or "").strip()
    if not choice:
        return ""
    for name in candidate_names:
        if str(name).lower() == choice.lower():
            return str(name)
    return ""


def _mark_ambiguity(lease: dict, session: dict, base: str, candidates: list, chosen_by: str) -> None:
    """候选不唯一且用户没选过 → 标记“必须问用户”，选项挂到会话上供答复匹配。"""
    options = [c for c in (candidates or [])[:5] if c.get("name")]
    if chosen_by or lease.get("selected_skill") or len(options) < 2:
        lease["needs_user_choice"] = False
        lease["choice_options"] = []
        return
    lease["needs_user_choice"] = True
    lease["choice_options"] = [{"name": c.get("name"),
                                "when_to_use": str(c.get("when_to_use") or "")[:160],
                                "score": c.get("score")} for c in options]
    pending = session.get("_skill_gate_choice_pending") or {}
    if pending.get("base") != base:
        session["_skill_gate_choice_pending"] = {"base": base,
                                                 "options": [c["name"] for c in options]}


def _lease(es: Any, session: dict, tool_name: str, args: Any) -> Dict[str, Any]:
    leases = _state(es)
    ctx = _base_context(es, session)
    pinned = [str(x) for x in (session.get("pinned_skills") or [])]
    active = leases.get(getattr(es, "skill_gate_active_key", ""))
    # 显式声明的子任务租约（skill_gate action='next'）：父任务未变就一直生效，
    # 这样一轮里第二、第三个分析才不会又被第一段的技能契约拦死。
    if active and active.get("subtask") and active.get("parent_base") == ctx["base"]:
        return active
    current = active
    if (tool_name in ("skill_view", "skill_gate") and current and current.get("base") == ctx["base"]
            and current.get("selected_skill") and not current.get("loaded")):
        return current
    # 2026-12-06：task_plan.md 的 Current Phase 是“当前子任务”的显式声明，
    # 检索时优先用 phase；只有 phase 检索不到候选才回退到整轮原文。
    text = ctx["text"]
    query = text
    if ctx["phase"]:
        phase_rows, phase_err = _search(ctx["phase"])
        if phase_rows:
            candidates, router_error, query = phase_rows, phase_err, ctx["phase"]
        else:
            query = (text + "\n" + ctx["phase"]).strip()
            candidates, router_error = _search(query)
    else:
        candidates, router_error = _search(text)
    if tool_name == "skill_search":
        extra = str(_args_dict(args).get("query") or "").strip()
        if extra:
            extra_rows, extra_err = _search(extra)
            router_error = router_error or extra_err
            if extra_rows:
                merged, seen = [], set()
                for row in extra_rows + candidates:
                    name = row.get("name")
                    if name and name not in seen:
                        seen.add(name)
                        merged.append(row)
                candidates = merged[:6]
            query = (query + "\n" + extra).strip()
    # 候选为空但工具参数里带领域证据（用户只给了路径/命令/代码）→ 用参数再检索一次，
    # 让“E:\data\a.h5ad 看一下”“把这个 .Rmd 跑一遍”这类请求也能自动选技能。
    if not candidates and tool_name in _EXEC_TOOLS and not _DOMAIN_RESEARCH.search(text):
        probe = ""
        try:
            probe = _code_only(args) or str(_args_dict(args).get("command") or "")
        except Exception:
            probe = ""
        probe = _analysis_focus(probe) if probe else ""
        if probe and (_STRONG_DOMAIN.search(probe) or _SCRIPT_PATH.search(probe)):
            # 代码标识符（read_h5ad / calculate_qc_metrics）先拆开再检索，
            # 否则 h5ad 这类关键术语会被当成一个长 token 漏掉。
            arg_rows, arg_err = _search(probe.replace("_", " "))
            arg_rows = [r for r in arg_rows if float(r.get("score") or 0) >= 30]
            if arg_rows:
                candidates, router_error = arg_rows, (router_error or arg_err)
                query = (query + "\n" + probe).strip()
    # 只给了文件/路径：用扩展名补一条领域提示词，压过 "data/sample" 这类通用词造成的噪声。
    hint_text = _extension_hint(text)
    if not hint_text and tool_name in _EXEC_TOOLS:
        try:
            hint_text = _extension_hint(str(_args_dict(args).get("command") or "")
                                        + " " + _code_only(args))
        except Exception:
            hint_text = ""
    if hint_text and not _METHOD_DOMAIN.search(text):
        hint_rows, hint_err = _search(hint_text)
        # 只有“原文没点名方法”（候选为空，或只靠 data/sample 这类水词命中）时才用扩展名兜底，
        # 否则会把用户明确点名的 CellChat 顶掉。
        if hint_rows and (not candidates or (
                not _has_strong_match(candidates)
                and float(hint_rows[0].get("score") or 0) >= 30)):
            candidates, router_error = hint_rows, (router_error or hint_err)
            query = (query + "\n" + hint_text).strip()
    candidate_names = [c["name"] for c in candidates]
    # 临床统计：候选里没有临床/统计技能时补一条规范化检索再合并。
    if _CLINICAL_HINT.search(text) and not any(n in _CLINICAL_SKILLS for n in candidate_names):
        clin_rows, clin_err = _search(_CLINICAL_QUERY)
        if clin_rows:
            merged, seen = [], set()
            for row in list(candidates) + list(clin_rows):
                name = row.get("name")
                if name and name not in seen:
                    seen.add(name)
                    merged.append(row)
            merged.sort(key=lambda r: -float(r.get("score") or 0))
            candidates = merged[:6]
            candidate_names = [c["name"] for c in candidates]
            router_error = router_error or clin_err
            query = (query + "\n" + _CLINICAL_QUERY).strip()
    # 化学/材料：同理补一条规范化检索，避免候选全是生信技能。
    if _CHEM_HINT.search(text) and not any(n in _CHEM_SKILLS for n in candidate_names):
        chem_rows, chem_err = _search(_CHEM_QUERY)
        if chem_rows:
            merged, seen = [], set()
            for row in list(candidates) + list(chem_rows):
                name = row.get("name")
                if name and name not in seen:
                    seen.add(name)
                    merged.append(row)
            merged.sort(key=lambda r: -float(r.get("score") or 0))
            candidates = merged[:6]
            candidate_names = [c["name"] for c in candidates]
            router_error = router_error or chem_err
            query = (query + "\n" + _CHEM_QUERY).strip()
    # 化学/材料任务：候选里只有文献/写作类技能时，不逼用户在这些里选，改为要求检索方法技能或 override。
    domain_gap = ""
    if _CHEM_HINT.search(text) and not any(n in _CHEM_SKILLS for n in candidate_names) \
            and candidates and all(_is_non_method_skill(str(c.get("name") or "")) for c in candidates):
        domain_gap = "chem"
    direct = _choose_candidate(query, candidates, pinned)
    # 用户已经答复过“用哪个技能” → 用它，不重新猜。
    user_choice = _take_session_choice(session, candidate_names)
    chosen_by = "user" if user_choice else ""
    if user_choice:
        direct = user_choice
    if active and active.get("base") == ctx["base"] and active.get("loaded"):
        # 已成功加载的租约是任务契约，不能被后续候选排序/弱匹配换绑。
        # 要换子任务：改 task_plan 的 phase，或先 skill_gate(action='next')。
        active["candidates"] = active.get("candidates") or candidates
        active["router_error"] = router_error
        return active
    if active and active.get("base") == ctx["base"]:
        selected = active.get("selected_skill") or ""
        if (not selected or not candidate_names or selected in candidate_names) and not active.get("loaded"):
            active["candidates"] = candidates or active.get("candidates") or []
            active["router_error"] = router_error
            # 路由失败是当次放行，不是永久豁免；恢复后必须重新履行技能契约。
            # 但 fallback/override 是显式裁决，不能被后续候选刷新覆盖掉。
            if not router_error and candidates and not active.get("fallback_kind"):
                active["fallback"] = False
                active["fallback_reason"] = ""
            if direct:
                active["selected_skill"] = direct
                if chosen_by:
                    active["chosen_by"] = chosen_by
                    active["needs_user_choice"] = False
                active["task_key"] = active["base"] + "|" + direct
                if active["task_key"] not in leases:
                    leases[active["task_key"]] = active
                es.skill_gate_active_key = active["task_key"]
            _mark_ambiguity(active, session, ctx["base"], candidates,
                            active.get("chosen_by") or "")
            return active
    selected = direct
    key = ctx["base"] + "|" + (selected or "ambiguous" if candidate_names else "no-candidate")
    lease = leases.get(key)
    if lease is None:
        lease = {"task_key": key, "base": ctx["base"], "task_text": ctx["text"][:400],
                 "phase": ctx["phase"][:300], "results_dir": ctx["results_dir"], "candidates": candidates,
                 "selected_skill": selected, "loaded": False, "fallback": False,
                 "fallback_reason": "", "fallback_kind": "", "search_observed": False,
                 "router_error": router_error, "wrong_skills": [], "checks": [], "block_hits": {},
                 "chosen_by": chosen_by, "needs_user_choice": False, "choice_options": [],
                 "ask_observed": False, "domain_gap": domain_gap}
        leases[key] = lease
    else:
        lease["candidates"] = candidates or lease.get("candidates") or []
        lease["router_error"] = router_error
        if domain_gap:
            lease["domain_gap"] = domain_gap
        if chosen_by:
            lease["chosen_by"] = chosen_by
            lease["needs_user_choice"] = False
        if not router_error and candidates and not lease.get("loaded"):
            lease["fallback"] = False
            lease["fallback_reason"] = ""
    _mark_ambiguity(lease, session, ctx["base"], candidates or lease.get("candidates") or [],
                    lease.get("chosen_by") or "")
    es.skill_gate_active_key = key
    return lease


def _event(es: Any, lease: Dict[str, Any], action: str, tool_name: str = "", detail: str = "") -> None:
    events = getattr(es, "skill_gate_events", None)
    if events is None:
        events = es.skill_gate_events = []
    events.append({"action": action, "task_key": lease.get("task_key"),
                   "selected_skill": lease.get("selected_skill"), "tool": tool_name,
                   "detail": detail[:300]})
    del events[:-80]
    try:
        root = str(lease.get("results_dir") or "")
        if root:
            directory = Path(root) / "log"
            directory.mkdir(parents=True, exist_ok=True)
            record = dict(events[-1])
            record["candidates"] = [c.get("name") for c in lease.get("candidates") or []][:6]
            with (directory / "skill_gate.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _skill_dir(name: str) -> Optional[Path]:
    root = _home() / "skills"
    try:
        root_key = str(root)
        stat = root.stat()
        cached = _META_CACHE.get(root_key)
        if not cached or cached[0] != (stat.st_mtime_ns, len(list(root.iterdir()))):
            mapping = {}
            for p in root.rglob("skill.json"):
                mapping.setdefault(p.parent.name.lower(), p.parent)
            _META_CACHE[root_key] = ((stat.st_mtime_ns, len(list(root.iterdir()))), mapping)
        return _META_CACHE[root_key][1].get(str(name).lower())
    except Exception:
        return None


def _manifest(name: str) -> Dict[str, Any]:
    d = _skill_dir(name)
    if not d:
        return {}
    try:
        data = json.loads((d / "skill.json").read_text(encoding="utf-8", errors="replace"))
        contract = data.get("skill_gate") if isinstance(data.get("skill_gate"), dict) else data.get("execution_contract", {})
        contract = contract if isinstance(contract, dict) else {}
        assets = []
        for key in ("required_scripts", "required_templates", "entrypoints", "required_entrypoints"):
            value = contract.get(key) or data.get(key) or []
            if isinstance(value, str):
                value = [value]
            assets.extend(str(x) for x in value if str(x).strip())
        packages = []
        for key in ("r_packages", "python_packages", "required_packages"):
            value = data.get(key) or []
            if isinstance(value, str):
                value = re.split(r"[,，]", value)
            if isinstance(value, dict):
                value = list(value)
            packages.extend(str(x).strip() for x in value if str(x).strip())
        tools = contract.get("required_tools") or data.get("required_tools") or []
        if isinstance(tools, str):
            tools = [tools]
        return {"assets": sorted(set(assets)), "packages": sorted(set(packages), key=str.lower),
                "tools": [str(x) for x in tools]}
    except Exception:
        return {}


def _code_only(args: Any) -> str:
    d = _args_dict(args)
    for key in ("code", "command", "script", "content", "text"):
        value = d.get(key)
        if isinstance(value, str) and value.strip():
            # working_dir / environment / notes / paths never count as domain evidence.
            return value[:20000]
    return ""


def _code_tokens(text: str) -> list:
    """Small R/Python/shell lexer: identifiers, strings, call punctuation only."""
    text = str(text or "")
    tokens, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "#":
            end = text.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        if ch.isspace():
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote, i, value, escaped = ch, i + 1, [], False
            while i < n:
                ch = text[i]
                if escaped:
                    value.append(ch)
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    i += 1
                    break
                else:
                    value.append(ch)
                i += 1
            tokens.append(("str", "".join(value)))
            continue
        if ch.isalpha() or ch == "_":
            start, i = i, i + 1
            while i < n and (text[i].isalnum() or text[i] in "_."):
                i += 1
            tokens.append(("id", text[start:i]))
            continue
        if text.startswith("::", i):
            tokens.append(("op", "::"))
            i += 2
            continue
        tokens.append(("op", ch))
        i += 1
    return tokens


def _domain_packages(text: str) -> set:
    """Actual import/library calls; comments and print strings are not calls."""
    tokens = _code_tokens(text)
    found = set()
    r_loaders = {"library", "require", "requirenamespace", "importr"}
    for i, (kind, value) in enumerate(tokens):
        if kind != "id":
            continue
        low = value.lower()
        if low in r_loaders:
            if i + 2 < len(tokens) and tokens[i + 1][1] == "(" and tokens[i + 2][0] in ("id", "str"):
                found.add(tokens[i + 2][1].split(".")[0].lower())
        elif low in ("import", "from") and i + 1 < len(tokens) and tokens[i + 1][0] == "id":
            found.add(tokens[i + 1][1].split(".")[0].lower())
        if i + 1 < len(tokens) and tokens[i + 1][1] == "::":
            found.add(value.split(".")[0].lower())
    return found


def _asset_evidence(text: str) -> str:
    """Only real source/interpreter invocations provide script-path evidence."""
    tokens = _code_tokens(text)
    parts = [value for kind, value in tokens if kind == "id"]
    source_calls = {"source", "source_python", "exec", "execfile", "run", "do.call"}
    interpreters = {"rscript", "rscript.exe", "python", "python.exe", "python3", "py", "bash", "sh", "julia"}
    for i, (kind, value) in enumerate(tokens):
        if kind != "id":
            continue
        low = value.lower()
        if low in source_calls and i + 2 < len(tokens):
            if tokens[i + 1][1] == "(" and tokens[i + 2][0] == "str":
                parts.append(tokens[i + 2][1])
        elif low in {"system", "system2"} and i + 2 < len(tokens):
            if tokens[i + 1][1] == "(" and tokens[i + 2][0] == "str":
                parts.append(_asset_evidence(tokens[i + 2][1]))
        elif low in interpreters and i + 1 < len(tokens) and tokens[i + 1][0] == "str":
            parts.append(tokens[i + 1][1])
    return "\n".join(parts).lower()


def _content_issue(lease: Dict[str, Any], tool_name: str, args: Any) -> str:
    name = lease.get("selected_skill") or ""
    meta = _manifest(name)
    tools = meta.get("tools") or []
    if tools and tool_name not in tools:
        return "技能 %s 要求使用工具 %s，当前为 %s" % (name, "/".join(tools), tool_name)
    assets = meta.get("assets") or []
    if assets and not lease.get("asset_verified"):
        evidence = _args_text(args, 20000).lower()
        if tool_name in _INLINE_CODE_TOOLS or tool_name == "terminal":
            evidence = _asset_evidence(_code_only(args))
        if not any(os.path.basename(a).lower() in evidence or a.lower() in evidence for a in assets):
            return "技能 %s 要求引用对应脚本/模板：%s" % (name, ", ".join(assets[:4]))
        lease["asset_verified"] = True
    # Inline code must show domain evidence.  External script execution is allowed
    # here because the script's own write_file/inline-code creation was gated.
    if tool_name in _INLINE_CODE_TOOLS and (meta.get("packages") or []):
        imported = _domain_packages(_code_only(args))
        declared = {p.lower() for p in meta["packages"] if p}
        if not imported.intersection(declared):
            return "已加载 %s，但代码未体现其声明的分析内容/依赖（%s）" % (name, ", ".join(meta["packages"][:6]))
    return ""


@_synchronized
def check_tool_call(es: Any, session: dict, tool_call_id: str, tool_name: str, args: Any) -> Dict[str, Any]:
    if _mode(session) == "off":
        return {"action": "pass", "reason": "off"}
    if tool_name in ("skill_view", "skill_search"):
        _lease(es, session, tool_name, args)
        return {"action": "pass", "reason": "self_help"}
    task_text = _task_text(es, session)
    needed, kind = _needs_lease(es, task_text, tool_name, args)
    if not needed:
        return {"action": "pass", "reason": kind}
    lease = _lease(es, session, tool_name, args)
    focus_text = str(lease.get("subtask_text") or task_text)
    if session.get("_skill_gate_overlap") or _mode(session) == "shadow":
        _event(es, lease, "shadow", tool_name)
        return {"action": "shadow", "lease": lease}
    if lease.get("router_error") and not lease.get("loaded"):
        # 未加载时当次 fail-open；已加载租约仍须通过工具/资产/依赖内容校验。
        _event(es, lease, "router_fail_open", tool_name)
        return {"action": "pass", "reason": "router_fail_open", "lease": lease}
    candidates = lease.get("candidates") or []
    if lease.get("fallback"):
        _event(es, lease, "fallback_pass", tool_name, lease.get("fallback_reason") or "")
        return {"action": "pass", "reason": "fallback", "lease": lease}
    # 候选不唯一且用户还没选 → 不猜，直接问用户（选择权交还给用户）。
    if lease.get("domain_gap") and not lease.get("chosen_by") and not lease.get("loaded"):
        kind = "化学/材料" if lease.get("domain_gap") == "chem" else "该领域"
        names = "、".join(str(c.get("name")) for c in (candidates or [])[:4])
        message = ("【Skill Gate】这是%s任务，但候选里没有对应的方法技能（现有：%s）。\n"
                   "下一步：调用 skill_search(query='<具体方法，例如 DFT band gap / XRD 精修 / 电化学阻抗拟合>')；"
                   "若检索仍无匹配，用 skill_gate(action='override', reason='<≥20字：为什么必须自实现>') 记录后自实现。\n"
                   "⛔ 不要拿文献/写作类技能顶替，也不要自己挑一个就开始跑。" % (kind, names or "无"))
        _event(es, lease, "domain_gap_block", tool_name, kind)
        return {"action": "block", "message": message + _retry_hint(es, lease, tool_name, args),
                "lease": lease}
    if lease.get("needs_user_choice") and not lease.get("chosen_by") and not lease.get("loaded"):
        opts = lease.get("choice_options") or [
            {"name": c.get("name"), "when_to_use": str(c.get("when_to_use") or "")[:160]}
            for c in candidates[:5]]
        lines = ["【Skill Gate】候选不唯一，禁止自行选择——这一题把选择权交给用户。", "候选："]
        for i, o in enumerate(opts[:5], 1):
            lines.append("%d. %s — %s" % (i, o.get("name"), o.get("when_to_use") or "适用场景见检索结果"))
        lines.append("下一步：调用 ask_user(question='这个子任务用哪个技能？', "
                     "options=[{label:'<技能名>', desc:'<一句话差异>'}, ...])，然后结束本回合等用户答复；")
        lines.append("用户答复后：skill_gate(action='select', skill='<用户选的名字>')，再 skill_view 加载。")
        lines.append("（用户直接回“用第2个/用 <技能名>”也能被识别，无需再问。）")
        lines.append("⛔ 不要自己挑一个就开始写代码。")
        _event(es, lease, "ask_user_choice", tool_name)
        return {"action": "block", "message": "\n".join(lines) + _retry_hint(es, lease, tool_name, args),
                "lease": lease,
                "awaiting_skill_choice": [o.get("name") for o in opts[:5]]}
    if not candidates:
        # 已识别科研/复杂任务先要求真实检索；明确噪声才允许无技能自主实现。
        if _DOMAIN_RESEARCH.search(_analysis_focus(focus_text)):
            message = ("【Skill Gate】已识别为科研/复杂任务，但当前候选检索为空。\n"
                       "下一步：调用 skill_search(query='<当前子任务的方法/目标>') 重试；"
                       "若实际无候选，再调用 skill_gate(action='fallback', reason='<具体自主实现理由>')。")
            _event(es, lease, "no_candidate_block", tool_name)
            return {"action": "block", "message": message + _retry_hint(es, lease, tool_name, args),
                    "lease": lease}
        # 明确噪声：只当次放行；不设置粘滞 fallback。
        _event(es, lease, "no_applicable", tool_name)
        return {"action": "pass", "reason": "no_applicable", "lease": lease}
    selected = lease.get("selected_skill") or ""
    if not selected or not lease.get("loaded"):
        names = []
        for c in candidates[:4]:
            names.append("%s（%s）" % (c["name"], c.get("when_to_use") or "适用场景见检索结果"))
        if selected:
            message = ("【Skill Gate】当前子任务尚未成功加载所选技能 %s。\n"
                       "下一步：调用 skill_view(name='%s')，成功后再写代码或执行。" % (selected, selected))
        else:
            message = ("【Skill Gate】当前子任务在写代码/执行前必须完成技能选择。\n候选：\n- " + "\n- ".join(names) +
                       "\n请对比 when_to_use，调用最匹配的 skill_view(name='<技能名>')。"
                       "\n若候选均不适用：先 skill_search 检索，再 skill_gate(action='override', reason='<≥20字理由>')。")
        _event(es, lease, "block", tool_name, selected)
        return {"action": "block", "message": message + _retry_hint(es, lease, tool_name, args),
                "lease": lease}
    issue = _content_issue(lease, tool_name, args)
    if issue:
        message = ("【Skill Gate】技能执行契约未满足：%s\n"
                   "请按已加载技能的脚本/模板/依赖修改后再试。\n"
                   "如果这是**另一个子任务**（不是 %s 该做的事）：先 skill_gate(action='next', "
                   "task='<子任务描述>')，再 skill_view 对应技能。" % (issue, selected))
        _event(es, lease, "content_block", tool_name, issue)
        return {"action": "block", "message": message + _retry_hint(es, lease, tool_name, args),
                "lease": lease}
    lease.setdefault("checks", []).append({"tool": tool_name, "task_key": lease.get("task_key")})
    del lease["checks"][:-40]
    _event(es, lease, "pass", tool_name)
    return {"action": "pass", "reason": "lease_valid", "lease": lease}


@_synchronized
def observe_start(es: Any, session: dict, tool_call_id: str, tool_name: str, args: Any) -> None:
    if tool_name == "skill_search":
        _lease(es, session, tool_name, args)
        return
    if tool_name != "skill_view":
        return
    lease = _lease(es, session, tool_name, args)
    name = str(_args_dict(args).get("name") or "").strip()
    if name:
        es.skill_gate_pending_loads[str(tool_call_id)] = {"task_key": lease["task_key"], "name": name}


def _success_payload(result: Any) -> Dict[str, Any]:
    value = result
    for _ in range(2):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except Exception:
                return {}
        else:
            break
    if isinstance(value, dict) and isinstance(value.get("result"), (dict, str)):
        return _success_payload(value["result"])
    return value if isinstance(value, dict) else {}


@_synchronized
def observe_complete(es: Any, session: dict, tool_call_id: str, tool_name: str, args: Any, result: Any) -> None:
    leases = _state(es)
    active = leases.get(getattr(es, "skill_gate_active_key", ""))
    current_ctx = _base_context(es, session)
    if tool_name in ("ask_user", "ask_user_question", "clarify"):
        # 真的问过用户 → 记下来；后续 select 才被允许。
        if active is not None:
            active["ask_observed"] = True
            _event(es, active, "asked_user", tool_name)
        return
    if tool_name == "skill_search" and (
            active is None or active.get("base") != current_ctx["base"]):
        active = _lease(es, session, tool_name, args)
    if tool_name == "skill_search" and active is not None:
        payload = _success_payload(result)
        active["search_observed"] = True
        if payload.get("success"):
            for row in payload.get("results") or []:
                name = str(row.get("name") or "")
                if not name or _is_meta_skill(name, str(payload.get("query") or "")):
                    continue
                if not any(c.get("name") == name for c in active.get("candidates") or []):
                    active.setdefault("candidates", []).append({"name": name, "score": row.get("score"),
                        "level": row.get("level"), "when_to_use": row.get("when_to_use", ""),
                        "matched_on": row.get("matched_on") or []})
        return
    if tool_name != "skill_view":
        return
    pending = es.skill_gate_pending_loads.pop(str(tool_call_id), None)
    if not pending:
        return
    lease = leases.get(pending["task_key"])
    if lease is None:
        return
    payload = _success_payload(result)
    ok = payload.get("success") is True and bool(str(payload.get("content") or "").strip())
    name = pending["name"]
    acceptable = [c.get("name") for c in lease.get("candidates") or []]
    if name not in acceptable:
        if name not in lease.setdefault("wrong_skills", []):
            lease["wrong_skills"].append(name)
        _event(es, lease, "load_rejected", tool_name, name)
        return  # 查看无关技能不撤销当前已经成立的租约
    if lease.get("needs_user_choice") and not lease.get("chosen_by"):
        # 候选不唯一、用户还没选 → 看了也不算“加载成功”，避免先看后猜。
        lease["deferred_load"] = name
        _event(es, lease, "load_needs_user_choice", tool_name, name)
        return
    if ok and not lease.get("loaded"):
        lease["selected_skill"] = name
        lease["loaded"] = True
        lease["loaded_content_chars"] = len(str(payload.get("content") or ""))
        lease["fallback"] = False
        _event(es, lease, "loaded", tool_name, name)
    else:
        # 重复加载/失败查看不撤销先前成功证据，也不让加载顺序换掉当前契约。
        _event(es, lease, "load_ignored" if ok else "load_failed", tool_name, name)


def _retry_hint(es: Any, lease: Dict[str, Any], tool_name: str, args: Any) -> str:
    """同一调用被拦第二次起给强提示，压掉“重试同一段代码”的 token 放大。"""
    sig = "%s|%s" % (tool_name, _digest(_args_text(args, 800), 10))
    hits = lease.setdefault("block_hits", {})
    hits[sig] = int(hits.get(sig, 0)) + 1
    n = hits[sig]
    if n < 2:
        return ""
    return ("\n（同一调用第 %d 次被拦：不要重复提交。换成 skill_view 加载，或 "
            "skill_gate(action='next'/'override') 说明情况再继续。）" % n)


def _open_subtask(es: Any, session: dict, task: str) -> Dict[str, Any]:
    """开一个新的子任务租约：让一轮里的第二个/第三个分析能换绑自己的技能。"""
    task = re.sub(r"\s+", " ", str(task or "")).strip()
    if len(task) < 4:
        return {"ok": False, "error": "next 需要子任务描述（≥4 字符，写清方法/对象）"}
    if not (_DOMAIN_RESEARCH.search(task) or _GENERAL_COMPLEX.search(task)):
        return {"ok": False, "error": "子任务描述里没有可识别的方法/对象，不能靠这个动作绕过技能门禁"}
    leases = _state(es)
    ctx = _base_context(es, session)
    pinned = [str(x) for x in (session.get("pinned_skills") or [])]
    candidates, router_error = _search(task)
    direct = _choose_candidate(task, candidates, pinned)
    candidate_names = [c["name"] for c in candidates]
    user_choice = _take_session_choice(session, candidate_names)
    chosen_by = "user" if user_choice else ""
    if user_choice:
        direct = user_choice
    key = ctx["base"] + "|sub:" + _digest(task, 10)
    lease = leases.get(key)
    if lease is None:
        lease = {"task_key": key, "base": key, "parent_base": ctx["base"], "task_text": task[:400],
                 "phase": ctx["phase"][:300], "results_dir": ctx["results_dir"],
                 "candidates": candidates, "selected_skill": direct, "loaded": False,
                 "fallback": False, "fallback_reason": "", "fallback_kind": "", "search_observed": False,
                 "router_error": router_error, "wrong_skills": [], "checks": [], "block_hits": {},
                 "subtask": True, "subtask_text": task, "chosen_by": chosen_by,
                 "needs_user_choice": False, "choice_options": [], "ask_observed": False}
        leases[key] = lease
    else:
        lease["candidates"] = candidates or lease.get("candidates") or []
        lease["router_error"] = router_error
        if not lease.get("loaded"):
            lease["selected_skill"] = direct or lease.get("selected_skill") or ""
        if chosen_by:
            lease["chosen_by"] = chosen_by
    _mark_ambiguity(lease, session, ctx["base"], candidates or lease.get("candidates") or [],
                    lease.get("chosen_by") or "")
    es.skill_gate_active_key = key
    _event(es, lease, "subtask_open", detail=task)
    return {"ok": True, "status": "subtask_opened", "lease": lease}


def _select_skill(es: Any, session: dict, skill: str) -> Dict[str, Any]:
    """把“用户选中的技能”绑定到当前租约（这是歧义场景的唯一出口）。"""
    skill = str(skill or "").strip()
    if not skill:
        return {"ok": False, "error": "select 需要 skill（用户选中的技能名）"}
    lease = _lease(es, session, "skill_gate", {})
    names = [str(c.get("name") or "") for c in lease.get("candidates") or []]
    match = next((n for n in names if n.lower() == skill.lower()), "")
    if not match:
        return {"ok": False, "error": "该技能不在当前候选里：%s" % ", ".join(names[:5])}
    if lease.get("needs_user_choice") and not lease.get("chosen_by") and not lease.get("ask_observed"):
        return {"ok": False, "error": "候选不唯一时不能自己定：先 ask_user 把候选给用户选，再 select"}
    leases = _state(es)
    lease["selected_skill"] = match
    lease["chosen_by"] = lease.get("chosen_by") or "user"
    lease["needs_user_choice"] = False
    lease["choice_options"] = []
    lease["fallback"] = False
    if not lease.get("subtask"):
        lease["task_key"] = str(lease.get("base") or "") + "|" + match
    leases[lease["task_key"]] = lease
    es.skill_gate_active_key = lease["task_key"]
    session["_skill_gate_choice_pending"] = {}
    _event(es, lease, "select", detail=match)
    return {"ok": True, "status": "selected", "lease": lease}


@_synchronized
def handle_tool(es: Any, session: dict, action: str = "status", reason: str = "",
                task: str = "", skill: str = "") -> Dict[str, Any]:
    action = str(action or "status").lower()
    if action == "next":
        return _open_subtask(es, session, task)
    if action == "select":
        return _select_skill(es, session, skill)
    lease = _lease(es, session, "skill_gate", {})
    if action == "status":
        return {"ok": True, "mode": _mode(session), "lease": lease}
    if action == "fallback":
        reason = str(reason or "").strip()
        if len(reason) < 8:
            return {"ok": False, "error": "fallback 必须给出至少 8 个字符的具体理由"}
        if not lease.get("search_observed"):
            return {"ok": False, "error": "先调用 skill_search 检索当前任务"}
        if lease.get("candidates"):
            return {"ok": False, "error": "仍有适用候选，不能声明无技能；请加载匹配的 skill_view，或重新检索并说明排除依据"}
        lease["fallback"] = True
        lease["fallback_kind"] = "fallback"
        lease["fallback_reason"] = reason[:500]
        _event(es, lease, "fallback", detail=reason)
        return {"ok": True, "status": "fallback_allowed", "lease": lease}
    if action == "override":
        # 候选都不合适的“审计出口”：必须真的检索过，并写清排除依据。
        reason = str(reason or "").strip()
        if not lease.get("search_observed"):
            return {"ok": False, "error": "先调用 skill_search 检索当前任务"}
        if len(reason) < 20:
            return {"ok": False, "error": "override 需要写清现有候选为何都不适用（≥20 个字符）"}
        lease["fallback"] = True
        lease["fallback_kind"] = "override"
        lease["fallback_reason"] = ("override: %s" % reason)[:500]
        _event(es, lease, "override", detail=reason)
        return {"ok": True, "status": "override_allowed", "lease": lease}
    return {"ok": False, "error": "action 仅支持 status / fallback / next / override / select"}


# Tool surface is discovered with the other built-in tools.  It is hidden when
# no MemOmics index exists, so other Hermes distributions are unaffected.
from tools.registry import registry
from tools.skills_search_tool import _index_available


def _tool_handler(args, **kwargs):
    sid = str(kwargs.get("task_id") or _args_dict(args).get("task_id") or "")
    session = _SESSIONS.get(sid)
    if session is None:
        return json.dumps({"ok": False, "error": "当前会话未接入 Skill Gate"}, ensure_ascii=False)
    from webui import enforcement as enf
    es = enf.get_enforcement(sid)
    a = _args_dict(args)
    return json.dumps(handle_tool(es, session, a.get("action", "status"), a.get("reason", ""),
                                  a.get("task", ""), a.get("skill", "")),
                      ensure_ascii=False)


registry.register(
        name="skill_gate", toolset="skills",
        schema={"name": "skill_gate", "description": (
            "查看/推进当前子任务的技能租约。"
            "status 看现状；换子任务用 next(task=...)；"
            "候选不唯一时先用 ask_user 让用户选，再用 select(skill=...) 绑定用户的选择；"
            "候选均不适用时先 skill_search，再用 override(reason=...)；"
            "确认无候选才用 fallback。不要用它们绕过可用技能，也不要替用户在歧义里做决定。"),
            "parameters": {"type": "object", "properties": {
                "action": {"type": "string", "enum": ["status", "fallback", "next", "override", "select"]},
                "reason": {"type": "string", "description": "fallback/override 的具体理由"},
                "task": {"type": "string", "description": "next 的子任务描述（方法+对象）"},
                "skill": {"type": "string", "description": "select 时用户选中的技能名"}},
                "required": ["action"]}},
        handler=_tool_handler, check_fn=_index_available, emoji="🧭")

