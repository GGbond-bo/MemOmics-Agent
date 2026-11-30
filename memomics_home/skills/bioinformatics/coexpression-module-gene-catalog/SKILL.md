---
name: coexpression-module-gene-catalog
description: >-
  「这些模块里到底有哪些基因」—— 共表达/基因模块的名录展示与解读纪律，适用于 monocle3 find_gene_modules、
  hdWGCNA/WGCNA 模块、任意 gene↔module 映射表。含三件套展示图（模块基因地图 / 全模块代表基因整页表 /
  关键模块 top10 条形卡）、模块内排序口径（Moran's I ≠ 重要性）、以及 GO 富集前必须剔除的技术轴模块判据。
  触发：模块里有哪些基因 / module 有啥基因 / 这些基因是什么 / 模块基因展示 / 模块成员表 /
  哪些基因属于这个模块 / 代表基因 / hub 基因清单 / top 基因条形图 / 模块基因地图 /
  怎么展示模块 / 模块的基因名单 / find_gene_modules 结果怎么展示。
when_to_use: >-
  已有 gene↔module 映射（find_gene_modules / hdWGCNA / WGCNA 的模块归属表），用户或你自己需要回答
  「这个模块里是谁」「54 个模块各是什么」「哪些基因定义这个程序」，或要给模块做一张名单展示图时。
  只画模块×分组表达热图不需要（那是 matrix-heatmap-geometry）；做富集本身不需要（那是 functional-enrichment）。
version: 1.0.0
author: MemOmics
license: MIT
platforms: [windows, linux, macos]
metadata:
  memomics:
    tags: [coexpression, module, gene-list, wgcna, hdwgcnac, monocle3, visualization, interpretation]
    difficulty: intermediate
    languages: [R, Python]
    category: bioinformatics
---

# 共表达模块的基因名录：展示与解读

模块分析的标准流程常常停在「模块 × 分组表达热图」：用户看到 54 个格子、每个格子一个 M 编号，
但**不知道 M1 里到底是哪些基因**。这是模块类分析里最必然被追问、而官方教程普遍不给的一步。

> 真实触发（用户原话，2026-11-18）：「那这些 module，**到底有哪些基因**呢？我只看到了有关系的 module，
> 但是这些 module 有啥基因，我觉得是不是可以做一下？有展示图吗？」

⛔ **别等问。** 只要跑完模块划分（`find_gene_modules` / `ConstructNetwork` / `blockwiseModules`），
紧接着就把名录做出来 —— 它比再多一张热图有用。

## 一、先确认手里有没有足够的信息

模块名录**不需要重跑上游流程**，只需三类表；先查磁盘，别急着回集群：

| 数据 | 从哪来 | 缺了怎么办 |
|---|---|---|
| `gene → module` 映射 | `find_gene_modules()` 输出（`id`/`gene_short_name`/`module`/`supermodule`/`dim_1`/`dim_2`） | WGCNA 用 `moduleColors` 与 `colnames(datExpr)` 拼；hdWGCNA 用 `GetModules()` |
| 模块汇总（规模 / 峰位） | `aggregate_gene_expression()` 的 rownames + 自算峰位 | 用映射表 `table(module)` 自算 |
| 模块内的排序键 | monocle3 自带 **Moran's I** 与 `q_value`；WGCNA 侧用 `kME`（module membership） | 缺失就用模块内平均表达兜底，并在图注声明换了口径 |

`sprintf("M%d", module)` 统一模块标签，并**落盘三份表**（见下）——用户会拿去自己核对。

## 二、三件套展示图（一图回答一问）

| 图 | 回答什么 | 版式要点 |
|---|---|---|
| **① 模块基因地图** | 这个程序在基因图上长什么样、谁定义它 | 每个关键模块一格（3×4 网格）；`dim_1/dim_2`（`find_gene_modules` 自带）灰点画全部基因 + 彩点画本模块（按 Moran's I 上色）+ 标 top4 基因名 |
| **② 全模块代表基因整页表** | 54 个模块各是什么，一页看全 | 6 列 × 9 行方格；每格 `M# · n=` + 阶段标签 + top3 基因名；关键模块换暖底 + 橙框以区分 |
| **③ 关键模块 top10 条形卡** | 这个模块最强的基因是哪些 | 每模块一格 `barh`，y = 基因名、x = 排序键，条端标数值；面板按时间/峰位排序 |

配套表（缺一不可 → 用户要能逐值核对）：

- `module_gene_full_list.csv` — 每基因一行：`module / module_label / rank_in_module / gene / morans_I / q_value / peak_pseudotime / dim_1 / dim_2 / supermodule / in_keyN`
- `module_top20_genes.csv` — 每模块一行：`n_genes / peak / phase / corr_with_global / top20_genes`（分号串，**取前 10 即 top10**，用户常只要 top10）
- `module_gene_atlas.xlsx` — 上面两表 + 模块阶段表，三个 sheet

**只勾了 top10 就别给 20 列**：用 `";".join(top20)` 保留 20 个、在正文说明"前 10 即 top10"，
或另出一份纯 10 列。用户说「只要每模块 top10」时不要拿 20 个列表糊过去。

## 三、三条解读纪律（不写进汇报就会被过度解读）

### 1. 模块内排序键是 Moran's I / kME，**不是重要性**

它衡量基因在低维图上成团的程度（或与模块特征向量的相关）—— 排前面 = 最能"代表这群的坐标位置"，
**不等于表达量最高、也不等于生物学最关键**。汇报时必须写明口径；若用户要"更有生物学代表性"的名单，
改用模块内平均表达或 logFC 重排，并说明换了口径。

### 2. 核糖体 / 管家 / 假基因模块是**技术轴**，做 GO 前必须剔除

实测（54 模块 / 9,095 基因，人示例组织 MuSC）：

| 模块 | 内容 | `corr_with_global` |
|---|---|---|
| M21 / M36 / M44 | 核糖体与管家：`RPS10/RPL39/NACA2`、`RPL37A/RPL10/RPL41`、`GAPDH/TPT1/RPLP1` | 0.91–0.98 |
| **M47**（仅 25 基因） | 几乎全是**核糖体蛋白假基因**：`RPL4P3/RPL3P4/RPL35P5/RPS4XP11/NACA3P` | 0.79 |

它们的伪时间曲线几乎就是全局轴本身 —— 正好印证"全局轴 ≈ 核糖体含量"。
拿它们去做富集只会得到一堆翻译/核糖体条目，把真正的程序淹没。

**判据**：先看模块 top10 里核糖体/线粒体/管家基因占比，再与"偏离全局轴"的相关阈值交叉；
两者都指向技术轴 → 在富集清单里剔除，并在方法里写明剔除了几个、依据是什么。

### 3. 定性必须靠富集，基因名只给"候选身份"

基因名能给直觉，但不能当结论。汇报措辞统一为「**基因名提示 X，待 GO/KEGG 确认**」。
实测可用的候选身份：

| 模块 | top10 关键基因 | 候选身份 |
|---|---|---|
| M53 | `MKI67/ASPM/CENPF/KIF20A/PBK/CDC20/TPX2/CDCA3/CDK1/NDC80` | 纯增殖（10/10 全是细胞周期与纺锤体） |
| M14 | `APOE/CST3/S100A4/VIM/TIMP1/COL3A1/TAGLN` | 纤维化 / ECM |
| M50 | `CKM/TPM2/TCAP` | 肌节结构 |
| M51 | `PYGM/CKMT2` | 糖原分解 / 肌酸代谢 |
| M45（28 基因） | `VWF/A2M/MCAM` | 血管内皮 —— **同时提示可能混入非目标细胞类型** |
| M5 | 含 `PAX7` | 静息态→早期活化过渡 |

## 四、核验：多格图必须裁单格，否则 OCR 会串读

宽裁图/整图 OCR 会把**相邻两格**的文字读成一条（实测：`3.LINC01837` 出现在 M52 格里，
而数据中 M52 第三位是 `RRM2`；单格裁图后读出 `1.TOP2A / 2.DIAPH3 / 3.RRM2` 才澄清）。
整图 OCR 还有条数上限（实测 84 条即截断），两个原因都会制造假 bug。

**排查顺序不能颠倒：数据表核对 → 代码是否同一循环绘制 → 单格裁图 OCR。**
先证数据，再证代码结构（逐格同一循环 ⇒ 不会单格缺失），最后才看局部图。
不要第一步就说"图画错了"。

标签拥挤的修法（四向散开 + 白底框 + 编号前缀）与会话实测数字 →
`figure-layout-geometry` 的「变体四：散点/地图图上的点+名称注记拥挤」。

## 五、交付后顺势推进一步

名录做完，用户的下一步几乎必然是 **按早晚/按功能分组做富集**：
把关键模块按去趋势峰位分成早/中/晚三组，各做一次 GO/KEGG，才能把
"早期程序是什么功能"变成能写进论文的句子。名录阶段就顺手导出这张分组表，别让他再问。

## 配套文件

  54 模块 top3 全清单、12 关键模块 top10、以及四条核验判据的实测数字

## 相关

- `trajectory-analysis` — 上游：`find_gene_modules()` 的调用与 module×分组热图（名录的上游）
- `matrix-heatmap-geometry` — 模块×分组的**热图版式**与列序口径（本 skill 只管"模块里是谁"）
- `functional-enrichment` — 下游：把模块基因名单做成 GO/KEGG
- `figure-layout-geometry` — 标签拥挤、越界、裁图核验的通用版式纪律