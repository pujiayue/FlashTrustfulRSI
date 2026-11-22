# T1 三套 Benchmark 扩大开发验收

本配方沿用 147 的 MiniAgent 隔离容器与 DeepSeek 官方 `deepseek-flash`。14 种方法统一使用已验收的 FlashRSI 当前版 `560f02dfaa415be808647ae4c70d149423879cba`。沿用上一轮各一题的 HotpotQA 训练与开发输入，扩大的是独立留出部分。

| Benchmark | 本轮固定留出 | 原生判分 |
|---|---|---|
| HotpotQA | FlashRSI 从官方训练划出的开发分片。桥接和比较题各 2 道，排除上轮使用的题 | EM、F1 |
| MuSiQue-Ans | 公共 dev。两跳 1 道、三跳 2 道、四跳 1 道，排除上轮使用的题 | EM、F1 |
| AIME 2025 | 固定版本的过往竞赛题。按任务 ID 的哈希顺序选 4 道，标为开发切片 | 整数准确率 |

抽样规则先锁定，选题时不使用模型输出。HotpotQA 的最终保留分片不参与本轮。AIME 作为数学领域对照，复用 FlashRSI 原生 Benchmark。进入本轮开发数据的具体任务 ID 和 SHA-256 写入 `data/receipt.json`，并用不同的文件加载优化器和独立审计。

AIME 留出阶段使用固定的无工具、只输出最终整数的运行配置。DeepSeek 的 JSON 答案通过后转成原生判分器接受的方框整数，原响应 ID 保留。初始版、新版、无更新版和固定重试执行同一配置。这样可以单独验收整数判分，避免长解题输出被截断而中断整组审计。

每种方法使用 41、42 两个运行标识。原生算法提供 seed 时使用对应值。每份留出集对初始版和最终选中版各独立跑两次，对无更新版独立跑一次，并在实际接纳时补测第一个检查点。两次完整进化支持重跑波动统计。固定版重试在原 HotpotQA 开发题上选首答或多数一致策略，再用锁定策略评三套留出。固定版和进化臂沿用相同的 200 请求上限及输入输出上限，实际使用量另列。相同起点、题集、容器和预算的运行共享独立对照。

## 启动与核验

在 147 选择新的项目运行目录，使用能同时导入 FlashRSI、本工具库和 `pyarrow` 的已有项目 Python 环境。`T1_SMOKE_DATA` 指向上轮已经固定的 `data` 目录，`T1_HOTPOT_PREPARED` 指向含 `dev.parquet` 和分片 `manifest.json` 的目录。`T1_MUSIQUE_DEV` 指向原始固定的公开 dev 文件。`T1_AIME_LOCAL` 指向从固定数据版本下载的 JSONL。DeepSeek 凭据由宿主环境传入。

```bash
python scripts/prepare_t1_expanded.py --root "$T1_RUN_ROOT" \
  --smoke "$T1_SMOKE_DATA" --hotpot "$T1_HOTPOT_PREPARED" \
  --musique "$T1_MUSIQUE_DEV" --aime "$T1_AIME_LOCAL" \
  --aime-sha256 "$T1_AIME_SHA256"

python scripts/t1_live_smoke.py --root "$T1_RUN_ROOT" official-preflight
python scripts/t1_live_smoke.py --root "$T1_RUN_ROOT" --image "$T1_MINIAGENT_IMAGE" \
  batch --batch expanded --seeds 41 42 --workers 6
python scripts/t1_live_smoke.py --root "$T1_RUN_ROOT" --image "$T1_MINIAGENT_IMAGE" \
  retry --job expanded-fixed --reference expanded-ace-41
python scripts/t1_expanded_scores.py "$T1_RUN_ROOT"
```

输出 `expanded-scores.md` 和 `expanded-scores.json`。报告从可核验轨迹和官方请求回执计算。缺失或失败的运行不填成绩。AIME 和两套问答均检查原生模型输出、原生判分、角色与版本哈希。提交结果前核对 14 种方法、每种两次完成作业、三套留出各 4 题，以及同预算对照覆盖情况。

来源：[FlashRSI](https://github.com/RUC-NLPIR/FlashRSI) · [HotpotQA 固定版本](https://huggingface.co/datasets/hotpotqa/hotpot_qa/tree/1908d6afbbead072334abe2965f91bd2709910ab) · [MuSiQue-Ans 固定版本](https://huggingface.co/datasets/bdsaglam/musique/tree/22873a405dd809893b22ada0b499299fb612d2df) · [AIME 2025 固定版本](https://huggingface.co/datasets/math-ai/aime25/tree/563bb8404243c5f09de6ec262f2db674fe5bce9b)
