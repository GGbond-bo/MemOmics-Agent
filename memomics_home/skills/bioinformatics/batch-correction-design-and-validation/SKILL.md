---
name: batch-correction-design-and-validation
description: "批次校正的方案设计与验收（跨流程通用）：批次变量怎么选（唯一值数 + 嵌套检查）、校正方法多臂对比（harmony 写回 / align_cds group / align_cds residual / 不校正基线）、插在官方流程的哪个位置、以及「校正是真有效还是把生物学一起洗掉」的定量验收。触发：'按 library 校正'、'批次变量用哪个'、'去批次'、'批次效应'、'校正后重聚类'、'官方流程 + 校正'、'harmony 还是 align_cds'。"
when_to_use: "需要为组学分析（单细胞/轨迹/聚类/差异）选择批次变量或校正方法时；用户点名某个批次列（如 library / samplename / donor）时；用户要求「在官方流程里加校正并重新聚类」时；需要证明校正没把研究效应回归掉时。"
version: 1.0.0
author: MemOmics
license: MIT
platforms: [windows, linux, macos]
metadata:
  memomics:
    tags: [batch-correction, harmony, align_cds, monocle3, batch-key, trajectory, clustering-quality, 02_基础分析]
    difficulty: intermediate
    language: R
    category: scRNA
---

# 批次校正：变量选择 · 方案多臂 · 定量验收

> 校正不是「跑个 harmony」这么简单。**选错批次变量**比不校正更糟：聚类会变干净，
> 但你要研究的衰老/运动/处理效应被一起回归掉，下游轨迹与差异分析全成空壳。
> 本 skill 的目标是让「校正确实只压技术批次、没压生物学」这件事**可被数字证明**。

## ⛔ 三条铁律

1. **批次变量先过两道检查**：唯一值数（防误用 barcode）+ **嵌套检查**（防把条件回归掉）。缺一道就阻断。
2. **校正必须插在「降维之前」**：先 preprocess → 再校正 → 再算 UMAP → 再聚类。顺序反了等于没校正。
3. **验收必须双向**：与注释一致性要**升**、与生物学条件一致性要**降**（或至少不升）。只报单向会漏掉「按组分群」。

---

## Step 0：批次变量怎么选（最高优先级，选错全盘皆输）

### 0.1 两道检查（缺一不可）

```r
# 检查① 唯一值数（防把 barcode 当批次）
n_unique <- length(unique(meta[[batch_col]]))
if (n_unique > 100) warning("唯一值 >100，疑似误用 cells/barcode 列")

# 检查② 嵌套检查（关键！batch 是否与生物学条件一一对应）
tab <- table(meta[[batch_col]], meta[[condition_col]])
nz  <- rowSums(tab > 0)
print(table(nz))
# nz 全为 1 → batch ≡ 条件（完全嵌套）→ 拿它当批次 = 把研究效应一起回归掉
```

同时在日志里打一行自审标记，便于事后追溯：

```r
lib_is_sample_alias <- (n_batch == n_sample) && all(nz == 1L) && all(colSums(tab > 0) == 1L)
cat("BATCH_IS_SAMPLE_ALIAS =", lib_is_sample_alias, "\n")
```

### 0.2 常见列的含义与可用性

| 典型列 | 含义 | 能否当批次 |
|---|---|---|
| `library` / `lib_id` | **10X 测序文库编号（技术批次）** | ✅ 首选：通常跨样本跨条件，只压测序批次 |
| `samplename` / `sample_id` | 样本 | ⚠️ 仅当样本内含多条件（有技术重复）时可用 |
| `individual` / `donor` | 供体 | ✅ 配对设计（同供体 Pre/Post）可用；代价是去掉供体间生物学变异 |
| `barcode` / `cell_id` / `celltype` | 细胞 / 注释 | ❌ 永远不能当批次 |

### 0.3 🔴 用户点名的变量按字面执行，不要重新诠释

用户说「**按 library 校正**」时，`library` 是 `meta.data` 里一个真实列名（10X 文库编号），
**不是「R 库 / 程序包」的泛指**。正确动作：

```r
stopifnot("library" %in% colnames(meta))   # 先核实列真的存在
n_lib <- length(unique(meta$library))      # 再报唯一值数
```

⛔ 不要把它换成 `samplename` / `individual` 再去问用户「到底用哪个」——
用户已经答复过的选项**不许重问第二遍**（实测：连问两次后用户反问「没听懂吗？」）。
只有当该列不存在、或嵌套检查判定它不可用时，才带着证据回头找用户。

---

## Step 1：校正方案（多臂对比，别只跑一种）

| 臂 | 做法 | 归属 | 特点 |
|---|---|---|---|
| **A_harmony_writeback** | `RunHarmony(...)` → 写回 PCA → 官方降维 | 外部包校正 + 官方下游 | 批次混合通常最好；与多数人自己的流程一致 |
| **B_aligncds_group** | 官方 `align_cds(alignment_group=<batch>)` | 纯官方 | MNN 按组对齐；稀有群易被压扁 |
| **C_aligncds_resid** | 官方 `align_cds(residual_model_formula_str="~<batch>")` | 纯官方 | 回归法；可能过度平滑 |
| **D_baseline_none** | 不校正 | — | 必留基线，否则无法证明校正有意义 |

> 三臂（A/B/C）+ 基线 D 是「花 30 分钟换一个可审阅结论」的最小组合。
> 若用户已有一版「注入自己 UMAP」的结果，把它作为**额外基线保留不重跑**。

### harmony 写回 PCA 的正确写法（易错）

```r
harm <- harmony::RunHarmony(data_mat = reducedDims(cds)$PCA,
                            meta_data = as.data.frame(meta),
                            vars_use = "<batch_col>",
                            theta = 2, max_iter = 20, dims.use = 1:30,
                            verbose = FALSE)
harm <- as.matrix(harm); rownames(harm) <- colnames(cds)
# ⚠️ RunHarmony 只返回 dims.use 指定的那些列（如 30 列），不是原始 50 列
#    ⇒ 不要写 harm[, 1:50]（越界）；直接把整个输出当作新 PCA
reducedDims(cds)$PCA <- harm
```

---

## Step 2：插在哪里（顺序反了等于没校正）

```
preprocess(拿 Size_Factor + PCA)  →  【批次校正】  →  reduce_dimension(UMAP)  →  聚类  →  下游
```

- 校正必须在 **UMAP/聚类之前**。先算完 UMAP 再校正 → 图上仍是原来的批次结构。
- 若流程要求「用已有 UMAP」，则校正已在那个 UMAP 里，**不要再校正一次**（双重校正会洗掉信号）。
- 用户要求「官方流程自己算聚类」时：`reduce_dimension()` **必须真跑**，
  不能沿用「跳过降维、注入已有 UMAP」的简化路径——那条路只适用于「只建轨迹」场景。

---

## Step 3：验收指标（双向，缺一不可）

| 指标 | 方向 | 判读 |
|---|---|---|
| ARI(聚类, **注释**) | ↑ 越高越好 | 聚类抓到的是细胞身份 |
| ARI(聚类, **生物学条件**) | ↓ 越低越好 | 聚类没在按组分群（升 = 校正失败或校准过头） |
| partition / 子群数 & 「单组占比 ≥90% 的 partition 数」 | 目标 **0** | **单组独占子群是批次未校正的指纹** |
| 每 cluster 的单样本最大占比 | < 15% | 样本已混匀 |
| 每 cluster 覆盖的样本数 | 接近总样本数 | 同上 |
| 无法获得伪时间/落在主结构外的细胞数 | 目标 0 | 校正后应无孤岛 |
| 伪时间/主成分 vs 技术协变量（核糖体%、线粒体%、测序深度）ρ | ↓ | 技术轴被压下去才算真校正 |

> 新旧对照要**同一套指标重算**，不能拿旧版一个数、新版另一个数比。
> 只在单向指标上变好（如 ARI 注释升了但 ARI 条件也升）→ 判为「校正在按组分群」，不通过。

---

## Step 4：结论措辞（这个类别最容易说过头）

| ✅ 可写 | ⛔ 禁止写 |
|---|---|
| 「以 library 为批次校正后，与注释一致性 0.07→0.56，与条件一致性 0.17→0.08」 | 「校正后聚类正确了」 |
| 「单组独占 partition 由 3 条降为 0，无伪时间细胞由 7.1% 降为 0」 | 「批次效应已完全消除」 |
| 「显著基因数由 16753 降至 8788，其中核糖体相关占比大幅下降，提示此前部分显著性为技术驱动」 | 「原有结论都是假的」 |
| 「技术协变量 ρ(深度) 仍为 0.27，未完全消除；组间比较需把深度作为协变量」 | 隐瞒残余混杂 |

---

## Common Issues

| 现象 | 根因 | 修复 |
|---|---|---|
| 校正后聚类变干净但组间差异消失 | 批次变量与条件**完全嵌套**（用 samplename 当批次） | 换 `library` / `donor`；先跑 Step 0.1 嵌套检查 |
| `RunHarmony` 后写回 PCA 报越界/维度不符 | harmony 只返回 `dims.use` 那些列 | `reducedDims(cds)$PCA <- as.matrix(harm)`，不要切片到原维数 |
| 校正后 UMAP 看起来没变化 | 校正插在了降维之后，或降维用了缓存 | 校正 → 再 `reduce_dimension()`；确认 preprocess_method 指向被改的那个 PCA |
| `align_cds()` 报参数不被接受 | 它没有 `num_dim` 参数（维度由已有 PCA 决定） | 只传 `preprocess_method` + `alignment_group` 或 `residual_model_formula_str` |
| 聚类碎成一堆小群（30+ 群） | `cluster_method="louvain"` 在该嵌入上过碎 | 用官方默认 `leiden`；必要时降 `resolution` |
| 用户说「按 library 校正」被误解成 R 程序包 | 没查 meta 列名就下判断 | 先 `stopifnot("library" %in% colnames(meta))`，按字面执行 |

---

## 参考

- 相邻 skill：`create_harmony_embeddings_scRNA`（harmony 执行与集成质量评估 4 项铁轨）、
  `dimred-representation-comparison`（表示对比与分群质量定级）、
  `trajectory-analysis`（Monocle3 四种路径；注意其「注入已有 UMAP」铁律只适用于「只建轨迹」场景）。

## 触发词举例（供索引匹配）

「按 library 校正」「批次变量用哪个」「去批次」「批次效应怎么处理」
「校正后重新聚类」「官方流程 + 校正」「harmony 还是 align_cds」「校正后聚类变差了」
「怎么证明校正没洗掉生物学效应」