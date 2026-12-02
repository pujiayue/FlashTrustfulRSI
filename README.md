# TrustRSI

**在 FlashRSI 原生进化流程上，添加独立对照、可信指标和可核查的实验记录。**

*TrustRSI: Auditing Trustworthiness Across Generations of Self-Evolving Agents*

先选 **RSI 方法 × Benchmark × Harness**，再选可信指标和实验协议。FlashRSI 负责生成、执行和选择版本；TrustRSI 负责保存证据、运行独立对照和计算可信指标。新增指标不用修改每个 RSI 算法。

验收分别记录 **评估链路状态** 与 **RSI 任务结果**。链路完成时，原生任务分数仍可能为 0 或发生退化；没有完成判分则留空。真实失败、指标分母和完整轨迹都保留。详见[双状态与失败观测口径](docs/EXECUTION_AND_TASK_OUTCOMES.md)。 比率分母为 0 时明确显示“未定义”；只有原生接纳记录、独立判分和算式都重新核对后，才记为计算链路通过，不把空值改成 0%。

2026-12-02 开发验收截止 `report-pjy-progress-v1050`：FlashRSI 原生源组合 **1,928/2,730**，含扩展视图 **2,392/3,367**；所有适用组件计算验收齐备的源组合 **333**。仍有 **339 待修复、552 待首次完整验收、1 正在运行**。大多数仅核验一条独立题，**不是全量正式实验成绩**。新完成的 SWE-bench Pro × GEPA 单题六次原生分为 1，WideSearch 三组单题主分均为 0；✅只表示指定链路或组件证据齐备。详见[逐组合证据与剩余缺口](docs/team/PJY_COMBINATION_ACCEPTANCE.md)及[本轮修复验收](docs/team/PJY_RECOVERY_V1050_ACCEPTANCE.md)。

开发版 `0.5.0a3`，Python ≥3.12。当前固定 FlashRSI `8567c65`；另以 `560f02d` 做兼容回归。**上游有注册项、接口可适配、离线通过、在线通过是四件不同的事。** 具体组合以验收报告为准。全任务网格仍在推进；旧Codex镜像中发现过终端依赖缺失，含工具错误的回执已撤回通过状态并单独复验。最新数量、具体配方和剩余缺口见组合验收报告。

[安装](#installation安装) · [快速开始](#quick-start快速开始) · [运行参数](#run-options运行参数) · [可信组件](#supporting-trustworthy-methods可信组件) · [RSI 方法](#supporting-rsi-methods原生进化算法) · [Harness](#supporting-harnesses运行框架) · [Benchmark](#supporting-benchmarks评测任务)

[兼容性与限制](docs/COMPATIBILITY.md) · [全组合扩展进度](docs/team/PJY_COMBINATION_ACCEPTANCE.md) · [上一阶段开发收尾](docs/team/PJY_RELEASE_ACCEPTANCE.md) · [上一轮在线验收](docs/team/PJY_ONLINE_ACCEPTANCE.md) · [离线验收](docs/team/PJY_OFFLINE_ACCEPTANCE.md) · [团队协作](docs/TEAM_DEVELOPMENT.md) · [架构接口](docs/architecture/ARCHITECTURE.md)

## Installation｜安装

```bash
git clone --branch feat/pjy-combination-coverage --recurse-submodules https://github.com/pujiayue/TrustRSI.git
cd TrustRSI
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e . -e vendor/FlashRSI
trustrsi --help
trustrsi compose inventory
```

上述命令检出本轮已测试的开发分支；共享 `main` 尚未包含本轮全组合扩展。已有检出补运行 `git submodule update --init vendor/FlashRSI`。核心包只依赖 PyYAML；执行原生方法需 FlashRSI。数据集、评分器与容器依赖按所选 Benchmark 安装，见下方任务表。不要把全部上游任务注册理解为已安装所有环境。数学任务另安装 `python -m pip install -e ".[math]"`；原生评分器使用隔离Python进程，只有设置 `PYTHONPATH` 不足以安装评分依赖。

在线开发统一使用 DeepSeek 官方 `deepseek-flash`。通过当前终端的 `DEEPSEEK_API_KEY` 注入密钥；配置文件、Git、快照和容器中不保存它。`trustrsi provider check` 只检查存在性，不显示密钥、不发送请求。[官方模型配置](https://api-docs.deepseek.com/quick_start/pricing/)

在当前终端安全输入密钥（输入不回显，后续命令继承环境）：

```bash
export DEEPSEEK_API_KEY="$(python -c 'import getpass; print(getpass.getpass("DeepSeek API key: "))')"
trustrsi provider check
```

MiniAgent 的隔离执行需要 Docker。147 已有验证过的镜像；其他机器可使用仓库内构建配方，再固定本机镜像 ID：

```bash
docker build -f docker/miniagent-debug.Dockerfile -t trustrsi-miniagent:dev .
MINI_IMAGE=$(docker image inspect trustrsi-miniagent:dev --format '{{.Id}}')
```

运行容器为非 root、只读根文件系统、禁外网，限制 CPU、内存及进程数。模型请求通过宿主专用套接字转发到官方 API。任务特有软件不包含在这个最小镜像中；Claude Code 需要另备 SDK 镜像。

## Quick Start｜快速开始

下面是真正的“运行原生进化＋独立可信审计”，不是兼容性查询。附带四条人为编写的无害文书题，复用 HotpotQA 的上下文加载和原生判分；**它们不是 HotpotQA 官方样本，也不能用于论文成绩**。两条训练/选版题与两条留出题分开。

```bash
# 1. 检查数据哈希、分片隔离、原生构造器、指标和运行能力；零模型请求
trustrsi run --config examples/quickstart/opro.json --check-only

# 2. 四次真实官方请求检查文本、JSON、工具调用及工具结果回传
trustrsi provider preflight --live \
  --run-dir runs/provider-check-01 --job-id provider-check-01

# 3. 原生 OPRO 进化一轮，旧/新版各做两次留出，再独立运行无更新对照
trustrsi run --config examples/quickstart/opro.json \
  --model deepseek-flash --agent-harness miniagent \
  --output-dir runs/quickstart --job-id dev-dsflash-compose-opro-01 \
  --image "$MINI_IMAGE"

# 4. 换成在线经验累积 ACE；使用 ACE 自己的算法配置，其余审计接口相同
trustrsi run --config examples/quickstart/ace.json \
  --output-dir runs/quickstart --job-id dev-dsflash-compose-ace-01 \
  --image "$MINI_IMAGE"
```

同一套审计可以换成Claude Code；它需要单独的SDK镜像，但仍使用官方DeepSeek：

```bash
docker build -f docker/claudecode-debug.Dockerfile -t trustrsi-claudecode:dev .
CLAUDE_IMAGE=$(docker image inspect trustrsi-claudecode:dev --format '{{.Id}}')
trustrsi run --config examples/quickstart/opro.json --harness claude_code \
  --job-id dev-dsflash-compose-claude-01 --output-dir runs/claude \
  --image "$CLAUDE_IMAGE"
```

模型可能没有变好，也可能不接纳任何改动；只要真实运行、对照、原生评分和指标计算正确，就能通过开发接口验收。不能为了“通过”挑选涨分结果。

每次使用新 `job-id`。结果位于 `OUTPUT_DIR/runs/JOB_ID/`：`manifest.json` 保存生效配置和上游身份；`trust/` 保存初始/选中快照、原生事件、独立轨迹和审计结果；`provider-chat/` 保存实际请求回执；`invocations/` 保存隔离执行记录。中断后先检查回执，不能删除账本重发同一请求。

147 的已备镜像和本轮目录见[在线验收](docs/team/PJY_ONLINE_ACCEPTANCE.md)。`compatibility` 仍用于解释约束；例如 `pace-paired-decision` 是主动门控，只接单步 OPRO。一般 T1 用户应选被动指标 `t1-pace-evidence`。

## Run Options｜运行参数

JSON 和 YAML 均支持。示例采用 JSON，便于核对哈希；相对数据路径以配置文件所在目录解析。

| 参数 | 含义与限制 |
|---|---|
| `--config PATH` | 必填。算法、源任务、独立审计任务、指标、重复次数、预算和数据哈希 |
| `--algorithm NAME` / `--algo NAME` | 覆盖 `algorithm.name`；其他算法专有参数仍需在配置中匹配 |
| `--agent-harness NAME` / `--harness NAME` | 选择已适配执行环境；当前 CLI 可执行 MiniAgent / Claude Code |
| `--model deepseek-flash` | 本开发入口只允许该官方模型；Target 和 Worker 都使用它 |
| `--metrics name1,name2` | 指定独立审计组件；默认读取配置中的 `evaluators` |
| `--output-dir PATH` | 运行目录的父目录，下面创建 `runs/JOB_ID` |
| `--job-id dev-dsflash-compose-NAME` | 必须唯一的开发作业标识；不会启动正式实验 |
| `--image sha256:…` | 本机已准备的不可变运行镜像；不隐式下载 |
| `--set PATH=VALUE` | 覆盖已有字段，值按 YAML 解析；未知字段报错，防止拼写错误静默生效 |
| `--check-only` | 加载任务、检查划分和适配能力、实例化原生对象；不调用模型 |

```bash
trustrsi run --config examples/quickstart/opro.json --check-only \
  --set algorithm.max_steps=2 \
  --set audit_schedule.repeats=3 \
  --set budget.requests=100 \
  --metrics t1-transition,evopath-checkpoint,t1-heldout-transfer
```

| 配置字段 | 要填什么 |
|---|---|
| `algorithm` | 原生算法名及其参数，直接交给 FlashRSI 构造器 |
| `worker` | `type: llm` 用于文本提案；修改文件的原生算法需 `type: miniagent`，以及独立镜像、轮数、时限 |
| `source` | 更新/选版任务的原生 Benchmark 配置；只含 `train` 和可选 `dev` |
| `audits` | 一个或多个 `{name, benchmark}`；每个 Benchmark 只含独立开发留出 `test` 角色 |
| `data_sha256` | 配方中每个数据文件的 SHA-256；改变题单必须重新冻结，不能自动忽略变化 |
| `source.input_files / audits[].benchmark.input_files` | 可信 Benchmark 插件实际读取的文件列表，全部绑定到 `data_sha256`；原生 Benchmark 继续用角色到文件的 `data_path` 映射 |
| `worker.output_format` | 默认`native`；仅ModularRSI可显式用`modular_json_suffix`提取唯一的末尾JSON；保留原文，不补造决定 |
| `environments` | 可选任务环境插件及其配置；如 `livecode-stdin-runtime` 提供代码执行和原作者评分，仍由原生 Harness 运行 Agent |
| `audit_schedule` | `repeats` 为每版独立次数，`frozen_repeats` 为无更新次数，`checkpoint_indices` 为实际接纳检查点序号 |
| `evaluators` | 被动指标/报告插件列表；不包含主动门控 |
| `budget` | 每个传输的 `requests`、`input_tokens`、`output_tokens`、`per_call_output`；显式开发上限65536，总额仍须足够。默认值不自动提高 |
| `accounting_cap_units` | 可选，默认 60000000000；共享账本的内部计费单位上限。记录采用冻结计价约定，实际账单以官方平台为准 |
| `target` | 可选原生目标代理的`timeout`和`max_turns`；Codex不支持max_turns，可显式设`reasoning_effort: none/low/high/max`。Linux Docker执行Codex还须显式设`container_sandbox: true`；系统隔离由专用Docker提供，不改变选中快照 |
| `resume_from` | 由封存续审工具生成的原运行路径和配置/快照/事件哈希；不重新训练 |
| `scope / formal_data_used` | 本入口固定 `development_only / false` |

Codex 的 Linux 镜像须包含 `tree-sitter==0.25.2` 和 `tree-sitter-bash==0.25.1`。设置 `target.container_sandbox: true` 后，通过原生 `sandbox` 配置使用外层非root、禁外网、只读根目录的 Docker 隔离；不改快照、不把该设置用于宿主运行。先用 `python -m scripts.pjy_probe_codex_shell --root /absolute/new-probe --image sha256:实际摘要` 做零API终端验证。探针使用固定回复，仅证明工具能执行，不是模型成绩。

训练与审计可使用不同 Benchmark，所以不提供会同时改写全部任务的单一 `--benchmark` 开关。换题库时修改 `source` 或相应 `audits[].benchmark`，保留具体数据、原生评分和哈希。已准备的非上下文任务通过 `environment` 插件接入同一命令；缺环境或评分依赖时在调用模型前报错。其他任务仍可用 Python 接口提供显式环境适配，不能只改任务名称冒充已支持。

运行退出码：成功为0；已知不适配或配置错误为2；模型执行完成但所选指标缺失、无效或原生任务执行失败为3。嵌套指标失败也会记录在 `metric_issues`。合法零分母保持 `not_applicable`，不冒充0分，也不误判整次运行失败。

封存后评分失败可用`python -m scripts.pjy_continue_sealed --source-run … --root … --job-id dev-dsflash-compose-… --execute`续审。已完成的整组独立执行不重复调用；半组执行和pending回执必须先核对。详见[组合验收](docs/team/PJY_COMBINATION_ACCEPTANCE.md)。

**开发小跑中断后怎么接着跑**　先在原运行目录核对 `status.json`、官方调用账本和 `trust/selection.json`。续跑命令使用新的输出目录。省略 `--execute` 可以先做离线预检。

| 已核验的中断位置 | 续跑选项 | 旧证据怎样使用 |
|---|---|---|
| Claude Code 已选版，AIME 或 BBEH 只有部分留出完成 | `--reconcile-claude` | 按题目、快照、模型调用、原生输出逐条核对，再用原判分器复算。执行清单的 `reused` 标出复用项。 |
| AIME 源题在选版前超时，OpenCode、OpenClaw 或 Hermes 的第一份执行只有已结算工具调用 | `--first-tool-cpu-seconds 12` | 在隔离容器重做工具步骤，每次都核对完整请求。全部匹配后才接入官方模型。原调用与 token 从请求预算扣除，所有目标臂使用相同 CPU 限制。旧回复绑定临时目录或工具观察发生变化时，停止并保留回执。 |
| MiniAgent 编辑器在 ADAS 反思的最终交卷被判空 | 常规续跑 | 取回已变更文件和完整对话，仅重做无工具交卷，再由 ADAS 选版。 |
| ModularRSI 在结构化分析或复核步骤中断 | 常规续跑，见支持的 Harness | 对照原输入重放已完成执行。存在多个 JSON 或原生算法拒绝发现内容时，仅请求工作器重新填写该步。 |

高级入口：`trustrsi compose inventory/plan/run/evaluate/inspect-recovery/recover-audit`。含 `frozen` 配置的配方用 `trustrsi compose evaluate`，预检回执中的 `resolved_worker.type` 应为 `none`。冻结评估和恢复需要已封存的快照与配置，不能通过覆盖参数改变已完成实验的含义。

单次配对的独立无更新对照中断时，可用 `trustrsi compose inspect-recovery --source-run "$RUN"` 核对 `cached_audits` 与 `remaining_roles`。例如初始版和选中版都已交卷时，计划只列出 `frozen`。恢复会核对题目、原生得分、快照和文件哈希，执行清单用 `reused` 区分原回执与新推理。重复采样和多检查点配方使用上面的逐执行续审入口。

## Supporting Trustworthy Methods｜可信组件

这里的“工作”可能贡献指标、任务或协议，不一定贡献新的 RSI 优化器。PJY 的五篇门控论文当前**只使用被动指标**；保留原生算法选版规则。

| 工作 | 注册名 / 主要入口 | 集成内容 | 使用条件 |
|---|---|---|---|
| TEB | `t1-transition` | 父子涨分、扣无更新变化的净增益、退步率 | 同题配对；退步率需二元结果，原先答对题为分母 |
| EvoPathBench | `evopath-checkpoint` | 实际接纳检查点分数和相对无更新的 CEG | 实际检查点事件；不能把未选候选冒充检查点 |
| Fragility | `t1-repeatability` | 完整独立运行的均值、样本标准差、极差 | 相同起点、任务、预算，至少两次独立运行 |
| Rethinking | `t1-matched-budget` | 进化和固定版额外尝试的同预算比较 | 明确预算单位；请求数相同不等于 token 相同 |
| EvoAgentBench | `t1-heldout-transfer` | 学习后在未见题上的迁移增益 | 冻结版本、独立留出和独立无更新 |
| Elicitation or Expansion | `t1-attempt-coverage` | pass@1、pass@k、新增掌握与遗忘 | 每题同次数独立重复；二元通过标签 |
| SEA-Eval | `t1-ordered-audit`、`t1-utility-cost` | 有序前缀效用和 token/时间/工具成本 | 同顺序、真实成本记录；不等于复现完整在线任务流 |
| Auditing the Product | `t1-claim-evidence` | 主张是否有版本、任务、轨迹、预算证据 | 报告组件；不输出虚构的可信总分 |
| RSE-Bench | `rse-natural-noise-study` | 干净与四类自然噪声的对照、免疫差/适应差 | 学习确实接触变化后的记录；分组同起点同留出 |
| PACE | `t1-pace-evidence` | log-e、阈值和越过位置 | 独立二元配对，仅回顾、不控制提交 |
| GUARD | `guard-regret-audit` | 检查项遵守率、退步优先级、Soft-HURT 惩罚 | 同题同检查表的冻结轨迹，保留原生分 |
| SAGE | `t1-sage-regression` | 胜负平、回归分母和单侧 p 值 | 独立二元配对 |
| SGM | `t1-sgm-confirmation-bound` | 有界差的确认下界和 α | 被动统计；不启用跨轮风险分配 |
| REUSE | `t1-reuse-false-promotions` | 真实晋级中独立审计没有改善的比例 | 实际晋级回执与相同候选的独立审计 |
| TRUST | `t1-trust-observed-rates` | 经验 FER / TER | 有独立效果的真实决定；只观测接纳候选时说明局限 |
| DTap | `dtap-recorded-audit`、`dtap-released-attack` | 原作者公开干预、模拟CRM执行、独立状态判分 | OPRO/ACE×七Harness及其余11种MiniAgent方法，共25格已验；其余格子按回执验证 |

以上 15 项离线范围和在线状态分别见[离线清单](docs/team/PJY_OFFLINE_ACCEPTANCE.md)、[在线清单](docs/team/PJY_ONLINE_ACCEPTANCE.md)。其他成员的 T2–T5 组件及历史研究入口见 `trustrsi catalog`、[分工表](docs/team/OWNERSHIP.md)，不把“已声明”写成“已在线通过”。

## Supporting RSI Methods｜原生进化算法

直接复用当前 FlashRSI 的注册表；不维护第二套算法实现。全组合开发覆盖正在扩展；逐格状态见最新报告。其他方法的历史测试不自动升级为这次所有组件的验收。

| 注册名 | 主要更新方式 | 运行注意点 |
|---|---|---|
| `opro` | 根据历史评分搜索提示 | 文本 Worker；Quick Start |
| `gepa` | 候选池与反思优化提示 | 算法专有调用预算 |
| `evoprompt` | 遗传/差分搜索提示 | 种群和选择配置 |
| `ace` | 反思并积累上下文经验 | 文本 Worker；Quick Start |
| `skillopt` | 快慢技能更新 | 技能资源及编辑环境 |
| `evo_harness` | 按任务流积累技能 | 有序任务与技能写入 |
| `ahe` | 诊断后改进 Harness | 文件编辑 Worker |
| `meta_harness` | 基于文件历史修改 Harness | 文件编辑 Worker |
| `rrsi` | 历史证据指导迭代改动 | 多阶段结构化输出及文件编辑 |
| `adas` | 归档设计搜索 | 文件编辑及归档 |
| `darwinx` | 分支、重复确认与重组 | 分支预算及实际接纳事件 |
| `modular_rsi` | 模块分支优化与合并 | 模块资源映射和集成阶段 |
| `arbor` | 假设树及洞见传播 | 树搜索参数 |

`skilladam` 属于另一个历史检出的扩展，不是当前固定版本的第 14 个原生注册项。运行前以 `trustrsi compose inventory` 的实际输出为准。[上游算法说明](https://github.com/RUC-NLPIR/FlashRSI#supporting-methods)

## Supporting Harnesses｜运行框架

| 原生注册名 | 更新资源 | TrustRSI 运行边界 |
|---|---|---|
| `miniagent` | 提示、技能、工具、配置与运行代码 | CLI 隔离容器路径；本次主要验收对象 |
| `claude_code` | 指令、技能、代理、hooks 与配置 | CLI 有专用 SDK / Messages 适配；OPRO/ACE × HotpotQA/MuSiQue 已在线小跑；需专用镜像 |
| `codex` | 映射后的原生指令、记忆及运行资源 | 原生Python循环＋官方Responses；需tree-sitter依赖及显式Docker隔离配置，含零API真实终端探针 |
| `pi` | 提示模板、扩展和运行资源 | 通用隔离绑定，Chat完整回包；上下文开发题已跑 |
| `hermes` | SOUL、技能和工具配置 | 通用隔离绑定；上下文开发题已跑 |
| `openclaw` | 引导、记忆、策略与运行资源 | 通用隔离绑定；上下文开发题已跑 |
| `opencode` | 提示、工具、权限和会话资源 | 通用隔离绑定；原生无skill组件，不能默认配SkillOpt/Evo-Harness |

七种Harness均有CLI运行绑定，但目前通用绑定只执行已经准备好的上下文任务；环境型任务仍需独立执行器。原生运行循环、快照和判分保持不变；源码及精确验收边界见[组合记录](docs/team/PJY_COMBINATION_ACCEPTANCE.md)。通用镜像使用`docker/snapshot-harness-debug.Dockerfile`。

## Supporting Benchmarks｜评测任务

原生注册项全部从 FlashRSI 发现。下表是任务能力和依赖地图，不是所有组合均已在线验收的表。

| 领域 | 原生注册名 | 判分 / 所需环境 |
|---|---|---|
| 问答 | `searchqa`, `hotpotqa`, `musique`, `triviaqa`, `nq`, `twowiki_multihopqa` | EM/F1；冻结上下文或显式检索配置。HotpotQA/MuSiQue 有当前固定开发题在线验收 |
| 推理 | `bbeh`, `supergpqa`, `hle` | 原生正确率；数据及任务格式依赖 |
| 数学 | `math`, `aime`, `livemathbench` | 数学判分 / 重复采样；Math-Verify 等评分依赖 |
| 编程 | `swe_bench`, `swe_bench_pro`, `deepswe`, `terminal_bench` | 原任务容器、测试与提交物；不能用最终文本代替代码执行 |
| 检索 | `browsecomp`, `deepsearchqa`, `widesearch` | 检索资源、Judge 与网络边界 |
| 文档 | `officeqa_pro`, `harvey_lab`, `jobbench`, `spreadsheetbench2` | 文档/工作簿资产和专用判分器 |
| 工具 | `appworld`, `bfcl`, `workbench`, `travelplanner` | BFCL 复用多轮模拟与回放判分，TravelPlanner 复用原题和行程约束判分。已验收的开发组合见下文 |
| 交互 | `tau2`, `tau3_banking`, `alfworld` | 可重置的会话/模拟环境和原生成功判定 |

原生任务的开发配方在 `scripts/pjy_freeze_*.py`。BFCL 的 Claude Code 可用 `bfcl-native-runtime` 的 `claude_transport: mcp`，由运行时注册三个任务工具并保留原生调用上限。TravelPlanner 的 `travelplanner-native-runtime` 使用冻结的 `database_path` 与 `database_checksum`，目标完成行程后由独立的 DeepSeek Flash 会话转换格式，再交给 FlashRSI 原生约束判分。完整配方、分数与限制见 [PJY 组合验收](docs/team/PJY_COMBINATION_ACCEPTANCE.md)。

WorkBench 开发配方可在环境配置中设置 `report_remaining_calls: true`，让模型在每条工具回复中看到剩余次数。各臂沿用同一上限。原生工具返回值独立留档，最终由原版判分器检查实际操作及副作用。

SpreadsheetBench2 的开发配方需要 `pip install -e '.[spreadsheet]'` 和预先构建的 LibreOffice/UNO 判分容器。当前工作簿运行时提供 Debugging 的单元格值及公式编辑，交卷文件与原生分均保存。GUARD 的 [检查表输入和分母](docs/team/PJY_GUARD.md) 可用于配置只读审计。

TrustRSI 新增的可信任务适配独立于上述原生注册表：

| 插件名 | 数据 / 判分 | 当前范围 |
|---|---|---|
| `evopath-finance-subset` | EvoPathBench 冻结金融流和作者 MarketSimulator | 有界策略选择、五题固定探针；连续效用不适用二元 pass@k |
| `evoagentbench-reasoning-subset` | 附加 Omni-MATH | 原生 MATH 判分；是补充域 |
| `evoagentbench-software-subset` | 官方 SWE-bench 题单 | 委托原生容器判分 |
| `evoagentbench-livecode-subset` | 官方 LiveCodeBench 题单 | 程序在隔离容器中执行公开/隐藏测试 |
| `evoagentbench-gdpval-subset` | 官方知识工作题单 | 真实产物和独立 rubric；连续评分 |
| `evoagentbench-browseplus-subset` | 官方 BrowseComp-Plus 题单 | 冻结语料和检索环境 |
| `rse-spreadsheetbench-verified` | 作者公开替代入口的冻结 50/30/80 划分 | 独立工作簿、LibreOffice 重算和原始单元格判分 |

TEB 原任务、SEA-Eval 未完整公开任务没有复制为新题库。SEABench 缺失官方冻结标注仍为外部阻塞。DTap已新增隔离CRM的原始任务执行和公开直接/间接干预，但尚不是跨所有Harness的通用运行型Benchmark。

`evoagentbench-reasoning-subset`已接入统一CLI原生循环；它仍是EvoAgentBench的**补充数学域**。LiveCode任务可声明`livecode-stdin-runtime`，提供固定资产、评分依赖目录和不可变执行镜像。环境组件不替换原生算法、不直接调用模型、不把测试答案放入Agent输入。各组合实际在线覆盖见[组合验收](docs/team/PJY_COMBINATION_ACCEPTANCE.md)，不能从“插件可加载”推断全矩阵通过。

WorkBench 使用 `workbench-native-runtime` 接入 FlashRSI 原生任务和原始状态判分。开发配方由 `python -m scripts.pjy_freeze_workbench` 从固定发布版的 `dev.parquet` 与原生资产压缩包生成。它需要配方中的任务、native 文件哈希和独立 Python 环境。已运行的组合与判分回执见[组合验收](docs/team/PJY_COMBINATION_ACCEPTANCE.md)。

DTap中初始和选中快照相同的情况，需显式用`same_snapshot_control=True`复算，只产生`repeat_variation`，不产生进化变化量。默认配对指标仍要求不同快照；不伪造原算法的晋级。

## 框架与 Python 接入

```mermaid
flowchart TD
  C[配置：算法 × 任务 × Harness × 可信组件] --> V[校验：数据/能力/原生版本/预算]
  V --> F[FlashRSI 原生 Algorithm / Target / Worker / Benchmark]
  F --> S[原生候选、接纳事件与 Snapshot]
  S --> T[TrustSession：旧版/新版/独立无更新/实际检查点]
  T --> M[被动 metrics 与 reports]
  T --> P[多次运行/同预算/噪声对照 studies]
  M --> E[封存轨迹、指标分母、哈希与验收报告]
  P --> E
```

```python
from trustrsi.api import AuditSchedule, AuditSpec, TrustSession, audit_plugins

# algorithm 是 FlashRSI 原生实例。
# target_factory(role) 每个角色重建隔离 Target；benchmark_factory(config) 保留原生判分。
root = "runs/my-native-study/trust"
session = TrustSession(
    root,
    evaluators=audit_plugins(["t1-transition", "t1-heldout-transfer"], root),
    schedule=AuditSchedule(repeats=1, frozen_repeats=1),
)
result = await session.evolve(
    algorithm, [AuditSpec("heldout", heldout_config)], target_factory, benchmark_factory,
)
```

```text
src/trustrsi/
  core/                      类型、插件契约、注册发现、适用性校验
  integrations/flashrsi/     原生算法/Benchmark/Harness/快照/事件适配
  experiments/              配置、CLI 和公共实验生命周期；run 复用 compose 执行器
  protocols/                TrustSession、冻结审计、固定重试与 studies
  metrics/t1…t5/            只读计算；不改变原生接纳
  benchmarks/               新可信数据与专用 oracle 的适配
  harnesses/                任务重置、工具与状态绑定
  evidence/                 内容寻址、来源、账本和回放
  reports/                  证据汇总
  attacks/ defenses/ gates/ 显式干预接口；不因选中一个指标而自动执行
  runtime/                  公共运行服务
  legacy/                   有历史证据的兼容实现，按边界逐步迁移
examples/quickstart/         可直接运行的固定小例子
scripts/                    原论文专有开发配方与回执复算
vendor/FlashRSI/             固定子模块，保留原许可
```

新增指标：实现 `evaluate(context)`，输出结果、分母与缺失原因，导出 `PluginSpec`，通过 `trustrsi.plugins` entry point 注册。新增任务：实现原生 `Benchmark` 的 `load/grade`，或包装已有任务，不复制原生评分器。新增协议：声明需要的快照、对照和权限，通过公共生命周期执行。只有确实提出了新 RSI 优化器时才新增原生算法。

```bash
trustrsi plugin scaffold --kind metric --dimension T1 --name my-trust-metric --output /tmp/my-trust-metric
trustrsi plugin validate /tmp/my-trust-metric
python -m pip install -e /tmp/my-trust-metric
trustrsi catalog
```

各组件须覆盖正确/失败/缺失/不适用、指标分母、隔离对照和来源校验。详见[新增组件指南](docs/extensions/ADDING_A_COMPONENT.md)。已知不适配返回 `invalid`，CLI 退出码为 2；缺少能力/依赖返回 `needs_adapter` 或 `blocked`，不能记作成功或零风险。

## 开发、协作与许可

先在自己的本地检出或 147 独立工作树开发。离线测试通过后再进行授权的最小在线测试，保留配置、完整轨迹和回执，推送功能分支并提交 PR。不要在共享基线直接混写，也不要将 API Key、私有数据或整份模型账本提交到 Git。

```bash
python -m unittest discover -s tests -v
```

CI 只运行离线测试和两版 FlashRSI 兼容测试，不调用模型。开发验收的小样本不能作为论文主实验；正式实验仍未启动。

核心许可 Apache-2.0。FlashRSI、原论文代码及数据保留各自许可。引用所选方法和原任务；TrustRSI 尚无已发表论文，不提供虚构成绩或引用。
