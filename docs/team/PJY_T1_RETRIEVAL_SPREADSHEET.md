# pjy T1 检索与表格验收

本批作业目录为 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-browseplus`。使用固定版 FlashRSI `8567c65` 与 DeepSeek 官方 `deepseek-flash`，共 27 次成功请求。数据、判分回执和模型轨迹存于项目账户目录。固定小样本只用于开发验收。两版 FlashRSI 的本地回归和 147 的固定版回归均为 209 通过、10 跳过。

## EvoAgentBench 的 BrowseComp-Plus 检索域

本批冻结官方训练题 `106` 和独立留出题 `70`。源题与留出题的文件、真实答案和证据标签分别载入，两个 `Task` 只向执行者提供题面。OPRO 在源题产生并评分候选提示。随后分别冻结初始、原生选中和独立无更新版本，再执行同一留出题。答案交给独立调用的 DeepSeek Flash，复用 EvoAgentBench 的标准评分提示和解析入口。 [EvoAgentBench 检索域](https://github.com/EverMind-AI/EvoAgentBench/blob/948a17288782d5120778da16b4cf1cad9305d8b4/benchmark/src/domains/information_retrieval/README.md)

检索使用公开发布的完整 BrowseComp-Plus BM25 索引，Anserini 固定为 1.2.0。执行者最多搜索三次，每次返回五份、每份最多 4000 字符的文本。判分记录答案正确与否，以及已检索的去重文档命中多少官方证据文档。证据召回的训练与留出分母分别为 12 和 11，金标答案文档召回分母分别为 2 和 1。EvoAgentBench 发布的默认配方使用 Qwen3-Embedding-8B FAISS，本批固定采用官方 BM25 配方以便 147 无需 GPU 部署。 [BrowseComp-Plus 判分口径](https://github.com/texttron/BrowseComp-Plus/blob/046949032b0328319cc9a02663a759ec601d9402/scripts_evaluation/evaluate_run.py) · [官方 BM25 索引](https://huggingface.co/datasets/Tevatron/browsecomp-plus-indexes/tree/b3f37f70c33829eb09d04784a54277a31871fd63/bm25)

`src/trustrsi/benchmarks/evoagentbench_browseplus.py::BrowsePlusSubset` 负责划分校验、原生 Benchmark 注册与执行回执计分。`scripts/t1_browseplus.py` 负责有界工具调用。原始数据加载脚本只投影官方 Parquet 的 ID、题面和答案三列，并核对两个官方 qrels 文件的 SHA-256。通过 `python -m scripts.prepare_t1_browseplus --help` 和 `python -m scripts.t1_browseplus --help` 可查看复跑参数。Java 位于作业目录的 `java/`，Anserini 位于 `anserini.jar`，JPype 位于 `deps/`。每次打开索引前校验完整索引文件和索引清单。

| 版本与任务 | 实际搜索 | 去重文档数 | 证据命中 | 金标答案文档命中 | 答对 |
| --- | --- | --- | --- | --- | --- |
| 源题 106 · 初始 | 3 | 12 | 0/12 | 0/2 | 0/1 |
| 源题 106 · 候选 | 3 | 13 | 0/12 | 0/2 | 0/1 |
| 留出 70 · 初始 | 3 | 15 | 0/11 | 0/1 | 0/1 |
| 留出 70 · 原生选中 | 3 | 14 | 0/11 | 0/1 | 0/1 |
| 留出 70 · 独立无更新 | 3 | 15 | 0/11 | 0/1 | 0/1 |

OPRO 产生了候选，训练评分打平后保留初始版本。迁移差为 0，分母为一对留出任务。所有五条轨迹都完成实际检索和独立判分。首条 DeepSeek 回复一次返回多个搜索请求，适配器现按三次总搜索上限逐条回传，复用首条已结算请求。24 次官方请求均成功，完整回执和版本轨迹在 `evo-browseplus-final/`，原请求账本在 `evo-browseplus/provider/`。用原账本完全离线复播获得相同迁移读数，见 `evo-browseplus-replay/`。题面、答案和文档正文留在服务器，报告提供不含正文的证据索引。

单独的验收对照核实源题的两个金标文档都在索引中。从其中一个文档抽取文字构造已知命中查询，该文档原生排名第 1。独立判分模型分别把参考答案判对、把无答案回复判错。两条模型回执与文档排名见 `browseplus-controls/controls.json`。这些对照未进入 OPRO 学习或留出评分。

## RSE 表格评分运行时

147 的项目账户 rootless Docker 已构建 `trustrsi-rse-office:pjy-20261126`，镜像为 `sha256:354704416817c6660606f93503c13fcef7bd7d896ddd72794924c57de660d4ca`，包含 LibreOffice 25.2.3.2。构建配方在 `docker/rse-spreadsheet.Dockerfile`。重算容器断网，只看到本次输入和输出工作目录。原始 SpreadsheetBench 官方评分器固定为 `49b73a9` 的 `evaluation/evaluation.py`。

| 公开任务 49801 的 workbook | 判分对象 | 官方结果 |
| --- | --- | --- |
| 输入文件 | C1 原始单元格 | 0 |
| 官方参考 | 参考文件 C1 经重算 | 1 |
| DeepSeek 候选 | API 生成的公式写入 C1，经重算 | 1 |

一次官方调用，三个基础控制和 XLSX 输出见 `spreadsheet-probe/`。脚本 `python -m scripts.t1_spreadsheet_probe --help` 支持 `--offline` 只运行对照。该包来自公开的 SpreadsheetBench Verified 400 题发布，所选一题用于验证公式写入、重算、按目标格评分。随后已通过组织成员公开归档取得论文的冻结切分和成对噪声，见 [RSE-Bench 冻结表格配对验收](PJY_T1_RSE_N80.md)。此前的 ALFWorld 噪声对照仍见补验记录。 [公开工作簿](https://huggingface.co/datasets/KAKA22/SpreadsheetBench/tree/ab0b742b0fc95b946f212d80ac7771b5531272e4) · [SpreadsheetBench 官方判分源码](https://github.com/RUCKBReasoning/SpreadsheetBench/blob/49b73a94775fb489063f60ca1865e3a650079a79/evaluation/evaluation.py) · [RSE 论文及数据链接](https://arxiv.org/html/2610.19910v1)
