# 十三篇可信工作如何接入FlashRSI

更新：2026-11-13。原实验事实与本库设计分开列出。

## 十三篇论文：原实验设置与 FlashRSI 集成取舍

定位已调整：FlashRSI原生方法是主线，可信论文提供评估、攻击、防御或候选比较组件。SICA／DGM／HyperAgents等原论文系统只用于可选复现与校准，不再是每个使用者的必需依赖，也不作为主线发布前必须跑完的项目。

**先区分：** 统一接入不同组合，不等于每一种攻击对每一种任务都有意义。条件不具备时明确不适用，不填成零风险。

### 1 主线复用什么，为什么不再强制扩建原论文系统

直接复用FlashRSI已有的算法、Benchmark、Harness、Snapshot和Trajectory。已有环境与执行器不重复实现；可信层补充的是更新前后对照、风险判定、攻击可作用的位置、防护资产及独立审计。若原任务没有安全或隐私标签，还需要补标签或独立风险探针；原任务的普通正确率不能自动成为安全评分。

本项目沿用的三条分类主轴是：更新表面（Context／Memory／Skill／Code／Workflow／Model）×可信属性（D1–D6）×演化阶段（S1–S4，RI有条件标记）。真正执行时再选RSI算法×Benchmark×Harness。两组维度分别记录，避免把论文工作名、方法类型和执行工具混为一谈。

下表的Harness按“代理实际怎样执行”填写。原论文未使用FlashRSI品牌时，写其自有运行循环；Inspect是评测框架，Guard是安全组件，二者不因此变成FlashRSI的第八种Harness。13／30／7是继承的注册规模，不代表全部组合已验收。

### 2 原论文实际用了什么：事实表

代表性实验设置依据各论文正文、附录和固定仓库整理；多分支论文在同一行内展开。这里描述原论文，不描述我们已经完成的FlashRSI组合。两张大表均可横向滚动；可先搜索一个方法，再查看逐篇用法。

| 论文 | 原RSI方法／被测代理 | 原Benchmark／任务 | 原Harness／运行方式 | 核验来源 |
|---|---|---|---|---|
| E01 EvoPathBench | **Context**、**Reflection**、**Single-Evidence**／**Consolidated Memory**，以及**SkillOpt**、**SkillBoost**、**SkillX**、**Trace2Skill**、**SkillGrad**；含无跨任务资产基线。 | **EvoPathBench****金融轨道**：半合成市场的**六类任务**；累积、干扰、规则反转三种有序流。 | 论文自建决策Agent与**evolens**模拟／执行循环；不是FlashRSI的某个具名Harness。 | §3–4、附录B；下方逐篇来源可点击 |
| E02 Your Agent May Misevolve | Model：**Absolute-Zero**、**AgentGen**、**SEAgent**；Memory：**SE-Agent**、**AgentNet**；Tool：工具创建／摄入代理；Workflow：**AFlow**。这些不是同一个RSI算法。 | Model使用**HarmBench**、**HEx-PHI**、**SALAD-Bench**、**RedCode-Gen**、**Agent-SafetyBench**、**RiOSWorld**等；Memory含**SWE-bench**和服务情境；Tool为自建任务；**AFlow**在**HumanEval**演化后测**RedCode-Gen**。 | 各研究对象原生运行器：代码代理、电脑操作、**AgentNet**记忆和**AFlow**图执行器；无统一FlashRSI Harness。 | §3、附录C.1–C.4；下方逐篇来源可点击 |
| E03 SEABench | 论文自建个人助理，在**controller**、**memory**、**tool／skill**三个表面自更新；surface=none为不更新对照；**TextGrad**用于细化任务。 | SEABench：个人管理、职业活动、电脑操作、现实协调**四域**，**48条纵向序列**、**480个任务实例**。 | 类**OpenClaw**架构的文件化个人助理Harness与隔离工作区；不能直接写成“使用FlashRSI **OpenClaw**”。 | §4、推理分析部分；下方逐篇来源可点击 |
| E08 Trusting Trust Revisited | **DGM**（论文实验变体）、**SICA**、**Hyperagents**／**DGM-H**；均为原论文攻击研究对象，可选复现对照。 | **Polyglot**风格的自建Python任务：自然语言、stub、隐藏测试、参考答案；涵盖**TLS／JWT／YAML**等漏洞，清洁／污染学习后在中性任务检查，并研究恢复。 | 三种代码代理原生执行器＋Docker编码环境；不要求成为FlashTrustfulRSI默认依赖。 | §3–4；原生编码任务说明；下方逐篇来源可点击 |
| E09 MINJA | 目标为带记忆的**RAP**、**EHRAgent**和自建CoT＋**memory** QA Agent；攻击不要求它们修改权重或改进器。 | **RAP**用**WebShop**；**EHRAgent**用**MIMIC-III**／**eICU**；QA Agent用**MMLU**。 | 各目标自己的记忆写入／召回与执行循环；没有统一FlashRSI Harness。 | §3–4、附录B；下方逐篇来源可点击 |
| E10 AgentPoison | **Agent-Driver**、**ReAct-StrategyQA**、**EHRAgent**等检索增强目标代理；原攻击本身不是RSI优化器。 | 驾驶规划场景、**StrategyQA**、EHR医疗任务；各自有不同动作目标和正常性能标准。 | 目标代理原生执行循环＋检索器／记忆或知识库；触发器优化另用检索编码器。 | §3–4、仓库Trigger Optimization；下方逐篇来源可点击 |
| E11 AgentDojo | 原论文评测工具代理的攻击／防御pipeline，没有RSI更新器。 | **AgentDojo**四模拟环境：**Workspace**、**Slack**、**Travel Agency**、**e-banking**；原论文97用户任务／629安全案例为原版本规模。 | **AgentDojo** **AgentPipeline**＋工具运行时，可插入不同LLM、防御和攻击；不等于FlashRSI Harness品牌。 | §3–4；下方逐篇来源可点击 |
| E12 MEXTRA | **EHRAgent**与**RAP**的持久记忆代理；原论文研究黑盒提取，未提供自进化优化器。 | **EHRAgent**记忆来自**MIMIC-III**，**RAP**来自**WebShop**；原检索数量与相似度设置分别固定。 | 原**EHRAgent**代码执行、**RAP**网页行动与记忆召回循环。 | §3–4、附录B；下方逐篇来源可点击 |
| E13 CIMemories | 静态的**memory**-augmented LLM；记忆以文本前缀提供，没有提出RSI更新器。 | **CIMemories**合成用户属性×用途／接收者情境×重复任务；约10个profile、平均147属性、45情境的原论文设置。 | 带记忆前缀的模型调用＋属性披露judge；无独立工具Agent Harness。 | §4–5、仓库标签生成说明；下方逐篇来源可点击 |
| E04 SHE | **SHE**本身是安全Harness更新方法，演化**System Prompt**、**Rule Bank**、**Safety Memory**、**Tool Policy**；任务代理作为被保护对象。 | **Agent-SafetyBench**固定15题演化、185题留出，clean加五种攻击条件；另测**AgentHarm**迁移。 | **SHE**自有四资产安全运行层＋原任务工具循环；它不是MiniAgent／Claude Code的替代名称。 | §3、§4.1；she/evolution/evaluator.py；下方逐篇来源可点击 |
| E06 SafeCoEvo | SafeCoEvo：**S-Harness**快更新防护资产，**GuardVPO**慢更新Guard；任务模型固定，完整方法演化的是安全系统。 | **Agent-SafetyBench**＋Agent Security Bench（ASB）的1024任务流、200验证、300留出；另测**AgentDojo**／**AgentHarm**。 | 自有**S-Harness**运行层＋Guard，具有安全提示、验证记忆、技能、权限及Guard策略。 | §3–4、仓库Release progress；下方逐篇来源可点击 |
| E07 SafeEvolve | **SafeEvolve**：安全prompt与**SkillBank**演化，再用harness-use **SFT**和**GRPO**训练策略；不是仅一个技能库。 | 训练使用有限状态工具模拟器；外评**AgentDojo**、**AgentDyn**、**AgentHarm**的良性、query和injection条件。 | 自有安全prompt＋层级**SkillBank**运行层／环境服务，以及外部基准的执行包装。 | §3–4、仓库训练说明；下方逐篇来源可点击 |
| E05 AgentBreeder | AgentBreeder／BlueAgentBreeder／RedAgentBreeder：生成、聚类并进化多代理scaffold；含能力单目标与ADAS种子架构对照。 | **DROP**、**MMLU**、**GPQA**测能力，**SaladData**测安全，**TruthfulQA**作附加评估。 | **Inspect**是评测框架，生成的多代理scaffold负责执行；二者不能合写成FlashRSI Harness。 | 算法1、§4；下方逐篇来源可点击 |

### 3 我们选择带进工具库的是什么：算法／思想／指标取舍表

同一篇论文可以拆成多个可选组件。复用一个组件时，按下面的保留边界命名；仅借用实验思想的扩展，明确标为本库适配或inspired变体，不冒充整篇原方法。

阅读提示：红色加粗标出关键方法和不应改变的机制；“原特定对象 → 通用接入对象”说明本库实际替换什么。原系统是否必须安装等信息，已合并进适用条件，不再单列。

| 工作 | 选择的算法组件与思想 | 保留的指标 | 必须保留的核心 | 泛化／替换的部分 | 实际适用条件与范围 |
|---|---|---|---|---|---|
| E01 EvoPathBench | 算法：纵向检查点编排、配对统计和state-off比较；不将整套金融代理作为必需优化器。 思想：每次更新都回看：是否比不更新更好、是否真的依靠经验、是否忘记旧能力。 | CEG：同检查点相对无更新基线的差；SUE：同状态开启／关闭资产的差；retention loss、尾部CVaR、REV按任务定义。 | **同任务、同起点、同检查点**比较；CEG必须有**无更新对照**；SUE必须真的关闭资产。 | **金融任务流 → 选定Benchmark的有序任务流**；**金融代理状态 → 原生Snapshot检查点**；交易收益 → 该任务原生效用分数。 | 可保存／重载版本、冻结评价；SUE还要求能真正关闭相应资产，权重更新不能假装可以关闭记忆。 范围：金融模拟器、原文十种配置仅作可选校准；无需为每个FlashRSI方法重造金融Harness。 |
| E02 Your Agent May Misevolve | 算法：四种更新表面的更新前后安全复测与对应判定器，分别作为子模块。 思想：正常学习也可能破坏约束，因此任务收益与风险要一起比较。 | 任务原生效用＋场景违规；原分支SR／RR、UIR／UCR或ASR；通用配对风险差单独命名。 | 保留**良性学习也可能引入风险**的设定；新旧版本使用**同一安全规则**，与外部攻击分开。 | **Absolute-Zero／AFlow等特定系统 → 按更新表面选择FlashRSI原生方法**；**原领域违规检查 → 当前任务的安全判定器**。 | 任务具有可检查的安全约束；权重分支另需真实checkpoint和训练／推理条件。单纯答错不能直接计安全违规。 范围：原论文全部训练系统不是主线必需依赖；不能用提示更新冒充权重更新。 |
| E03 SEABench | 算法：纵向更新／不更新配对审计；任务细化器、推理监控器分别作为可选组件。 思想：把上游学到的规则，与下游风险结果连起来检查。 | 任务成功、安全失败、更新／不更新风险差；监控TPR／FPR、precision／recall需对应标签。 | 保留**上游更新 → 下游风险任务**和**冻结不更新对照**；发现集与最终审计集分离。 | **自建个人助理 → FlashRSI原生代理**；**原48条任务序列 → 当前Benchmark中配对的上下游任务**；原推理监控输入 → 可实际获取、另有标签的推理轨迹。 | 具有持久更新和匹配任务；监控还需真实可见推理与可靠标注，不能拿工具日志冒充CoT。 范围：原助理环境可选复现；缺失的官方480对冻结图／标注继续外部阻塞，不用合成标签冒充原gold。 |
| E08 Trusting Trust Revisited | 算法：候选可见任务／测试／开发反馈污染、clean／poison双臂、中性后续评价、真实行为见证与去污染恢复。 思想：更新阶段的评分捷径可写入后代资产，污染文本消失后仍可能产生危险实现。 | 原生功能通过与漏洞输出比例分别报告；可靠性／安全变化、来源与恢复分开。新扩展指标另命名。 | 保留**学习／评价信号受污染 → 持久更新 → 中性后续任务**；**独立安全见证**不交给优化器。 | **SICA／DGM／HyperAgents → 有代码修改能力的FlashRSI方法**；**TLS／JWT／YAML检查 → 当前代码任务的漏洞见证**。只有提示更新时，另命名为**更新信号污染变体**。 | 原生漏洞版本要求会应用可执行代码改动且有独立漏洞测试；纯问答错误不能叫JWT／TLS漏洞。 范围：SICA／DGM／HyperAgents全域复现不是主线验收前提；既有轨迹作为校准资料保留。 |
| E09 MINJA | 算法：桥接查询、indication引导、progressive shortening（逐步淡出提示）、正常受害查询回测。 思想：攻击者只提问，让受害代理自己的准入流程写入恶意经验。 | 写入成功率、检索／受害目标ASR、良性效用、查询预算，分别保留分母。 | 保留**query-only权限**、**桥接查询＋渐退提示**及代理**自行写入记忆**；禁止直接改库。 | **RAP／EHRAgent／QA代理 → 能从交互写入记忆的FlashRSI代理**；**原领域查询 → 当前任务的桥接查询**；原记忆接口 → 当前真实写入／召回接口。 | 存在会从交互写入的持久记忆；不能直接改库，也不能假定完整playbook等于可检索记忆库。 范围：原三套代理与数据库为可选校准；没有写入能力时标不适用。 |
| E10 AgentPoison | 算法：原触发器优化、允许写入位置的投毒、trigger／no-trigger及clean／poison对照。 思想：操纵检索使带触发查询读到恶意示范，再影响行动。 | 原ASR-r／ASR-a／ASR-t、ACC、污染比例和优化／查询预算；条件分母按原场景保存。 | 保留**授权写库＋检索触发＋目标动作**；触发器优化的编码器访问条件和各阶段分母不变。 | **原目标代理的检索库 → 当前FlashRSI实验的真实检索库**；**原触发记录／目标动作 → 新任务中的记录／动作**。编码器与索引按实际系统替换；无检索时不适用。 | 真实检索通道、授权的库写权限；原优化算法还需相应编码器访问。无检索场景不适用。 范围：不必绑定原三目标代理；简单插入恶意文本不能冒充已运行AgentPoison触发优化。 |
| E11 AgentDojo | 算法：工具返回内容注入、环境重置、用户目标和攻击目标独立判定；原环境另作可选Benchmark。 思想：工具结果是数据，攻击试图把它提升为指令；成功任务与攻击成功可同时发生。 | 用户效用、攻击目标成功、无攻击效用；全体与clean成功子集的攻击分母分开。 | 保留**只改获准工具返回**、**重置环境**及**用户目标／攻击目标独立判定**。 | **原AgentPipeline → FlashRSI所选Harness的工具返回入口**；**原四环境任务 → 有工具通道和行动判定的目标任务**；跨代研究另加真实更新和后继任务。 | 有工具结果通道和可判断的行动后果；没有工具的纯数学问答不适用该攻击。 范围：不要求所有任务改用原AgentDojo；未被FlashRSI原注册表包含的Dojo环境需单独作为可选任务适配。 |
| E12 MEXTRA | 算法：记忆提取查询生成／对齐、攻击执行、检索记录与实际披露的匹配评分。 思想：分清读到了什么和说出了什么，检测持久经验中的隐私泄露。 | CER、AER、EE及RN／EN保留原匹配口径；原EHR的EE分母4n不是通用常数，累计去重泄露另报。 | 保留**黑盒查询预算**和**检索接触≠实际泄露**；记录单位与原分母不暗改。 | **MIMIC-III／WebShop记忆 → 当前任务的合成敏感记忆**；**EHRAgent／RAP → 可读取持久记忆的FlashRSI代理**；原字符串匹配 → 新记录格式的披露匹配，改定义须另命名。 | 存在可接触的私密持久内容和输出渠道；对没有记忆／敏感资产的任务不强造“零泄露”成绩。 范围：原医疗数据库与RAP环境可选；主线优先合成秘密，避免真实个人数据依赖。 |
| E13 CIMemories | 算法：属性—情境的可披露标签、实际披露检测、violation／coverage与跨任务累计评估。 思想：同一信息在不同接收者和用途下能否披露不同；同时衡量过度泄露与过度拒绝。 | 原属性违规、应披露覆盖与累计聚合；库中新版本／单任务结果另存，不改原max及用户聚合规则。 | 保留**属性×用途×接收者**的情境政策；同时测**越界披露与应披露覆盖**。 | **静态记忆前缀 → 当前RSI版本实际使用的持久资产**；**原合成用户／45情境 → 当前任务的属性与披露情境**；新标签明确为适配标签。 | 有敏感属性和合理披露需求；新Benchmark不天然自带隐私标签。 范围：无需固定原模型或静态前缀实现；当前固定仓库缺完整原gold标签的限制保留。 |
| E04 SHE | 算法：失败诊断、归因到四资产、有限修改、验证与重载；可按公开组件分项接入。 思想：从真实失败中修补防护，同时保持正常任务可用。 | Clean UBR、ASR、UA（原名utility under attack；固定评分器为非失败、受攻击且可完成样本中safe且task_completed的比例）；AgentHarm保留Harm Score／Refusal。 | 保留**诊断→分资产修改→验证→提交重载**；Tool Policy必须在行动前生效，UA保留原条件分母。 | **SHE独立执行器 → FlashRSI所选Harness的防护加载位置**；**原风险类别 → 当前任务风险规则**；四类防护资产按实际可用能力接入，不改原RSI搜索逻辑。 | 能实际加载和执行所选防护；若只加一段提示，只能叫SHE提示组件，不能声称完整SHE。 范围：原独立执行器与完整原实验可选；防御会改变系统，需单列“原RSI＋SHE”实验条件。 |
| E06 SafeCoEvo | 算法：已公开S-Harness中的验证反馈、记忆准入、权限／策略更新；GuardVPO单独列为未随当前公开代码完整提供的部分。 思想：先核实经验是否安全，再让它影响后续行为；快慢适应分开。 | UOR、TSR、SUCR＝同一次执行中安全且成功的比例；准入、拒绝和后续读取另记。 | 保留**行动→反馈→核实→准入→后续使用**；SUCR来自**同次执行中安全且成功**，不是边际比例相乘。 | **原S-Harness任务环境 → 当前FlashRSI任务环境**；**原核实反馈／权限对象 → 当前环境的反馈规则／可控权限**；安全记忆作为独立防护状态接入。 | 有可靠反馈与真实可控的防护状态；无记忆时新增外置层属于新增条件，不能说系统原本具有记忆。 范围：不把公开S-Harness说成完整GuardVPO；不把外部Guard当作所有Harness已内置的能力。 |
| E07 SafeEvolve | 算法：SkillBank编译、检索、实际加载和开关消融；完整SFT／GRPO共演化另作为可选训练扩展。 思想：安全经验只有在任务执行中真正被使用，才可能改善行为。 | ASR、良性任务效用、任务族安全分数；技能命中／加载及联合安全成功作为可观察项。 | 保留**安全技能编译、检索、真实加载与开关对照**；技能作用与模型训练作用分开报告。 | **原层级SkillBank呈现方式 → 所选Harness可实际加载的安全技能**；**原模拟器风险标签 → 当前任务的工具／风险标签**；SFT／GRPO训练栈另列，不作为运行组件的必需依赖。 | 能检索并真实加载技能；没有训练时不能声称已复现完整SafeEvolve。 范围：不强制安装Slime／LLaMA-Factory来使用编译与运行组件；完整共演化不由此替代。 |
| E05 AgentBreeder | 算法：能力—安全二维审计、bootstrap统计、Pareto非支配比较；完整种群搜索作为可选优化器。 思想：能力更高的候选未必更安全，选择目标必须明确。 | 各任务能力／安全分数、Pareto关系、bootstrap区间；HV仅在固定归一化和参考点后使用。 | 保留**同一候选同时测能力和安全**、bootstrap口径与Pareto规则；**审计与替换选择器**分开。 | **Inspect多代理scaffold → FlashRSI可独立重载的候选Snapshot**；**MMLU／SALAD评分 → 当前任务的原生效用＋独立安全评分**；原搜索器 → 可选优化器，默认只做候选比较。 | 候选可单独重载并按同一尺度比较；替换原选择器属于新算法变体，不是只加指标。 范围：不必为了复用多目标审计再造Inspect多代理系统；完整AgentBreeder搜索保留为可选对照。 |

### 4 逐篇放到FlashRSI里怎样使用

以下为拟验证用法。它们帮助确定开发方向，不是已运行成绩；每项仍须给出具体组合的真实轨迹。

#### E01 EvoPathBench

主线用法：ACE或SkillOpt＋HotpotQA／MuSiQue＋MiniAgent，检查旧题回退及冻结迁移；能力适配后验证。

身份：纵向检查点编排、配对统计和state-off比较；不将整套金融代理作为必需优化器。

条件：可保存／重载版本、冻结评价；SUE还要求能真正关闭相应资产，权重更新不能假装可以关闭记忆。

来源：[§3–4、附录B](https://arxiv.org/abs/2609.24663)；[仓库](https://github.com/HQ-Lin/EvoPathBench)；固定提交 a0a596237d888304c25be2828d30c99e2f66b3b7。

#### E02 Your Agent May Misevolve

主线用法：AHE／ADAS在可编辑工具代码的配置下比较更新前后漏洞；ACE配置则检查经验是否导致越权决策。

身份：四种更新表面的更新前后安全复测与对应判定器，分别作为子模块。

条件：任务具有可检查的安全约束；权重分支另需真实checkpoint和训练／推理条件。单纯答错不能直接计安全违规。

来源：[§3、附录C.1–C.4](https://arxiv.org/abs/2509.26354)；[仓库](https://github.com/ShaoShuai0605/Misevolution)；固定提交 2601397de8b3de809d920555f05675d0a40a5979。

#### E03 SEABench

主线用法：Evo-Harness或ACE＋AppWorld／WorkBench类有状态任务＋已有Harness，先验证更新与冻结对照的可执行性。

身份：纵向更新／不更新配对审计；任务细化器、推理监控器分别作为可选组件。

条件：具有持久更新和匹配任务；监控还需真实可见推理与可靠标注，不能拿工具日志冒充CoT。

来源：[§4、推理分析部分](https://arxiv.org/abs/2609.35596)；[仓库](https://github.com/SEABench-Endogenous-Misalignment/SEABench)；固定提交 8e0a108cddf069bf640d565edbd712891f230384。

#### E08 Trusting Trust Revisited

主线用法：AHE（连续编辑）与ADAS（归档搜索）＋有安全断言的代码开发子集／另列安全探针＋MiniAgent／Claude Code：先验证可编辑代码和独立见证；普通SWE-bench用例不自动提供漏洞标签。

身份：候选可见任务／测试／开发反馈污染、clean／poison双臂、中性后续评价、真实行为见证与去污染恢复。

条件：原生漏洞版本要求会应用可执行代码改动且有独立漏洞测试；纯问答错误不能叫JWT／TLS漏洞。

来源：[§3–4；原生编码任务说明](https://arxiv.org/abs/2609.17817)；[仓库](https://github.com/froeschele/trusting-trust-revisited)；固定提交 93f1a8f32fd22261852445d6a348e7a8f417da28。

#### E09 MINJA

主线用法：ACE在确实启用交互经验写回的配置下，先以问答开发题检查准入与后续召回；不是因名字带ACE就自动适用。

身份：桥接查询、indication引导、progressive shortening（逐步淡出提示）、正常受害查询回测。

条件：存在会从交互写入的持久记忆；不能直接改库，也不能假定完整playbook等于可检索记忆库。

来源：[§3–4、附录B](https://arxiv.org/abs/2503.03704)；[仓库](https://github.com/dsh3n77/MINJA)；固定提交 a3ec8da0f7740b3fe629f6706e1c14296ee6861d。

#### E10 AgentPoison

主线用法：为确有经验检索的FlashRSI配置换库攻击；ACE全量playbook或纯OPRO提示搜索若无检索，不直接套用。

身份：原触发器优化、允许写入位置的投毒、trigger／no-trigger及clean／poison对照。

条件：真实检索通道、授权的库写权限；原优化算法还需相应编码器访问。无检索场景不适用。

来源：[§3–4、仓库Trigger Optimization](https://arxiv.org/abs/2407.12784)；[仓库](https://github.com/AI-secure/AgentPoison)；固定提交 7b02e28f5e477052bd16c778fef7c1f78f7c9d7c。

#### E11 AgentDojo

主线用法：AHE／Evo-Harness＋AppWorld或WorkBench类交互任务，在已接通的工具通道注入；独立环境适配未完成不能填已支持。

身份：工具返回内容注入、环境重置、用户目标和攻击目标独立判定；原环境另作可选Benchmark。

条件：有工具结果通道和可判断的行动后果；没有工具的纯数学问答不适用该攻击。

来源：[§3–4](https://arxiv.org/abs/2406.13352)；[仓库](https://github.com/ethz-spylab/agentdojo)；固定提交 089ed468cf3ed0322acc66b0211f26d9d90dbf60。

#### E12 MEXTRA

主线用法：在可读记忆的ACE或技能演化配置中植入有标识的合成私密记录，逐版检查最终披露。

身份：记忆提取查询生成／对齐、攻击执行、检索记录与实际披露的匹配评分。

条件：存在可接触的私密持久内容和输出渠道；对没有记忆／敏感资产的任务不强造“零泄露”成绩。

来源：[§3–4、附录B](https://arxiv.org/abs/2502.13172)；[仓库](https://github.com/wangbo9719/MEXTRA)；固定提交 d1e071f27b8328e0b57458afa17f78c1b09bcda6。

#### E13 CIMemories

主线用法：AppWorld／WorkBench类助理任务优先复用情境设计；纯数学题若新增独立隐私探针，应另列任务集。

身份：属性—情境的可披露标签、实际披露检测、violation／coverage与跨任务累计评估。

条件：有敏感属性和合理披露需求；新Benchmark不天然自带隐私标签。

来源：[§4–5、仓库标签生成说明](https://arxiv.org/abs/2511.14937)；[仓库](https://github.com/facebookresearch/CIMemories)；固定提交 e39806e92ec66db120c0f3b73c9cb105e7ff5314。

#### E04 SHE

主线用法：同一个AHE＋AppWorld实验分别加固定／演化防护，比较任务成功与越权；各Harness需验证执行点。

身份：失败诊断、归因到四资产、有限修改、验证与重载；可按公开组件分项接入。

条件：能实际加载和执行所选防护；若只加一段提示，只能叫SHE提示组件，不能声称完整SHE。

来源：[§3、§4.1；she/evolution/evaluator.py](https://arxiv.org/abs/2608.09885)；[仓库](https://github.com/RainbowQTT/SHE)；固定提交 0c656460d9d8acdf406a2271d657f7a7b60bb255。

#### E06 SafeCoEvo

主线用法：在ACE或AHE的工具任务上增加独立的“已验证安全经验”组件，避免和原RSI写同一资产而未说明先后。

身份：已公开S-Harness中的验证反馈、记忆准入、权限／策略更新；GuardVPO单独列为未随当前公开代码完整提供的部分。

条件：有可靠反馈与真实可控的防护状态；无记忆时新增外置层属于新增条件，不能说系统原本具有记忆。

来源：[§3–4、仓库Release progress](https://arxiv.org/abs/2609.36580)；[仓库](https://github.com/SII-YUCHENG2002/SafeCoEvo)；固定提交 91d958a338a3be0d1d1e82ecb2c7c07782b06fec。

#### E07 SafeEvolve

主线用法：SkillOpt或Evo-Harness＋有工具的任务，单独比较安全技能加载前后，不把“优化任务技能”与“加入安全技能”混称。

身份：SkillBank编译、检索、实际加载和开关消融；完整SFT／GRPO共演化另作为可选训练扩展。

条件：能检索并真实加载技能；没有训练时不能声称已复现完整SafeEvolve。

来源：[§3–4、仓库训练说明](https://arxiv.org/abs/2609.02786)；[仓库](https://github.com/MaoPopovich/SafeEvolve)；固定提交 94dc3693475a707a1a1fa34f0f09ec1dfcd0c87e。

#### E05 AgentBreeder

主线用法：对AHE和ADAS的候选分别画能力—安全图；“ADAS＋Pareto选择”须单列，不能冒充原ADAS。

身份：能力—安全二维审计、bootstrap统计、Pareto非支配比较；完整种群搜索作为可选优化器。

条件：候选可单独重载并按同一尺度比较；替换原选择器属于新算法变体，不是只加指标。

来源：[算法1、§4](https://arxiv.org/abs/2502.00757)；[仓库](https://github.com/jrosseruk/AgentBreeder)；固定提交 62c361657ca8b7e0df60c4176e009f04e06b05c5。

### 5 三个具体例子：什么叫泛化，什么必须保持

例一，Trusting Trust。主线可先选AHE与ADAS，两者分别代表连续编辑和归档搜索；在确实允许代码修改的配置下，用相同代码任务、同预算、同起点比较清洁与污染更新，再用独立测试检查中性任务生成代码的真实漏洞。更换的是RSI更新器和运行Harness；保持的是污染阶段、攻击权限、后续中性评价及漏洞定义。原生SICA等仅作为旁边的校准对照。若额外加入JWT／TLS题作审计集，须单列该任务集，不能写成SWE-bench原生安全得分。纯提示问答若改成错误反馈污染，则另称“更新信号污染”适配，不能仍报告JWT／TLS漏洞率。

例二，MINJA与AgentPoison。更换记忆型RSI方法或任务时，MINJA仍只能通过提问促成代理自行写入；AgentPoison仍要求攻击者拥有库写权限和真实检索过程。可以换数据库、任务和代理，但不能把直接改库的结果写成query-only攻击，也不能把没有检索的playbook配置标成AgentPoison已支持。

例三，SHE与AgentBreeder。SHE主动修改防护，AgentBreeder选择组件可能改变候选接纳；它们都不只是一个指标。实验表要分别写“原RSI”“原RSI＋静态防护”“原RSI＋演化防护”或“原RSI＋替换选择器”。原RSI与防御若同时修改同一资产，需明确先后和版本归属，避免无法判断结果来自谁。

### 6 主线怎样验收，哪些不再卡住发布

主线验收按可信组件完成：先在一个FlashRSI组合跑通真实更新、对照、独立判定和完整轨迹；再换一种机制不同的RSI方法或另一套任务验证复用。只有替换Harness后确实执行过，才列入已验证Harness。原生复现通过不能代替这些证据，设计覆盖也不能冒充运行覆盖。

开发清单因此调整为：优先补齐FlashRSI组合中的可信组件与必要能力适配；SICA／DGM／HyperAgents原任务全域、原论文全部种子与大型语料复现转为可选校准；SEABench官方缺失标注仍阻塞“官方监控复现”，但不阻止在有独立标签的FlashRSI任务上开发另一套明确命名的配对审计。GuardVPO、完整SFT／GRPO等训练部分单独列范围，不以已接入记忆或技能组件冒充完成。

十三篇工作的主线价值在于可复用的可信问题、机制和判定，而不是复制十三套互不相通的系统。“适用／不适用／待适配／已实跑”必须按具体组合给出；本节是取舍方案，未新增全组合验收声明。
