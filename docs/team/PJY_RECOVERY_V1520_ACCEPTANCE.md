# PJY 开发验收 v1520

本版源回执封存于北京时间 2026-12-03 12:56。2,456/3,367 个去重源组合完成开发小跑，其中 FlashRSI 原生组合 1,986/2,730。326 个待修、500 个待首次验收、2 个运行中、83 个结构性不适用。

26,933/44,313 行组件通过。521 个去重源组合的全部适用组件证据齐全。比 v1510 新增 1 个源组合和 19 行通过。

| 组合 | 独立留出题数 | 原生分（初始／选中／无更新） | 新增官方成功请求 |
|---|---:|---|---:|
| AHE × Codex × DeepSWE | 1 | 0、1／0、0／0 | 127 |

本轮沿用相同快照，留出五次分别运行。源任务恢复前已有的 14 条官方回复沿用。零分与重复测试波动均保留，评估链路已完成。

| 共同预算对照 | 官方新增请求 | 进化／固定版的独立留出分 |
|---|---:|---|
| ACE × MiniAgent × HotpotQA | 6 | HotpotQA 1／1，MuSiQue 0／0 |
| OPRO × Hermes × HotpotQA | 7 | HotpotQA 1／1，MuSiQue 0／0 |
| GEPA × MiniAgent × HotpotQA | 6 | HotpotQA 1／1，MuSiQue 0／1 |
| EvoPrompt × Pi × HotpotQA | 6 | HotpotQA 1／1，MuSiQue 0／0 |
| GEPA × MiniAgent × MuSiQue | 4 | MuSiQue 0／0 |
| EvoHarness × Pi × MuSiQue | 4 | MuSiQue 0／0 |

每个审计集固定一题。这六组复用原有进化和选版证据，只运行缺失的固定版重试。双方遵守同一请求上限，分别记录实际请求数。上述差值仅用于开发验收。DeepSWE 的 SAGE 独立复算为 0 胜、0 负、1 平，旧版首轮未答对，退步率分母为 0，保留为空值。REUSE 与 TRUST 缺少将独立审计绑定到实际接纳的证据，仍未通过。原有通过行无回退。

封存后，BrowseComp × MetaHarness × OpenClaw 零调用复用了第一条源得分和独立裁判，已排队从第一条编辑请求开始。ModularRSI × Hermes × τ³ Banking 在四条已判分源轨迹后停在分析校验，原生日志仍记为失败。两版 FlashRSI 各检查 575 项，563 通过、12 跳过。HLE 独立开发切分、HarveyLab 原始双裁判和 SEABench 冻结标注仍受外部材料或模型约束。

开发小跑只用官方 DeepSeek deepseek-flash。原生分和评估链路分别汇总。正式实验尚未启动，五篇门控只算指标。 147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1520/public/`。已启用每半小时巡检。
