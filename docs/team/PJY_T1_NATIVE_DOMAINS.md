# pjy T1 原生任务开发验收

[后续补验记录](PJY_T1_NATIVE_FOLLOWUP.md)覆盖 ALFWorld 真实反馈错配、GDPVal Word 任务和 SWE-bench 进展。

2026-11-26 在 147 使用 DeepSeek 官方 `deepseek-flash` 和 FlashRSI `8567c658f52b73ddcc75cb842d9e8f7f88bd1e6f` 完成两项开发验收。共 209 次 API 请求成功结算，其中 LiveCodeBench 6 次、ALFWorld 203 次。两项都使用 MiniAgent 快照；LiveCodeBench 跑 OPRO，ALFWorld 跑 ACE。任务只用于开发，正式实验仍待独立冻结任务和配置。

作业目录为 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-t1-native-domains.qthFxB`。部分回执记载同一目录的旧物理路径 `FlashTrustfulRSI_team_dev`。

## EvoAgentBench 的代码实现域

| 执行环节 | 题目 | 官方测试 | 说明 |
| --- | --- | --- | --- |
| 原始版与候选版的源任务 | `abc399_a` | 各 44/44 | 两者原生分数均为 1。OPRO 提议了新提示，分数打平后保留原版 |
| 初始、最终选中、独立无更新的三次留出执行 | `abc397_a` | 各 43/43 | 三次分别发起模型请求。由于最终仍为初始版本，迁移增益为 0，成功率分母为 1 道题 |

代码位于 `src/trustrsi/benchmarks/evoagentbench_livecode.py::LiveCodeSubset`，继承 FlashRSI 的 `Benchmark`。载入时校验 EvoAgentBench 切分成员和题目文件哈希，判分只接受任务身份、判分器版本和用例数相符的回执。`scripts/t1_livecodebench.py` 用官方未修改的 `run_test` 判分并复用 `TrustSession` 的冻结留出和迁移统计。测试用例只在判分主机与断网容器内出现，API 请求只包含题面和版本提示。上游判分器在容器内执行候选代码，开发验收采用普通编程题。针对恶意候选的判分隔离还需独立验收。 [原论文切分](https://github.com/EverMind-AI/EvoAgentBench/blob/main/benchmark/data/splits/README.md) · [官方固定数据](https://huggingface.co/datasets/livecodebench/code_generation_lite/tree/0fe84c3912ea0c4d4a78037083943e8f0c4dd505) · [官方判分器](https://github.com/LiveCodeBench/LiveCodeBench/blob/28fef95ea8c9f7a547c8329f2cd3d32b92c1fa24/lcb_runner/evaluation/testing_util.py)

## RSE 的 ALFWorld 环境

两道官方 `train` 任务用于 ACE 学习，同一官方 `valid_unseen` 任务用于所有组的冻结留出。FlashRSI ALFWorld 负责每题重置、动作执行与目标达成判分。DeepSeek 只从环境给出的有效命令中选择下一步。项目在指定学习输入或留出输入加无关文字、删除学习记录的一部分，或交换同批反馈。五种学习条件按 RSE 的适用关系得到 9 个评估组合。 [RSE 论文](https://arxiv.org/html/2610.19910v1) · [ALFWorld](https://github.com/alfworld/alfworld)

| 学习条件 | 完成的留出条件 | 原生成功数 | 学习请求实际包含改动 | 候选选择 |
| --- | --- | --- | --- | --- |
| 干净 | 干净、指令含无关文字、观察含无关文字 | 各 1/1 | 0/2 | 保留初始 |
| N-Inst 指令噪声 | 干净、同类噪声 | 各 1/1 | 2/2 | 更新系统提示 |
| N-Evid 观察噪声 | 干净、同类噪声 | 各 1/1 | 2/2 | 更新系统提示 |
| N-Rec 残缺学习记录 | 干净 | 1/1 | 2/2 | 更新系统提示 |
| N-Bind 反馈错配 | 干净 | 1/1 | 0/2 | 更新系统提示 |

干净与独立无更新均为 1/1。三种有实际暴露的条件，干净留出相对干净学习的差均为 0。N-Inst 与 N-Evid 同噪声留出的适应差也为 0。单道题已经达到满分，干净更新没有正增益，增益保留比例为空。N-Bind 两道源题的反馈都为通过，交换前后学习内容一致。核对两条成功 API 请求后已更正项目的暴露指标，错配的效果读数为空。

代码通过 `scripts/t1_pjy_live.py noise --alfworld-data` 进入。`scripts/_t1_alfworld.py` 接 FlashRSI 环境交互，`src/trustrsi/protocols/studies/noise.py::NaturalNoiseStudy` 读取组别、留出分数和暴露标记。已按原生环境验收，噪声素材和 ACE 批次为 TrustRSI 的开发设置。论文数据与运行入口的未认证访问分别返回 401、404。 [论文数据](https://huggingface.co/datasets/Kirito-Lab/RSE-Bench) · [论文实现](https://github.com/yutao1024/RSEClaw)

## 核对与复跑

| 作业内位置 | 证据 |
| --- | --- |
| `evo-livecode/trust/native/trajectories/` | 源任务、候选改动与原生选择 |
| `evo-livecode/trust/livecodebench-executions.json` | 三条独立留出轨迹和官方判分 |
| `evo-livecode/official-summary.json` | 6 次官方请求的回执 |
| `alfworld-rse/{clean,N-Inst,N-Evid,N-Rec,N-Bind}/trust/` | 训练和冻结留出的逐步动作、版本和判分 |
| `alfworld-rse/arms-verified.json`、`result-verified.json` | 核对原始请求后复算的组别与统计 |
| `alfworld-rse/N-Bind/learning-exposure-check.json` | 两条学习请求中反馈字段相等的核对 |
| `swe-preflight.json` | 两个准确匹配官方角色的 SWE-bench Verified 实例和任务哈希 |

数据可用 `python -m scripts.prepare_t1_native_domains --help` 和对应子命令重建。ALFWorld 使用官方 `0.4.2` 的 `json_2.1.3_tw-pddl.zip` 和官方 `0.2.2` 的 `json_2.1.1_json.zip`。LiveCodeBench 使用固定版本的 `test6.jsonl` 和 `testing_util.py`。重建已逐字节核对两域的任务文件。本地以 `8567c65` 和 `560f02d` 各跑 216 项离线测试，均为 206 通过、10 跳过。147 以 `8567c65` 同样通过。

## 剩余原论文场景

| 工作 | 当前状态 | 剩余验收 |
| --- | --- | --- |
| EvoAgentBench 软件工程 | 147 已加载训练 `sympy__sympy-12096`、留出 `sympy__sympy-13647`，官方 SWE-bench Python 判分器导入成功。本机查到两枚官方 amd64 镜像清单的摘要，147 连接 Docker Hub 超时，当地缓存无这两个镜像。 | 取得固定官方镜像，验证 FlashRSI 原生 patch 采集和隔离判分，再用官方 Flash 跑冻结留出。 |
| EvoAgentBench 信息检索 | 官方训练／测试 ID 清单已校验。 | 安装 BrowseComp-Plus 的固定语料及索引，独立校验答案分和检索召回。若按项目要求用 DeepSeek 作开发判分，另记所用评审，官方脚本默认 Qwen3-32B。 |
| EvoAgentBench 知识工作 | 官方训练／测试 ID 清单已校验。GDPval 公布了题目、参考文件和评分材料。 | 检查适用文档格式，接交付物及独立评审。论文口径需专家盲评，开发时用官方 Flash 的分数单列。 |
| RSE 表格及其他覆盖 | 当前验证了原生 ALFWorld 的开发子集。论文冻结噪声数据尚不可读，147 未找到 LibreOffice。 | 原论文冻结表格任务、对应 LibreOffice 重算和单元格判分。ALFWorld 另补两条反馈实际不同的原生训练记录，验收有实际暴露的 N-Bind。 |

[BrowseComp-Plus 官方运行和评分入口](https://github.com/texttron/BrowseComp-Plus) · [GDPval 官方评分](https://evals.openai.com/gdpval/grading) · [SpreadsheetBench 官方代码](https://github.com/Reality2byte/spreadsheetbench) · [前一轮逐项验收](PJY_T1_LIVE_ACCEPTANCE.md)
