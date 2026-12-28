---
name: statistical-design-review
description: "审查/审计已提出的统计方案与实验设计：分析单位（伪重复）、多重比较校正、比例/组成数据的相关分析、样本量与功效、预注册。触发：\"审一下这个统计方案\" / \"指出问题并给出正确做法\" / \"这样用 t 检验两两比较合适吗\" / \"Pearson 分析相关性对不对\" / \"每组 6 只够吗\" / 统计设计审查 / statistical plan review / pseudoreplication。"
when_to_use: "[statistical-design-review] 用户给出实验设计 + 打算用的统计方法（几组、每组几只/几例、测量在哪一层、用什么检验），要求审查、挑毛病、给正确做法时；或投稿前统计自查、审稿人质疑重复数/检验方法时。区别于 design 阶段的样本量规划（那是 experimental-design-statistics）。"
trigger_level: RED
trigger_keywords: ["审统计方案", "统计方案审查", "统计设计审查", "实验单位", "伪重复", "pseudoreplication", "多重比较", "两两 t 检验", "每组 6 只", "Pearson 相关", "比例相关", "功效不足", "统计方法审查", "statistical plan review", "两组比较", "小样本两组比较", "Welch t 检验", "Hedges g", "效应量计算", "BH FDR", "q 值校正", "多重检验校正", "differential 判定", "双峰", "组内结构", "结构缺陷", "离群点", "Grubbs", "MDES", "最小可检出效应", "留一法", "jackknife", "结论分级", "能不能下结论", "结论有多可靠", "数据不干净"]
---

# 统计方案审查（Statistical Design Review）

审查**已提出**的统计方案（不是帮用户设计新实验），产出 = 严重度分级的问题清单 + 可落地的正确做法 + 复核证据。
上游设计与功效规划见 `experimental-design-statistics`；统计报告口径与失败模式分类见 `nature-statistics`
（本 skill 与它们互补：它们讲"怎么设计 / 怎么写方法学"，本 skill 讲"**怎么审一份已成型的方案并给出修正**"）。

## 关键算法只调用发布包

统计检验、效应量、置信区间、多重校正、功效、聚类、降维及异常检测必须直接使用与设计匹配的正式发布包函数。执行前核对包和函数，保留版本、调用参数和运行日志。只允许自行编写读表、分组、列映射、输入检查、编排及展示代码。不得照着公式、论文、历史脚本或其他语言手写算法，也不得只导入包却自行计算关键结果。

缺少正式函数、包缺失、版本不兼容或适用条件未满足时，停止相关分析并说明原因。未经确认不得安装包或切换方法。历史案例只供解释，不得照搬其中旧算法和模拟结果。

MemOmics Agent 只通过受检入口提交完整的公开包函数调用。下文 R 示例供独立人工环境复核，禁止通过终端、动态加载或临时脚本绕过检查。若入口不支持所需调用，保留设计审查和未完成项，不能声称已完成模拟或出图。已核验摘要的两组比较 Python 固定模板按下文专用指引使用。

## 何时用 / 何时不用

- ✅ 用户话里同时有**设计**（组数、每组 n、测量层级）+ **统计方法**（t 检验/Pearson/ANOVA…），并要求审/挑错/给正确做法。
- ✅ 只给了方法没给数据 → **照样能审**（本 skill 用模拟数据演示偏差，不依赖用户数据）。
- ❌ 只是问某个检验的定义（走 knowledge 查询）。
- ❌ 用户给了数据要"帮我跑分析"（走对应分析 skill，不适用本流程）。

## 🔴 核心手法：用模拟数据把偏差跑出来（本 skill 的命门）

**不要只断言"这样会有伪重复、p 值会虚小"**——按用户的设计造一份模拟数据，把**错误口径与正确口径的 p 值并排**给出来。
这一步把"我认为"变成"跑出来就是这样"，是这类审查唯一有说服力的证据；也是后续 rail_review(post) 的图来源。

按真实设计设置模拟数据（组数 × 每组动物数 × 每只子样本数，组间效应取小/中 `d≈0.5`）→
① 错误口径（子样本当 n，未校正两两 t）② 个体均值 + ANOVA + Tukey ③ LMM + ICC ④ 功效表 → 打印对照表。

**历史模拟示例（2026-09-25，小鼠 3 组×6 只×16 根纤维/只，真实效应 d=0.5）**：

| 口径 | A-C / B-C 的 P | 判定 |
|---|---|---|
| 纤维当 n=288，两两 t 检验 | 3.7e-05 / 1.6e-03 | ✗ 虚假显著 |
| 每只小鼠均值（n=6/组）+ ANOVA + Tukey | 0.174 / 0.457（p adj）| ✓ |
| LMM `y ~ Group + (1\|Mouse)` | 0.077（C vs A），**ICC=0.289** | ✓ 推荐 |

历史模拟中，按个体处理后证据不足。不可据此断言没有效应。功效和 ICC 应在当前设计和实际环境下重新计算。

当前脚本 `scripts/stats_plan_audit_demo.R` 使用 `lmerTest::lmer` 和 `performance::icc` 的调整后 ICC。此处为高斯随机截距模型，ICC 排除固定效应方差。控制组别的偏相关使用哑变量矩阵和 `ppcor::pcor.test`。各组共享样本时，独立检验的家族错误率仅作演示。

## 输出骨架（照此组织，别写成散文）

1. **一句话结论 + 严重度标签**（"方向对，但有两处 P0 会被审稿人打回"）。
2. **逐条问题表**：`级别 | 问题 | 为什么错 | 后果`。
3. **实测证据**（上节的对照表 —— 数字优先）。
4. **正确做法**：比较类 / 相关类 / 样本量与可复现分块给，配检验选择流程。
5. **方法复核**：列出已发布的包函数、版本和参数。缺包时说明缺项，不擅自安装。
6. **待补信息 AUTHOR_INPUT_NEEDED**：只列**会改变下一步动作**的问题（测量层级、是否配对、协变量、细胞数）。
7. **参考来源**：KB/技能 + ≥2 篇带 PMID/DOI 的文献 + 本次模拟复现的脚本/图路径。

## 五大红旗（P0/P1 速查，带判据）

| 级别 | 红旗 | 判据 / 要说清什么 |
|---|---|---|
| **P0** | **分析单位错位（伪重复）**：纤维/细胞/视野/孔/读数都不是独立实验单位 | 动物/供体才是 n；报 **ICC 或方差分量**作证据 |
| **P0** | **多组两两 t 检验未校正** | 明确比较族。按设计使用 `stats::TukeyHSD` 或 `multcomp::glht` |
| **P1** | **比例/组成数据直接 Pearson** | 受限 [0,1] + 和恒为 1 + 二项抽样误差 + 常非正态 → logit/CLR/ILR 变换或 beta 回归 |
| **P1** | **相关分析忽略分组** | 多组合并画一条线 = 组间均值差被读成"相关"（Simpson 悖论）→ 偏相关 / 分组散点 / Group 入模 |
| **P1** | **小样本无功效说明** | 给 MDE（最小可检测效应）；`n=6/组` 只能检出大效应 |
| **P2** | 只报 P 无效应量/CI；比较族未定义；配对/区组不明；技术重复当独立点；体重等协变量未纳入 | 报告 = 效应量 + 95% CI + 精确 P + **n 的定义（一律写动物数）** |
| **P1** | **配对与独立效应量混排** | 使用 `effectsize::repeated_measures_d` 前核对所装版本的标准化分母和修正选项。报告所选尺度，不能将配对效应量直接与独立组 Hedges’ g 混排 |

配套：**相关 ≠ 因果**（措辞限"关联"）；**技术重复先平均**；**有序因素（剂量/年龄梯度）用趋势检验**（线性趋势 / Jonckheere-Terpstra）而非两两比较。

## 正确做法

### 比较类（多层测量的多组比较）

```mermaid
flowchart TD
  A[原始测量] --> B{数据在哪一级?}
  B -->|子样本级 每条一个记录| C[主分析 LMM<br/>y ~ Group + 动物随机截距<br/>报 ICC 与方差分量]
  B -->|已聚合到个体| D[个体均值 n=每组动物数]
  C --> E{残差正态 + 方差齐?}
  D --> E
  E -->|是| F[one-way ANOVA + Tukey HSD]
  E -->|否| G[Kruskal-Wallis + Dunn 或稳健/置换]
  F --> H[效应量 + 95% CI + 精确 P<br/>n 写动物数]
  G --> H
```
> mermaid 节点文字里**不要写竖线**（会破坏解析）——随机截距写"动物随机截距"而不是 `(1|Animal)`。

- 主分析 LMM，**同时给一个不依赖 LMM 的敏感性分析**（个体均值 + ANOVA + Tukey 或 Kruskal-Wallis + Dunn）；两法一致才下结论。
- 子样本按类型分层（如纤维类型 I/IIa/IIx）→ 类型进固定效应：`y ~ Group*FiberType + (1|Animal)`。

### 相关类（有界变量 vs 连续表型）

1. **单位对齐**：每个个体一个配对点；表型重复测量先取均值；**细胞数决定比例精度，不能当 n**。
2. **变换**：logit / CLR / ILR；出现 0/1 时先核对分母和过程，再选择明确支持边界值的发布包模型。
3. **主分析**：Spearman（对单调非线性/离群稳健）+ Pearson 作敏感性；比例在 (0,1) 且要建模方差 → beta 回归。
4. **控制分组**：用 `ppcor::pcor.test` 控制组别哑变量，或将 Group 纳入回归模型；各组截距不同时优先"分组散点 + 组内/偏相关"，**不要合并成一条总体相关线**。
5. **多重比较**：多个细胞类型 → BH-FDR。
6. **报告**：r 或 ρ + 95% CI + n + 精确 P + 分层散点图。

### 样本量与可复现
n 太小且无法加动物 → 方法里写功效/MDE，结论降级为探索性；**投稿前冻结统计分析计划（SAP）**（主模型/校正/变换/离群规则事先写死，防事后试到显著）。

## 小样本两组比较的执行口径（n ≤ 10/组，独立两组）

**触发**：用户给了小表（几个基因/指标 × 每组 5–10 例）要「两组比较 + p + 效应量 + q」，且**表头/列名由用户指定**。
先定口径再写代码；四项（检验名、效应量定义、校正方法、flag 判据）都要落进产物和回复。
调用 `scripts/two_group_compare.py` 前，核对 `requirements-lock.txt` 中的 NumPy 2.4.6、SciPy 1.18.0、statsmodels 0.14.6。脚本校验导入和分发版本，将版本与函数名打印到标准错误流。缺包或版本不符即停止。可用 `--selftest` 复核固定输入，不能把自测输出写成用户结果。任一指标数据不足时停止，以免静默改变检验族。

在 MemOmics 内，先用 `terminal` 运行固定模板自检 `python -I memomics_home/skills/bioinformatics/statistical-design-review/scripts/two_group_compare.py --selftest`。仅已核对摘要的本机模板可走此路径。分析时将末尾的 `--selftest` 换成已确认的输入、输出、组别和判据，例如 `--input expr.csv --output results.csv --groups A,B --flag q`。其他脚本请使用受检的完整包调用入口。

**先核对独立对象。** 输入 CSV 的每行对应一个样本的一项指标，默认列为 `sample,donor,group,gene,expr`。样本 ID 和真实独立对象 ID 均必填，必须来自用户核对过的原始记录并分列提供。默认识别 sample_id、donor、subject、patient、batch 等列名。非标准列名用 `--sample-col`、`--unit-col`、`--batch-col` 指定。若原表只有样本 ID，或对象列和样本列完全相同，停止计算，请用户核对原始采样记录并提供真实对象列。口头确认样本独立无法替代该列。禁止由模型复制、改名或重新编号样本列充当对象 ID，也不能拿行号、细胞或文库编号代替供者。保留批次和其他原有标识列。

输出必须使用新的 CSV 文件名。极小的非零 P 值和 q 值以科学计数法显示。若 SciPy 双侧 Welch 检验返回精确零，模板会因数值下溢停止整个检验族。请先复核输入和数值精度，不得报告 P=0、擅自设定下限或删除该指标后继续校正。

同一对象多次取样、配对、组别与批次完全重合、指标间样本集合不一致或记录缺失时，停止后说明原因，按研究设计选用其他正式方法。此模板不会自动聚合、筛选、去掉缺失行或校正批次。多批次存在重叠仍需评估混杂。报告两组的独立对象数及本次校正涵盖的指标数。

### 1) 检验选择（按数据结构，不按口味）

| 数据结构 | 主检验 | 说明 |
|---|---|---|
| 独立两组、方差不齐风险 | **Welch 双侧 t**（不等方差） | `scipy.stats.ttest_ind(equal_var=False, alternative="two-sided")`，须核对独立性和异常值 |
| 同一供体 Pre/Post（真配对） | 配对 t / Wilcoxon signed-rank | 使用适合配对设计的正式函数，禁止调用本独立组模板 |
| 有序梯度（剂量/年龄档） | 趋势检验 | 不要退化成两两比较 |
| 明显非正态 + n 相同 | Mann-Whitney U | p 常与 t 检验同量级；别为"更保守"无脑换 |

⚠️ **样本命名 `A_1..6 / B_1..6` 不构成配对证据**：编号相同可能只是列表顺序。判定配对看是否同一供体/同一批次，
拿不准就**问一句**（`ask_user`），并给「若按配对算结果怎么变」的敏感性分析。

### 2) 效应量与方向

调用 `statsmodels.stats.meta_analysis.effectsize_smd`，将 B 组参数放在前面，A 组放在后面。输入使用 `numpy.mean` 和 `numpy.std(ddof=1)` 的结果。Hedges’ g 采用合并标准差和小样本修正，正值代表 B 组均值较高。Welch 检验的标准误与该标准化尺度不同。模板保留原 Welch 统计量 A 减 B 的顺序，双侧 P 值不受方向影响。

### 3) 多重检验

按预先定义的检验族调用 `statsmodels.stats.multitest.multipletests(method="fdr_bh")`。报告原始 P 值和校正结果，不得根据初次结果剔除指标后再重新选择检验族。

### 4) 🔴 固定表头同时含 `pvalue` + `qvalue` + `differential` 时：flag 判据必须自曝

用户指定的表头同时要原始 p、校正 q 和 yes/no 判定列 ⇒ **判据选择会改变结论，必须写明**：

- 默认按 BH 校正后的 `q < 0.05` 判定。仅在用户明确指定原始 P 值时使用 `--flag p`，并说明该标记未控制多重比较。
- **主动点出边界行**（`p < 0.05` 但 `q ≥ 0.05`）——本次 GENE3 `p=0.0271 / q=0.0813`。
  不说 = 用户自己发现产物自相矛盾（交付缺陷）；说到 = 严谨性加分项。
- 同时报告 p 和 q。校正结果可能与原始值一致，尤其当检验族只有一项时。以实际包函数返回值为准。
- 列名写不下判据时，把判据写进回复 + 备注列/notes，别默默决定。

### 5) 小样本局限清单（回复里必写，4 条起）

1. 小样本不显著不能证明无差异。按事先指定的效应大小和设计评估功效，报告置信区间。
2. 正态性/方差齐性在 n=6 下几乎无法检验 ⇒ 前提只能写"未发现明显违背"。
3. 配对结构不明（见 1 节）；未校正性别/年龄/批次等协变量。
4. 数据若形似合成/演示数据（基因名 `GENE1..N`、数值整齐、样本名 `A_1..6`）→ **如实说"疑似模拟数据"**，
   不要把演示产物当生物学结论；同时**不做**任何额外分析（用户只要口径说明时）。

## 小样本表「有缺陷」时怎么算：结构缺陷分诊 → 结论分级（2026-10-18 实测）

**触发**：用户给的小样本表**不是干净数据**——文件名带 `flawed/clean/v2`、某组内出现大间隙或离群点、或你上一轮说过"干净"；
用户要「**哪些真有差异、结论有多可靠**」。完整实测数字与三情景模拟见 `references/small-n-two-group-structural-flaws.md`。

### 功效与可检测效应

平衡独立两组的规划值使用 `statsmodels.stats.power.TTestIndPower.solve_power`。选择双侧、等方差、组比 1、α=0.05、目标功效 0.80，求解 `effect_size=None`。每组 6 例时，最小可检测效应为 |Cohen’s d| 约 1.796。该模型不能估计异方差 Welch 检验的实际功效，不能据此直接给 Hedges’ g 划线。样本量不平衡或设计不同应另选正式函数。要支持等效性结论，必须预先定义有意义的等效界值，并使用适合设计的等效检验。

### 结构审查

- 组内存在多个峰时，先看原始点和采样批次。必要时以 `diptest::dip.test` 考察单峰性并说明小样本局限。禁止用自设间隙阈值判定存在亚群。
- 单点异常时核查样本来源和预设质控规则。符合假设时可用 `outliers::grubbs.test`。不要用离群检验代替结构审查。
- 组内重复值使用 `base::duplicated` 核对行、样本 ID 和测量精度。不得自行推算重复期望再据此删除观测。
- 下表为历史示例。只有独立的质控或来源证据才能更改标签和剔除观测，必须同时保留原始数据。

### 单点离群不要二选一 —— 跑三情景（本次实测）

| 情景 | n | diff | p | g |
|---|---|---|---|---|
| 保持原点（真高反应者） | 6v6 | 2.458 | 4.3e-3 | 2.62 |
| 剔除（QC 不合格） | 5v6 | 2.957 | ~1e-10 | 28.6 |
| 标签错误（归入另一组） | 5v7 | 2.961 | ~1e-10 | 30.3 |

三方向一致 ⇒ **方向结论稳健、不依赖该点归属**；但机制解读仍不可下。
（注：离群点让差异被**低估**，剔除后更强 ⇒ "剔除后更强"能证方向稳健，不能证原结论。）

### 敏感性分析与报告

根据实际设计选用 `scipy.stats.ttest_ind`、`stats::lm` 的分层和交互模型、`sklearn.model_selection.LeaveOneOut` 生成留一子集，并在每个子集调用相同正式检验。记录效应量、区间、原始与校正 P 值、设计假设和无法估计的情况。探索性分层结果不能作为事先预设的确认性结论。

### 🔴 交付格式（用户偏好，2026-10-18）

- 每条"**能下**"的结论必须**并排**给出"**不能下 + 原因**"。用户原话是"哪些真有差异、**哪条结论不能下、为什么**"——只报阳性发现 = 没答完。
- 按用户要求和数据权限展示原始值，核对有效样本、重复记录和异常观测，说明所用正式诊断函数及局限。
- 文献检索若未命中对口证据（本次两轮 `search_papers` 均返回不相关论文）⇒ "是批次结构""是错标"这类归因**必须标注为推断而非文献支持**，不得虚构引证。

### 平台机制（本次踩到）

- 裁决 `next_actions` 中 `owner=ai` 的条目**必须真执行**，并在 `todo` 里把对应项（id 形如 `debate_todo_<n>_<i>`）标 `status='completed'`；否则 `save_knowledge` / `generate_report` 等入库类工具被硬拦：`⛔ 辩论裁决的硬约束还没满足…`。
- `record_run(script_name=...)` 里的脚本名**必须真实落盘**——先 `write_file` 写脚本再 record_run，否则运行记录指向不存在的文件。
- 辩论场景 = `stats_design`；本次 L2 裁决 = **modify / medium**，rubrics 扣分集中在 `design_validity=5`（缺元数据）。

## 可复用 R 代码（2026-09-25 实测跑通）

```r
m <- lmerTest::lmer(CSA ~ Group + (1 | Mouse), data = fiber)
car::Anova(m)
lme4::VarCorr(m)
performance::icc(m)[["ICC_adjusted"]]
emmeans::emmeans(m, pairwise ~ Group, adjust = "tukey") # 未装 → 先问用户再装

# 敏感性分析：不依赖 LMM。⚠️ 按分组聚合用 tapply，不要 aggregate（字符型分组列报 non-numeric-alike）
mu  <- tapply(fiber$CSA, fiber$Mouse, mean)
grp <- tapply(as.character(fiber$Group), fiber$Mouse, function(x) x[1])
agg <- data.frame(Mouse = names(mu), Group = factor(grp), CSA = as.numeric(mu))
stats::TukeyHSD(stats::aov(CSA ~ Group, data = agg))
rstatix::kruskal_test(CSA ~ Group, data = agg)          # 非正态备选

# 比例 - 表型（每个体一个点）
stopifnot(all(is.finite(d$prop) & d$prop > 0 & d$prop < 1))
d$lg <- stats::qlogis(d$prop)
stats::cor.test(d$lg, d$grip, method = "spearman")             # 稳健主分析
controls <- stats::model.matrix(~ Group, data = d)[, -1L, drop = FALSE]
ppcor::pcor.test(d$prop, d$grip, controls, method = "pearson")

stats::power.t.test(n = 6, delta = 0.5, sd = 1)$power
```

先在实际运行环境核实包版本。偏相关的控制变量和表型应使用同一组完整观测。选择组别哑变量时排除截距，检查矩阵秩和样本自由度。如果包或适用条件缺失，停止对应步骤，报告未完成项。

## 诊断图（统计审查也该出图，且这是过 rail_review(post) 的正解）

rail_review(post) 对无图脚本硬判 failed（`未生成任何图片`）。**正解不是凑占位图，而是出一张真实诊断面板**（本身就是交付内容）：
四联图（`par(mfrow=c(2,2))`，base graphics，零依赖）= A 伪重复代价（`-log10(P)` 双色柱 + 0.05 阈值线）/ B 嵌套结构（逐动物箱线 + 动物均值点）/
C 功效缺口（power vs n 三条线 + n=6 标注）/ D 比例-表型散点（按组着色 + 三口径相关值）。

🔴 **中文标签在 R 里能出**：`png(f, width=2600, height=2100, res=200, type="cairo")` + `par(family="Microsoft YaHei")`
（实测：中文正常、无 `mbcsToSbcs` 警告、文件正常落盘）。**先试这一行，别默认切 Python。**

## 平台集成（实测口径）

- **辩论场景 = `stats_design`**：topic/context 写清"统计设计审查 + 单位/多重比较/比例方法/功效/预注册"，裁判即用
  「实验单位判定 / 伪重复控制 / 多重比较校正 / 效应量与区间 / 相关有效性 / 功效论证 / 预注册」rubric；传 `statistics_kb` 注入更有效。
- ⚠️ **L1 辩论角色可能只回 reasoning 草稿**（`pro_draft_only/con_draft_only: true`）⇒ 引用裁决时**如实说明"正反方未按契约输出，
  裁判依据上下文数据与规则裁决"**并按中等置信处理；不要包装成满血 L2，也不要编造辩论轮次。
- 裁决的 `missing` = 交付里要写的"待补证据"清单。
- 纯审查回合不建 task_plan、不跑分析管线。仅报告实际生成并核验的模拟结果和诊断图，未执行时明确说明原因。
- 复用脚本前重新核对所需的已发布函数、版本、输入和参数。不能仅凭历史运行记录、打分或审查通过就直接执行。
- 交付里的每个数字必须来自**当次实际输出**；旧案例文件/本 SKILL.md 的数字只是参考，参数一改就变。

## Pitfalls

- ⛔ **别把审查扩成"顺手帮你重跑全套分析"**——用户没给数据时，模拟数据只用于**演示偏差**，报告里明说"数据为模拟、仅验证统计流程"。
- ⛔ **别替用户假定设计细节**（每只几条腿/是否左右配对/有无协变量/细胞总数）→ 全部进 `AUTHOR_INPUT_NEEDED`。
- ⛔ 别把"不显著"写成"无差异"、把关联写成因果、把效应量大写成"显著"。
- 只能在正式方法的适用范围内解释异常、聚类和等效性。不得自行设阈值判定某一亚群或宣称没有差异。
- ⛔ 说数据"干净"却不出示原始值 = 会被用户追问（2026-10-18 原话"再确认一次它两组各有 6 个样本的原始数值有没有异常"）。**当轮列全原始值 + 量化判据**。
- ⛔ `aggregate()` 遇字符型分组列报 `non-numeric-alike`（stdout 全丢）→ 按分组聚合一律 `tapply`。
- ⚠️ 缺包（emmeans/betareg/ppcor）先查用户环境、问过再装，装到项目内库（铁律 29）。
- ⚠️ **模拟数据里个体 ID 必须由「组别」生成，不能由「只序」生成**（2026-09-25 实测踩到）：
  `sprintf("%s%02d", c("A","B","C")[m], m)` 会让 18 只小鼠重名成 6 只 → `tapply(..., Mouse, mean)`
  把跨组纤维并成一只，Tukey/箱线全部失真。信号：`boxplot(CSA ~ Mouse)` 只画出 6 个箱子、
  或 `length(unique(d$Mouse)) != n_group * n_mouse`。**跑完先打印个体数核对**：
  `cat(length(unique(d$Mouse)), nrow(d))` 应为 `18` 与 `288`。
- ⚠️ **数字脚本与图脚本必须共用同一 `set.seed` + 同一套参数**（2026-09-25 复现时踩到）：两份模拟分开写，
  极易一份 `n_fiber=20`、另一份 `n_fiber=16` → 报告里的 p 值表与诊断图**互相矛盾**（本次已统一为 16 根/只）。
  同理**图例/文字里的 n 要随参数走**：旧版图例写"纤维当 n=96"而实际已是 288，属自相矛盾的证据，改参数后必须同步图例。
- ⚠️ **出图后核验非空白**：`vision_describe(图路径)` 应能 OCR 出四个面板标题与关键数值
  （本次读到"A 伪重复的代价 / B 嵌套结构 / C 功效缺口 / D 比例-表型"与 `d=0.5 时 power = 0.12`）。
  读不到标题 = 字体或空白问题，先修再交付。

## 配套文件

历史参考材料仅解释案例，不得复用其中手写公式和旧功效标签。

- `references/small-n-two-group-structural-flaws.md` — **有缺陷数据**的小样本两组比较完整案例（2026-10-18，`expr_flawed.csv` 3 基因×6v6）：三类结构缺陷的检测与边界、Grubbs 双峰失明实测、MDES 表、离群点三情景模拟、期望重复对数公式、"干净"的完整量化判据、结论分级三档、七件套报告模板、辩论裁决与 missing 清单。
- `references/mouse-fiber-csa-review-2026-09.md` — 小鼠肌纤维 CSA 方案审查完整案例：实测数字、脚本清单、四联图配方、文献锚点（Aarts 2014 / McKinnon Reish 2024 / Zhang 2024）、辩论裁决与 missing 落地。
- `scripts/stats_plan_audit_demo.R` 供独立人工环境复核多层模拟设计、三种分析口径、ICC、功效和四联诊断图。
- 相关 skill：`experimental-design-statistics`（设计/功效规划）、`nature-statistics`（统计报告与失败模式分类）、`platform-execution-pitfalls`（执行层坑）。

## 参考来源

- [SciPy Welch 检验](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.ttest_ind.html)
- [statsmodels 标准化均差](https://www.statsmodels.org/stable/generated/statsmodels.stats.meta_analysis.effectsize_smd.html)、[多重校正](https://www.statsmodels.org/stable/generated/statsmodels.stats.multitest.multipletests.html)、[双样本功效规划](https://www.statsmodels.org/stable/generated/statsmodels.stats.power.TTestIndPower.solve_power.html)
- [performance 调整后 ICC](https://easystats.github.io/performance/reference/icc.html)、[ppcor 偏相关](https://cran.r-project.org/package=ppcor)

- Aarts et al. 2014, *Nat Neurosci*, DOI 10.1038/nn.3648（PMID 24671065）— 嵌套数据应做多水平分析。
- McKinnon Reish et al. 2024, *Appl Environ Microbiol*, DOI 10.1128/aem.01033-24（PMID 39082810）— 伪重复的常见形态。
- Zhang et al. 2024, *Comput Struct Biotechnol J*, DOI 10.1016/j.csbj.2024.11.003（PMID 39624165）— 比例/组成数据变换。
- skill `nature-statistics` → `references/common-failure-modes.md`（P0 伪重复 / 未校正多重比较 / 分析单位不匹配）。

## Proven Scripts

> Auto-generated from actual analysis runs. Each row records a successful execution.

| 物种 | 组织 | 方向 | 日期 | 脚本 | auto | user | ✔ |
|------|------|------|------|------|------|------|----|
| mouse | example_tissue | statistical_review | 2026-09-25 | stats_review_demo_pseudoreplication.R | - | - |  |
| human | example_tissue | aging | 2026-10-18 | expr_outlier_stats.py | - | - |  |
