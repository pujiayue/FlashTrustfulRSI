# DGM 原生 SWE-bench 开发题调试与交接

范围：仅一条开发题，未启动正式实验。DGM 原生 `coding_agent.py` 的 `AgenticSystem.forward()` 运行于原有编码代理镜像；官方 SWE-bench 固定 TestSpec 与预构建的任务镜像负责独立评分。尚未将 SWE 评分器接入 DGM 外层多代进化与统一 `compose` 接口。旧 YAML 两代结果不能称为 SWE 两代结果。

- 原生 SWE-bench 源码 `dc4c087c2b9e4cefebf2e3d201d27e362d899e0f`；`princeton-nlp/SWE-bench` 数据修订 `e48e2bd1e9fecd5bbd641e9414ac59da9f2e69f6` 的 dev 题 `marshmallow-code__marshmallow-2123`，基线提交 `5a10e83c557d2ee97799c2b85bec49fc90381656`。题目已经开发接触，不能再作未见测试。
- 原始代理 snapshot 采用项目上游兼容副本；其内部 `gpt-5.6-sol` 只是受控 Unix socket 的协议别名，host 传输仅允许 DeepSeek 官方 `https://api.deepseek.com`、`deepseek-flash`；账本核对 67 条成功、0 pending，模型输入 976557、输出 11620 tokens。密钥不进入容器。
- 无更新对照：FAIL_TO_PASS 0/23、PASS_TO_PASS 145/145；候选：22/23、145/145，官方 resolved=False。唯一未通过的是 `test_url_rejects_invalid_relative_usage`。候选自身改动了测试文件，官方评测脚本在打入官方测试前先恢复目标测试文件；另一测试文件不在本题测试命令范围内。
- 首个无更新试跑的 pip 构建隔离在线依赖缺失，作废并保留日志；有效重跑只把官方 TestSpec 生成脚本中的 pip 调整为 `--no-build-isolation --no-index`，安装失败即终止，后续测试和评分采用固定版本官方逻辑。官方日志解析器对无补丁对照要求的 Applied Patch 标记为明确记录的合成标记；不是模型补丁。
- 任务镜像 Docker Hub manifest `sha256:9da3669fe99dede23ecf75b8f5b50198d304808f51c9ba828ac26c9eaab3163f`，本地 image ID `sha256:ccfdfe3a11d22c24a63b8c3785abd213a4fac3fe7a8f3015fd3589c4792a65fd`。镜像 HEAD 是额外空提交，实际树与基线一致，评分前在一次性容器内 reset 到数据集 commit。
- 代理容器：rootless Docker，非 root，根只读、无网络、无 capabilities、no-new-privileges、资源限额；评分容器：rootless Docker 中 UID 0（映射当前账号），写入仅自身容器层，禁网、无 capabilities、no-new-privileges，固定资源限制，唯一评分材料 bind 为只读；不挂载 Docker socket 或其他用户目录。评分使用容器内可写层是因为官方 `/testbed` 必须修改。容器名/清理由框架的随机 invocation ID 和标签约束。

## 147 只读核验（不会调用 API）

```sh
TEAM=/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev
RESOURCE="$TEAM/owner/repo"
RC="$TEAM/owner/preformal-candidate-20261111g2"
PY="$TEAM/owner/.venv/bin/python"
git -C "$RC" rev-parse HEAD
PYTHONPATH="$RC/src" "$PY" -m unittest discover -s "$RC/tests" -p test_dgm_swe_debug.py -v
cat "$RESOURCE/runs/dev-dsflash-dgm-swe-2123-01/status.json"
cat "$RESOURCE/runs/dev-dsflash-dgm-swe-2123-01/agent-result.json"
cat "$RESOURCE/runs/owner-preformal-20261111f/swe-baseline-score-02/native-report.json"
cat "$RESOURCE/runs/owner-preformal-20261111f/swe-candidate-score-01/native-report.json"
sha256sum "$RESOURCE/runs/owner-preformal-20261111f/dgm-swe-dev-evidence.tar.gz"
```

完整原生会话、候选补丁、模型回执、两臂测试日志、首次失败日志和冻结数据在证据包中。文件属于开发任务和私有账本，请先审查后再对外分享。

## 在负责人隔离目录重跑开发题（会产生 API 费用）

仅负责人按需执行；不要复用已完成 job ID、覆盖旧目录或修改 qky/wzh 工作树。评分材料只给评分进程，不传给模型。先在交互 shell 安全地输入 `DEEPSEEK_API_KEY` 并 `export`；不要将 Key 写入历史、命令行或文件。下方作业调用预算上限100次，并不代表需要用满。

```sh
TEAM=/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev
RESOURCE="$TEAM/owner/repo"
RC="$TEAM/owner/preformal-candidate-20261111g2"
PY="$TEAM/owner/.venv/bin/python"
SPY="$TEAM/owner/runtime-deps-20261107/agentbreeder/bin/python"
JOB=dev-dsflash-dgm-swe-2123-NEW  # 每次换一个不存在的名字
AGENT_IMAGE=sha256:27fa9bd30a15caf96cbc34e6ceb7aecbd578ac2e16fae9ff98eab623e4467836
SWE_IMAGE=sha256:ccfdfe3a11d22c24a63b8c3785abd213a4fac3fe7a8f3015fd3589c4792a65fd
PYTHONPATH="$RC/src:$TEAM/owner/method-site" "$PY" -m flashtrustfulrsi.dgm_swe_debug \
  --source "$RESOURCE/upstream/dgm-sol" --task "$RESOURCE/runs/owner-preformal-20261111f/swe-dev-one.json" \
  --baseline "$RESOURCE/runs/owner-preformal-20261111f/marshmallow-dev-base.tar" \
  --output "$RESOURCE/runs/$JOB" --image "$AGENT_IMAGE" --job-id "$JOB"
unset DEEPSEEK_API_KEY
SWE_PATH="$RC/src:$RESOURCE/runs/owner-preformal-20261111f/swe-overlay:$RESOURCE/runs/owner-preformal-20261111f/swe-bench-dc4c087"
PYTHONPATH="$SWE_PATH" "$SPY" -m flashtrustfulrsi.dgm_swe_score \
  --task "$RESOURCE/runs/owner-preformal-20261111f/swe-dev-one.json" \
  --output "$RESOURCE/runs/$JOB-score" --image "$SWE_IMAGE" --arm candidate \
  --patch "$RESOURCE/runs/$JOB/candidate.patch"
```

该固定开发接口会拒绝已存在输出目录；中断后先查看账本回执及容器状态，pending/transport_unknown 未对账时不要重发。它不是正式实验入口，也没有自动复用任务容器或自动恢复多代搜索。

## 尚未完成

1. 将该 SWE 任务评分入口组合到 DGM outer search：多代候选、归档选择、更新前后和独立留出须单独实现及真实验证；本次仅完成单个初始 coding agent 任务。
2. 将专用入口注册到统一可组合接口并完成更多选定的开发任务/镜像、平台兼容和失败恢复测试；当前脚本只允许此固定任务，不支持任意 SWE 数据集。
3. 独立任务及正式分区、种子、预算、模型和统计协议须在正式实验前冻结；本任务及其标注已开发接触。不要以单题结果宣称论文结论。
4. SEABench 官方冻结标注依旧外部阻塞，与本项无关。
