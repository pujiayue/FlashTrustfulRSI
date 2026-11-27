# GUARD 只读指标接入

GUARD 研究智能体改写提示、技能、工具规则或记忆时，怎样区分**更新刚弄坏的能力、一直没解决的能力、已经掌握的行为**。它先从公开任务和工具说明预登记检查项，然后用行为轨迹逐条判定。原论文还使用平行候选、规则范围修复和 Soft-HURT 晋级。作者在附录 B 表示参考实现拟在获批后发布，本轮核查未定位可运行的官方源码。论文实验使用 PAST-Bench、EvoHarnessBench、Drift Gauntlet 以及法律和金融评测。[论文 §4 与附录 B](https://arxiv.org/html/2611.23476v1#S4)

## 接入方式

在有检查表的冻结审计配方中加入 `guard-regret-audit`。插件入口在 `src/trustrsi/protocols/t1.py::specs`，计算在 `src/trustrsi/metrics/t1/guard.py::GuardRegretAudit.evaluate`。每个原生 Harness 继续产出自己的轨迹，环境侧记录同题的预登记检查表哈希、二元判定和是否发生阻断错误。初始版与选中版的题目、重复数和检查表须一致。

- **遵守率**等于某一检查项通过次数除以有效判定次数。退步量是旧版遵守率减新版遵守率，最低为零。缺口是 1 减新版遵守率。两项相加得到优先级。
- **Soft-HURT**先按任务求重复运行的平均检查表分。降分严格超过噪声阈值的任务计入受损集，受损幅度之和除以全部配对任务数。报告平均涨分和扣除受损惩罚后的差值，单位是百分点。
- **严格分**在阻断错误时记零，全部检查通过时记 100，其余情况记普通检查表分的一半。任务原生分照常保存。
- 缺少检查表证据返回 `not_applicable`。题集、检查表身份或有效评分项不一致时返回 `invalid`。公式复算只读，不接入 FlashRSI 的候选晋级。

SpreadsheetBench2 的开发配方先使用工作簿交卷、真实单元格修改、工具执行是否报错三项执行性检查。它们在预检时冻结，和原生单元格正确性独立报告。这是本项目新增的开发检查表。BFCL 和 WorkBench 可以采用各自的工具轨迹或状态检查，HotpotQA 和 LiveMathBench 则需先登记逐条证据。适用范围取决于可核验的检查项。

## 验收

147 的 OPRO × Claude Code 已完成独立留出，分母为 1 个任务，初始与选中各执行两次。两臂快照相同，平均涨分与 Soft-HURT 惩罚均为 0 个百分点，原生通过分均为 0。

ACE × MiniAgent 使用原生进化留下的不同初始版与候选版，在相同独立留出题各执行一次。68 次官方调用成功，两个工作簿经原生判分的通过分均为 0，目标区准确率为 4.08% 和 6.46%，平均检查表涨分与 Soft-HURT 惩罚均为 0 个百分点。第二个快照是原作业保存的候选，原生选择仍保留父版。验收对象是只读检查表及其计算。详见 [PJY 组合验收](PJY_COMBINATION_ACCEPTANCE.md)。

- 公式测试覆盖 1→0、0→0、1→1、拒绝候选诊断、严格噪声阈值、错配和缺失。
- 在 147 用官方 DeepSeek Flash 对 OPRO 与 ACE 的冻结开发配方分别核对检查表哈希、逐条判定、原生分与全部轨迹。
- 原论文完整的语义审查、候选池、规则范围修复和晋级机制另行验收。

已在 [TrustRSI 分工与进展记录 · 浦嘉越](https://dcnlu47cuxtl.feishu.cn/wiki/FTgTw6Ni8iv54AkqDwhc2Srtnyg?sheet=f67686) 写入 GUARD 第 18 行，重开后逐格核对了 A18:U18。后续将 ACE 和 OPRO 的最终独立留出结果写入 R18，再次重开后已读回。

### 四个原生基准的开发检查表

在审计配方的 `evaluators` 中选择 `guard-regret-audit`。每项判定都取自独立留出上的原生重判，规则在 `metrics/t1/guard_checklists.py` 中固定。每个任务的检查项等权。结果中的 `criteria` 和逐项哈希用于核对版本。

| 基准 | 每题检查什么 | 分数解释 |
|---|---|---|
| HotpotQA 短答案 | 答案完全匹配、与参考答案至少有一个有效词重合 | 部分重合可以满足第二项。原生 EM 和 F1 另列。 |
| BFCL | 状态与回复、无关工具处理、协议三项独立裁判标签 | 协议无效时严格分记零。 |
| WorkBench | 任务正确完成、无意外副作用 | 出现意外副作用时严格分记零。 |
| LiveMathBench | 至少一个样本答对、所有样本均答对 | 读取独立裁判的逐样本标签，至少需要两个样本。 |

以上为本项目在 FlashRSI 上定义的检查表。对旧轨迹的复算标记为回顾性验收，在线新配方在运行前固定规则。分数和百分比分母从逐题回执计算。相同快照的结果用于标明固定版本的变化。

在 LiveMathBench × GEPA × Claude Code 的预登记开发小跑中，留出为 1 题。初始版和选中版各跑 2 次，每次由独立裁判判 2 个答案。原生 G-Pass@2_1.0 分别为 0、0 与 1、0，无更新版为 0，检查点为 1。两版是同一快照，检查表均分相差 25 分，退步罚分为 0。这组数据能验收接线，也能观察固定版本的采样波动。147 回执在开发目录的 `pjy-native-context-livemathbench-v106/runs/dev-dsflash-compose-gepa-claude-code-b91944ef/trust/heldout-evaluators.json`。

续跑时，只有能逐条对应独立执行凭据、快照、题目、轮次和文件哈希的旧回执才能补进配对。BFCL × RRSI × MiniAgent 的两次初始版与第一次选中版来自原作业，第二次选中版来自续跑；两边都覆盖相同的两轮。

`trustrsi compatibility` 的 `frozen_checklist` 表示有冻结、可逐项复核的判定标准。已知不满足的开发配方在模型调用前返回 `invalid`。例如 LiveMathBench 必须对每题至少采样两次，SpreadsheetBench2 原生运行器必须开启 `guard_delivery_checklist`。使用外部任务环境时，可按上述字段提供自己的 `GuardChecklistReview`；最终验收仍要求逐项回执。
