# PJY 开发验收 v1486

本版源回执封存于北京时间 2026-12-03 11:35。2,452/3,367 个去重源组合完成开发小跑，其中 FlashRSI 原生组合 1,982/2,730。329 个待修、501 个待首次验收、2 个运行中、83 个结构性不适用。

26,881/44,313 行组件通过。519 个去重源组合的全部适用组件证据齐全。比 v1480 新增 2 个源组合和 15 行通过。

| 组合 | 独立留出题数 | 原生分（初始／选中／无更新） | 官方成功请求 |
|---|---:|---|---:|
| ModularRSI × Claude Code × BrowseComp | 1 | 0、0／0、0／0 | 439 |
| AHE × Pi × WideSearch | 1 | 0、0／0、0／0 | 197 |

ModularRSI 的候选更新产生了不同快照，独立检查点也为 0。WideSearch 初始和选中快照相同。WideSearch 的五次逐行 F1 依次为 0.054、0.338、0.366、0.568、0.522，逐项 F1 依次为 0.054、0.858、0.767、0.862、0.692。各臂的原始逐项指标、任务 ID 和轨迹随附。

DarwinX × Claude Code × Terminal-Bench 的 SAGE 已独立复算，旧版答对题数为零，退步率留空。评估链路和原始任务结果分别记录。两组新增验收各覆盖一题开发留出。

GEPA × Claude Code × WorkBench 已把六个源任务与两个优化器回复接回原生过程。零调用预检抵达第三次优化器请求，待继续原生选版和独立留出。GEPA、RRSI 在 Codex 的两个 BFCL 组合共复算十个封存源成绩，仍各有一个未完成源回合和后续验收。两版 FlashRSI 各 574 项离线检查，562 通过、12 跳过。

封存时 ModularRSI × Codex × BrowseComp 与 ModularRSI × MiniAgent × τ³ Banking 仍在执行。HLE 独立开发切分、HarveyLab 原始双裁判和 SEABench 冻结标注仍受外部材料或模型约束。

开发小跑只用官方 DeepSeek deepseek-flash。原生分和评估链路分别汇总。正式实验尚未启动，五篇门控只算指标。 147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1486/public/`。已启用每半小时巡检。
