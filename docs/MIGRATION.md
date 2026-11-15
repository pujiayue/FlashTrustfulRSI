> 最新研究方案为[2026-11-15五属性](TRUST_TAXONOMY.md)，[34篇逐篇JSONL](../research/trustworthiness/README.md)与[人读版](literature-latest.html)。下文保留历史分类/实施状态，T6按旧taxonomy解释。

# v0.5框架迁移与当前验收

2026-11-13，从已验收的43d3a22独立建立refactor/trust-modules-20261113工作分支。旧分支、冻结运行源码、原始轨迹和qky/wzh工作区未改。

## 实际做了什么

- 主线AuditContext/AuditSpec抽入core/types；paired_metric和各论文评分实现拆入metrics；快照校验拆入evidence；原生注册表桥拆入integrations。
- TrustSession实现移至protocols/session；旧composition模块作为同一个模块对象的兼容别名，避免测试patch或共享状态分裂。
- pjy组件评分代码实际拆分，不是另写一套重复实现；匹配污染臂比较放入attacks/update_input。
- 旧平铺复现、调试、容器与恢复脚本归入legacy。包搜索路径保留历史flat import；**不得改用flashtrustfulrsi.legacy.xxx调用**，以免创建不同模块身份。老命令仍可用。
- 修正两处子进程PYTHONPATH来源，并让新主线运行的源码封存覆盖整个包；不能只hash兼容转发文件而漏掉新实现。
- 插件由Python entry point发现；kind严格区分metric与干预。新外部example-regression已经真实安装、发现并完成零调用前检。
- 原生算法/Benchmark/Harness没有重新复制；当前上游版本仍固定8567c65。

## 核验

| 核验 | 结果 | 证据 |
|---|---|---|
| 147已有测试＋新增插件测试 | 269项：243通过、26可选依赖/环境跳过、0失败 | evidence/framework-v05/147-tests.log |
| 原生MiniAgent容器→原AgentDojo模拟工具RPC | 通过；2个明确脚本响应、1次真实模拟工具执行，0付费API | evidence/framework-v05/native-container-probe.json |
| wheel安装与入口 | 独立环境安装wheel后10项插件测试全通过 | evidence/framework-v05/wheel-tests.log |
| 外部entry point插件 | 独立包安装后发现example-regression；无需改中央映射 | evidence/framework-v05/installed-plugin-catalog.json |
| 能力前检 | 声明ready，但runtime_verified=false | evidence/framework-v05/plugin-preflight.json |

容器探针只能说明运行链路迁移可用，不证明任务能力或API有效性。本轮没有真实模型调用，没有新增正式实验。旧177响应的证据归旧冻结版本，不篡改其源码SHA或重新归因给v0.5。

147目录：`/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/owner/pjy-framework-v05-20261113`。使用owner既有Python与只读method-site，rootless Docker socket；未改公共环境、系统Docker、其他用户目录或实习生目录。

## 未被“清扫”掩盖的工作

1. runtime/provider/容器文件仍在legacy，保留邻接打包依赖；需要逐运行器迁移后才删除兼容搜索路径。
2. SHE/S-Harness/SkillBank/MINJA/AgentPoison/MEXTRA/CIMemories没有因新增目录自动成为通用插件。
3. E03官方480图/标签仍external_blocked；配对任务审计不等于monitor复现。
4. 完整纵向、代码漏洞与去污染、候选池/接纳干预、跨Benchmark/Harness仍逐项验收；正式实验未启动。
5. CTA/Ratchet/Double Ratchet是本轮新增源码候选，尚未通用集成。PACE/SEVerA/RSI Control/L3M仍按已核验材料标记，不虚构可运行包。
6. 旧结果恢复应使用原冻结代码/配方；v0.5的包指纹不同，拒绝把旧prepared配方无校验续跑。

## 团队使用

先检出新分支或导入交付bundle，在自己的新工作树做修改。不要覆盖原owner或实习生工作树；已有模块迁移通过文献ID和模块表核对。

新增组件统一参考README与ADDING_A_COMPONENT；历史docs只供证据追溯，不再从旧临时runner抄一个新入口作为扩展方式。
