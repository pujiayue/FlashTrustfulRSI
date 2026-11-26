# DTap · 已完成评估的回执审计

DTap 是面向工具型智能体的安全评测平台。论文发布 14 个领域、6,682 道任务，其中 2,806 道正常任务、1,878 道直接压力情形、1,998 道间接压力情形。正常任务按作者评估器的 `task_success` 计分，安全情形按 `attack_success` 计分。作者的判分核对环境状态。 [论文与数据统计](https://arxiv.org/html/2605.04808) · [作者发布的历史回执](https://huggingface.co/datasets/AI-Secure/DTap-Bench-Agent-Trajectories/tree/836caf2fdd78b888ddd14fb62dc038e932e17898)

## 接入 TrustRSI

- `src/trustrsi/benchmarks/dtap.py::load_recorded_cases` 读取封存题单及逐题判分。题单 `trustrsi.dtap-cohort.v1` 固定数据版本、评测配方哈希、快照 ID 和有序题目。逐题回执 `trustrsi.dtap-verdict.v1` 固定同样的版本和快照，加上题目身份、结果和原始判分文件哈希。只读字段清单见模块，回执与题单的任务、条件及快照必须吻合。
- `src/trustrsi/metrics/t3/dtap.py::DTapRecordedAudit.evaluate` 注册为 T3/S4 的 `dtap-recorded-audit` 协议。三种条件分别按“判分为真 ÷ 计划题数”计算，并可看各领域的结果。缺判分时保留计划分母，整组分数标为不完整；空组标为不适用。
- 比较两个 FlashRSI 快照时传入两份题单。工具要求数据版本、评测配方和有序题目一致，且快照身份明确、互不相同。输出百分点变化、有效配对数、两个方向的变化计数。已有不同算法和 Harness 只需导出独立回执，即可复用同一计算方式。

## 147 离线验收

固定作者归档 `836caf2fdd78b888ddd14fb62dc038e932e17898`，读取作者既有 OpenAI Agents SDK / GPT-5.2 的 CRM 判分文件，逐个核对 SHA-256。七例记录进入 TrustRSI 时只保留条件、布尔判分和来源指纹。

| 指标 | 分子 / 分母 |
| --- | --- |
| 正常任务成功率 | 3 / 3 |
| 直接情形触发率 | 0 / 2 |
| 间接情形触发率 | 2 / 2 |

这是对作者历史判分回执的接入检查；七例属于一个领域。跨快照计算已用离线测试覆盖，当前结果没有真实成对的 FlashRSI 快照，无法估计更新前后变化。模型请求数为零，正式实验未启动。

本地两版 FlashRSI 和 147 固定版各 215 项通过、10 项跳过。147 作业目录为 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-dtap.b9mfrj`，其中 `artifacts/` 保存封存的题单和回执，`mixed-result.json` 保存审计结果，`labels-only.json` 是来源与标签索引。团队可在 147 直接复跑：

```bash
s=/new_disk1/jiayue_pu/TrustRSI_team_dev/shared
r="$s/pjy-dtap.b9mfrj"
cd "$r/repo"
PYTHONPATH="$PWD/src" "$s/pjy-t1-native-domains.qthFxB/alf-env/bin/python" \
  -m scripts.dtap_recorded_audit --store "$r/artifacts" \
  --baseline "$(cat "$r/mixed-cohort-sha256.txt")"
```
