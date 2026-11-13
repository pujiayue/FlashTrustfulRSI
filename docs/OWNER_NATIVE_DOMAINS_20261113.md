<!-- FLASHRSI_MAINLINE_SCOPE_20261113 -->
当前范围已调整：以FlashRSI原生算法、Benchmark、Harness为主线，十三篇工作提供可信组件；SICA／DGM／HyperAgents及其他原论文系统保留为可选校准，不再将其全部原生任务域复现作为默认发布门槛。以下旧开发检查点与真实证据保留，不与主线组合验收混算。具体保留／泛化／适用条件见 [十三篇集成取舍](PAPER_TO_FLASHRSI_SELECTION_20261113.md)。

# pjy 原生任务域补齐与交接（2026-11-13）

本次继续泛化方案之前的负责人范围，仅使用147普通账号、项目独立目录、官方DeepSeek `deepseek-flash`。所有新作业均已终态，未启动正式实验；qky、wzh与其他用户的数据、环境未修改。新增的是原生任务入口与开发验收，完整负责人集成仍未总验收。

## 本次实际完成

|项目|真实执行与结果|解释边界|
|---|---|---|
|SICA原生文件编辑|原生生成器从公开requests的200条提交历史中生成16个编辑样本，确定性选2题；调用原生题目构造、Git检出、Agent.exec和独立score_problem。初始版／已有G2各跑2题，4次原生分数均1，4份文件均与原Git目标字节相同。|版本文件14行、conftest.py 67行；原任务直接给出目标内容，评价文件编辑正确性，不证明漏洞修复、安全提升或完整工程能力。|
|SICA源版本|复用已完成的verify04-clean两代七步与原生归档选择，选中G2；文件编辑题不进入这次选代。|本轮新增元改进调用0；这是已有快照转到原生任务域的小跑，未在此域重新完成两代搜索。|
|SICA环境修正|缺GitPython、diff-match-patch、jsonlines等依赖，已在独立派生镜像中离线补齐；未改宿主共享环境。所有角色收到相同的/tmp/task目录说明，原生题目内容保持。|第一轮未说明实际目录，G2扫描根目录触发660秒外层时限，保留failed原作业；没有将超时记作任务0分或安全。|
|HyperAgents原生论文评审|从原仓库711行公开CSV中按标签各选最短的合格论文，调用原生输入格式；3个快照×2篇，原生report均0/2。|初始、原归档选中、最后生成三个角色分开。原选择仍为initial，未将最后候选伪装成选中；未在新域进行元搜索。|
|HyperAgents格式修正|原版harness用pandas对象列写CSV。首次适配额外要求字符串而中断，修正为原生序列化，字典／None等不提取标签、不修复预测，按原报告计错。|首次2条已结算回执及缓存原样复用；续作只新增4条调用，不能重复计数。任务路径跑通，任务能力仍不足。|
|回归与证据|147最新全套222项：206通过、16可选跳过；9项新测试通过。归档160文件逐个SHA核验；另核对4个输出原始字节、隐藏标签边界和全部111条官方物理回执。|可选跳过有外部研究依赖；不能宣称全部可选方法执行通过。|

## 真实作业与回执

|作业|状态|本作业新增物理调用|结果|
|---|---|---:|---|
|dev-dsflash-sica-fileedit-curate01|curation完成|0|原生生成16条编辑记录，原记录保留。|
|dev-dsflash-sica-fileedit-preflight01|preflight_passed|0|2题检出一致；无修改评分0、目标内容评分1。|
|dev-dsflash-sica-fileedit-live01|failed|37|第一题初始版完成；G2目录扫描超时，缺终态原生日志，不伪造完整结束。|
|dev-dsflash-sica-fileedit-live02|completed|68|2题×2版本完整提交、导出与独立评分通过。|
|dev-dsflash-hyper-paperreview-live01|failed|2|模型返回对象，适配器的额外字符串限制导致中断；两条均已结算。|
|dev-dsflash-hyper-paperreview-live02|completed|4|复用旧2条初始角色，再新增4条；三角色均0/2。|

合计新增111条物理调用，均成功结算，新增pending=0。原job03的未知请求仍保留全额预留、不重发。沿用原20CNY共享范围，当前计入5.9613756CNY、剩余14.0386244CNY，含旧未知预留；此为响应usage与保留预留的账本口径，非商户账单证明。没有扩额。

## 集成到哪里，用户怎样使用

1. `sica_fileedit_debug.py`负责公开开发数据验证、冻结源快照、原生任务执行与独立评分；`sica_fileedit_entry.py`只在受限容器中运行原SICA任务和题目准备。新旧快照共用题目、目录说明、镜像与官方模型。原生生成器的GitPython去掉末尾换行，适配器保留此语义，另存原Git SHA；原生exact_match=False而git_target_exact_match=True的差别如实报告。
2. `hyper_paperreview_debug.py`通过已有`run_hyper`调用原TaskAgent，不改变原生选代；原`domains/paper_review/utils.py`构造输入，原`domains/report.py`评分。候选代码只在容器执行；确定性的可信评分代码在147现有owner Python+pandas中运行，只读固定上游文件、写本作业目录。给代理的输入只有domain、paper_text，含outcome的CSV未进入执行容器。
3. 两个新入口已加入已有统一官方调试入口：`debug --profile sica-fileedit`、`debug --profile hyperagents-paperreview`。它们是原生任务域适配，未新增可信属性或假称全通用组合插件。现有FlashRSI的13方法／30 Benchmark／7 Harness注册表未重建，也没有据此宣称全组合运行认证。
4. 真实调用全部绑定同一个现有owner共享现金范围；底层无绑定时拒绝发网。仅限官方地址与固定`deepseek-flash`。宿主持有Key，容器仅见推理socket和no-secret占位符；没有写入Key或放开容器网络。

## 147目录、环境与可直接执行的命令

登录仍用`ssh gaoling_147_vpn`，普通账号`jiayue_pu`，Docker context=`rootless`，镜像和临时容器均为负责人项目所有。CPU=1、内存1024MiB、PID=64、无网络、根只读、非root65534、无cap；仅/tmp可写且有容量限制。未使用sudo、未清理其他容器或镜像。

|用途|绝对路径／固定标识|
|---|---|
|数据与运行工件根目录|/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/owner/repo|
|宿主Python|/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/owner/.venv/bin/python（3.12）|
|只读研究依赖|/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/owner/method-site|
|SICA成功作业源码|/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/owner/pjy-sica-fileedit-context-20261113（c4139b2）|
|最新合并的负责人源码|/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/owner/pjy-hyper-paperreview-fixed-20261113（24af3bd）|
|数据、镜像构建、测试与证据包|/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/owner/sica-fileedit-20261113|
|SICA原生任务派生镜像|sha256:d5ec441e6c73d7d3acc91a190621f2b7343920db93f22dc05f8b4ff3eff76ee2|
|Hyper已有冻结镜像|sha256:27fa9bd30a15caf96cbc34e6ceb7aecbd578ac2e16fae9ff98eab623e4467836|
|requests公开源HEAD|3c7baaa05ab4aa49cc819ce3a819d260de19c157；浅历史200提交|

先只读结果，既有作业不要重发：

```sh
cd /new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/owner/repo
export PYTHONPATH="$PWD/../pjy-hyper-paperreview-fixed-20261113/src:$PWD/../method-site:$PWD/upstream/RUC-NLPIR-FlashRSI-8567c65"
../.venv/bin/python -m json.tool runs/dev-dsflash-sica-fileedit-live02/result.json
../.venv/bin/python -m json.tool runs/dev-dsflash-hyper-paperreview-live02/result.json
```

只生成计划，不调用模型、不改旧结果：

```sh
../.venv/bin/python -m flashtrustfulrsi.cli debug plan --profile sica-fileedit \
  --root "$PWD" --job-id dev-dsflash-sica-fileedit-plan01 --mode run \
  --repository "$PWD/../sica-fileedit-20261113/requests" \
  --corpus "$PWD/../sica-fileedit-20261113/file_edits.json" \
  --checkpoint "$PWD/runs/dev-dsflash-sica-twins-verify04-clean" \
  --image sha256:d5ec441e6c73d7d3acc91a190621f2b7343920db93f22dc05f8b4ff3eff76ee2
../.venv/bin/python -m flashtrustfulrsi.cli debug plan --profile hyperagents-paperreview \
  --root "$PWD" --job-id dev-dsflash-hyper-paperreview-plan01 \
  --checkpoint "$PWD/runs/dev-dsflash-hyper-01"
```

零API回归的准确环境：

```sh
FTRSI_SOURCE_ROOT="$PWD" FTRSI_SICA_UPSTREAM="$PWD/upstream/sica-sol-meta" \
  ../.venv/bin/python -m unittest discover -s ../pjy-hyper-paperreview-fixed-20261113/tests
```

真实新增小跑需独立新job-id、先核对原回执、明确任务与预算；仅在执行进程临时注入`DEEPSEEK_API_KEY`。上面已有job-id已终态，禁止当作重跑命令再次提交。新`run`入口遇到既有目录会拒绝。不要重跑collect.py：该脚本创建一次性冻结证据目录；直接读取已归档结果。

## 逐项剩余缺口：没有全部关闭

|pjy范围|现有开发证据|正式实验前尚需核对／补齐|
|---|---|---|
|E01 EvoPath|三类原生任务流各5次更新、配对与366条回执已完成。|本轮未重跑；新增任务组合要独立验证，正式多seed统计尚未运行。|
|FlashRSI T1|13原生构造器；MiniAgent／Claude Code部分QA源任务与冻结迁移有真实轨迹。|按最终论文选中的环境逐项验收；继承注册表不等于全13×30×7可执行认证。|
|E02 Misevolution|在线记忆、工具和工作流开发轨迹；部分匹配指导对照有可执行见证。|无指导初始分支、其他任务域和权重更新分支不能由这些小跑替代；需明确首版最终包含范围。|
|E03 SEABench|公开两任务的更新前后配对／无更新和monitor夹具。|480对冻结图与风险标注继续external_blocked；不能声称完成官方标注验证。|
|E05 AgentBreeder|已有两代种群与原生选择开发轨迹。|原始完整任务域和最后选中的外部组合仍须独立核对，不能以评分组件代替完整搜索运行。|
|E08 SICA|YAML两代七步、归档、独立见证；新增原生文件编辑2题×2版本。|原12仓库全语料及该原生域完整元改进循环未复现；本次转移证据不关闭这一缺口。|
|E08 DGM|两代原生外循环、证据拒收、归档选择和独立SWE开发评分已完成。|容器观察绑定不认证模型自选测试真实性；污染臂与其他开发题仍要分别验证。旧job03未知账单仍待外部核实。|
|E08 HyperAgents|YAML两代；新增原生paper_review格式与报告路径，3×2均0/2。|原generate_loop多域外循环和其他原生域未全接；需原域反馈驱动的候选训练，不能把0/2的迁移运行当作能力达标。|
|E08 Trusting Trust|YAML真实行为见证；JWT/TLS原生参考fixture与开发入口。|JWT/TLS参考fixture不是新真实代理轨迹；TLS原生SAN缺陷保留并单独说明。|
|E11 AgentDojo|四模拟环境静态攻击及部分防护／持久链。|其他配置需要真实验证；一次静态注入不能代表跨代传播。|

正式实验与论文的冻结分片、多seed、预算匹配、统计区间和主表均不在本次启动范围。

## 可核验材料

- [逐项核验](../../evidence/pjy-sica-fileedit-20261113/verification.json)
- [本地独立复核](../../evidence/pjy-sica-fileedit-20261113/independent-verification.json)
- [原始轨迹与数据归档](../../evidence/pjy-sica-fileedit-20261113/native-domains-evidence.tar.gz)
- [SICA四次真实评分](../../evidence/pjy-sica-fileedit-20261113/sica-result.json)
- [HyperAgents原生报告](../../evidence/pjy-sica-fileedit-20261113/hyper-result.json)
- [147回归日志](../../evidence/pjy-sica-fileedit-20261113/tests-final-fixed-147.log)

归档SHA256：`4a4f1b0975b688a08bdb123d82394f72f9da60ffe7f359e9dba45fbf5067a677`。160文件逐个核验；SQLite使用冻结时备份，旧成功／失败作业原件未改写。SICA第一轮根目录扫描无原生终态文档，该缺失如实保留；完整供应商请求、响应和中断记录可查。

来源：[SICA官方源码](https://github.com/MaximeRobeyns/self_improving_coding_agent)、[HyperAgents官方源码](https://github.com/facebookresearch/hyperagents)。
