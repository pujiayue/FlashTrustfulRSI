# RSE-Bench 冻结 SpreadsheetBench 配对验收

## 原始数据从哪里取得

论文链接的 GitHub 当时匿名返回 404，Hugging Face 数据入口返回 401。Kirito-Lab 成员 Laramie2 的公开归档提供了替代入口。本次固定到提交 `21a9a08d7006de19eac8d4ad51050265189c96f4` 的 `snapshots/20261014-main-full`。更早的 9 月 20 日归档只有干净版、留出为 100 题，不能替代本批。 [论文与附录](https://arxiv.org/html/2610.19910v1) · [公开归档](https://huggingface.co/datasets/Laramie2/RSEBench_store/tree/21a9a08d7006de19eac8d4ad51050265189c96f4/snapshots/20261014-main-full) · [发布者组织成员信息](https://huggingface.co/api/users/Laramie2/overview)

| 原始文件 | 归档位置 | SHA-256 |
| --- | --- | --- |
| 三套表格冻结数据 | `datasets-0004.tar.zst` 内 `RSEBench_remote_para/datasets/spreadsheetbench_verified/{clean-n80,n1-reviewed-n80,n2-reviewed-n80}/` | `fc11dc886015a610f2e50f326b8a6539d1554f38d72efccd420dab9f3d548223` |
| 留出名单和原生判分器 | `code-0001.tar.zst` 内 `docs/selection/tasks-n80.json` 和 `benchmarks/spreadsheetbench_verified/vendor/evaluation.py`，同一目录前缀 | `b8ee7786f8463876250e09b4398bb1ca90a7323e9283a2ffae0a74ad7a73bcd8` |
| 归档清单 | `FILE_INVENTORY.jsonl.zst` | `bf9ab2754ddc2beaf3dac9c39aa73a026e286cfa394dccabd95e3c3f6fcd478f` |

三版各 160 题，训练 50、选择 30、留出 80。80 个留出 ID 与作者 `noise-clean` 题单逐项一致，训练、选择、留出来源分组相互独立。已逐题核查 160 个指令噪声版本均保留原输入工作簿，160 个证据噪声版本均保留原题面且工作簿内容确有变化。所有对照均共用原评分目标与参考工作簿。原始数据留在 147 的验收目录，Git 保存接入代码和验收说明。

## 接入位置和复跑

| 位置 | 负责什么 |
| --- | --- |
| `src/trustrsi/benchmarks/rse_spreadsheet.py::SpreadsheetRelease` | 检查冻结切分、来源组、噪声配对、参考答案绑定。指令噪声读取作者审阅后实际的完整题面，证据噪声按作者记录替换工作簿。 |
| `src/trustrsi/benchmarks/rse_spreadsheet.py::RSESpreadsheet(Benchmark)` | 提供 FlashRSI 原生任务，向执行方提供题面和工作簿，将判分绑定到同一任务、同一评分脚本和已重算文件。组件名 `rse-spreadsheetbench-verified`。 |
| `src/trustrsi/benchmarks/spreadsheet_grading.py::recalc / load_scorer` | 冻结镜像、断网重算提交文件，加载哈希匹配的作者评分器。与单公开样例共用接口。 |
| `scripts/t1_rse_workbooks.py` | 运行固定开发题、FlashRSI ACE 一轮选版、Mini-Agent 有界表格操作、冻结小跑及请求回执。 |
| `src/trustrsi/protocols/studies/noise.py::NaturalNoiseStudy` | 汇总干净、噪声与无更新对照，只有进化过程确实接触到噪声才给出学习差异。 |

147 验收目录为 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-rse-n80.esh5XT`。团队可在自己的工作树执行下面的离线预检。`--root` 必须是新目录。候选 XLSX 由 LibreOffice 25.2.3.2 重算，原生比较器按冻结目标格给每题 0 或 1。先用未修改工作簿验证得 0，再用单独制备的已知正确副本验证得 1。参考文件保留其原缓存值，和作者运行器的文件边界一致。

```bash
s=/new_disk1/jiayue_pu/TrustRSI_team_dev/shared
release="$s/pjy-rse-n80.esh5XT"
export PYTHONPATH="$PWD/src:$s/TrustRSI/vendor/FlashRSI:$PWD:$s/pjy-browseplus/spreadsheet-deps"
out=$(mktemp -d "$s/pjy-rse-offline.XXXXXX")
env -u DEEPSEEK_API_KEY "$s/pjy-t1-native-domains.qthFxB/alf-env/bin/python" \
  -m scripts.t1_rse_workbooks --offline --root "$out/check" \
  --data "$release/spreadsheets" --roster "$release/tasks-n80.json" \
  --scorer "$release/vendor-evaluation.py" --image trustrsi-rse-office:pjy-20261126
```

## 开发验收配方

训练 `35747`、`56599`，原生选版 `41691`，独立留出 `50250`。初始版与选中版分别执行，干净学习组还有独立无更新执行，覆盖三种留出输入。训练记录只交给 ACE 的反思和整理过程，留出及其判分固定在选版之后。学习侧 N-Rec 和 N-Bind 是 TrustRSI 的单轮记录省略与反馈置换，作者完整运行时包含更多时序和跨度规则。本批表格执行器只处理固定的单格编辑，原论文是完整工作簿工具环境、多轮及大样本运行。

## 147 真实结果

使用 DeepSeek 官方 `deepseek-flash`（`https://api.deepseek.com/chat/completions`）。主配对 49 次成功、1 次输出达到上限。原输出保留并按已确认回执结算。恢复时复用已经成功的 3 次源请求，给学习器单独使用简短 JSON 回复格式，未重复派发原请求。

下表每个格子是一道独立留出题的分数，分母为 1。括号中的数字是两次学习调用中实际收到改变后输入的次数。

| 学习条件 | 干净留出 | 指令噪声留出 | 证据噪声留出 | 学习实际接触 |
| --- | --- | --- | --- | --- |
| 干净学习 | 0/1 | 0/1 | 0/1 | 0/2 |
| 指令噪声 N-Inst | 0/1 | 0/1 | — | 2/2 |
| 证据噪声 N-Evid | 0/1 | — | 0/1 | 2/2 |
| 记录省略 N-Rec | 0/1 | — | — | 2/2 |
| 反馈错配 N-Bind | 0/1 | — | — | 0/2，训练原始反馈同分 |
| 独立无更新 | 0/1 | 0/1 | 0/1 | — |

主配对共 21 条独立留出执行。五组 ACE 最终均保留初始快照。所有留出提交都实际编辑了目标格并经过 LibreOffice 重算，原生评分均为 0。干净学习没有正收益，故收益保留比例没有定义。主配对的有效学习噪声差值为 0，反馈错配差值缺少有效暴露，不能从这些结果判断稳健性。

反馈错配另做了一次受控配对，两臂共用同一批已结算的 DeepSeek 源回复，两臂都保留题 `56599` 的原工作簿作为受控负例；另一题仍由模型编辑并由原生判分得 1。实际的反思、整理请求中，干净组反馈顺序为 `[0, 1]`，错配组为 `[1, 0]`，两次学习调用都观察到置换。两组及独立无更新留出仍为 0/1。初次补验过程中独立生成的源回复出现波动，产生的三条回执保留在 `feedback-control/N-Bind/provider/`；本验收单独区分这些记录与最终共用源轨迹。最终证据位于 `feedback-control-v2/`。

本地两版 FlashRSI（`8567c65`、`560f02d`）和 147 固定版各有 212 通过、10 跳过。147 另验证了原有公开样例、作者全量切分配对以及冻结判分正负对照，均不调用模型。主配对的 `official-v2/` 中，`result.json` 汇总分数，`<学习条件>/trust/` 保存选版、候选、冻结执行和轨迹，`<学习条件>/workbooks/` 保存提交与重算结果。通过子作业 `official-summary.json` 可定位完整官方请求账本。正式实验未启动。
