# MemOmics-Agent

选中已完成消息中的一段文字，点 **划线提问**，就能单独追问、查文献或仅保存批注。主对话支持中途插话和三种回答风格。先看[操作指引](docs/chat-annotations-guide.zh-CN.md)和[插话示例](docs/priority-and-plain-language.zh-CN.md)。在 **分析结果** 里可用合成示例试用离线科研制图和[两组比较复核](docs/study-review.zh-CN.md)。

**升级前请留意执行限制。** Agent 默认启用[已发布算法包检查](docs/published-algorithms.zh-CN.md)。未登记的函数、任意终端命令、脚本片段和部分集群流程可能被拦截。建议先在独立副本验证现有流程。详见[研究工作区更新与验证记录](docs/2026-12-28-verified-research.md)。

> **面向生物信息学的自主科研 Agent**：接入你的 API Key，用自然语言把科学问题变成完整分析流水线——从环境校验、数据读取、质控分析，到出版级图表与结论交付，全程自主执行、自主审查、自我纠错。同时，自主搭建知识库，查阅、提炼、翻译、引用文献，润色、设计文章，科研全方位一体。

[![Platform](https://img.shields.io/badge/平台-Windows%20%7C%20Linux%20%7C%20macOS%20%7C%20HPC-blue)](#平台支持)
[![Python](https://img.shields.io/badge/Python-3.11%2B-green)](#系统要求)
[![R](https://img.shields.io/badge/R-4.2%2B-276dc3)](#系统要求)
[![Skills](https://img.shields.io/badge/生信技能-300%2B-orange)](#核心能力)

---

## 它是什么

MemOmics-Agent 是一个以 [Hermes](https://github.com/NousResearch/hermes-agent) Agent 框架的工具层为底座、专为组学数据分析打造的自主科研 Agent（Hermes 官方页面：<https://hermes-agent.nousresearch.com/>，[官网](https://hermes-agent.nousresearch.com/) · [文档](https://hermes-agent.nousresearch.com/docs/)）。你只需要给出**数据路径 + 科学问题**，它会自主完成：

```
加载技能 → 环境校验 → 执行前审查 →（必要时）多角色辩论
→ R/Python 持久内核执行 → 执行后审查 → 经验沉淀 → 结果交付
```

- **你负责提问，它负责把活干完**：长任务后台运行 + 心跳监督，跑完自动汇报
- **任务全程留痕**：每步写磁盘任务账本（task_plan.md），崩溃/重启后可恢复续跑
- **不会撒谎的审查**：执行前查依赖环境、执行后查产出文件，任一不达标都会拦住并要求修复后再交

## 核心能力

| 方向 | 内容 |
|---|---|
| scRNA-seq | QC / CellBender 去背景 / 归一化 / 聚类 / 注释 / 轨迹 / 细胞通讯 / SCENIC 调控网络 |
| scATAC-seq | ArchR 全流程（Arrow → QC → 降维 → Peak Calling → Motif） |
| 空间转录组 & Bulk | 空间降维与注释；Bulk RNA 差异表达与富集 |
| 多组学 | 代谢组 / 蛋白组 / 微生物组 / 表观（甲基化、ChIP-seq） |
| 统计与检验 | t-test / Wilcoxon / 回归 / 相关性 + BH-FDR 多重校正，自动选择正确方法 |
| 出版级可视化 | UMAP / 热图 / 火山图 / 小提琴图 / 箱线图，CNS 风格排版，300dpi PNG/SVG/PDF |
| 文献与知识库 | 文献导入 / 翻译 / 提取 / 整理；物种 × 组织 × 方向三维知识库随用随查 |

**400+ 生信技能模块**：每个分析方向都有成文操作规程（参数铁律、已知坑位、验证清单），Agent 按技能执行而不是自由发挥。

## 架构亮点

1. **审轨（rail_review）**：执行前 pre 审查（skill 加载、依赖包真实可用、参数合规）+ 执行后 post 审查（产出文件存在且非空、代码完整、结论有效）。环境检查**多库自动发现**，不再误报。
2. **辩论门控（debate_analysis）**：高影响结论/入库/出报告前触发多角色辩论（L0-L2 三级，按风险分级），防止「看似合理实则错误」的结果溜过去。
3. **持久内核**：`execute_r` / `execute_python` 同会话常驻 R/Python worker——几十 GB 对象读一次常驻内存，后续步骤秒级热调用，不再反复 readRDS。
4. **自愈监督（看门狗）**：以**进程级 CPU / 内存 / IO 证据**区分「真在算」「真卡死」「网关挂起」——几十万细胞的长时间计算绝不误杀；进程真冻结时自动唤醒 Agent 诊断并解决，而不是摆烂。Windows/Linux 统一实现。
5. **长任务全托管**：CellBender 批量等 >30 分钟任务自动后台运行 + 心跳监控（三源交叉验证），完事即报；任务类型（普通/长任务）自动判别、设施自动配齐。
6. **完成即停**：任务完成后自动归档 + 停止自检唤醒，不烧多余 token；进行中则持续监督。
7. **三层长期记忆**：L1 常驻注入（用户铁律/高频经验）→ L2 向量检索注入 → L3 归档永不删除，自动打分流转，长会话不爆内存、经验不丢失。
8. **会话持久化**：state.db 存全部消息与工具调用，重启/重连后无缝续聊。
9. **微信桥接**：进度推送、图片直发微信（可选）。
10. **旧安装自愈（fix bundle）**：升级后首次启动自动迁移配置级修复，无需手动处理。

## 快速开始

**安装包都在 [Releases](https://github.com/GGbond-bo/MemOmics-Agent/releases/latest) 页面下载** —— 第一次用下**全量包**，已经有装在升级就下**更新包**。

### Release 里各包是什么

| 包 | 用途 | 怎么装 |
|---|---|---|
| `MemOmics-Windows.zip` | **Windows 全量包**（约 700 MB，自带 Python 运行环境，无需另装） | **解压 → 双击 `启动.bat`** |
| `MemOmics-macOS-arm64.tar.gz` | **macOS 全量包**（Apple 芯片 M1/M2/M3/M4） | **解压 → `./start.sh`** |
| `MemOmics-macOS-x86_64.tar.gz` | **macOS 全量包**（Intel 芯片） | **解压 → `./start.sh`** |
| `MemOmics-Linux.tar.gz` / `MemOmics-Cluster.tar.gz` | **Linux / 服务器 / HPC 集群全量包** | **解压 → `bash start.sh`** |
| `MemOmics-update.zip` | **更新包**（约 157 MB，只含代码与技能，**不含运行环境**） | 给**已经装过**的老用户升级用；解压后用包内更新脚本覆盖，或直接在 WebUI 里「检查更新」一键更新 |

> 全量包 = 完整可用的程序（第一次安装用）。
> 更新包 = 补丁式升级（不动你的配置、记忆、知识库、文献、分析结果，只换代码与技能）。

### Windows（解压即用）

1. 从 [Releases](https://github.com/GGbond-bo/MemOmics-Agent/releases/latest) 下载 `MemOmics-Windows.zip`，解压（路径不含中文为佳）
2. 双击 `启动.bat` —— 随包已带 Python 环境，无需另装；首次启动会自检并补齐依赖
3. 浏览器打开 `http://127.0.0.1:8899`
4. 左侧「⚙️ 设置」填入 API Key（DeepSeek / GPT / Claude 等 **任意 OpenAI 兼容网关**）
5. 开始提问，例如：

```
"E:\数据\示例数据_meta.csv 里面有我的 AUCell 打分，
 样本名是 samplename，组别是 type，帮我可视化一下这些分数"
```

### macOS（解压即用）

```bash
tar -xzf MemOmics-macOS-arm64.tar.gz     # Intel 机换成 MemOmics-macOS-x86_64.tar.gz
cd MemOmics
./start.sh
```

首次运行若被 Gatekeeper 拦下（提示"已损坏"）：右键 `start.sh` →「打开」，或执行 `xattr -dr com.apple.quarantine .`

### Linux / 服务器 / HPC 集群

```bash
tar -xzf MemOmics-Linux.tar.gz && cd MemOmics && bash start.sh   # 集群版用 MemOmics-Cluster.tar.gz
# 常驻服务：参考包内 launchers/memomics.service（systemd）
```

### 更新旧版本（三种方式，任选其一）

1. **WebUI 一键更新（推荐）**：打开页面 → 左下角「检查更新」→ 应用 → 按提示重启生效
2. **更新包脚本**：下载 `MemOmics-update.zip` → 解压到**安装目录的上一级** → Windows 双击包内 `update_windows.bat`，macOS/Linux 运行 `bash update_macos_linux.sh`（脚本自动定位安装目录，只覆盖代码，不删用户数据）
3. **手动覆盖**：解压更新包 → 关闭程序 → 把包内 `MemOmics/` 里的内容整体覆盖到安装目录 → 重新启动

> 更新后**必须重启程序**才加载新代码。你的 API 配置、记忆、会话、知识库、文献与分析结果都会保留。


## 目录结构

```
MemOmics-Agent/
├── memomics/          # 领域核心：分析工具、知识库、控制平面（LoopX）、进程监控
├── webui/             # Web 服务：会话、审查门禁、自愈看门狗、任务状态机
├── hermes-agent/      # Agent 底座：Hermes 框架（Nous Research, MIT）工具执行器、持久内核、记忆
├── memomics_home/       # 技能库(400+) / 记忆 / 文献 / 会话数据库
├── results/           # 每个会话的分析结果（独立目录）
├── docs/              # 设计文档
├── 启动.bat / start.sh # 各平台启动器（Linux/macOS/集群分版）
└── scripts/           # 环境校验、修复迁移等自愈脚本
```

## 常见问题

- **支持哪些模型 API？** 任意 OpenAI 兼容接口（DeepSeek、GPT、Claude、本地 vLLM 等），WebUI 设置页切换。
- **端口被占用？** `start.bat 9000` 换端口，或结束旧实例后重启。
- **提示「执行保护」拦截？** 这是审轨在把关：先让 Agent 按要求修正环境/参数，重跑 `rail_review` 通过即放行；或直接发新消息重置本轮审查状态。
- **任务卡住不动？** 系统会按进程 CPU/内存/IO 自动判断是「在算」还是「卡死」；真卡死会自动唤醒 Agent 诊断处理。

## 技术栈与致谢

- [Hermes](https://github.com/NousResearch/hermes-agent) Agent 框架（MIT，© Nous Research）：官方页面 <https://hermes-agent.nousresearch.com/>（[官网](https://hermes-agent.nousresearch.com/) · [文档](https://hermes-agent.nousresearch.com/docs/) · [GitHub](https://github.com/NousResearch/hermes-agent)）。MemOmics 借用其**工具层**（工具执行器 / 持久内核 / 会话与记忆原语），源码 vendor 于 `hermes-agent/`，其 LICENSE 保留在该目录。WebUI、运行逻辑（审轨/看门狗/长任务托管）与生信工具链为 MemOmics 自研。
- [LoopX](https://github.com/loopx-project/loopx) 控制平面（MIT，vendor 于 `memomics/vendor/loopx`；对应上游 [`v0.4.1`](https://github.com/loopx-project/loopx/tree/v0.4.1)，含少量本地补丁，补丁清单见 [`VENDOR.md`](memomics/vendor/loopx/VENDOR.md)）
- Seurat / Scanpy / ArchR / data.table 等社区生信生态

## 贡献者

| 贡献者 | 负责的部分 |
|---|---|
| [@GGbond-bo](https://github.com/GGbond-bo) | 整体架构、WebUI 与运行逻辑、ImageJ 接入、知识库证据链、辩论与交付闸、打包发布 |
| [@C814](https://github.com/C814)（XYC） | 项目多会话、多服务器密码 SSH 管理、集群目录与凭据管理，及配套界面与回归测试 —— 自 v2026-11-10 起的「多集群」「密码登录集群」能力 |
## License

本仓库整体以 MIT 发布（见 [LICENSE](LICENSE)，© GGbond-bo）；`hermes-agent/` 与 `memomics/vendor/loopx` 等 vendor 组件分别遵循其原始许可，版权归各自作者所有。
