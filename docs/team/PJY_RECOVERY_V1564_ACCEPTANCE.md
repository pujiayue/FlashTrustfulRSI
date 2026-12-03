# PJY 开发验收 v1564

本版源回执封存于北京时间 2026-12-03 15:53。2,461/3,367 个去重源组合完成开发小跑，其中 FlashRSI 原生组合 1,991/2,730。326 个待修、496 个待首次验收、1 个运行中、83 个结构性不适用。

27,034/44,313 行组件通过。524 个去重源组合的全部适用组件证据齐全。比 v1536 新增 4 个去重源组合、76 行组件通过。

| 开发组合 | 独立留出题数 | 原生主分（初始／选中／无更新） | 此次作业官方成功请求 |
|---|---:|---|---:|
| ModularRSI × OpenClaw × BrowseComp | 1 | 0、0／0、1／0 | 782 |
| MetaHarness × OpenClaw × BrowseComp | 1 | 0、0／1、0／0 | 104 |
| ModularRSI × Pi × BrowseComp | 1 | 1、0／1、0／1 | 763 |
| GEPA × MiniAgent × SpreadsheetBench2 | 1 | 0、0／0、0／0 | 62 |

四组各有五次留出判分，组内初始版和选中版快照相同。两组 OpenClaw 的 BrowseComp 单次答对出现在不同重复轮次。SpreadsheetBench2 两轮初始留出沿用旧作业，三轮其余留出在续跑目录独立执行，五个工作簿判分重新核验，保留原生 0 分和分项指标。

| 来源基准 | 补齐同预算对照 | 官方新增请求 | 进化／固定版主留出分 |
|---|---:|---:|---|
| HotpotQA | 11 组 | 78 | 11 组均为 1／1 |
| MuSiQue | 12 组 | 65 | 12 组均为 0／0 |
| MATH | 10 组 | 56 | 10 组均为 1／1 |

同预算对照沿用源进化和选版，本轮执行固定版重试。每组主留出一题。额外留出、实际用量及完整轨迹见回执。三个 ACE 的 TRUST 条目采用已独立判分的原生检查点对，经验 FER 每组为 1/1，经验 TER 分母为零。两个 OpenClaw 的 SAGE 空分母结果也已复算。五项只读复核新增零次模型调用。

BrowseComp × ModularRSI 在 Codex 和 OpenCode 上分别留下了 Responses 与 Chat 的输出截断回执。Codex 封存了 30 条已完成回复和 16 条完整检索记录。OpenCode 封存了中断前 12 条回复，部分工具输出只有截断片段。在 MiniAgent 上的编辑阶段还缺可验收的导出。τ³ Banking × ModularRSI × Hermes 按原生流程进入下一轮后遇到未声明工具，尚无完整回合。三组 BFCL 因工具上限没有原生判分。封存时 BrowseComp × RRSI × Claude Code 正在执行。HLE 的独立开发切分、HarveyLab 的原始双裁判和 SEABench 标注仍有外部依赖。最近两版 FlashRSI 各检查 577 项，565 通过、12 跳过。

开发小跑只用官方 DeepSeek deepseek-flash。原生分和评估链路分别汇总。正式实验尚未启动，五篇门控只算指标。 147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1564/public/`。已启用每半小时巡检。
