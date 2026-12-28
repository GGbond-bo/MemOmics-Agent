# 2026-12-28 · 研究工作区更新与验证记录

## 目标与起点

从 [v2026-12-27，527f0bf](https://github.com/GGbond-bo/MemOmics-Agent/commit/527f0bfd8e6a0426b86eef7bd1cb9ab48506345b) 开始，整合在 v2026-12-20 上开发的对话、统计复核和科研制图功能。重点处理两类实际失误。一类是同一个 R 参数错误反复出现，另一类是回答中的数字看似正确，导出的表却把组名写进了人数列。现在可以单独检查最终文件，并在重复失败时给模型更具体的纠错提示。

集成时核对了 [安装与项目说明](../README.md)、[Hermes 开发约定](../hermes-agent/AGENTS.md)、[技能检查流程](../.github/workflows/skills-gate.yml)、[锁定依赖](../requirements-lock.txt)、[批注设计](chat-annotations-design.zh-CN.md)和[制图调研](research-tools.zh-CN.md)。保留主分支的重连、草稿恢复、版本提醒、阶段正文及折叠回放逻辑。

## 如何试用

1. 选中一段已完成的回答，点 **划线提问 → 仅保存**。重新打开会话，进入 **批注** 找回问题。只有主动选 **询问模型** 才会发送相关内容。每轮可另选模型和思考强度，文献检索需主动勾选并提供公开关键词。详见[操作指引](chat-annotations-guide.zh-CN.md)。
2. 在长任务中输入“先解释这里用了多少位独立对象，再继续原任务”。检查回执和当前会话。已经启动的工具可能需要先结束。左侧短线保留最近十个问题，三点仍可打开完整可滚动列表。详见[插话与表达设置](priority-and-plain-language.zh-CN.md)。
3. 打开 **分析结果 → 比较复核**，依次试“重复供者”和“配对前后”。前者应停止，后者可核对 B 减 A 的均值差、置信区间和逐一排除结果。到 **科研制图** 试用分组点图、配对线、原始行回查与 SVG 导出。详见[比较复核](study-review.zh-CN.md)。
4. 让 Agent 先用 `scan_data` 登记导出的分组人数表，再读取同一份文件核对。可直接使用下面的合成示例，工具参数中的预期值来自单独确认的名单。

```csv
group,n,part_a,part_b
X,6,2,4
Y,4,4,0
```

```python
scan_data(file_path="profile.csv")
scan_data(
    file_path="profile.csv", action="verify_summary",
    group_col="group", count_col="n", part_cols=["part_a", "part_b"],
    expected_total=10,
    expected_counts=[{"group": "X", "count": 6}, {"group": "Y", "count": 4}],
)
```

将 X、Y 的标签互换并重新扫描。只给总数 10 仍可通过，提供完整的逐组预期清单才能发现这个错误。若在扫描后修改文件，需重新扫描。切勿从待核表自身反推预期值。

| 状态 | 可以据此说明什么 |
| --- | --- |
| `consistent` | 仅通过表内检查。每组一行，人数为正整数，所选分项均为非负整数且合计正确 |
| `matched` | 表内检查通过，同时满足实际提供的总数或逐组清单。检查范围见 `checks` |
| `blocked` | 文件、登记记录、输入要求或核对结果有问题。停止交付该表，先查明原因 |

限当前会话已扫描、指纹一致的本地 UTF-8 CSV/TSV，最多 2 MB、2,000 行和 64 列。预期清单最多 100 组。只应提交非敏感的分组名。该工具无法判断原始个体是否重复、各分项是否互斥穷尽、预期值是否独立，也不校验其他统计量。交付前调用由提示词引导，尚未强制拦截所有报告出口。

## 主要改动与适用范围

| 模块 | 涉及文件 | 行为和边界 |
| --- | --- | --- |
| 会话与批注 | `webui/index.html`、`server.py`、`middleware_routes.json`、`chat_annotations.py`、`reply_style.py` 和 `assets/` | 独立问答、项目查找、解决与导出。主会话可选通俗、精简或专业。检索仅用 Europe PMC，模型可能忽略推理强度 |
| 研究工作区 | `webui/result_evidence.py`、`assets/{workspace,draft_review,answer_evidence,figure_studio,study_review}.*`、`assets/vendor/d3/` | 发送前提示、证据缺项、离线 D3 7.9.0 及许可证、比较和导出。证据面板不会逐一复算引用中的统计结果 |
| 任务插话 | `hermes-agent/agent/{priority_steer,conversation_loop,tool_executor,model_metadata}.py` | 新消息绑定会话和当前请求，延后未开始的工具，保留原任务。修正模型上下文探测回退。停止、预算、掉线和模型遵循程度仍会影响续接 |
| 报错处理 | `hermes-agent/agent/{display,tool_guardrails}.py` | 区分 R/Python 成功和失败，识别内核超时及 Rscript 错误。反复遇到 aggregate 缺参时提示检查 x。保留停止阈值，不自动改写代码或保证重试成功 |
| 文件登记与复核 | `memomics/bio_tools/data_scanner.py`、`memomics/{study_table,study_review,summary_check}.py`、`requirements.txt` | portalocker 跨进程锁和原子替换保护登记清单。仅接收单个文件，扫描、设计检查、单指标比较和人数表检查各自返回状态 |
| 科研计算 | `memomics/published_*.py`、`bio_tools/{__init__,execute_python,execute_r}.py`、统计设计与 hdWGCNA 技能 | 工具分发时检查代码和公开函数，目标环境预检包版本及来源。两组模板使用当前解释器和锁定依赖，兼容带连字符的 R 版本号。详见[执行限制](published-algorithms.zh-CN.md) |
| 索引与回归 | `memomics_home/SKILLS_INDEX.md`、`webui/tests/`、`hermes-agent/tests/` | 按现有技能重建索引，与干净基线重建结果逐字一致。更新流式引用、过程折叠、快照与确认表单的测试 |

**升级影响**　Agent 默认启用严格检查。未登记的包函数、任意命令、脚本片段、部分旧技能及集群命令可能被拒绝。请先在副本试运行现有流程。检查不能覆盖手动终端、手工笔记本、独立插件或只在聊天里展示的代码。它也无法替研究者确认方法适用性。

## 验证记录

在 Windows 隔离副本中运行以下检查。各组有重叠，结果分开列出。

| 检查 | 结果 |
| --- | --- |
| WebUI 与科研工具专项 pytest | 278 通过、23 跳过。跳过包括锁定环境依赖 19 项、scikit-learn 1 项、符号链接权限 2 项及空知识库 1 项 |
| 补充科学计算环境 | 两组模板 20 项和运行时 19 项全部通过，含主环境缺依赖的用例。固定模板 `--selftest` 及 Rscript 模块稳定性测试通过 |
| Hermes 的 `scripts/run_tests.sh` | 4 个文件共 27 项通过，覆盖插话、原任务续接、上下文和失败纠偏 |
| Node 与隔离浏览器 | 17 个专项脚本通过，含 6 个浏览器脚本。另跑的 `session_lifecycle_v2.test.js` 在两版均未通过模型切换测试，后续用例未在该脚本运行 |
| `python scripts/check_skills_gate.py` | 官方快照先报 5 处索引漂移。两份副本均用 `python -m webui.skills_registry --build` 重建后，基线 885 通过、25 失败、4 跳过。此版 889 通过、24 失败、4 跳过。逐条比对 JUnit，无新增失败，引用界面用例已通过 |

技能检查仍有失败，涉及未随公开快照提供的技能、路由清单、旧页面断言、任务详情、记忆治理与沙箱探测等。未删除用例或放宽门禁。浏览器回归使用模拟会话与模型，未验证真实模型效果、外部检索可用性、集群或跨平台安装。另以两份既有公开研究汇总表做离线文件回读，错误人数列被拦截，修正表通过分项与总量检查。此次未重跑整篇论文。

## 部署与回退

先保存工作，备份会话、批注、配置和分析结果。前端、后端、路由和技能脚本需同步部署。已有安装若保留旧技能，先核对固定模板的摘要和依赖。需要回退时停止服务，恢复原版本程序、依赖和对应技能副本，保留最新用户数据及独立批注库。旧界面不显示新批注，也不会随会话删除同步清理它们。
