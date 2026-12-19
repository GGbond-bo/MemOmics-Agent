---
name: create_scvi_embeddings_scRNA
description: "Create scVI and scANVI embeddings for single-cell RNA-seq data, saving the results to an AnnData object."
when_to_use: "[create_scvi_embeddings_scRNA] scVI深度嵌入：scRNA counts→变分自编码器→去噪潜变量嵌入"
version: 1.0.0
author: MemOmics
license: MIT
platforms: [windows, linux, macos]
metadata:
  memomics:
    tags: []
    difficulty: basic
    language: Python
    category: scRNA
prerequisites:
  r_packages: []
  python_packages: []
### 规则N: 运行记录只是参考，不能跳过审查
- skill_evolution(action="query_logs") 返回的历史运行日志仅供参数参考
- 即使有 quality_score=9.0 的历史日志，仍必须执行 rail_review(pre)、debate_analysis、rail_review(post)
- 禁止因"之前跑过"而跳过任何审查步骤
- 禁止直接用历史日志里的脚本运行而不经本次审查
- 运行日志是"参考"不是"免审凭证"

---


<!-- memomics:executable-action -->
> ✅ **可执行实现（2026-12-19 实测升级）**：`scripts/run.py` 已对接 vendored Biomni `biomni.tool.genomics.create_scvi_embeddings_scRNA`（v0.0.8 真实函数，非 TODO）。
> - 查看参数：`python scripts/run.py --schema`；执行：`python scripts/run.py --params '{"参数":"值"}'`
> - 输出 JSON：`{"ok": true, "action": ..., "result": ...}`；缺 Python 包时在**当前执行解释器**按需安装并写入 MemOmics 环境台账（`memomics_home/env_on_demand.json`）。

# Create Scvi Embeddings Scrna

Create scVI and scANVI embeddings for single-cell RNA-seq data, saving the results to an AnnData object.

## When to Use

When you need create scvi embeddings scRNA analysis

## Parameters

| Parameter | Default | Notes |
|-----------|---------|-------|
| `adata_filename` | [Required] Filename of the AnnData object to load (str) | |
| `batch_key` | [Required] Column name in adata.obs for batch information (str) | |
| `label_key` | [Required] Column name in adata.obs for cell type labels (str) | |
| `data_dir` | [Required] Directory path where the AnnData file is located and where output will be saved (str) | |

> **⚠️ batch_key 预检查（写代码前必须执行）**：使用 `batch_key` 前必须先用 `adata.obs['<batch_key>'].nunique()` 检查唯一条目数。若 >100 且 ≠ 预期样本数 → **阻断执行**，提示用户可能误用了 barcode/cells 列。已有 `sample_id (16,003 unique)` 的前车之鉴。

> **Parameter Adaptation**: Adjust parameters based on tissue quality, species, and condition. Literature values take priority, then official defaults, then tissue-specific adjustments.

## Proven Scripts

> Scripts that have been successfully executed and passed analysis review.
> These are automatically saved after successful runs.

| Species | Tissue | Condition | Date | Score |
|---------|--------|-----------|------|-------|
| *(none yet)* | | | | |

## Common Issues

| Error | Cause | Solution |
|-------|-------|----------|
| *(accumulated from runs)* | | |

## References

- Source: Biomni
- Category: genomics
- Language: Python

## 📊 集成质量评估（必输出）

> **铁轨规则**：scVI 嵌入后，**必须**运行 4 项评估并输出图表。未输出 → rail_review(post) 阻断。

### 必输出指标（4 项铁轨）

| # | 指标 | 通过 | 警告 | 阻断 |
|---|------|------|------|------|
| 1 | **LISI** | > N_batch×0.8 | 0.5-0.8 | < 0.5 |
| 2 | **ASW(batch)** | < 0.1 | 0.1-0.15 | > 0.15 |
| 3 | **kBET** | rejection < 0.05 | 0.05-0.15 | > 0.15 |
| 4 | **ELBO 收敛** | loss 平稳 | loss 波动 < 10% | loss 未收敛 |

### scVI 额外检查
- **latent 维度**：`adata.obsm['X_scVI'].shape[1]` ≤ 30，过大 → 过拟合
- **重构误差**：NMSE 应在 0.1-0.5

### 不通过处理
- 警告 → debate_analysis 辩论
- 阻断 → 降 latent dim / 增 epochs / 切换 Harmony/Scanorama

### 代码模板
```python
import scib
lisi = scib.metrics.lisi(adata, batch_key)
asw = scib.metrics.silhouette_batch(adata, batch_key, 'leiden')
kbet = scib.metrics.kBET(adata, batch_key, 'leiden')
print(f"Latent dims: {adata.obsm['X_scVI'].shape[1]}")
```


---

## 🗣️ 辩论机制（debate_analysis）

本 skill 在执行后，如果涉及**参数选择、方法决策、结果判断**等不确定环节，**必须**调用  工具进行多角色辩论。

### 辩论规则
- **正方 3 位专业编辑**（各自独立，互相看不到）：生物学编辑 / 统计学编辑 / 生信编辑
- **反方 4 位专业编辑**（各自独立，互相看不到，也看不到正方）：生物学编辑 / 统计学编辑 / 生信编辑 / 历史经验编辑
- **裁判**：看到所有 7 方论点后给出裁决 + 置信度（高/中/低）
- **上下文隔离**：每个编辑是独立的 LLM API 调用，messages 只包含自己的 prompt

### 触发场景
- 参数选择有多个合理选项时（如分辨率 0.4 vs 0.6 vs 0.8）
- 结果可能受方法选择影响时（如不同注释方法给出不同结果）
- 生物结论需要验证可靠性时
- QC 阈值不确定时（如 MT% 阈值 10% vs 15% vs 20%）

### 不触发场景
- 参数有明确知识库推荐且无争议时
- 纯计算步骤（如保存文件、读取数据）


## 🔒 审查机制（rail_review）

本 skill 执行代码前**必须**调用  进行前置审查，执行后**必须**调用  进行后置审查。

### 审查内容
- **pre 审查**：环境检查（包是否安装）→ 参数校验（参数是否合理）→ 代码审查（语法/逻辑）→ 硬件检查（内存/GPU是否够）
- **post 审查**：结果质量评估（输出是否合理）→ 图表检查（图是否生成）→ 数值检查（细胞数/基因数是否异常）→ 错误检查（有无 warning/error）

### 审查不通过
- pre 不通过 → **阻断执行**，修正后重新审查
- post 不通过 → **阻断下一步**，修正后重跑，直到通过
- 失败时调用  记录错误
- 修复成功后调用  +  替换脚本


---

## 🔒 审查与辩论机制（分析 skill 必须执行）

### 执行前审查 (rail_review pre)
使用此 skill 的分析步骤前，**必须**调用 ：
- 检查环境：R/Python 版本、必需包是否安装
- 检查参数：参数来源（知识库/文献/辩论/经验），不能凭空设值
- 检查数据：输入数据格式、细胞数、维度是否合理
- 不通过则阻断，修正后重试

### 执行后审查 (rail_review post)
分析步骤完成后，**必须**调用 ：
- 检查输出：文件是否生成、大小是否合理
- 检查质量：QC 指标、聚类质量、注释置信度
- 检查图表：是否生成了预期图表、图表是否合理
- 不通过则阻断，修正后重试
- **失败时**：调用  记录错误
- **修复成功后**：调用  +  替换脚本

### 多角色辩论 (debate_analysis)
当遇到**不确定的参数选择或结果判断**时，**必须**调用 ：
- 正方 3 位专业编辑（各自独立，互相不知道）：生物学编辑 / 统计学编辑 / 生信编辑
- 反方 4 位专业编辑（各自独立，互相不知道，也看不到正方）：生物学编辑 / 统计学编辑 / 生信编辑 / 历史经验编辑
- 裁判编辑：看到所有 7 方论点，给出裁决 + 置信度（高/中/低）
- 上下文隔离：每个编辑独立 HTTP API 调用，messages 只有自己的 prompt
- 分科知识库：生物学编辑用 biology_kb / 统计学编辑用 statistics_kb / 生信编辑用 bioinfo_kb / 历史经验编辑用 history_errors
- 辩论结果自动归档到 results/.../log/debate_*.json

### 辩论触发场景
- 聚类分辨率选择（0.3 vs 0.5 vs 0.8 vs 1.2）
- QC 阈值设定（MT% 10% vs 15% vs 20%）
- 细胞类型注释争议（marker 不明显时）
- 归一化方法选择（SCT vs LogNormalize）
- 降维参数选择（PC 数量 10 vs 20 vs 30）
- 差异表达阈值（p<0.05 vs p<0.01, logFC 阈值）
- 任何需要多方审视的分析决策
---

## ⛔ Terminal 完成后强制协议（铁律 26）

```
1. rail_review(phase='post')
2. debate_analysis(
     topic="{当前分析} 参数与结果 —— {样本}",
     context="参数: {实际参数} | 结果: {输出摘要}",
     knowledge_base_info=<KB内容>,
   )
3. save_conclusions(module="{模块}", topic="{分析名}", ...)
4. skill_evolution(action="record_run")
5. 更新 task_plan.md
```

⛔ 未完成以上 5 步 = 禁止启动下一个分析步骤。
⛔ debate confidence=low → 调整参数重跑。
