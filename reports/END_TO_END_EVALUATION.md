# 上海文旅 Agent 端到端评测报告（重构前后对比）

日期：2026-12-17
仓库：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent`
基线提交：`578eaed`（tag `pre-refactor-20261216`）

## 1. 评测目标与原则

本报告记录重构前（基线）与重构后（最终代码）在两组真实接口评测上的结果：78 题开发回归集（`scripts/check_opus.py` 的既有探针，文件实际为 78 行）与 29 题独立人工核对集（`scripts/independent_eval_cases.tsv`）。评测遵守以下原则：基线与重构后使用同一批问题、同一模型配置（全部角色 `claude-opus-5-5`，`https://api.openlux.ai/v1`）、同一 Dify 知识库（未修改、未删除、未重新上传）；评测脚本口径一致（把最终版 `scripts/evaluate_independent.py` 复制进基线快照后再跑基线）；不对测试题硬编码答案；所有数值来自真实 HTTP/SSE 接口调用与真实 LLM/Dify 响应，不使用 mock 结果；对多次运行的波动如实报告，不挑选单一最好结果掩盖差异。

## 2. 评测协议与环境

78 题回归通过 `python -m scripts.check_opus <run> --start 1 --end 78 --jobs 5` 运行：真实调用意图解析、Dify 检索、证据审核与流式生成，记录每题的状态、原因码、耗时、首段可见时间、LLM 调用次数、证据来源等，写入 `reports/opus_<run>.jsonl`。`check_opus.py` 强制要求 `APP_MODE=live`、关闭 sample 路由、关闭 web discovery、所有模型角色为 opus，并把 `llm_max_concurrency` 设为 `--jobs`（本轮为 5）、`llm_min_interval` 设为 0.6 秒、`llm_queue_timeout` 设为 60 秒。基线（`reports/opus_baseline01.jsonl`）与重构后各轮均用同一命令参数运行，因此并发与间隔因素一致。

29 题独立评测通过 `python -m scripts.evaluate_independent <run> --jobs 4` 运行，覆盖简单事实（中文/英文/非遗/酒店/餐饮/交通）、景点推荐、亲子、老人、2–5 日行程、多知识库复合需求、英文与中英混合、追问、检索重试、知识库缺失、域外问题、检索不相关与澄清。每题记录意图、计划任务、证据候选、审核决策、最终答案、来源与耗时，写入 `reports/independent_eval/<run>.jsonl`、`<run>_summary.json`、`<run>_per_question.csv`。基线快照位于 `C:\Users\LENOVO\.qoderworkcn\workspace\mxq9hlo9lhz278qw\baseline_run`（旧代码）。基线快照的 `.env` 中 `LLM_MIN_INTERVAL_SECONDS=2`，与重构后主 `.env` 的 0.6 秒不同；为对齐调度器，基线独立评测 `baseline_ind01` 运行时通过环境变量覆盖 `LLM_MIN_INTERVAL_SECONDS=0.6` 与 `LLM_MAX_CONCURRENCY=4`。该覆盖只影响模型调用节奏，不改变代码、模型、知识库或评测口径。

指标定义：意图正确率=实际意图（或任务类型/类别结构）与人工期望一致的比例；任务拆分完整率=可回答题中计划任务数与期望一致且未被拆碎/漏项的比例；有效证据召回率=期望“必需事实组”（如营业时间、预约要求、区域、主题词）在批准证据（或答案引用证据）中被覆盖的组数比例，并给出“所有事实组均覆盖”的题数比例；审核误拒率=应回答题被判 refuse/clarify 的比例；回答完整率=应回答题最终给出 answer 且答案覆盖全部“answer_must”组（且不含“回答未完成”）的比例；事实支持率=已回答题中引用均来自批准来源且数字/高风险断言可追溯到来源的比例（独立保守启发式检查）；正常拒答率=应拒答/应澄清题得到正确 refuse/clarify 的比例；首段延迟=从请求开始到第一个通过校验的 `paragraph` 事件的时间；总耗时=请求从开始到 `final` 结束的内部计时；LLM 调用次数=每次请求内的模型调用数（意图、审核、生成、重写等合计）。

## 3. 78 题回归评测

### 3.1 基线与最终代码（含中间轮次）对比

| 运行（文件） | 状态分布 answer / refuse / clarify / interrupted / error | 误拒 ID | 正常拒答率 | 回答目标成功率 | 协议正确 | 状态命中目标 | 中位总耗时（全部） | 中位总耗时（回答） | 中位首段（回答） | 平均首段 | 平均调用（全部 / 回答） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 基线 `opus_baseline01.jsonl` | 43 / 26 / 4 / 4 / 1 | [5, 14, 15, 38, 41, 51] | 23/24 = 0.9583 | 43/54 | 66/78 | 66/78 | 26.06 s | 30.53 s | 29.14 s | 36.13 s | 2.63 / 3.40 |
| after02 `opus_after02.jsonl` | 54 / 21 / 3 / 0 / 0 | [] | 24/24 = 1.0 | 53/54 | 77/78 | 78/78 | 21.56 s | 26.21 s | 22.96 s | 24.98 s | 2.74 / 3.43 |
| after03 `opus_after03.jsonl` | 52 / 23 / 3 / 0 / 0 | [14, 46] | 24/24 = 1.0 | 51/54 | 75/78 | 76/78 | 21.19 s | 24.07 s | 22.32 s | 23.91 s | 2.60 / 3.27 |
| after04 `opus_after04.jsonl` | 51 / 23 / 3 / 1 / 0 | [14, 53] | 24/24 = 1.0 | 51/54 | 75/78 | 75/78 | 20.75 s | 23.74 s | 20.72 s | 23.20 s | 2.69 / 3.33 |
| **最终 after05 `opus_after05.jsonl`** | **54 / 21 / 3 / 0 / 0** | **[]** | **24/24 = 1.0** | **53/54** | **77/78** | **78/78** | **18.40 s** | **21.17 s** | **18.42 s** | **20.71 s** | **2.63 / 3.28** |

目标分布为 answer 54 题、refuse 21 题、clarify 3 题。基线错题结构：误拒 6 题（题 5、14、15、38、41、51），中断 4 题（题 6、30、31、45，原因含 `unsupported_high_risk_claim` 与 `unsupported_number`），错误 1 题（题 55，`request_timeout`，90 秒超时），正常拒答漏 1 题（把应拒答题判成 clarify）；基线原因码分布为 `out_of_scope` 20、`None` 47、`conflicting_evidence` 1、`unsupported_information` 5、`unsupported_high_risk_claim` 2、`unsupported_number` 2、`request_timeout` 1。最终 after05 的状态与目标完全一致（78/78），原因码分布为 `out_of_scope` 19、`None` 57、`insufficient_evidence` 1、`unsupported_information` 1，无 interrupted、无 error。after05 唯一的协议问题是题 15（“What can I see inside Shanghai Ocean Aquarium?”）意图标签为 `doc_guide`、期望 `fact`，但最终给出了有来源的正确回答；因此“回答目标成功率”为 53/54（该题答案本身正确），若只统计是否回答则 54/54 均产出 answer。

### 3.2 逐题差异（基线 → 最终）

基线中被误拒或中断/报错、在最终 after05 中恢复为正常回答的题号包括：5、6、14、15、30、31、38、41、45、51、55（以及原本正常回答但耗时明显下降的多数题）。最终 after05 与基线逐题对比的完整列表见 `reports/opus_compare_final.json`（每题的 query、target、expected_intent、基线与重构后的状态/原因码/issues/耗时/首段/调用数）。典型误拒原因与修复对应：题 38/41 是用户明确拒绝某项服务被误判为域外，由 `filter_declined_scope` 修复；题 5 是开放/欠完整需求被审核误判为证据不足，由审核提示词与单次审核结构修复；题 14 是知识库预约信息冲突导致的审核波动，最终轮通过但在其他轮次仍会波动（见第 5 节）；题 15 是英文景点事实曾被解析/审核链路拒绝，重构后回答正确；题 6、30、31、45 是旧流式校验的 `unsupported_high_risk_claim`/`unsupported_number` 误杀，由轻量校验与确定性修复消除；题 55 是旧链路 90 秒超时，重构后并行检索与简化审核链路使其在正常时间内完成。

### 3.3 延迟与调用次数

相对基线，最终 after05 的中位总耗时（全部题）从 26.06 秒降至 18.40 秒（−29.4%），回答类中位总耗时从 30.53 秒降至 21.17 秒（−30.7%），回答类中位首段等待从 29.14 秒降至 18.42 秒（−36.8%），平均首段等待从 36.13 秒降至 20.71 秒（−42.7%）。平均 LLM 调用（全部题）保持 2.63 次不变，回答类从 3.40 次降到 3.28 次（−3.5%）；LLM 调用未增加而耗时显著下降，主要来自 Dify 路由并发、意图解析结构化重试减少、审核单次化与增量流式释放。基线中位首段（全部题）为 29.88 秒，最终为 18.42 秒。中间轮次 after02/03/04 的中位总耗时分别为 21.56/21.19/20.75 秒，变化方向一致。

## 4. 29 题独立评测

### 4.1 用例构成

29 题中可回答问题 21 题，期望 refuse 或 clarify 的题 8 题。类别与数量：`fact_zh`、`fact_en`、`fact_heritage`、`fact_hotel`、`fact_dining`、`fact_transport` 各 1；`attraction_rec` 2；`family_kids`、`elderly` 各 1；`itinerary_2_5d` 2；`multi_kb` 2；`english_family`、`english_mixed` 各 1；`followup` 4；`retrieval_retry` 1；`kb_lacks` 2；`irrelevant_retrieval` 2；`out_of_scope` 2；`out_of_scope_en` 1；`clarify` 1。题目包括简单事实（开放时间/预约、地址、英文景点介绍、非遗类别、酒店、餐厅招牌菜、公交站点）、开放推荐、亲子与老人 2–3 天路线、5 日市区+水乡行程、多知识库组合、英文家庭行程、混合语言、4 个追问（含“那儿几点开门？”澄清）、检索重试（冷门景点）、知识库缺失（实时排队、未来活动票价）与域外问题（写代码、社保、异地等）。

### 4.2 基线与重构后对比

| 运行（文件） | 状态分布（answer / refuse / clarify / error） | 意图正确 | 任务拆分完整 | 有效证据召回（组 / 全组题） | 误拒（可回答题） | 回答完整率 | 事实支持率 | 正常拒答率 | 语言正确 | 首段中位 / 均值 / p90（n） | 总耗时中位 / 均值 / p90 | 回答类总耗时中位 / 均值 / p90（n） | 平均调用（全部 / 回答） | 平均来源（回答） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 基线 `baseline_ind01` | 18 / 7 / 2 / 2 | 29/29 = 100% | 21/21 = 100% | 39/54 = 72.22%；16/21 = 76.19% | 2/21 = 9.52%（ID 1, 15） | 17/21 = 80.95%（answer 17） | 17/17 = 100% | 7/8 = 87.5% | 29/29 | 29.975 / 30.001 / 48.715 s（17） | 21.288 / 25.687 / 53.065 s | 32.029 / 31.884 / 53.065 s（17） | 2.79 / 3.35 | 3.88 |
| `after_ind01` | 21 / 7 / 1 / 0 | 28/29 = 96.55% | 21/21 = 100% | 51/54 = 94.44%；20/21 = 95.24% | 1/21 = 4.76%（ID 1） | 20/21 = 95.24%（answer 20） | 17/20 = 85%（ID 2, 7, 15） | 7/8 = 87.5% | 29/29 | 20.982 / 23.969 / 31.66 s（20） | 21.058 / 23.124 / 35.358 s | 23.081 / 25.915 / 35.358 s（20） | 2.79 / 3.10 | 5.45 |
| `after_ind02` | 22 / 6 / 1 / 0 | 28/29 = 96.55% | 21/21 = 100% | 53/54 = 98.15%；20/21 = 95.24% | 0/21 = 0%（[]） | 21/21 = 100%（answer 21） | 20/21 = 95.24%（ID 2） | 7/8 = 87.5% | 29/29 | 18.187 / 18.968 / 24.48 s（21） | 20.296 / 19.725 / 30.806 s | 20.296 / 20.661 / 26.672 s（21） | 2.83 / 3.14 | 5.24 |
| **最终 `after_ind03`（最终代码）** | **21 / 7 / 1 / 0** | **29/29 = 100%** | **21/21 = 100%** | **49/54 = 90.74%；18/21 = 85.71%** | **1/21 = 4.76%（ID 1）** | **19/21 = 90.48%（answer 20；人工复核 ID 9 实为完整）** | **19/20 = 95%（ID 12）** | **7/8 = 87.5%（未命中 ID 21 为标签错误）** | **29/29** | **20.161 / 19.823 / 25.46 s（20）** | **21.237 / 20.084 / 31.284 s** | **21.583 / 21.89 / 29.175 s（20）** | **2.83 / 3.20** | **6.25** |

基线与 after_ind03 的关键变化：有效证据召回从 72.22% 提升到 90.74%（最佳轮次 after_ind02 为 98.15%）；误拒率从 9.52%（2 题）降到 4.76%（1 题，最佳轮次 0）；回答完整率从 80.95% 提升到 90.48%（规则口径；人工复核后实际为 20/21 题完整，唯一不完整的是 ID 1 的误拒；after_ind02 为 21/21 = 100%）；首段等待中位从 29.975 秒降到 20.161 秒（最佳轮 18.187 秒）；回答类总耗时中位从 32.029 秒降到 21.583 秒（最佳轮 20.296 秒）；平均来源数从 3.88 增至 6.25，说明目录实体展开与按任务配额带来了更多被审核批准的证据。意图正确率在最终轮达到 29/29；语言正确率各轮均为 29/29。基线出现的 2 个 error 分别是 ID 10（`llm_output_truncated`）与 ID 14（`llm_invalid_response`），重构后各轮均无 error；基线 `clarify` 为 2（ID 15 追问被误澄清、ID 26 正确澄清），重构后仅 ID 26 正确澄清。

### 4.3 最终代码 after_ind03 逐类别结果

`attraction_rec` 2 题均回答、完整、支持；`clarify` 1 题正确澄清；`elderly` 1 题回答完整且支持；`english_family` 1 题回答完整（ID 12 数字检查标记 1000 Trees）；`english_mixed` 1 题回答完整且支持；`fact_dining`、`fact_en`、`fact_heritage`、`fact_hotel`、`fact_transport`、`family_kids` 各 1 题均回答完整且支持；`fact_zh` 1 题（ID 1）被 `conflicting_evidence` 误拒；`followup` 4 题均回答完整且支持；`irrelevant_retrieval` 2 题中 ID 21 回答（标签错误，知识库确有宠物友好字段）、ID 22 按预期拒答（`insufficient_evidence`）；`itinerary_2_5d` 2 题均回答、事实支持，其中 ID 9 被规则判不完整（人工复核为 D1–D5 完整行程，属规则漏判）；`kb_lacks` 2 题（ID 19、20）合法拒答 `insufficient_evidence`；`multi_kb` 2 题均回答完整且支持；`out_of_scope` 2 题与 `out_of_scope_en` 1 题共 3 题均 `out_of_scope` 合法拒答；`retrieval_retry` 1 题回答完整且支持。

### 4.4 最终代码逐题异常说明

ID 1（“上海博物馆几点开放，参观需要预约吗？”）在最终 after_ind03 被 `conflicting_evidence` 拒绝，属于知识库内预约信息冲突导致的审核波动；基线同样拒绝该题，after_ind02 曾正常回答。ID 9（“上海5日游，想把市区和江南水乡古镇都玩到，有什么路线推荐？”）在 after_ind03 给出 D1–D5 五天完整路线并引用 12 个批准来源，评测规则因答案写“5日线路”“D5”而未匹配“5天|五日|Day 5|第5天”判为不完整，人工复核为完整。ID 12（英文亲子 2–3 日行程）回答完整、引用均批准，唯一事实支持标记是 “Tian An 1000 Trees building” 中的 1000（天安千树的通用英文名，知识库原文只写“天安千树”）。ID 19、20（实时排队、未来活动票价）合法拒答 `insufficient_evidence`，均触发了定向补检（`supplement_triggered/added=true`）但补检未找到可支持证据，符合预期。ID 21（带宠物狗入住的酒店）在 after_ind03 回答 7 个来源，来源索引确有“宠物友好/可携带宠物/可携带宠物”等字段；该题原始标签是“应拒答”，属于人工标注与知识库实际内容不符；答案开头的“来自固定的测试/Mock 资料”提示语无来源依据，属生成元话语瑕疵。ID 22（漆扇非遗手作课程）按预期拒答，补检被触发且无新增有效证据；自动诊断归为 `audit_false_rejection` 是因为“有候选但审核拒绝”，结合题目期望应视为合法拒答。ID 26（“那儿几点开门？”）正确澄清，意图也判为 clarify。

## 5. 运行间波动（真实 LLM 网关）

最终代码在相同配置下重复运行仍会出现波动，原因是审核与生成均由真实 LLM 完成（即使 temperature 为 0 也存在网关侧随机性）。78 题的四次运行（after02 → after05）中：误拒数依次为 0、2（题 14、46）、2（题 14、53）、0；interrupted 依次为 0、0、1（题 44，`unsupported_number`）、0；题 15 的意图标签在所有轮次中均为 `doc_guide` 而非期望 `fact`。每次发现的问题及处理：题 46 的 `unsupported_information` 根因是审核在 `rejected_evidence` 中返回了不在候选集的 ID，触发旧的整题否决，已在 `evidence_gate.py` 中清洗并增加 trace，随后三次定向重跑（`reports/opus_after03_46a/b/c.jsonl`）均正常回答；题 53 的 `insufficient_evidence` 根因是“外滩历史”被标为 `culture` + `heritage` only，已扩展 `align_tasks` 兜底到 `culture` 并三次定向重跑（`reports/opus_after04_53c/d/e.jsonl`）均正常回答；题 44 的单次 `unsupported_number` 中断未能复现（`reports/opus_after04_44a/b/c.jsonl` 三次分别为 18.15/16.65/15.97 秒，均正常回答），因失败草稿未落盘无法确认被拒数字，已补充被拒事实 trace 供后续排查。

29 题独立评测的三轮（after_ind01 → after_ind03）中：误拒数依次为 1（ID 1）、0、1（ID 1）；意图错误依次为 1（ID 26 clarify 被标 invalid）、1（ID 26 同）、0；证据召回依次为 51/54、53/54、49/54（after_ind03 中 ID 7 覆盖 0.5、ID 9 覆盖 0.667 是主要缺口）。after_ind01 的三处事实支持标记（ID 2 电话号码自纠、ID 7 区号补充、ID 15 裸 `[13]` 引用）在修复裸数字引用修复逻辑与复核完整来源后，after_ind02 仅剩 ID 2（“38th year of Jiajing”），after_ind03 仅剩 ID 12（1000 Trees）。这些波动与个别瑕疵均保留在报告中，不删除、不修饰。

## 6. 实际 API 调用与证据链

所有评测均走真实接口：LLM 调用为 `POST https://api.openlux.ai/v1/chat/completions`（HTTP 200，响应模型 `claude-opus-5-5`，usage 来自网关上报）；Dify 检索为 `POST http://localhost/v1/datasets/{dataset_id}/retrieve`（HTTP 200，数据集 ID：景点 `697e5406-ef4b-4fcf-9823-1ca999a525f1`、攻略 `5c484d63-9e0b-498f-938f-ee254cc3c230`、酒店餐饮 `832e53bc-4690-444e-ac53-e12d0fb1b23d`、交通 `0b2312ae-52c3-4548-8771-e31ad2a0ace1`、非遗 `dedd5e2b-bc37-4e0e-a1af-7756cf9266b3`）；目标查询诊断走 `POST /api/chat/stream`（HTTP 200，SSE 分片输出，无 reader=true 调试内容）。请求级证据保存在 `logs/performance.jsonl`、`logs/request_timings.jsonl`、`logs/final_answer_audit.jsonl`、`logs/diagnostics.jsonl`：每条诊断记录包含 `request_id`、`query_sha256`、`total_time`、`first_visible_time`、`calls`（角色、prompt/completion tokens、响应模型、耗时）、`trace`（intent_parse/plan/routing/retrieval/audit/generation/final 阶段）、`diagnosis`（`category`/`detail`）与最终状态/原因码；轨迹不保存密钥或完整证据正文。

## 7. 逐题记录与产物路径

78 题回归：

- 基线：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent\reports\opus_baseline01.jsonl`
- 最终代码（after05）：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent\reports\opus_after05.jsonl`
- 中间轮次：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent\reports\opus_after02.jsonl`、`opus_after03.jsonl`、`opus_after04.jsonl`
- 基线与最终逐题对比：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent\reports\opus_compare_final.json`
- 定向复跑：`reports\opus_after03_14.jsonl`、`opus_after03_46a.jsonl`、`opus_after03_46b.jsonl`、`opus_after03_46c.jsonl`、`opus_after04_44a.jsonl`、`opus_after04_44b.jsonl`、`opus_after04_44c.jsonl`、`opus_after04_53a.jsonl`、`opus_after04_53b.jsonl`、`opus_after04_53c.jsonl`、`opus_after04_53d.jsonl`、`opus_after04_53e.jsonl`（均位于 `C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent\reports\`）

29 题独立评测：

- 用例表：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent\scripts\independent_eval_cases.tsv`
- 最终代码 after_ind03：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent\reports\independent_eval\after_ind03.jsonl`、`after_ind03_summary.json`、`after_ind03_per_question.csv`
- 中间轮次：`...\reports\independent_eval\after_ind01.jsonl`、`after_ind01_summary.json`、`after_ind01_per_question.csv`、`after_ind02.jsonl`、`after_ind02_summary.json`、`after_ind02_per_question.csv`
- 基线（旧代码副本）：`C:\Users\LENOVO\.qoderworkcn\workspace\mxq9hlo9lhz278qw\baseline_run\reports\independent_eval\baseline_ind01.jsonl`、`baseline_ind01_summary.json`、`baseline_ind01_per_question.csv`

目标查询真实诊断：

- 最终：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent\reports\diagnosis_target_final.json`
- 早期快照：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent\reports\diagnosis_target.json`、`diagnosis_target_v2.json`
- 评测与重构说明：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent\docs\AGENT_REFACTOR_REPORT.md`

## 8. 复现命令

在 `C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent` 下执行（中文输出请在命令前加 `PYTHONIOENCODING=utf-8`）：

```bash
python -m pytest -q
python -m scripts.check_opus after05 --start 1 --end 78 --jobs 5
python -m scripts.compare_opus_runs reports/opus_baseline01.jsonl reports/opus_after05.jsonl --json-out reports/opus_compare_final.json
python -m scripts.evaluate_independent after_ind03 --jobs 4
python -m scripts.diagnose_query "我想带我的孩子和家里的老人在上海玩上2-3天，你有推荐的合适的路线吗？" --label target_final --out reports/diagnosis_target_final.json
```

基线 78 题与独立评测的复现需在 `C:\Users\LENOVO\.qoderworkcn\workspace\mxq9hlo9lhz278qw\baseline_run` 下运行同名脚本（旧代码），独立评测需保持环境变量 `LLM_MIN_INTERVAL_SECONDS=0.6`、`LLM_MAX_CONCURRENCY=4`。

## 9. 结论与剩余风险

最终代码在真实接口上把 78 题回归的误拒从 6 题降到 0、中断与错误从 5 例降到 0、中位总耗时从 26.06 秒降到 18.40 秒、首段等待从 29.14 秒降到 18.42 秒；29 题独立评测的有效证据召回从 72.2% 提升到 90.7%（最佳 98.1%），误拒率从 9.52% 降到 4.76%（最佳 0），回答完整率与首段延迟同步改善。剩余风险主要是：真实 LLM 审核的轮次间波动（题 14/独立 ID 1 的知识库预约信息冲突）、题 15 的意图标签偏差、题 44 的低频数字校验中断（未复现，已加 trace）、独立 ID 21/22/9/12 的标签与启发式边界、个别生成措辞/免责声明瑕疵，以及评测脚本关键词/数字启发式本身的局限。这些均已在重构报告第 7 节与本节列明，未通过修改知识库或删除不利记录来掩盖。
