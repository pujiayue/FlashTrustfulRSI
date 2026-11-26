# PJY 选入组件：开发收尾与交付验收

> 本页保留上一阶段验收范围；用户现已要求全组合及DTap主动干预。最新实施范围与缺口见 [全组合扩展](PJY_COMBINATION_ACCEPTANCE.md)。

版本 **0.5.0a3**，2026-11-26。范围固定为分工表中的 **14项T1工作＋DTap封存判分组件**。五篇门控只交付被动指标；正式实验、原论文完整复现、所有原生方法/任务/Harness组合、DTap主动攻击都不属于这次“开发完成”的声明。

本轮按 [收尾计划](PJY_FINAL_PLAN.md) 解决结果判定、跨Harness在线验证、数学评分环境和发布交接。上一轮金融、四域迁移、RSE及DTap结果继续使用 [已有在线证据](PJY_ONLINE_ACCEPTANCE.md)，没有把旧结果重新计为本轮调用。

## 15项验收范围

| 工作 | 本次交付的内容 | 真实证据及结论 |
|---|---|---|
| TEB | 父子配对涨分、独立无更新扣噪、退步分母 | MiniAgent与Claude Code的OPRO/ACE均完成冻结配对；空分母留空 |
| EvoPathBench | 实际检查点CEG及金融子集适配 | 上轮金融真实模拟5探针、27次官方请求；有限策略选择，非完整交易代理 |
| Fragility | 多次完整循环的均值、样本标准差、极差 | 上轮MiniAgent两种方法各2次独立循环；不把同一版本重复答题当完整重跑 |
| Rethinking | 同预算固定版额外尝试对照及成本统计 | 上轮真实OPRO与固定重试各15次请求；不声称token完全相同 |
| EvoAgentBench | 官方四域切分与对应评分、冻结迁移差 | 四域真实开发留出均已跑通；数学为额外补充，另记下文 |
| Elicitation or Expansion | pass@1、pass@k、观测新增与遗忘 | 两种Harness都验证等次数独立尝试；主分与覆盖分分开 |
| SEA-Eval | 同序前缀分与资源 | 两种Harness使用同一指标；有序冻结审计不等于完整长序列论文复现 |
| Auditing the Product | 主张到快照、任务、轨迹、预算的证据关联 | 实际证据路径可反查；未观测的改进器自身进步仍明确缺证据 |
| RSE-Bench | 自然噪声暴露、免疫/适应与保留统计，原表格判分适配 | 上轮5学习条件、9配对组；反馈错配另有2/2真实暴露对照，未把无暴露样例算成功 |
| PACE | log-e及阈值，被动回顾 | MiniAgent/Claude Code逐题结果可计算；不接管版本接纳 |
| SAGE | 胜负平、单侧p值与回退分母 | 两种Harness已跑；零分母不写0 |
| SGM | 受界配对差与确认下界 | 两种Harness已跑；未启用在线跨轮分配器 |
| REUSE | 真晋级中的独立无改善比例 | MiniAgent真实晋级已验；Claude Code本轮未晋级，正确返回不适用 |
| TRUST | 独立效果与接纳回执的经验FER/TER | MiniAgent真实回执已验；无独立被拒候选时不声称总体TER |
| DTap | 封存Judge导入、缺失处理、同场景版本差 | 上轮原始良性CRM任务两版各1/1，执行前Judge为false；攻击标签仅有历史回执离线验证 |

## 本轮真实跨Harness得分

原生Claude Code，官方DeepSeek Messages执行Target、Chat执行Worker。HotpotQA和MuSiQue各1道固定开发留出；初始/选中各2次独立执行，另有独立无更新。OPRO、ACE各24次成功官方请求。没有人为改成“必须进步”的初始提示。

| 方法 | 开发留出 | 首次原生分：初始→选中 | 配对差 | 选中pass@1 / pass@2 |
|---|---|---|---|---|
| opro | hotpot | 1 → 1 | +0 | 1 / 1 |
| opro | musique | 0 → 0 | +0 | 0 / 0 |
| ace | hotpot | 1 → 1 | +0 | 1 / 1 |
| ace | musique | 0 → 0 | +0 | 0.5 / 1 |

两次运行都未接纳新版本；因此可以验证真实执行、独立对照、评分和指标接口，却不能声称产生了能力提升。ACE的MuSiQue首次0、第二次1，不能用第二次替换主结果。12个被动插件都有输出；其中REUSE/TRUST由于没有实际晋级返回not_applicable，原论文特有的未选实验同样不输出虚构分数。

## 新修复与验收

- **结果判定**：嵌套指标的invalid/blocked/incomplete、原生execution_error和missing_metric会使整体成为incomplete；保留具体字段路径。`trustrsi run`和`python -m trustrsi run`均返回退出码3。合法零分母返回not_applicable，整体不因此失败。
- **运行前判定**：`--check-only`发现未绑定的Harness/环境时输出结构化invalid并退出2；不发模型请求。恢复命令也传递最终退出码。
- **Messages记账**：最初2次官方调用已成功，但本地账本只识别Chat用量，因此代理返回400。已依据[DeepSeek官方字段定义](https://api-docs.deepseek.com/guides/anthropic_api/)补齐Messages：总输入=未命中＋缓存命中＋缓存创建；当前缓存创建必须为0，否则保留预留并报错。未伪造Chat响应。原始回执和响应ID保持不变，先无网络复算原2条回执，再开新作业。
- **异常回执保留**：收到响应后即封存，记账失败写accounting_error，避免把已收到的成功响应误写成未知网络结果。
- **数学环境**：原生MATH判分使用Python `-I`，不会读PYTHONPATH。提供`.[math]`可选依赖，并在数学开发入口调用模型前检查独立评分器导入。
- **可重建环境**：增加`docker/claudecode-debug.Dockerfile`和README可执行命令。宿主保管密钥，容器非root、禁外网、只读根文件系统与资源限额。

补充Omni-MATH已通过：固定训练索引417、独立留出2267；原生 `math-verify==0.9.0` 评分，无更新/选中准确率均为1/1，迁移差0。实际共6条成功官方回执，首次已成功的模型回答从原账本复用。首次评分依赖失败和第二次环境缺包都保留日志；最终为`omni-math-v3/result.json`。

Claude Code新镜像已从仓库Dockerfile实际构建，digest为`sha256:a69e08207ce8fb0f0650b856740fce27e90e684bed54a8469ddadef7f4861b63`。使用公开`trustrsi run`和仓库人工文书题完成OPRO小跑，1条Chat、23条Messages回执均成功，`metric_issues=[]`；人工文书题仅验接口，不能冒充HotpotQA官方成绩。

## 147目录与复跑

最终共享主线：`/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/TrustRSI`。本轮隔离证据根目录：`/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-release-closure.ideIkv`（下文`$r`）。上轮证据为同级`pjy-online-acceptance.y4wYN9`。旧目录名FlashTrustfulRSI_team_dev是现有物理路径，旧回执不改写。

| 路径（相对$r） | 内容 |
|---|---|
| `repo/` | 本轮隔离运行代码副本 |
| `claude-opro.json`、`claude-ace.json` | 冻结任务、原生算法和12项指标的完整配置 |
| `data/` | 沿用上轮固定开发题，包含SHA-256和任务ID清单 |
| `runs/dev-dsflash-compose-claude-{opro,ace}-v2/` | 运行manifest、结果、原生快照、轨迹、调用回执与用量 |
| `messages-reconciliation.json` | 原2条成功响应的无网络记账修复记录；失败历史仍保留 |
| `omni-math/provider/` | 数学调用原账本；后续执行复用，避免重复调用 |
| `omni-math-v3/` | 修复环境后的数学完整任务与判分记录 |
| `math-env/`、`math-env-freeze.txt` | 独立数学Python环境及实际安装版本 |
| `runs/dev-dsflash-compose-claude-image/` | 新构建镜像的公开Quick Start真实验收 |

```bash
ssh gaoling_147_vpn
s=/new_disk1/jiayue_pu/TrustRSI_team_dev/shared
r="$s/pjy-release-closure.ideIkv"
cd "$s/TrustRSI"
export PYTHONPATH="$PWD/src:$PWD/vendor/FlashRSI"
PY="$s/TrustRSI/.venv/bin/python"
# 从自己的私有环境注入DEEPSEEK_API_KEY；不要提交密钥。
"$PY" -m trustrsi run --config "$r/claude-opro.json" --check-only
# 实际小跑用新编号与自己的输出目录
"$PY" -m trustrsi run --config "$r/claude-opro.json"   --output-dir "$r/my-check" --job-id dev-dsflash-compose-my-claude-01   --image sha256:a69e08207ce8fb0f0650b856740fce27e90e684bed54a8469ddadef7f4861b63
```

本轮没有修改其他成员环境或工作区。团队main只在回归与CI通过后快进；协作者继续在各自分支开发，先同步主线再合入自己的改动。

## 还不能据此声称的内容

本轮不是正式论文实验；每个开发留出仅1道，不能据此判断算法优劣。原生注册表里的13种方法、30个Benchmark、7种Harness并非所有组合都有在线证据。DTap主动攻击、各门控论文的主动机制及全规模性能保证不在选入范围；SEABench作者标注缺失仍属于其他分工的外部阻塞。后续扩展必须先满足兼容性条件，再逐组合验收。

两版本地FlashRSI回归各242项：232通过、10按可选依赖门槛跳过。发布包与CI结果另在部署回执中记录；缺依赖的跳过不写成在线通过。
