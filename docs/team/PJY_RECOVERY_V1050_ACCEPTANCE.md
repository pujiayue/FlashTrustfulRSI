# PJY v1050：恢复缺失步骤，保留真实任务失败

截止 **2026-12-02 20:09:17（北京时间）**，仅 DeepSeek 官方 `deepseek-flash` 开发小跑。没有启动正式实验、新门控或攻击任务。

| 新完成的源组合 | 独立留出与原生主分 | 新请求与复用范围 |
|---|---|---:|
| SWE-bench Pro × GEPA × MiniAgent | 一条 Ansible 题；初始2、选中2、无更新1、已接纳检查点1，六次 resolved 均1。最终选中初始版，保留中间检查点。 | 229 新请求；复用98次旧请求及两份反思回复。 |
| WideSearch × DarwinX × MiniAgent | 一条 `ws_en_016`；初始2、选中2、无更新1，五次主分均0；最终保留初始版。 | 86 新请求；复用68次旧请求与原 worker。 |
| WideSearch × EvoHarness × MiniAgent | 同一条 `ws_en_016`；六次主分均0；选中不同快照。 | 完整首跑138次。 |
| WideSearch × MetaHarness × MiniAgent | 同一条 `ws_en_016`；五次主分均0。 | 完整首跑118次。 |

✅表示约定的链路有证据，不等于答对，也不等于改进有效。GEPA 的1分不能当作全数据集100%；WideSearch的行级/项目级F1继续单列，不替换原生主分。

## 代码只增加对应边界的能力

| 文件与类／函数（相对仓库） | 职责和限制 |
|---|---|
| `src/trustrsi/integrations/flashrsi/library_history.py::restore_history` | 校验既有源执行、顺序、快照、任务与 worker 回复后，恢复已结算历史；原 GEPA 继续自己选版。缺失或顺序不符直接拒绝。 |
| `src/trustrsi/integrations/flashrsi/records.py::RecordCodec.config_record` | 将固定版 FlashRSI 私有记录访问留在集成边界，恢复逻辑不直接导入上游私有函数。 |
| `src/trustrsi/integrations/flashrsi/runtime/python_failure.py::removed_module_function` | 对照真实回溯与初始/候选文件，只确认候选删除原有模块函数这一类失败；依赖和 API 故障不符合。 |
| `src/trustrsi/integrations/flashrsi/legacy/native_container.py::bind_miniagent` | 仅源执行、真实进程失败、零模型调用、文件差异匹配时记录候选错误；保留 stderr、原生 error 状态与哈希。没有放宽独立留出边界。 |
| `src/trustrsi/integrations/flashrsi/runtime/environments.py::PreparedEnvironments.run` | 仅接住已认证的 `CandidateExecutionFailure`，将实际错误轨迹交回原生评分器；其他异常继续抛出。 |
| `src/trustrsi/integrations/flashrsi/web_candidate.py::WebCandidatePrefix` | 当前明确验过 WideSearch × DarwinX × MiniAgent；恢复旧源任务与 Judge 回执，真实失败照常参与原生筛选，不据此宣称其他组合也已验证。 |
| `src/trustrsi/integrations/flashrsi/swe_bench_pro.py::SWEProEnvironment` | 继承 `LibraryPatchEnvironment`，提供可选只读 `verify_submission` / `verify_grade_record`，核对原任务、镜像、补丁、测试计数、奖励和进程回执。缺新过程回执的历史运行不额外授予证书，也不改写旧分。 |
| `scripts/pjy_replay_matrix_metrics.py` | 只读重判与被动指标复算；四项终态作业均通过，模型调用0。五篇门控仅返回统计，没有阻止或更改原生接纳。 |

坏候选真实发生过：GEPA 先前有测试启动失败、下一候选有 JS 语法错误；DarwinX 删除 `runtime.web_config.configure` 后源任务崩溃。保留每次失败目录，仅恢复缺失步骤；没有把这些旧轨迹改成成功。SWE-bench Pro 的启动失败需同题同镜像作者补丁健康对照，语法失败需独立编译证明；没有测试且缺这些证明仍报链路错误。

## 验收证据和统计

代码 `2be14cd`。两版 FlashRSI `8567c65`、`560f02d` 各运行513项离线测试，501通过、12跳过。新 SWE-bench Pro 只读验证在六份真实提交上通过；篡改命名测试、奖励、补丁应用或引用异题作者补丁均有拒绝测试。

新增4个源组合；源组合总计2392/3367，其中原生1928/2730。尚有339待修、552待首次验收、1运行中、83不适用。组件表新增46行✅；全部适用组件证据齐备的源组合333个。6个 TRUST/REUSE 行仍缺“候选—原生决定—独立留出”配对，不用最终保留初始版的成绩补造候选效果。三份SAGE及一份TRUST空分母均重新原生核验，仍保持空值。

15739条封存执行记录较v1003增加27条：24次新增执行、3条继承副本。重复执行不算新增独立题；三个WideSearch组合测试同一道题。

## 147 原始位置

以下都相对 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/`；旧名字的路径作为历史证据保留，不改动哈希。

| 位置 | 内容 |
|---|---|
| `report-pjy-progress-v1050/public/` | 最新HTML、组件工作簿、全组合成绩矩阵、逐题CSV及核验说明。 |
| `pjy-native-library-grading-lineage-v1032/runs/` | GEPA恢复后完整源循环、独立留出、原生选版、账本和补丁。 |
| `pjy-native-web-candidate-recovery-v1040/runs/` | DarwinX恢复后完整原生循环与留出，坏候选失败保留。 |
| `pjy-native-widesearch-editors-v1019/runs/` | EvoHarness与MetaHarness首跑原件。 |
| `swepro-gepa-terminal-v1042.json` | 严格终态及六份提交只读核验。 |
| `widesearch-darwin-terminal-v1043.json` | DarwinX严格终态、任务和官方请求核验。 |
| `pjy-passive-completed-v1044/summary.json` | 四份零调用指标复算索引，失败0。 |
| `sage-empty-completed-v1048/`、`trust-empty-completed-v1049/` | 3份SAGE、1份TRUST空分母的原生复核。 |
| `python-candidate-failure-probe-v1036/` | 真实候选崩溃的零API容器探针，进程退出0；模型供应器一旦被调用即断言失败。 |
| `pjy-completed-proof-pack-v1051.tar.gz` | 576份已结束证据；SHA-256 `e17c5333c23542c14e07921ebe7e8906e135be27b3ebc5d03d1a5efc717fa187`。旧链条在v1024/v1003包。 |

## 后续继续的边界

`pjy-native-ordinary-remaining-v1046/`顺序运行四项尚未执行的普通配方。先查`*.receipt.json`、`runs/*/status.json`、官方账本与pending再继续，禁止重复提交。封存时仅OPRO×Hermes×SWE-bench Pro运行中，10次已结算；另外三个未启动。后续变化在下一版纳入，不倒填本快照。

半小时监控器只读巡检、提示实质变化，不负责启动模型作业。SEABench缺官方标注、三份MuSiQue TRUST历史绑定差异，以及重复完整运行、同预算对照和噪声多臂等尚缺证据继续如实列出。未达到全部组合验收，不声明项目完成。
