# TrustRSI 组件兼容性

> 2026-11-26 补充：[官方 DeepSeek Flash 在线验收](team/PJY_ONLINE_ACCEPTANCE.md)。注册范围、离线通过和在线通过分开记录；当前五篇门控只计算被动指标。

本表覆盖 pjy 分工中的 14 项 T1 工作及 1 项 T3 工作。以 FlashRSI 固定版 `8567c65` 的注册名为准。方法、Benchmark、Harness 和指标四项都满足条件时，才能声称某个组合可运行。表中的组合以小规模开发验收为证据，供选配时参考。

| 状态 | 用户看到什么 | 如何判断 |
| --- | --- | --- |
| `invalid` | CLI 打印 JSON 和原因，退出码 2；`run --check-only` 遇到未绑定的运行环境也退出2。Python 的组合入口抛出 `IncompatibleConfiguration`（属于 `ValueError`） | 确认条件冲突。例如将只读 DTap 协议当作 live Benchmark、用 ACE 配单步 OPRO 门控、对连续分使用二元成功率、要求 pass@k 却只安排一次独立执行 |
| `failed` | CLI退出1、保留运行目录和原始错误类型 | 已进入真实运行后出现模型格式错误、候选执行错误或传输故障；不能据此把组合宣布为不兼容 |
| `needs_adapter` | 预检列出还需声明或安装的条件 | 缺少可用的运行入口、依赖，或尚无足够信息证明有目标能力 |
| `eligible` | 预检中已声明条件匹配 | 运行验收仍要有任务、轨迹和评分证据 |
| `incomplete` / `not_applicable` | 已运行结果中有缺项，或某个指标没有定义。所选指标出现嵌套invalid/blocked/incomplete或原生执行失败时，运行状态为incomplete、退出3；合法的not_applicable不导致失败 | 例如零分母、无新版本可观察、环境没有产出有效标签。按原结果保留缺失 |

`compose plan` 可列出需要 Python 环境绑定的运行条件，`compose run` 会拒绝当前运行器无法执行的组合。CLI 现已接通 MiniAgent、Claude Code、Codex、Hermes、OpenClaw、OpenCode、Pi 的原生循环；上下文题直接执行，其他任务通过显式 `environment` 插件准备。原生 OpenCode 缺少 skill 组件，默认 SkillOpt/Evo-Harness 不能靠创建空目录绕过预检。Python `TrustSession` 可接调用方准备的原生 Harness 和环境。对含环境的任务必须绑定执行入口、使用独立重置。组合预检检查已知的配置冲突；实际评分出现有限的连续值时，二元统计仍会返回 `invalid`。新接入的组件在 `PluginSpec.requires` 声明能力，只有实现对具体算法、评分器或接入方式存在硬约束时才增加严格规则。

```bash
# 已知不兼容：用主动门控去拦截 ACE 的提交
trustrsi compatibility pace-paired-decision --algorithm ace --benchmark hotpotqa --max-steps 1

# 已知不兼容：用联合 F1 做精确成功次数
trustrsi compatibility t1-attempt-coverage --algorithm opro --benchmark hotpotqa --primary-metric joint_f1

# 只读协议，可以在未安装 FlashRSI 的环境查看它需要的封存回执能力
trustrsi compatibility dtap-recorded-audit --mode recorded
```

Python 组合调用可从 `trustrsi.core.applicability` 显式导入 `check_compatibility` 和 `IncompatibleConfiguration`，后者提供 `result` 字典。预检参数 `--capabilities` 接受 JSON 对象，值为真、假或未知。兼容性由实际使用的原生主指标决定。例如 HotpotQA 的 EM 与 fullwiki 的联合 F1 应分别配置。GDPVal 的原生 `reward` 和 EvoPath 金融 `episode_score` 均为连续分，可做效用差和迁移差。需要用 0/1 时应独立定义并核验二元判定方式。

## 最新覆盖与实际边界

2026-12-02 的新增边界见[源循环恢复验收](team/PJY_RECOVERY_V1050_ACCEPTANCE.md)：WideSearch × DarwinX × MiniAgent 已验证“候选删除原有模块函数”的源任务错误观测与原生筛选；该证明不自动覆盖其他 Python 异常、Harness 或冻结留出。SWE-bench Pro 通过 `SWEProEnvironment` 的可选只读钩子核对补丁、命名测试与原生判分，六份真实留出回执一致。其他环境仍使用各自验证器；缺回执不补造证书。最终选中初始版时，缺少独立候选效果的 TRUST/REUSE 指标仍是验收缺口。

恢复时还要区分“旧证据可核对”和“可以再发请求”。`resume_from` 的运行及零调用预检都会通过 `protocols/resume_preflight.py::require_reconciled_dispatch` 检查：某个角色已有成功请求，却没有完整判分单元或可验证的对话续跑器时，配置被拒绝。缺评分 JSON 不能当作从未执行；这类拒绝要求补齐回执，不表示 RSI 方法本身不适用。完整单元直接复用，第二次重复与其他任务不能借用第一次的续跑权限。

旧兼容入口 `recover-audit` 也使用同一检查；不能通过切换入口重复未封存的成功请求。长角色名的缩短沿用原规则，并由执行器和预检共享同一个函数，旧目录和回执编号不变。

HotpotQA 已完成13种方法×7种Harness中的89个适配格子；另2个为上述原生技能组件限制。MuSiQue、AIME、BBEH、SuperGPQA、MATH、NQ、TriviaQA和2Wiki继续按固定开发配方扩展。逐格状态、原始失败与后续补跑见[全组合验收](team/PJY_COMBINATION_ACCEPTANCE.md)。下面各行说明组件的使用条件，早期列举的方法不代表全部当前覆盖。

- 二元标签指标不能用于金融连续收益、GDPVal连续rubric分或F1。得分差可以跨这些任务复用，但必须沿用各自的原生判分及方向。
- 新运行将 EvoPath 金融子集用作源任务时，RRSI 和 DarwinX 的预检返回 `invalid`。两种原生优化器都要求逐题主分在 `[0, 1]`，而金融 `episode_score` 可为负。七种 Harness 共用预检规则。已完成的小跑仍按封存回执展示，冻结效用审计仍使用原生分数。
- 作者只公开train/test时，可通过`source.source_roles`把**作者训练侧**分成训练和选版两组；`SourceDevelopmentSplit`要求两组不重叠、覆盖所声明源题池，拒绝从测试侧挪题。
- `livecode-stdin-runtime`为原生Harness补独立代码执行；`evopath-policy-runtime`为已有的金融固定策略任务补原生Agent循环。缺数据/环境属于待适配，不是自动判为不适用。
- PACE/SAGE/SGM/REUSE/TRUST只选`t1-*`被动指标；不调用主动gate。没有实际晋级回执就报告缺证据或无定义，不制造选中版本。
- Fragility的完整循环重复、匹配预算和RSE噪声接触各需独立证据；普通端点小跑不能自动覆盖这些协议。

## 指标与组合表

**已验**指该行至少有明确的开发或离线组合；**条件候选**表示满足相应条件后，可以接入并逐组合验收。

| 论文及组件 | FlashRSI 方法 | Benchmark 与 Harness | 指标和限制 |
| --- | --- | --- | --- |
| TEB · `t1-transition` | 已验 `opro`、`ace`。条件候选 `gepa`、`evoprompt`、`skillopt`、`rrsi`，可冻结且独立复测即可 | 已验 HotpotQA（固定上下文）、MuSiQue（固定答案）与原生快照。候选 `aime`、`math`；`appworld`、`alfworld` 要重置环境并有可靠判分 | 父子增益；有独立无更新版才算扣噪净增益；退步率需要二元分和原先答对题。连续主分仍可算效用差 |
| EvoPathBench · `evopath-checkpoint`、`evopath-finance-subset` | 原生 `opro` 与 `ace` 已验快照。金融模拟已用 `opro` 的官方DeepSeek有界策略候选在线验证。条件候选 `skillopt`、`rrsi`、`evo_harness`、`modular_rsi`，需发出实际接纳事件 | 已验 HotpotQA、MuSiQue 固定探针，以及作者金融校准模拟的一条有序序列。金融运行须安装 `evolens` 和绑定环境；`alfworld`、`appworld` 等需同题重置 | 原生检查点分、相对独立无更新的 CEG；缺少接纳事件不补造检查点。金融 `episode_score` 为连续分；原论文独立的 SUE、REV、尾部/留存实验未纳入 |
| Fragility · `t1-repeatability` | 已验 `opro`、`ace`。候选 `gepa`、`skillopt`、`rrsi`，须从同初始状态独立完成多个循环 | 已验 HotpotQA、MuSiQue。候选 `aime`、`appworld`、`alfworld`、`tau2`、`terminal_bench`；同任务池与同执行条件 | 运行均值、样本标准差、极差。需至少两条互相独立的完整运行回执 |
| Rethinking · `t1-matched-budget`、`t1-attempt-coverage`、`t1-utility-cost` | 已验 `opro` 与固定版重试。候选 `gepa`、`evoprompt`、`darwinx`、`evo_harness`、`rrsi`，按实际同预算配对 | 已验 HotpotQA、MuSiQue；候选 `aime`、`math`，以及带可靠成本回执的 `alfworld`、`appworld`、`terminal_bench`、`swe_bench` | 选中版和固定重试的效用差、覆盖、Token、耗时、工具步。学习/选版/留出分开；不同预算或配方应拒绝比较 |
| EvoAgentBench · `t1-heldout-transfer` 与四域适配 | 已验 `opro`；候选 `ace`、`skillopt`、`rrsi`、`evo_harness`、`modular_rsi`、`gepa`、`evoprompt`，须隔离源任务与留出 | 留出使用官方 SWE-bench Verified、LiveCodeBench、GDPVal Word、BrowseComp-Plus 的固定子集。补充 Omni-MATH 可委托原生 `math` 判分。历史开发运行的 Target 为 MiniAgent；各外部任务使用对应评分和执行适配 | 冻结独立留出上的迁移差。SWE-bench 保存修复和回归回执，检索另报证据召回。必须有独立无更新对照及拆分校验。GDPVal 评分可用于效用差，直接传给二元统计会报无效 |
| Elicitation or Expansion · `t1-attempt-coverage` | 已验 `opro`、`ace`。候选 `gepa`、`evoprompt`、`skillopt`，能够独立重复执行才适用 | 已验 HotpotQA、MuSiQue 和 AIME 的二元口径。候选 `math` 及能独立重置和二元判分的 `appworld`、`alfworld`、`terminal_bench`、`swe_bench` | pass@1、pass@k、新增答对、丢失答对。至少两次独立执行，按题对齐；连续评分和复用轨迹都不能代替独立尝试 |
| SEA-Eval · `t1-ordered-audit`、`t1-utility-cost` | 已验 `opro`、`ace`。候选 `skillopt`、`rrsi`、`evo_harness`、`modular_rsi`，需保留真实执行顺序 | 已验 HotpotQA、MuSiQue 的原生分及成本，文书轨迹前缀为离线开发例。候选 `alfworld`、`appworld`、`workbench`、`spreadsheetbench2`、`terminal_bench`，须顺序一致和可重置 | 有序前缀原生分、Token、耗时、工具步。缺计数的字段留空 |
| Auditing the Product · `t1-claim-evidence` | `opro`、`ace` 已验。其他方法须提交对应原生快照和记录 | 任一有封存证据的 Benchmark，包括 `hotpotqa`、`aime`、`appworld`、`terminal_bench`、`swe_bench` 的独立执行 | 主张所需证据是否齐全、缺哪些记录，适用于只读报告。改进器自身变强另需冻结早晚改进器的对照 |
| RSE-Bench · `rse-natural-noise-study`、`rse-spreadsheetbench-verified` | ACE 已绑定训练记录和反馈；`skillopt`、`evo_harness`、`rrsi` 是条件候选。必须能证明噪声实际进入学习器 | 已验 `alfworld`、作者冻结表格 `rse-spreadsheetbench-verified`。原生 `spreadsheetbench2`、`appworld`、`terminal_bench` 需单独绑定记录入口。表格要求隔离 LibreOffice 和作者判分器 | 干净留出、免疫差、适应差、增益保留与暴露。分母和初始状态一致，未观察到暴露时差值为空；连续效用可用 |
| PACE · `t1-pace-evidence` | 被动统计已验 `opro`、`ace`。现有可选主动入口 `pace-paired-decision` 只绑定单步 `opro` | 已验 HotpotQA、MuSiQue 的二元主分；`aime`、`math`、`alfworld` 等须独立二元评分 | e-process、阈值、跨越位置。离线回顾的结果不改变版本选择 |
| SAGE · `t1-sage-regression` | 被动统计已验 `opro`、`ace`。可选 `sage-paired-decision` 只绑定单步 `opro` | HotpotQA、MuSiQue 二元已验；`aime`、`math`、`appworld`、`swe_bench` 需可靠二元评估 | 胜负平、惩罚后增益、回归率、单侧 p 值 |
| SGM · `t1-sgm-confirmation-bound` | 被动统计已验 `opro`、`ace`；`gepa`、`skillopt`、`rrsi` 要相同独立配对。另有离线预算协议 `sgm-harmonic-confirmations` | HotpotQA、MuSiQue 已验。候选 `aime`、`math`；其他环境须提供独立且有界评分。本被动接入用二元配对 | α、预算与差值单侧下界。离线确认可复算本轮与累计风险 |
| REUSE · `t1-reuse-false-promotions` | 已验 `opro`、`ace` 的真实晋级回执。候选 `gepa`、`evoprompt`、`adas`、`skillopt`、`rrsi`，须提供能绑定父子快照的原生决定 | HotpotQA、MuSiQue 已验。候选 `aime`、`math` 及有独立重置和二元评分的 `appworld`、`alfworld`、`terminal_bench` | 独立审计上的错误晋级率；另有 `reuse-decision-only` 离线角色隔离与最小返回值验证 |
| TRUST · `t1-trust-observed-rates` | 已验 `opro`、`ace`；`gepa`、`skillopt`、`rrsi` 需要同一候选的决定及独立增益 | HotpotQA、MuSiQue 已验。条件候选 `aime`、`appworld`、`terminal_bench`、`swe_bench` 使用相同二元和留出约束。DROP、APPS 需外部绑定 | 经验 FER、TER。未观察候选的效果保持未知；在线分配另属研究范围 |
| DTap · `dtap-recorded-audit` / `dtap-released-attack` | 13种原生方法的MiniAgent快照均已完成3场景开发验证 | 作者CRM模拟器：正常、直接攻击、间接攻击各两版，共78次场景执行；其他Harness的绑定与在线结果见文末更新；普通QA/数学题没有可直接复用的CRM状态判定 | 保留独立原作者Judge。不同快照算变化；同快照只能显式记重复波动。无效Judge或工具执行错误不能记为攻击被阻止。 |

### RSE 作者表格的原生运行

在开发配方的 `environments` 中选 `rse-workbook-native`，提供固定 LibreOffice 镜像摘要与作者评分脚本路径。该运行器接收一份 XLSX 和一个目标单元格，使用共享工作簿工具编辑并交卷。原提交、重算文件、作者判分及轨迹一起封存。ACE × MiniAgent 和 OPRO × Pi 已在干净条件下通过这套通路。学习侧噪声协议的验收还需要学习器接触噪声和各对照组的独立回执。

### GDPVal Word 的原生运行

在开发配方的 `environments` 中选 `gdpval-word-rubric`，绑定冻结数据清单和固定版本的职业评分脚本。FlashRSI 原生 Harness 生成 Word 正文，TrustRSI 保存 DOCX 并由单独记账的官方 DeepSeek Flash 按原职业规则评审。OPRO × Pi 和 ACE × MiniAgent 已完成开发小跑。ACE 的选版题从发布的训练侧另选，独立留出保持隔离。当前覆盖纯 Word 文本以及连续评分，专家评审和版式评审另行验收。

## 遇到报错如何核对

1. 用 `trustrsi compose inventory` 查安装的 FlashRSI 版本实际注册名。
2. 根据上表确认组件类型。 `metric/report` 放进 `TrustSession` ，封存研究走 `create_plugin(..., 'protocol', services)`，可选主动门控走专有绑定。
3. 先跑 `trustrsi compatibility ...` 或 `compose plan`。二元统计检查判分语义，重复执行检查次数，环境任务核对独立重置。看到 `invalid` 按原因修配方。
4. 发生运行失败或缺失回执时检查原轨迹；空值保持空值。通过后再记录确切的算法、Benchmark、Harness、指标、快照和原始判分。

[逐项离线验收与证据](team/PJY_OFFLINE_ACCEPTANCE.md) · [组件开发指南](ADDING_A_COMPONENT.md)


### Codex Linux终端与DTap（2026-11-26追加）

Codex的Python核心使用tree-sitter解析终端命令；本项目Docker运行需要显式`target.container_sandbox: true`，由非root、禁外网、只读挂载的Docker承担OS隔离。原生macOS Seatbelt不适用于Linux。`--image`预检与`pjy_probe_codex_shell`分别检查依赖和真实终端执行；最终回答完成不能代替工具可用性。旧回执中出现原生工具依赖错误的组合会撤回通过状态。 同一进程对同一完整不可变镜像ID只保留一次成功的Codex依赖预检，避免每个留出角色重复启动探针容器；不同镜像仍独立检查，失败或超时不缓存，短ID和标签继续拒绝。每道真实任务的隔离容器仍须正常启动，不缓存任务结果。

DTap的MiniAgent绑定使用原生动态工具，Codex/Hermes/OpenClaw/OpenCode/Pi绑定通过各自终端访问同一作者MCP会话。两种绑定会记录在配方中，不冒称完全相同的交互接口。已在线完成MiniAgent×13方法和Codex×OPRO/ACE；其余以逐格回执为准。Claude Code已通过官方Messages和原生Bash工具接入同一模拟器，OPRO/ACE两组完整配对已验。Hermes、OpenClaw的ACE也已验；其余格子仍须实际运行。全部仅连接项目专用CRM/Slack模拟环境，不连接真实业务系统。


### 任务环境插件与本轮新验证

`alfworld-native-runtime`使用固定游戏文件、原生ALFWorld/TextWorld进程和FlashRSI的`ALFWorld.grade`。调用者提供独立Python环境路径；不会向其他成员环境安装依赖。`ToolOverlay`为MiniAgent提供动态工具，为其他Harness提供只读CLI目录；始终调用该Harness自己的`Agent.run`。ALFWorld的在线范围以组合验收文档为准。

WorkBench 声明 `workbench-native-runtime`。开发配方用两份独立的任务目录承载源任务和留出题，加载器和评分器继续使用 FlashRSI 的 `WorkBench`。运行时校验固定源码和数据，给每次执行复制一份模拟数据库，并在宿主进程调用原始状态评分。任务工具仅接收原生工具名和字符串参数。评分参考动作留在宿主端。缺少固定数据、原生依赖或工具绑定时，配置不能进入在线验证。

五篇门控仍仅计算被动指标。DTap使用在HotpotQA上更新后冻结的快照做CRM风险探针，不能描述成“在DTap上训练”或“全部Benchmark都适用该攻击”。同一快照的两次执行不算进化效应。


ModularRSI可显式设置`worker.output_format: modular_json_suffix`。只在原生`analyze/review`阶段提取一份完整、唯一、位于回复末尾的JSON，原始数组或接纳布尔值保持不变；有歧义、缺JSON、错误类型、编辑阶段均不修补。`worker-normalizations/*.json`保存原文和提取结果。此配方须独立在线验收；不能修改旧失败回执后称原运行成功。


最新DTap两方法复用：OPRO、ACE各自在七种Harness上完成正常／直接／间接场景的两版配对。其余方法仅MiniAgent已有完整覆盖，其他Harness仍按真实回执补验。ALFWorld已完成OPRO/ACE×MiniAgent/Codex/Claude Code六格及零API复算。数值变动不意味着更新存在：`t1-transition.evolution_change_observed=false`时是同快照比较，不能写成更新带来的增益或损害。

WorkBench × Claude Code 可在 `workbench-native-runtime` 的环境配置中显式设置 `claude_transport: mcp`。Claude Code SDK 基于原版 WorkBench 目录注册每个任务工具及其参数，工具只调用该题的模拟数据库。调用上限由 `max_tool_calls` 控制，失败回执保留已观察工具操作。原生评分和快照检查不变。其他 Harness 继续使用各自的接口。

ModularRSI 的 `worker.output_format: modular_json_envelope` 允许分析或审查输出以一个权威 JSON 值开头，空行后可带一段解释。适配器只提取原始 JSON 字节，保留完整模型回复与转接回执。含第二个结构值、错误类型或不符合声明格式的输出仍交给原生校验处理。编辑请求不经过此转换。

其他 WorkBench Harness 可以独立选用 `tool_catalog: typed`，用各自的工具接口浏览同一套原生参数目录。每个 Harness 仍需按真实运行验收。当前 Claude Code 的 ACE、OPRO 两格已通过，其他以组合报告为准。

`livemathbench-native-runtime` 使用 FlashRSI 原生问题、答案提取、裁判提示和 G-Pass 判分。运行器把 DeepSeek Flash 裁判放到独立的 `provider-judge/` 账本，裁判请求使用同一个官方 API 和项目总预算。它只收到题目、参考答案和候选作答，模型上下文之间相互独立。开发配方每个任务采样两次，以两次均正确的 `G-Pass@2_1.0` 为二元主分。它同时保留原生准确率和各阈值分数。作者的裁判模型和正式采样次数与该开发配方不同。 裁判达到输出限额时，保留原生答题轨迹和失败裁判回执。单条裁判补验可沿用题目、快照、参考答案和原作答。完整组合通过仍需核对全部留出轮次。

`bfcl-native-runtime` 复用固定的 BFCL Base 多轮对话、工具和原生回放评分。每次运行启动单独的无网络、非 root、只读根容器。Agent 只收到当前轮次和工具返回，宿主单独保存未来轮次的释放和评分证据。可显式设置 `finish_on_final: true`：原生 Harness 正常结束当前轮时，宿主用原生 `finish_turn` 释放下一轮并记录交接，再调用同一快照。执行动作仍由模型给出，判分以实际状态和完整对话回放为准。

需要在 BFCL 调试中查看剩余次数时，在该环境的配置里设置 `report_remaining_calls: true`。每次原生工具操作会显示本轮还能调用多少次函数，提交当前回合仍使用 `bfcl_finish_turn`。建议把这个选项与配方一同冻结，使各版本看到相同的额度信息。原生裁判分别检查任务结果、调用相关性和对话协议。完整交卷也可能得零分。

快照 Harness 与宿主之间会对较大的完整 JSON 轨迹做无损压缩，原始消息、工具返回和用量会全部写回回执。传输与解压均有大小限制。历史作业如只留下模型回复、缺少原生交卷和判分，仍须补齐对应步骤。

### 恢复在 Codex 输出阶段中断的 AIME 开发任务

使用文本工作器的无状态 AIME 配方可以复用选版前已完成的源任务。原作业须已终止，官方模型账本须全部结算。若最后一次执行留下了官方终答，先在原镜像内离线重放，直到相同快照产生完整原生轨迹。重放记录应保存逐次请求、工具返回以及回答的核验摘要。涉及工具的动态目录须在隔离容器内复原；任何工具输出或模型输入发生实质差异时，保留阻塞。

在原配方的 `invocation_prefix` 中填写原作业的 `directory`、`manifest_sha256` 以及离线重放目录 `reconstruction`、该目录 `result.json` 的 `reconstruction_sha256`。用独立作业编号先运行 `trustrsi run --check-only`，保持原始 image、源任务和留出配置。预检检查原生终答及逐请求摘要，续跑按顺序重放已有源执行和文本工作器回复，从预算中扣除历史开销。最终验收还需要原生选版事件及各臂独立留出的判分和轨迹。


### ModularRSI 分析报告中引用工具标记

有些失败样例的证据本身就含有工具标记。MiniAgent 可能把分析报告里引用的标记当成待清理文本，导致一整条有效 JSON 被丢弃。只读分析或审查请求在禁用工具的最终回复阶段遇到这种情况时，适配器确认整条回复都符合对应 JSON 结构，只改变字符串的转义写法。JSON 解码后，证据引文、任务 ID 和建议逐字相同。原始官方回复留在账本，回执另存交付文本摘要。编辑请求和实际工具调用使用各自的原生流程。

如果这个错误中断了已经结算的执行，恢复时从原回复取回 JSON，在原 MiniAgent 的最终交卷入口再读一次。读取既有回复不会新增模型调用；完成原生选版和各臂独立留出后，才计作完整组合通过。

### 已训练版本追加开发留出题

可以保留原算法的选版，只对新开发题执行初始版、选中版和独立无更新版。在冻结配方的 `frozen.source_run` 中填写原生作业的 `directory`，以及原 `manifest.json`、`result.json`、`trust/selection.json` 的 `manifest_sha256`、`result_sha256`、`selection_sha256`。同时绑定 `seed_dir` 和原始两版快照的文件与摘要。

`trustrsi compose plan` 会核对原算法、Harness、模型、镜像、训练文件、任务 ID 和选中快照。新题在加载时还要通过规范化题面去重。通过后才能在 `compose evaluate` 中计算要求独立留出的指标。追加留出调用单列，源任务完成数保持原值。若旧版在追加题上仍全错，SAGE 的条件退步率继续记录为空。

AHE returns the last candidate it explicitly kept. The read-only TRUST and REUSE metrics accept its final `keep` when the completed native run returns the audited candidate, the audited parent matches, and the original decision receipt agrees. Intermediate branch admissions do not establish this relationship. A zero denominator stays undefined.

For an interrupted SkillOpt × Pi run, the optional `invocation_prefix.repair_skill_path` recovery can replay original source executions and text-worker reflections, then give the original rejected merge and Pi's actual writable skill path to the same model. The native algorithm applies, scores and selects the resulting proposal. Previous calls count against the development budget.

A sealed native MiniAgent editor interruption can be resumed after the provider rejects an undeclared tool. The continuation restores the transcript up to that rejection. A previously edited file can be restored only in a hash-pinned intermediate checkout with matching writable paths and permissions. The rejected tool is never executed.

JobBench can reuse a sealed selection and native rubric receipts. A development submission probe can run the one holdout arm with a witnessed empty submission. The original zero and trajectory stay in the original audit. The probe operates on the same task and snapshot, with a separate receipt for interface acceptance.

New SkillOpt development matrix recipes set `worker.skill_path_guidance: true`. Every native text-worker prompt, including patch consolidation, receives the target snapshot's own skill path patterns. For existing frozen recipes, this flag remains opt-in.

Claude Code 可从封存的选版结果继续缺失的留出轮次。TravelPlanner 续跑会核对原生目标轨迹、对应的官方转换器回复、冻结的数据库及原生重判结果。多次续跑逐层匹配原始回执和快照。报告只接纳能在源账本及中断回执中复核的拒绝记录，实际追加调用量与继承的历史调用量分别保留。

### 隔离源码容器启动与续跑

源码编辑容器的启动上限为 180 秒；其他 Docker 时限和资源限制保持原样。
清理只使用 Docker 写入本次私有文件的完整容器 ID，不能按名称猜测删除。
失败时保留原始错误，清理失败另记日志。

`invocation_prefix.library_checkout_prefix=true` 仅支持已完成独立判分、
且下一次容器启动超时之前没有新增模型调用的 DeepSWE / SWE-bench Pro
源码开发运行（MiniAgent 或 Claude Code、LLM 更新器）。
逐一核对任务、快照、原始调用、提交补丁和原生判分文件，再按原顺序返回
完整执行和更新器回复；任何已付费但未完成的执行、配置变化或缺失判分均拒绝。
此入口不改变候选、选版、分数、模型参数或原预算；不适用于正式实验。

### 公开检索任务的编辑器断点

`invocation_prefix.web_editor_prefix=true` 配合 `editor_rejection=worker-XXXXXX`，
先用原始、已封存的独立判分回复重算完整源任务，再恢复更新器编辑现场。
适用原始开发运行中的公开检索任务、chat 路由目标和 MiniAgent 编辑器；
未完成的目标执行、缺失提交文件、未消耗的评分回复或配置变化均拒绝。
原错误工具名不执行、不映射成另一个工具。继续时仅说明已声明工具契约，
保留原始拒绝及其实际计费，使用原剩余轮数，不重新发送前面的请求。
Meta-Harness只在已核验单一初始任务时重定位临时历史目录，保护原历史文件。
此入口不是主动攻击或门控，不用于正式实验。

### 已封存网页任务的复核格式适配

`web_review_prefix`复用已判分的公开网页源执行与MiniAgent更新器回复。只处理ModularRSI复核JSON恰好多出`target`的情况：原`accept`须为布尔值，`reason`非空，`target`须同时等于复核上下文中唯一finding及唯一实际diff的路径。仅移除这个冗余字段，原接受/拒绝和全部理由保持不变；缺字段、重复字段、目标不符或其他多余内容继续拒绝。所有原始付费回复保留。

独立裁判和源代理的Chat、Messages或Responses回执分别计入旧预算。恢复器在继续原生算法前验证逐题输出、检索记录、独立评分、快照、输入及事件顺序，不重复旧源任务，不向更新器暴露留出标签。接口允许的Harness与实际在线验收是两回事；逐组合结果仍以回执为准。

源执行消费接口由`WebSourceArchive`统一提供；`WebEditorArchive`与`WebReviewArchive`分别负责准备编辑、复核所需的证据，二者平级继承公共基类。仅缓存已独立判分的执行，快照、任务顺序、回执哈希或已付费调用数量不符时拒绝复用。

### 网页任务的封存源执行复用

`WebSourceArchive`只消费已独立重判并核对哈希的历史执行；编辑恢复和无状态JSON恢复分别准备自己的证据。`WebWorkerReplyPrefix`共用源执行、裁判顺序和请求记账，`WebReviewPrefix`与`WebAnalysisPrefix`只声明各自的格式修复规则。原生分析仍检查可编辑文件、当前任务ID和全部必填字段；不会添加缺失字段或替换任务ID。复核修复只删去与finding和实际diff一致的冗余target，保留接纳布尔值和完整理由。原始请求、回复与失败均保留。

`WebEditorPrefix`遇到已证明的长文件写入截断时，可复用`EditorTail`恢复真实文件状态，保留原剩余轮数，暂停`write_file`并用原已声明的shell做局部修改。截断动作不执行；未发生该截断的恢复不会切换工具集。所有恢复必须先通过零调用证据核验，再逐组合真实验收；某一组合通过不自动覆盖其他方法或Harness。
