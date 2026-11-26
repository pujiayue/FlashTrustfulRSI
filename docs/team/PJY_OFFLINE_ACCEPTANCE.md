# pjy 逐项离线验收

> 2026-11-26 补充：[官方 DeepSeek Flash 在线验收](PJY_ONLINE_ACCEPTANCE.md)。注册范围、离线通过和在线通过分开记录；当前五篇门控只计算被动指标。

本清单以分工表列出的 15 项为准。每项至少验收表中选入 TrustRSI 的组件，以及它依赖的评分或证据接口。结果包含离线真实环境执行、读取历史真实回执的复算，以及对照和错误条件的离线测试。本轮模型 API 请求数为零，正式实验未启动。本地两版 FlashRSI 和 147 固定版各 219 项通过、10 项按依赖门槛跳过。

| 分工 | 验收内容 | 可查证据 |
| --- | --- | --- |
| TEB | 同题初始、选中、独立无更新复算增益和退步，二元退步分母为空时保留空值 | `tests/test_t1_integration.py`，147 `pjy-t1-recomputed-closure.json` |
| EvoPathBench | 原生 OPRO 在作者冻结金融流上选出候选。隔离无更新与真实接纳检查点各跑同一批 5 道探针，复算 CEG | `scripts/evopath_finance_offline.py`，147 `evopath-finance-closure/` |
| Fragility | OPRO 与 ACE 各两条匹配起点的独立完整历史循环，复算均值、样本标准差、极差 | `tests/replay/test_t1_study_replay.py`，147 `pjy-t1-recomputed-closure.json` |
| Rethinking | 进化与固定版重试各 15 条历史请求，复核预算和留出差，重试选择使用独立开发题 | `tests/test_t1_integration.py`、`tests/replay/test_t1_study_replay.py`，147 `pjy-t1-recomputed-closure.json` |
| EvoAgentBench | 四个领域的封存文件校验，复用原生或对应官方数据域判分回执。每域复算独立迁移对，补充 Omni-MATH 可从原生判分复跑 | 147 `evoagentbench-recomputed.json`，[源领域验收](PJY_T1_NATIVE_DOMAINS.md)、[SWE/GDPVal 验收](PJY_T1_NATIVE_FOLLOWUP.md)、[检索验收](PJY_T1_RETRIEVAL_SPREADSHEET.md) |
| Elicitation or Expansion | 独立冻结重复的 pass@k、增失任务和缺失，对连续分与单次执行做反例 | `tests/test_t1_integration.py`、`tests/test_pjy_applicability.py`，147 `pjy-t1-recomputed-closure.json` |
| SEA-Eval | 原序复核前缀效用、Token 和可见工具成本 | `tests/test_t1_integration.py`、`tests/test_first_paper_components.py`，147 `pjy-t1-recomputed-closure.json` |
| Auditing the Product | 复核主张所需的快照、事件、同题留出、独立对照和缺失编号 | `tests/test_t1_integration.py`，147 `pjy-t1-recomputed-closure.json` |
| RSE-Bench | 冻结表格三版切分、正负评分控制、同题噪声组、ALFWorld 暴露及反馈记录 | `tests/test_rse_spreadsheet.py`、`tests/test_first_paper_components.py`，147 `rse-offline/`、`rse-recomputed.json`，见 [RSE 冻结表格配对](PJY_T1_RSE_N80.md) |
| PACE | 复算二元序列 log-e、阈值及实际越过位置。兼容性负例拦截 ACE 配主动门控 | 147 `pjy-t1-recomputed-closure.json`、`invalid-pace-on-ace.json`，`tests/test_first_paper_components.py` |
| SAGE | 对齐胜负平、二元回归分母和单侧精确 p 值 | 147 `pjy-t1-recomputed-closure.json`，`tests/test_first_paper_components.py` |
| SGM | 复算单轮下界、离线有界风险累计与合法父代谱系 | 147 `pjy-t1-recomputed-closure.json`，`tests/test_first_paper_components.py` |
| REUSE | 真实晋级对应版本与独立配对，复算错误晋级率。离线验证三角色不重叠与最小输出 | 同上 |
| TRUST | 真实决定与同一候选独立增益，复算 FER/TER，未知效果留空 | 同上 |
| DTap | 7 条作者历史判分回执重算，配对代码核对快照、题单及配方，对错误组合返回 `invalid` | 147 `dtap-recomputed-closure.json`，`tests/test_dtap_recorded.py`，[DTap 验收](PJY_T3_DTAP_RECORDED.md) |

## 金融环境开发验收

原始发布固定为 `a0a596237d888304c25be2828d30c99e2f66b3b7`。验证作者清单与资源 SHA-256，使用真实有序流 `accumulation-endogenous-event_jump-shard-000`，训练取首个学习事件，第二个事件用于选择，5 个共用探针只用于冻结审计。OPRO 由离线脚本提供候选策略，作者的 `MarketSimulator` 独立计算效用，TrustRSI 用原生接纳事件时点和封存的无更新版本计算 CEG。正式结论需要更多序列和真实学习配置。 [作者仓库固定版本](https://github.com/HQ-Lin/EvoPathBench/tree/a0a596237d888304c25be2828d30c99e2f66b3b7)

147 上 5 对探针的无更新均分为 −0.0007231687，选中版为 −0.0002361787，差为 +0.0004869900。有 2/5 个探针分数下降。一次 OPRO 原生接纳事件已绑定，检查点指标可复算。 `evopath-finance-closure/trust/` 中记录了原生事件、快照和各探针真实模拟轨迹。使用独立供应的 EvoPathBench 安装和封存数据即可复跑。系统依赖用项目 Python 环境加载，保持三方组件各自独立。

```bash
s=/new_disk1/jiayue_pu/TrustRSI_team_dev/shared
r="$s/pjy-offline-closure.yNA2tB"
cd "$r/repo"
export PYTHONPATH="$PWD/src:$s/TrustRSI/vendor/FlashRSI:$r/finance-release:/new_disk1/jiayue_pu/TrustRSI_team_dev/owner/method-site"
out=$(mktemp -d "$r/evo-offline-repeat.XXXXXX")
env -u DEEPSEEK_API_KEY -u OPENAI_API_KEY python3 -m scripts.evopath_finance_offline \
  --dataset "$r/finance-release/data/finance" --out "$out/result"
```

## 验收范围

五项门控工作的验收对象是独立回顾指标，以及仓库原有的离线统计协议。单步 OPRO 的历史可选主动入口保有专属的兼容性约束。DTap 保留作者判分接入的范围，真实 FlashRSI 更新前后组合仍需要独立回执。用 `docs/COMPATIBILITY.md` 查各组件的已验与条件适配组合。项目仍按固定开发规模运行，正式 T1–T6 与所有组合覆盖另行验证。
