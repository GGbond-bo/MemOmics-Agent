# Monocle2 `State` 语义判定 + 离散标签的可读性交付

来源：人类示例组织 MuSC 衰老/运动/糖尿病数据（15810 细胞 × 50000 基因，monocle 2.30.1 / monocle3 1.4.27）。
触发原话：
- 「`P01_trajectory_State` 这张图有命运 1,2,3……9，这是什么意思？后面又没有结果展示他们的作用。」
- 「`B_top50_noTech_heatmap` 和 `E_branched_heatmap_manual`，为什么只展示三个亚群和两个命运呢？」

本文件给出：判定代码、明细表形态、组成表、「只有几块/几条」的归因与修法。

---

## 1. `State` 判定：只看伪时间范围，不看编号顺序

`plot_cell_trajectory(cds, color_by = "State")` 画的是 **DDRTree 主图的分段编号**（principal graph segment id）。
不是发育阶段、不是细胞类型、不是伪时间刻度。

```
min(PT) ≈ 0          → root
min(PT) > 分支点 PT  → terminal
其余                 → parallel mid
```

实测（9 个 State，n 之和 = 15810，可作自检）：

| State | n | 占 | 中位 PT | PT 范围 | 性质 | 主要亚型 | 主要条件 |
|---:|---:|---:|---:|---|---|---|---|
| 1 | 2973 | 18.8% | 1.06 | 0.00–4.05 | **root**（唯一含 PT=0） | cluster2 39.5% | GrpC_Post 42.3%（OD 合计 60.1%）|
| 2 | 254 | 1.6% | 4.38 | 4.17–4.59 | parallel mid | cluster2 37.8% | GrpA_Pre 29.1% |
| 8 | 629 | 4.0% | 5.18 | 4.75–5.72 | parallel mid | cluster1 34.3% | GrpA_Post 35.6% |
| 3 | 24 | 0.2% | 5.34 | 4.89–5.65 | parallel mid | cluster2 54.2% | GrpA_Post 29.2% |
| 9 | 2363 | 14.9% | 5.78 | 4.07–6.34 | parallel mid | cluster2 58.6% | GrpB_Post 28.6%（O 合计 53.7%）|
| 7 | 1380 | 8.7% | 6.40 | 5.75–7.16 | parallel mid | cluster2 53.2% | GrpA_Pre 25.9% |
| 4 | 756 | 4.8% | 6.69 | 5.80–8.25 | parallel mid | cluster2 34.5% | GrpA_Pre 33.6% |
| 6 | 833 | 5.3% | 8.87 | 8.31–10.34 | **terminal** | cluster1 24.1% | GrpA_Post 36.7% |
| 5 | 6598 | 41.7% | 13.44 | 8.25–18.27 | **terminal** | cluster3 34.8% | GrpA_Pre 38.8%（Y 合计 71.9%）|

**6 个中间段的 PT 全挤在 4.4–6.7、区间互相重叠 ⇒ 同一时间点的并列分支段。**
⛔ 禁止写成"第 3、4…9 步命运"。

### 判定代码（只需 `pseudotime_per_cell.csv`：`cell, Pseudotime, State, annotation_L3, type`）

```python
import csv, statistics as st
from collections import Counter, defaultdict

rows = list(csv.DictReader(open("pseudotime_per_cell.csv", encoding="utf-8-sig")))
by = defaultdict(list)
for r in rows:
    by[r["State"]].append((float(r["Pseudotime"]), r["annotation_L3"], r["type"]))

BRANCH_PT = 8.2   # 由 min(PT) 突变位置估计：某段开始只含更晚细胞处
for s in sorted(by, key=int):
    pts = [x[0] for x in by[s]]; n = len(pts)
    seg = ("root" if min(pts) < 1e-6 else
           "terminal" if min(pts) > BRANCH_PT else "parallel mid")
    ct = Counter(x[1] for x in by[s]).most_common(2)
    tp = Counter(x[2] for x in by[s]).most_common(1)
    print(f"S{s:<2} n={n:<5} med={st.median(pts):<6.2f} {seg:<13} {ct} {tp}")
print("sum n =", sum(len(v) for v in by.values()), "== ncol(cds)?", len(rows))
```

明细表字段（可直接落 CSV 交付）：
`State, n_cell, pct_of_all, PT_median, PT_q1, PT_q3, PT_min, PT_max, segment_type, top_celltype, top_celltype_pct, top_condition, top_condition_pct, pct_Young, pct_Old, pct_OldDiabetic`

---

## 2. 根敏感性：换根会翻转组间方向（必须一并报）

| 根 State | 组间排序（高→低） | 相对默认 |
|---|---|---|
| 1（默认） | GrpC_Post > GrpB_Pre > GrpC_Pre > GrpB_Post > GrpA_Post > GrpA_Pre | — |
| 5 | GrpA_Pre > GrpA_Post > GrpB_Post > GrpC_Pre > GrpB_Pre > GrpC_Post | **完全反向** |
| 9 | GrpB_Pre > GrpC_Post > GrpC_Pre > GrpB_Post > GrpA_Post > GrpA_Pre | Spearman 0.795 |

monocle3 侧同现象（6 个候选根，每亚型取众数节点）：

| 根 | Spearman vs monocle2 |
|---|---|
| cluster2 | **0.943**（选为默认根）|
| cluster1 | 0.371 |
| dMuSC | −0.657 |
| CCND2+MuSC | −0.714 |
| lpMuSC | −0.714 |
| cluster3 | **−0.829（完全反向）** |

→ 正文一个根，补充材料必须给多根对照表；措辞不得写成"X 诱导 Y 转换"。

---

## 3. 「只展示三个亚群」——`dominant cell type` 注释的信息损失

旧顶栏只画"每箱**占多数**的那一个亚型"。60 个伪时间箱平均/最大占比：

| 亚型 | 均值 | 最大 | 选中箱数（>0.5%） |
|---|---:|---:|---:|
| cluster2 | 0.379 | 0.715 | 60/60 |
| cluster1 | 0.301 | 0.443 | 60/60 |
| cluster3 | 0.219 | 0.453 | 56/60 |
| CCND2+MuSC | 0.067 | 0.204 | 58/60 |
| dMuSC | 0.017 | **0.171** | 20/60 |
| lpMuSC | 0.017 | **0.129** | 32/60 |

dMuSC / lpMuSC 永不当选 ⇒ 图例里整类消失 ⇒ 读成"只展示了三个亚群"。

**修法**：全量组成堆叠条 + 独立图例（见 SKILL.md 代码块）。
⚠️ `anno_barplot` 的观测数必须 `== ncol(热图矩阵)`；平滑后常 150 列而注释按 60 箱算 → 报
`number of observations in top annotation should be as same as ncol of the matrix`。

---

## 4. 「只有两个命运」——拓扑决定，写进图注

`DDRTree` 只有 **1 个分支点**（本例 PT≈8.25）→ 下游只有 2 段：
State 5（PT 8.25–18.27，6598 细胞）与 State 6（PT 8.31–10.34，833 细胞）。

图注固定写法：

```
DDRTree has exactly 1 branch point -> 2 terminal segments:
State 5 (PT 8.25-18.27, n=6598) vs State 6 (PT 8.31-10.34, n=833)
```

monocle 2.30.1 三级取分支策略：
① `cds@auxOrderingData[[DDRTree_method]]$branch_states`（本版**没有**该字段）
→ ② 内部 `calABCs()`（本版实测失败）
→ ③ 明确标注来源的"中位伪时间最晚的两个 State"作为后备，并**在图内写明** `branch source: ...`
`BEAM()` 在本版**返回 data.frame**（`out$gene_id <- rownames(out)`），无 `@branch_states`。

---

## 5. 与旧版图保持一致：模块口径必须锁定

同一份数据、同一 k=4，换一次平滑方式模块边界就变：`4/2/18/26` vs `4/2/32/12`。
**只改版式时**：直接读旧表 `module` + `peak_pseudotime` 作 `row_split` 与图例，不要重聚类。
代码骨架：

```r
from_table <- function(tb) {
  g <- if ("gene_id" %in% names(tb)) tb$gene_id else tb$gene_short_name
  list(cl   = setNames(as.integer(tb$module), g),
       peak = setNames(as.numeric(tb$peak_pseudotime), g))
}
cc0 <- from_table(old_table)
cc  <- list(cl = cc0$cl[rownames(mz)], peak = cc0$peak[rownames(mz)])
```

---

## 6. 取表达的维度坑（6 GiB 与下标越界）

```r
ex <- as.matrix(exprs(cds))                                    # ❌ sparse→dense 50000×15810 ≈ 6 GiB
sub <- cds[genes, ]; ex <- as.matrix(exprs(sub))[, ord, FALSE]  # ❌ 列数与 ord 对不上 → subscript out of bounds
ex <- as.matrix(cds@assayData$exprs[genes, ord, drop = FALSE])  # ✅ 稀疏槽按行列切片，只转小矩阵
```

读旧表基因列前先判别列名，并加防御：

```r
genes <- genes[genes %in% rownames(cds)]
if (length(genes) < 2) stop("smooth_z: 有效基因数 < 2，检查基因列名是否正确")
```

---

## 7. 交付形态（用户实际认可的版本）

| 件 | 内容 |
|---|---|
| `STATE_00_what_are_the_9_states.{png,pdf,svg}` | 四联图：A State×伪时间箱线（证明重叠）／B State×亚型堆叠／C State×条件堆叠／D 伪时间轴上 6 亚型全量堆叠 |
| `STATE_profile_9states.csv` | 上表字段，9 行 |
| `{A,B,E}_*_FIXED.{png,pdf,svg}` | 注释修好后的热图；导出后按体积判活（<5 KB = 空图） |
| 正文措辞 | 「State 是 DDRTree 分段编号，1 根 + 6 平行中段 + 2 终末；E 的 2 条分支由 1 个分支点决定」 |

出图核验顺序：先 `vision_describe`（或本地 OCR 管道）确认标题/图例/轴标齐全，再报"已完成"。