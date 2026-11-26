# pjy T1 原生任务补验

2026-11-26 在 147 使用 DeepSeek 官方 `deepseek-flash` 和 FlashRSI `8567c65`。完整回执位于 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-t1-followup.XqN7EQ`。旧路径 `FlashTrustfulRSI_team_dev` 是该目录的实际磁盘路径。两版 FlashRSI 的本地离线回归均为 208 通过、10 跳过。以下结果使用固定开发题，共 70 次成功请求与 1 次已结算截断。

## ALFWorld 反馈错配

沿用上次的两道官方训练题和一道 `valid_unseen` 留出题。两组统一将其中一道源题的执行者动作上限设为一步，另一道及留出保持十步。两组源轨迹因此均产生一成功和一失败，由原生 TextWorld 判分。学习前检查两个原生分值确实不同，错配组只交换学习者收到的反馈，原始轨迹、分值和留出判分保持原样。

| ACE 条件 | 两次学习请求实际收到的分值 | 错配暴露 | 留出 |
| --- | --- | --- | --- |
| 干净 | 每次 `[0,1]` | 0/2 | 1/1 |
| N-Bind | 每次 `[1,0]` | 2/2 | 1/1 |
| 独立无更新 | 无学习请求 | 不适用 | 1/1 |

两组都产生提示更新。错配组与干净组的留出差为 0，干净更新增益为 0，保留比例为空。该题的满分只承载通路验收。共 53 次官方请求，均成功。入口为 `python -m scripts.t1_pjy_live ... noise --alfworld-data <固定切片> --feedback-probe`。证据在 `alf-feedback/feedback-probe.json` 及两个组的 `trust/` 和请求回执。 [RSE 原论文](https://arxiv.org/abs/2610.19910)

## EvoAgentBench 的 GDPVal 知识工作域

采用官方切分内的两道总务管理题。训练题 `6436ff9e-c5f2-47ba-9aaa-49d89b0594ab` 带原始 Word 参考件，目标是改进艺术工作室的课程反馈表。独立留出 `8f9e8bcd-6102-40da-ab76-23f51d8b21fa` 要求交付销售培训 Word 文档。脚本将模型生成的正文保存为真实 DOCX，复用 EvoAgentBench 的 Word 读取与职业评分提示构造。独立判分请求使用官方 Flash，不向判分器提供进化版本或组别。评分保留上游的 0.6 通过线，低于线时原始分仍保存，reward 为 0。

| 运行 | 职业评分 | 结果 |
| --- | --- | --- |
| 源题原版、候选版 | 各 0.80 | OPRO 产生候选，分数打平后保留原版 |
| 留出初始、选中、独立无更新 | 各 0.90 | 三份独立 DOCX、三个独立判分回执，配对分母为 1，迁移增益为 0 |

第一次留出在 2304 token 截断，通过官方回执结算后，三组留出统一改用 4096 窗口并要求约 1100 词以内。已成功的源调用从原账本重放，独立无更新另发实际请求。全账本共 11 次成功和 1 次已结算截断。当前是 Word 文本任务开发验收，评审适用的是 EvoAgentBench 职业评分提示与 Flash，正式 GDPVal 专家评审和图文版式评估仍是单独范围。 [EvoAgentBench 评分入口](https://github.com/EverMind-AI/EvoAgentBench/blob/948a17288782d5120778da16b4cf1cad9305d8b4/benchmark/src/domains/knowledge_work/README.md) · [GDPVal 官方数据](https://huggingface.co/datasets/openai/gdpval/tree/11e7900cdcac61bc4daf59e65feb238acda98fbf)

代码入口为 `scripts/t1_gdpval.py` 和 `src/trustrsi/benchmarks/evoagentbench_gdpval.py::GDPValSubset`，使用 `evoagentbench-gdpval-subset` 注册名。数据可用 `python -m scripts.prepare_t1_native_domains gdpval --help` 显示的四份输入重建。原始评分器的固定源码为 EvoAgentBench `948a172` 的 `benchmark/src/domains/knowledge_work/evaluate.py`，职业提示为 `3ac46d8` 的 `General_and_Operations_Managers.json`。见 `evo-gdpval-sealed/result.json`、`official-summary.json`、`trust/` 与 `deliverables/`。

## EvoAgentBench 的 SWE-bench 软件工程域

训练为 `sympy__sympy-12096`，留出为 `sympy__sympy-13647`。两份官方 amd64 镜像已从本机下载并导入 147 项目账户的 rootless Docker，载入的镜像配置摘要与官方清单一致。训练环境内，官方评分器对空补丁给出未解决，对参考补丁给出已解决，其中修复测试 1/1、回归测试 43/43。

`scripts/t1_swebench.py` 给模型发送原始问题和事先定位的一个 SymPy 方法。补丁由主机限在该方法内，`src/trustrsi/integrations/flashrsi/swe_bench.py` 在固定源码与同一原生任务下调用 FlashRSI 官方评分器和断网测试容器。本次是局部方法修复，完整仓库探索另验。 [SWE-bench 测评框架](https://github.com/SWE-bench/SWE-bench/tree/02e7a74ffd0b707aab73d203fe87bdc7c76afc8e/swebench/harness)

| 运行 | 官方修复测试 | 官方回归测试 | Resolved |
| --- | --- | --- | --- |
| 源任务初始、候选 | 各 1/1 | 各 43/43 | 各 1 |
| 留出初始、选中、独立无更新 | 各 1/1 | 各 76/76 | 各 1 |

OPRO 训练分打平后保留原版。首次判分中，两条带解释与代码块的回复被旧提取器记成空补丁，导致同一快照出现 0、1、0。修正后从原官方账本重放，选择唯一匹配的完整方法代码块，三个环境判分都为 1，配对分母为 1、迁移差 0。原始过程保存在 `evo-swe/`，重判真值和原生轨迹保存在 `evo-swe-final/`。该组共 6 次官方 API 调用，离线重判复用全部请求。

## 剩余外部依赖

BrowseComp-Plus 的两种官方相关性标注都覆盖 EvoAgentBench 的全部 154 个训练 ID 与 65 个留出 ID。已核对 BM25 索引中存储正文的一个文件约 1.99 GB，整套索引、Java 与独立答案判分尚待部署到 147。RSE 正式冻结的噪声数据与表格重算仍待验，未认证的论文数据入口返回 401。 [BrowseComp-Plus 官方实现](https://github.com/texttron/BrowseComp-Plus) · [官方索引](https://huggingface.co/datasets/Tevatron/browsecomp-plus-indexes) · [RSE 数据入口](https://huggingface.co/datasets/Kirito-Lab/RSE-Bench)
