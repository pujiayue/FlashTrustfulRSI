# PJY 开发验收更新

2026-12-03 03:01 北京时间封存的 v1214 记录中，有 **2,408/3,367 个源组合**完成开发小跑。原生组合完成 1,942/2,730。另有 341 个待修、533 个待首次验收、2 个运行中、83 个结构性不适用。v1216 补充了一个已复算指标，工作簿中 **25,170/44,313 行通过**，比 v1195 新增 9 行。346 个源组合已具备各适用组件的证据。

SpreadsheetBench2 × OPRO × Hermes 完成同一留出题的五个角色执行。初始版两次、选中版两次和冻结对照的原生 reward 都是 0。复核使用原隔离数据缓存，验证了 332 条成功请求及一条原始 HTTP 429 中断。v1216 以原始首轮评分和续跑后的工作簿回执复算 Elicitation。每版各两次独立执行，初始与选中版的 pass@1 和 pass@2 都为 0。两次复核均新增模型调用 0 次。五项门控指标仍缺各自要求的独立配对或原生接纳证据。

147 上的报告、分数与轨迹索引位于 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1214/public/`。最新组件工作簿和额外的复算回执位于其 `post-v1216/` 子目录。原生任务详情和原始记录在同一项目根下的 `pjy-native-context-sheet-opro-hermes-429-v571/runs/dev-dsflash-compose-sheet-opro-hermes-v571/`。

ModularRSI × Claude Code × DeepSearchQA 已在原生环境中零调用复用了三个评分回执、7 条历史回复和 6 条公开检索结果。补跑排在现有三项网页恢复之后，缺失留出仍未验收。EvoPrompt × Codex × EvoAgentBench 推理子集的本轮复放核对了 44/71 条旧请求，第 45 条未通过一致性校验，保持待修。所有在线运行均为官方 DeepSeek Flash 开发任务。
