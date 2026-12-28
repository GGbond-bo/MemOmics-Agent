# 核对 Agent 使用了哪个算法包

Agent 可安排读取数据、选列、整理结果和排版。统计检验、效应量、校正、建模、聚类、降维、评分和定量制图等关键计算要直接调用已登记的公开包函数。缺包、版本不兼容或无法检查时，先停止对应步骤。

要先试用单个连续指标的两组比较，打开[比较复核使用说明](study-review.zh-CN.md)。网页和 Agent 的这项计算共用 SciPy，按独立对象或完整配对计数。下面的多指标模板有单独的输入要求。

## 使用方法

1. 在“操作指引与提问示例”里点“设计组间比较”。填写组别、指标和独立观测单位。先让 Agent 说明配对、协变量、检验族和缺失值如何处理，再确认计算。
2. 展开工具输出，找 `[MemOmics]`。例如 `scipy==1.18.0 -> scipy.stats.ttest_ind` 说明运行环境找到了这个版本和函数。只有 `import only` 或 `load only` 时，程序只核对了包，没有识别到该包的算法调用。
3. 再看执行是否成功，核对实际代码、参数、样本数、结果文件和方法出处。预检会在计算前打印，后面的计算仍可能报错。固定的两组比较模板另用 `[packages]`、`[methods]` 报告依赖和方法。
4. 需要复现时，请保存输入表版本、运行记录和脚本。在“分析结果 → 科研制图”里，核对横线对应的中位数、原始点与配对 ID。导出的 SVG 保留绘图引擎版本和主要函数，源表请另存。

可以直接在对话中这样提问。

> 请先检查这两组数据是否配对，确认独立样本数和多重比较范围。每项核心计算列出算法包、版本、公开函数、关键参数和官方文档。无法核实时停在这一步。计算后区分计划调用、成功结果和未完成的项目。

## 用合成数据检查

在干净的测试副本中，让 Agent 用本机 Python 工具提交完整代码。

```python
from scipy import stats
test = stats.ttest_ind([1, 2, 3], [2, 4, 6], equal_var=False)
print(test.pvalue)
```

同一组测试输入也可以用 R 工具提交。

```r
print(stats::t.test(c(1, 2, 3), c(2, 4, 6))$p.value)
```

两者都是独立两组、双侧 Welch 检验。这里的 P 值约为 0.220881，只用于复核工具链。换成 `p = (a - b) / se` 或 `avg <- sum(x) / length(x)` 会在执行前被拦截。即使同一段已经调用正式包，也不能再手写其他关键计算。

## 核心计算及出处

| 任务 | 本版使用的函数 | 核对要点 |
| --- | --- | --- |
| 独立两组检验 | [SciPy ttest_ind](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.ttest_ind.html) 或 [R stats::t.test](https://stat.ethz.ch/R-manual/R-devel/library/stats/html/t.test.html) | Welch 需要关闭等方差假设。配对设计要单独选择对应方法 |
| 标准化效应量 | [statsmodels effectsize_smd](https://www.statsmodels.org/stable/generated/statsmodels.stats.meta_analysis.effectsize_smd.html) | 两组模板中 Hedges’ g 正值代表 B 组更高，Welch 的 t 统计量按 A 减 B |
| 多重检验 | [statsmodels multipletests](https://www.statsmodels.org/stable/generated/statsmodels.stats.multitest.multipletests.html) | 方法为 `fdr_bh`。模板默认 `--flag q` 按校正值判定。只有明确指定 `--flag p` 时才按原始值判定 |
| 功效规划 | [statsmodels TTestIndPower.solve_power](https://www.statsmodels.org/stable/generated/statsmodels.stats.power.TTestIndPower.solve_power.html) | 仅解释为平衡等方差两独立组模型下的最小可检测 Cohen’s d |
| 多层测量与偏相关演示 | [performance::icc](https://easystats.github.io/performance/reference/icc.html)、[ppcor::pcor.test](https://cran.r-project.org/package=ppcor) | R 演示采用模拟数据，需准备依赖及独立输出目录 |
| 模块稳定性 | [mclust::adjustedRandIndex](https://mclust-org.github.io/mclust/reference/adjustedRandIndex.html)、[proxy::simil](https://cran.r-project.org/package=proxy) | 按基因标识对齐。旧模板曾在逐基因置换后额外转置，非方形矩阵可能跳过该对照。引用旧结果前先核对日志与 CSV |
| 科研制图 | [D3 7.9.0](https://github.com/d3/d3/releases/tag/v7.9.0) 的 [group、index](https://d3js.org/d3-array/group)、[median、extent](https://d3js.org/d3-array/summarize) 和 [比例尺](https://d3js.org/d3-scale) | 只显示描述性汇总。D3 随包提供，不能加载或版本错误时停止绘图和导出 |

## 被拦截后怎么处理

- **未登记的包或函数**　先用“检查分析环境”核对运行位置、安装版本和官方公开接口。提供正式函数名、发布地址及可复核的测试数据，供维护者审查加入清单。不要转用旧会话自定义函数或近似公式。
- **Python 或 R 脚本不能执行**　用 `execute_python` 或 `execute_r` 提交可独立复核的完整代码。Python 同一段显式导入包，R 优先用 `包名::函数名` 和完整参数名。已保留的基础数据变量可以作为输入，回调、模型及筛选器尽量在本段中明确给出。
- **需要集群运行**　已确认目标后使用 `cluster_kernel` 的 `exec` 或 `submit` 并注明 `python` 或 `R`。常驻 R 会话也可通过 `remote_cluster` 的 `session_exec` 提交源码。远端 R 仍需本机有 Rscript 做语法检查。代码未通过时不会发往执行工具。
- **包来源冲突**　先核查同名本地模块、旧内核绑定、发行元数据和环境版本。R 已加载的同名函数可能使显式命名空间调用也被拒绝。确认旧变量已保存后，才考虑干净会话。程序不会自动安装或替换依赖。
- **想保存脚本**　用 `write_file` 一次提交完整的 `.py` 或 `.R`。文件保存时只查源码，实际执行仍需走检查入口。脚本片段、交互进程输入、任意 shell、外部批处理、动态代码、浏览器脚本和未审查的云端流程会受到限制。常用文件查询、环境查询、普通文档编辑及任务状态查询可以继续。

### 固定的两组比较模板

仅本机固定模板支持下面这条经核对的终端命令。Agent 会按本安装位置解析该相对路径，核对脚本摘要后再交给原工具。

```text
python -I memomics_home/skills/bioinformatics/statistical-design-review/scripts/two_group_compare.py --selftest
```

该命令使用 MemOmics 当前 Python 解释器，保留隔离模式。模板锁定 NumPy 2.4.6、SciPy 1.18.0、statsmodels 0.14.6。实际分析将末尾的 `--selftest` 换成已确认的 `--input observations.csv --output result.csv --groups A,B --flag q` 等参数。路径和组名在此入口需要不含空格，输出只能写入新 CSV。独立组长表常用列名为 `sample,donor,group,gene,expr`，每个样本的每个指标一行。必须提供真实的独立对象列，有批次时也请保留。仅有样本编号时模板会停止，请回到原始记录核对。R 演示和模块稳定性脚本供独立审阅和验证，未开放任意 `source()` 或命令行执行。

版本不兼容、脚本摘要或解释器身份不匹配时停止。已有安装可能保留旧技能文件，升级后请核对脚本与策略来自同一版本，保留自行修改的副本。R 演示及模块稳定性示例还需按脚本准备 mclust、proxy、car、lmerTest、performance 和 ppcor 等依赖。

## 适用边界与维护

- 约束安装在 MemOmics 进程中 Agent 的工具分发路径。解析器检查完整代码和已知返回对象方法，执行前核对安装元数据、来源路径、版本及计划 API。仅特定模板固定到项目锁文件的精确版本，通用调用会报告目标环境版本。
- 这套检查无法证明包文件经过发布者签名、每个函数实际成功执行、任意旧对象的方法派发或包函数组合构成的科研方法一定正确。带有开发版或非标准安装元数据的合法包也可能被拦。
- 普通聊天及批注里的代码示例通过提示约束。人工终端、手工运行的笔记本、直接调用底层库、独立插件或其他进程都需另行管理。没有逐份认证上游全部技能脚本。请在干净的测试副本中验证已有工作流。
- 维护清单见 [Python](../memomics/published_python.py)、[R](../memomics/published_r.py)、[执行环境](../memomics/published_runtime.py) 和[工具分发](../memomics/published_policy.py)。新增函数时核对公开文档、发行版本、返回类型和回调参数。用成功样例、缺包、旧变量遮蔽和手写替代反例验证，再开放给 Agent。
