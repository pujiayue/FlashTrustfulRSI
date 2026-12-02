# TrustRSI PJY 开发验收进展

封存于北京时间 2026-12-03 00:47:07。只使用 DeepSeek 官方 `deepseek-flash`，没有启动正式实验，五篇门控只算指标。

| 统计对象 | 本版 v1137 | 较 v1085 |
|---|---:|---:|
| 原生源组合小跑完成 | 1,940 / 2,730 | +6 |
| 含扩展视图的源组合小跑完成 | 2,406 / 3,367 | +8 |
| 源组合需修复 / 待首次验收 | 339 / 539 | −2 / −6 |
| 结构性不适用 | 83 | 不变 |
| 每项适用组件均有证据的源组合 | 345 | +10 |
| 组件页通过行数 | 25,154 / 44,313 | +74 |

74行新✅复用了8个新完成源组合及6组补充固定版重试，不是74次独立实验。组件状态共变动86行，其中74行转为✅，12行保留实际缺口，旧✅没有撤回。一次源运行还可能包含多个迁移视图：6组真实固定版对照对应7行Rethinking组件验收，不重复计算源实验数。

## 新完成的八个源组合

以下每项只有1道独立留出题。初始版、选中版各独立执行2次，无更新版执行1次。多个分数代表同题重复，不能冒充整个Benchmark的成绩。

| Benchmark | RSI方法 | Harness | 初始版两次 | 选中版两次 | 无更新版 | 原生主指标 | 最终快照 |
|---|---|---|---|---|---|---|---|
| deepswe | darwinx | miniagent | 0 / 0 | 0 / 0 | 0 | reward | 保留初始版 |
| swe_bench_pro | evoprompt | claude_code | 1 / 1 | 1 / 1 | 1 | resolved | 保留初始版 |
| evoagentbench-gdpval-subset | evoprompt | hermes | 0.8 / 0.8 | 0.8 / 0.8 | 0.8 | reward | 保留初始版 |
| deepsearchqa | meta_harness | openclaw | 0.8 / 0.8 | 0.5 / 0.8 | 0.9091 | f1_score | 已更换 |
| deepsearchqa | meta_harness | pi | 0.9091 / 0.8 | 0.9091 / 1 | 0.8 | f1_score | 保留初始版 |
| evoagentbench-gdpval-subset | opro | claude_code | 0.85 / 0 | 0.85 / 0.9 | 0.85 | reward | 保留初始版 |
| browsecomp | skillopt | hermes | 0 / 0 | 0 / 0 | 0 | accuracy | 保留初始版 |
| widesearch | skillopt | openclaw | 0 / 0 | 0 / 0 | 0 | score | 保留初始版 |

只有MetaHarness × OpenClaw × DeepSearchQA更换了快照。其两次初始F1均0.8，新版为0.5和0.8；开发样本显示退化，仍保留链路完成状态及真实分数。其他七项保留初始快照，分数波动不能解释为更新效果。DeepSearchQA使用连续F1，不套二元pass@k和门控公式。GDPval表内采用原生reward，rubric_score、success及全部辅助指标保留在逐题CSV。

## 这轮补齐了什么

- EvoPrompt × Claude Code × SWE-bench Pro：23次旧请求和两个旧源执行已核验，只补缺失候选与留出，新增174次成功请求。Ansible留出题五次原生resolved均为1；独立补丁/测试回执已复核。
- DarwinX × MiniAgent × DeepSWE：先复用两个已判分初始版，完成两个选中版后，独立无更新版第14次请求返回了未声明的工具名。修复只保留合法的13次回复并重放真实文件观察，在缺失位置提示使用已声明工具；错误工具不执行、不改名。四个已完成评分直接复用，最后补20次真实请求。五次reward均0，真实失败保留。
- MetaHarness × OpenClaw × DeepSearchQA：复用完整源任务及12次合法更新器回复，继续实际文件编辑、原生选版和六次独立审计执行。新增97次成功请求，原始非法bash回复继续封存，工具校验没有放宽。
- 六组固定版重试完成并经零调用原生重判核对：ACE/Hermes/AIME、ACE/Pi/HotpotQA（附MuSiQue迁移）、EvoPrompt/OpenCode/MuSiQue、EvoPrompt/Codex/MuSiQue、OPRO/Codex/WorkBench、OPRO/OpenClaw/WorkBench。先在独立dev选重试规则，再做留出；两臂共享请求上限并分别报告实际调用数，不声称实际token或费用相等。
- 新批次实体账本合计1,426次成功请求及2次无效付费回复。历史复制与回放没有再次发送，不算新增调用。这个数字含真实失败尝试和下述新64步条件，不等于只统计八个完成源组合的消耗。
- 两个FlashRSI版本各539项离线测试：527通过、12跳过。代码d6b2103的GitHub离线CI已通过。只修复相关适配与恢复边界，没有重写原生RSI优化逻辑。

## 仍未完成，后续继续

WorkBench × OPRO × Pi 的原24步固定版重试确实耗尽模型步数。另开64步条件时，进化版与固定版均使用相同新条件，保留原数据、任务权限、原生工具调用48次限制及判分；新进化版118次请求完成，但固定版20次请求后触及工具次数上限。该对照仍未通过，不混用旧24步与新64步结果。后续先核验任务状态与真实调用回执，再补缺失步骤，不能简单提高任务权限或把基础设施错误当0分。

其余普通未验收组合先冻结小样本、校验任务不重叠、核对镜像并零调用预检。通过后只排一个普通任务执行通道；已有付费或仍运行组合自动跳过，连续相同错误、未结请求、额度不可用或磁盘不足时停止新增调用。τ³ Banking的现有隔离tau2依赖已发现，正在补运行路径后预检。这里的排队或预检结果都不计✅。

独立外部阻塞继续保留：SEABench官方冻结标注缺失；HarveyLab双裁判要求与当前仅DeepSeek条件不一致；HLE仅正式test不符合当前不开正式实验的范围。另有已运行的编辑器格式、输出截断和候选接纳证据缺口，见工作簿备注。没有声称全部组合通过。

## 文件与147目录

- `TrustRSI_pjy_组合验收.xlsx`：60个组件页，D列链路状态、E列任务结果。
- `TrustRSI_PJY_第一阶段开发验收实验大表.xlsx`，`TrustRSI_PJY_第一阶段开发验收实验大表.md`，`TrustRSI_PJY_第一阶段组合实验结果.csv`。
- `逐题原生分数与轨迹.csv`：15,815行包含继承副本，不等于独立题数。
- `pjy-terminal-proof-pack-v1144.tar.gz`，含失败、成功、原始请求回复、任务操作和独立评分；每个文件都有哈希。旧v1085及其原始回执包继续保留。
- `coverage.json`、`scores.csv`、`metrics-long.csv`、`本次组件状态变化.json`。

147根目录：`/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm`。本版封存报告：`report-pjy-progress-v1137/public/`。新普通队列：`pjy-native-ordinary-backlog-v1143/`，当预检完成后才实际建批次目录。半小时监控已启用，只读核对，不调度额外推理。

## 开发与断点接入边界

代码提交 `d6b2103` 已通过CI。恢复逻辑保留在 FlashRSI 集成边界：

- `integrations/flashrsi/library_checkout.py::LibraryCheckoutPrefix` 核对已判分源执行与更新器前缀。
- `integrations/flashrsi/library_audit.py` 核对初始、选中等已完成原生评分；只读索引不能制造缺失判分。
- `integrations/flashrsi/library_tool_audit.py` 绑定未声明工具边界与四个已有评分，恢复冻结对照的合法请求。
- `integrations/flashrsi/runtime/chat_replay.py::DeclaredToolChatReplay` 重放合法请求及实际工具观察，缺失请求才在线发送；原错误工具不执行。
- `integrations/flashrsi/web_editor.py::WebEditorPrefix` 复用公开检索源执行和合法编辑前缀，继续真实编辑与原生选版。
- `protocols/recovery.py` 验证恢复索引、可重放调用和已有评分；`resume_preflight.py` 保留付费但未落盘请求的重复提交保护。

上述路径均相对`src/trustrsi/`。没有改写FlashRSI原生优化逻辑，没有应用五篇门控的接纳方法。新增依赖通过项目专属解释器和明确的PYTHONPATH接入，不修改其他同学的环境。

普通未开始配方共357个：先在`ordinary-backlog-zero-preflight-v1129/`做零调用验证，再用`ordinary-backlog-preflight-deps-v1142/`补tau2路径并重做基础设施预检；软件子集使用已安装原生评分器的SWE解释器另验，不能因PYTHONPATH中能导入就绕过`python -I`检查。已有付费或活动组合不重新调度。

半小时监控只读，不承担批量派发。普通任务执行通道会核对STOP标记、旧付费记录、同组合活动作业、未结请求与可用磁盘；不删除其他用户文件、容器或镜像。所有预检、排队、外部阻塞均不算线上通过。

## 封存后执行队列（不计入封存通过数）

357个普通未开始配方已全部通过零模型调用预检。首轮327个通过；现有tau2依赖路径补齐及临时Docker预检重查后另13个通过；17个软件子集切到已安装原生SWE评分包的项目专属解释器后通过。配方数据、判分、工具权限和worker镜像均保留，预检没有模型调用。

`pjy-native-ordinary-backlog-v1143/`包含340个配方，已顺序启动真实开发小跑。另17个软件配方在`pjy-native-software-backlog-v1147/`执行，等待普通通道结束后才启动，维持一个普通任务执行通道。已有付费和活动组合自动跳过，失败不原样自动重试，遇到连续同类错误、未结请求、额度阻塞或磁盘低于60GiB会停止派发。全部队列终态仍待收集，不能根据预检把357项填为✅。
