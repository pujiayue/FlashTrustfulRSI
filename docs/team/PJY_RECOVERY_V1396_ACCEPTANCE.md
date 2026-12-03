# PJY 开发验收 v1396

源回执封存于北京时间 2026-12-03 08:28。2,429/3,367 个去重源组合完成开发小跑，原生 1,962/2,730。342 个待修、512 个待首次验收、1 个源任务在运行、83 个结构性不适用。

26,667/44,313 行组件通过。518 个去重源组合的全部适用组件证据齐全。比 v1384 新增 37 行通过、7 个全组件验收组合。

## 新增单题源组合

| 组合 | 初始／选中／无更新原生分 | 官方成功请求 |
|---|---|---:|
| EvoPrompt × MiniAgent × SWE-bench | 1／1／1 | 219 |
| SkillOpt × MiniAgent × SWE-bench | 1／1／1 | 64 |
| EvoHarness × Hermes × BrowseComp | 0、0／0、0／0 | 117 |

三组各使用一题开发留出，初始与选中快照相同。原生链路通过，逐题结果保留。完整得分、快照和逐题索引附在证据文件。

## 四组同预算对照

| EvoHarness 的 Harness 与基准 | 共同请求上限 | 进化／固定版实际请求 | 进化／固定版得分 |
|---|---:|---:|---:|
| MiniAgent × MuSiQue | 240 | 21／4 | 0／0 |
| OpenClaw × MuSiQue | 240 | 42／4 | 0／0 |
| Codex × MuSiQue | 720 | 34／4 | 0／0 |
| Claude Code × WorkBench | 560 | 60／21 | 1／1 |

## 三组独立重复留出

| 组合 | 初始／选中 pass@2 | 补跑调用 |
|---|---:|---:|
| SkillOpt × Pi × EvoAgentBench 软件 | 1／0 | 13 |
| SkillOpt × Hermes × OfficeQA Pro | 1／1 | 18 |
| EvoPrompt × MiniAgent × EvoAgentBench 软件 | 1／1 | 18 |

两组比较均从原生封存执行重算。固定版补跑 33 次，重复留出补跑 49 次。复核环节模型调用 0 次。SkillOpt 软件组合的已观察退步继续写入结果。

## 正在补齐

OPRO × Claude Code 软件重复留出的初始第二次已判分，选中第二次收到未声明的工具请求并被拒绝。Banking × AHE × Pi 已保留初始和选中臂各 0 分的独立裁判，剩余无更新臂通过零调用续跑预检。JobBench × EvoPrompt × Hermes 修正跨零点的原生会话日期后，已在无新请求的环境抵达已封存断点。等待在线补跑。当前两版 FlashRSI 各 569 项检查，557 通过、12 跳过。

HLE 独立开发切分、HarveyLab 原始双裁判和 SEABench 冻结标注仍属外部限制。HLE 作者提供的公开加载示例使用 `test` 切分，并要求保护评测数据完整性。[HLE 官方数据卡](https://huggingface.co/datasets/cais/hle)

在线验证只用官方 DeepSeek deepseek-flash，覆盖开发留出小样本。先前真实失败、0 分和完整轨迹继续保留。正式实验尚未启动，五篇门控仍只算指标。

147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1396/public/`。半小时巡检继续核对终态。
