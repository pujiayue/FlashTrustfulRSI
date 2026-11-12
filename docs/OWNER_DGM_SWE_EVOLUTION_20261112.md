
## 最新更正：原生选择器回退，非完整验收通过
历史 job02 exit 0、1164 条供应商成功回执仍属实，但两条 selected 开发留出轨迹均出现 `Error in score_tie_breaker: Error code: 400`。原生 o1 别名未适配，网关拒绝后算法吞错并回退首候选。内部 test_report 为空，内部0分不能解释为有效测试失败。官方独立测试数字保留，新的集成验收必须标记 incomplete / fallback_affected。原始回执、冻结源和结果未改。严格别名映射和失败门禁已修复，尚未真实模型重验。三个开发任务不能再作为未见留出。

# DGM × SWE-bench 两代开发调试交接

本节记录已完成的 job02 开发调试及随后零模型调用集成验收。正式实验尚未启动。

## 系统边界

- `dgm_swe_loop.py` 连接原生 DGM `DGM_outer.py` 的 `main`、`choose_selfimproves`、`filter_compiled`、`update_archive`，并将原始外循环的自改进和评估边界适配为隔离代理、原生 SWE TestSpec/评分器；不是直接执行原始会清理全局容器的 harness。
- 原生 SWE 编码代理由 `dgm_swe_loop_entry.py` 在只读、非 root、无网络容器执行，凭据只留在宿主的官方 DeepSeek 传输层。评分使用独立官方任务镜像，rootless Docker 中 UID 0、无 capabilities、无网络、无宿主写入挂载，复制写入容器层，具有 CPU、内存和 PID 限额。
- 只读开发协议：训练任务 marshmallow-2123；留出 marshmallow-1810 与 1702。训练过程接触训练日志和测试反馈，留出数据在本次归档选择封存后才提供给推理和评分。题目属于 SWE-bench dev，已经开发接触，不可称正式未见测试。
- `development.py` 提供 `debug ... --profile dgm-swe-dev`；`recipes prepare/run/inspect` 冻结代码、输入哈希、镜像 ID、端点及模型。SWE 报告通过 `dgm_swe_audit.py` 映射为共享 `AuditContext` 和 `NativeUtilityEvaluator`；`compose audit-dgm-swe --source-run ...` 可在作业完成后零 API 重新审计。它使用同一被动评分插件协议，不将 DGM 伪装为 FlashRSI 原生 Snapshot，也不证明安全性。
- 原始训练题基线代理 `dev-dsflash-dgm-swe-2123-01` 复用前核对源码文件哈希、任务基线、原生补丁与评分及完成账本；其 67 条历史请求不计入新作业。新作业每个代理调用限制 512 次，总限制 2400 次；若触顶或发现被原生代理吞掉的推理错误，则作业失败，不能把部分补丁当完整候选接纳。

## 当前作业和失败记录

`dev-dsflash-dgm-swe-loop-01` 因 120 次单代理上限造成原生代理吞掉网关错误而判无效；仅项目专属容器被停止。157 条官方调用成功且全部结算，无 pending；保留完整原始轨迹，禁止复用该作业 ID 或将其归档分数作为有效比较。

`dev-dsflash-dgm-swe-loop-02` 已完成：exit0、1164次请求全部success，无pending/failed。两代训练resolved分别true/false，归档含initial与两候选，留出前选择candidate-0000。训练初始F2P22/23、第一代23/23，P2P均145/145；第二代只新增测试文件，不能称运行行为改善。留出1810两版本均解决；1702初始解决、选择版本未解决，F2P28/28→14/28，P2P71/71保持。2题结果不足以建立统计泛化结论。

完整141文件轨迹归档已与147逐文件哈希匹配。本次数据已开发接触，不得在后续调整算法后仍称未见留出。新被动审计模块仅报告日志标记；两条selected轨迹的内部3次评分均0，最终选第1次，不等于内部验证通过。统一 `compose audit-dgm-swe` 现检查配对测试身份、重复/冲突、resolved一致性和封存标记，并输出尝试诊断；已对147原作业成功只读运行。

原生 Bash 工具对 heredoc 拼接标记的缺陷导致长时间等待。另有独立的 `owner/dgm-swe-bash-adapter-20261112` 实验分支，只在一次性容器副本中调整换行；147 无网络容器验证约 0.2 秒完成，但上述 job 02 并未使用此补丁，不能混淆两种配置。这个分支采用重新评估初始代理，避免将不同行为的基线混作配对。

## 147 只读状态命令

```sh
TEAM=/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev
ROOT="$TEAM/owner/repo"
RC="$TEAM/owner/dgm-swe-dev-20261112"
PY="$TEAM/owner/.venv/bin/python"
JOB=dev-dsflash-dgm-swe-loop-02
cat "$ROOT/runs/$JOB/status.json"
cat "$ROOT/runs/$JOB/output_dgm/native/dgm_metadata.jsonl"
"$PY" -m sqlite3 "$ROOT/runs/$JOB/provider/deepseek-debug.sqlite3" \
  'select status,count(*) from calls group by status'
cat "$ROOT/runs/recipe-control/$JOB/receipt.json"  # 仅完成后存在
PYTHONPATH="$RC/src:$TEAM/owner/method-site" "$PY" -m flashtrustfulrsi \
  compose audit-dgm-swe --source-run "$ROOT/runs/$JOB"  # 仅完成后执行；不调用模型
```

正在运行时不要更改 `RC` 代码、任务输入、图像或 prepared 配方；pending 或 transport_unknown 必须先核对，不能盲目重发。不要把用户密钥写入文件、命令参数或容器。qky/wzh 各自目录保持独立，本次不修改。

## 完整验收所需证据

需检查两代 metadata 和父子关系、每个候选的非空源代码差异、原生训练评分、选中快照先于留出被封存、两道留出的 initial/selected 原生评分与对应完整轨迹、所有回执终态，以及公共被动评分与原生报告重新计算一致。如果 final selected 与 initial 相同，结果是同一快照的随机对照，不能当作更新因果效应。首次失败需与后续有效作业的物理调用分开计数。

完整原论文规模、多种子、多模型、匹配预算、各种 benchmark/harness 组合和正式 T1–T6 不在本调试完成范围。SEABench 的官方冻结标注仍为外部阻塞。

## 新独立集成候选

本地 owner/offline-audit-20261112，3653b0d；147 owner/offline-audit-20261112-3653b0d。历史运行绑定的d07d232不变。不要将新审计器或Bash兼容测试说成已用于原作业。

Bash对照测试使用已固定镜像、无网络只读容器，无模型网关：原始heredoc和尾部注释在0.8秒测试上限超时，修正约0.2秒返回；普通和多行命令一致通过。该证据证明运行时协议兼容，不代表修正后的真实模型实验已运行。
