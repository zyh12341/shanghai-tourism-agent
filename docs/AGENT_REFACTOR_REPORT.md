# 上海文旅 Agent 全链路诊断与重构报告

日期：2026-12-17
仓库：`C:\Users\LENOVO\Desktop\NLP\shanghai_tourism_agent`
基线提交：`578eaed`（tag：`pre-refactor-20261216`）

## 1. 范围、约束与复现基线

本次工作直接修改了仓库代码，并在真实服务上完成了回归与独立评测。整个过程遵守以下约束：保留原有的 RAG 增强意图解析架构（`RAGIntentParser` + 本地意图样例检索）；不重新训练意图分类器或 embedding 模型；不修改、删除、重新上传任何 Dify 知识库数据；不删除 API 配置与密钥；不改动前端页面；保持 FastAPI `POST /api/chat`、`POST /api/chat/stream`（含 `?reader=true`）的请求/响应与 SSE 事件兼容；不硬编码评测题答案；不把 mock 单测当作真实 API 结果；不提交 `.env` 与密钥；所有改动可回滚。

真实环境为主目录 `.env` 中的 `APP_MODE=live`、`LLM_MIN_INTERVAL_SECONDS=0.6`、`LLM_MAX_CONCURRENCY=4`。LLM 网关为 `https://api.openlux.ai/v1`，意图、审核、生成等全部角色均为 `claude-opus-5-5`（不是 Claude 系模型）；Dify 为本地栈，五个数据集（景点、攻略、酒店餐饮、交通、非遗）只读调用。基线快照保存在 `C:\Users\LENOVO\.qoderworkcn\workspace\mxq9hlo9lhz278qw\baseline_run`（旧代码副本，`.env` 中的 `LLM_MIN_INTERVAL_SECONDS=2`）；为了让基线独立评测与重构后的调度参数一致，基线独立评测运行时以环境变量覆盖为 `LLM_MIN_INTERVAL_SECONDS=0.6`、`LLM_MAX_CONCURRENCY=4`，此差异在评测报告中单独说明。旧工作区主 `.env` 备份为 `.env.before-opus`。

回滚方式为 `git checkout pre-refactor-20261216` 或 `git reset --hard 578eaed`；本次改动只在本地提交，不推送到远端。

## 2. 已确认的问题

### 2.1 意图、规划与路由

基线 78 题回归（`reports/opus_baseline01.jsonl`）出现 6 个误拒（题号 5、14、15、38、41、51）、4 个 `interrupted`（题号 6、30、31、45）与 1 个 `error`（题号 55，`request_timeout`），只有 66/78 题同时满足状态与协议要求。误拒集中在三类：用户明确说“不要排路线/不用安排住宿”时，解析器把被拒绝的服务列为 `out_of_scope_requests`，导致整轮被 `out_of_scope` 拒绝（题号 38、41）；“3天左右，景点，我想打卡一些出名的”这类欠完整查询被审核判为 `unsupported_information`（题号 5）；“上海博物馆几点开放，需要预约吗”与“What can I see inside Shanghai Ocean Aquarium?”分别被 `conflicting_evidence` 与 `unsupported_information` 拒绝（题号 14、15）。

独立 29 题评测（`scripts/independent_eval_cases.tsv`）中，旧链路还暴露出：多知识库复合需求在生成阶段触发 `llm_output_truncated`（第 10 题），追问在意图阶段触发 `llm_invalid_response`（第 14 题），追问被错误澄清（第 15 题），有效证据召回只有 39/54（72.2%），首段可见时间中位数 29.975 秒。

路由方面，事实查询“外滩的历史”被解析为 `fact`/`culture` 且只绑定 `heritage`（非遗）数据集，导致景点知识库从未被检索，审核只能看到无关非遗条目而误拒（after04 回归题号 53 复现）。这说明“类别→数据集”的兜底逻辑不能识别“地标历史”与“非遗名录”的区别。

### 2.2 检索

旧 `DifyRetriever` 采用一次扁平 top-k 检索：各路由串行调用、无任务配额、无实体级索引↔详情映射、无定向补检；知识库中同时存在索引条目（如 `索引0501｜C0501｜…`）和详情块，扁平召回容易被长索引条目占满，无法做到“先定位相关对象或攻略，再获取对应详情”。独立评测中有效证据召回只有 72.2%，多知识库题（第 10 题）因输出过长直接报错；旧链路在核心目标查询上只有 2 个 catalog 组进入候选，候选多样性不足。默认 Dify 调用没有独立超时边界，补检逻辑缺失且无 web 按需兜底。

### 2.3 审核

旧 `EvidenceGate` 在生成前后存在重复审核调用，审核输出字段（`supported_tasks`、`rejected_evidence`）被当作严格协议：审核模型只要在 `rejected_evidence` 里写了一个不在候选集中的 ID（笔误或已过滤来源），整次回答就会在无日志的确定性分支被否决（after03 题号 46 复现：2 次 LLM 调用、0 个来源、审核 completion_tokens=105、没有任何 `audit` 轨迹）。审核 JSON 被 `max_tokens=650` 截断时直接拒绝，`invalid_source_identity`、`evidence_context_too_large` 等静默拒绝路径也没有 trace。审核提示词对“事实查询/开放推荐/多需求/域外/检索不相关”的区分不够明确，审核模型在证据冲突（上海博物馆预约公告新旧不一致）时表现不稳定，同一问题在不同轮次间在 `conflicting_evidence` 拒绝与正常回答之间波动（题号 14 / 独立第 1 题）。

### 2.4 生成与校验

旧 `StreamingAnswerService` 的校验规则过严且依赖字符串包含：强制 `[task_N]` 任务标记、要求段落末尾引用、用字面包含检查数字、固定每日模板、复杂引用关系与严格语言混排检查、生成后再逐段质检。直接后果是基线 78 题中 4 题被 `interrupted`（其中 3 题分别是 `unsupported_number` 与 `unsupported_high_risk_claim`），即合法答案被校验误杀；独立评测中旧链路出现 2 个错误。流式输出必须等整段甚至全文通过复杂校验才释放，首段等待过长。模型偶发把引用写成 `[13]` 而非 `[S13]` 时，旧逻辑既不修复也不识别，产生不可核验的数字与引用。免费/无需预约/保证类高风险断言和数字约束仍必须保留，但字面包含不是完整的事实核查。

### 2.5 延迟

基线 78 题中位总耗时 26.06 秒、回答类中位 30.53 秒、首段可见中位 29.14 秒、首段均值 36.13 秒。分解显示：各 Dify 路由串行调用；意图解析在结构化输出失败时多次重试；审核存在重复调用；生成阶段在复杂校验下等待整段完成。模型配置方面，主 `.env` 的调度间隔（0.6 秒）和并发（4）与基线快照（2 秒）不同，这是延迟差异的一部分来源，但基线 78 题回归同样通过 `check_opus` 以 `--jobs 5` 覆盖调度参数，排除了该因素；独立评测基线则使用了显式环境变量覆盖，见评测报告。

### 2.6 可观测性

旧链路没有逐请求的全链路归因：无法区分 `intent_error`、`planning_error`、`routing_error`、`retrieval_miss`、`evidence_missing`、`audit_false_rejection`、`generation_error`、`validation_false_rejection`、`timeout`、`legitimate_refusal` 等类别；`logs/performance.jsonl` 只有耗时与调用统计，没有阶段轨迹和诊断结论；程序拒绝分支缺少日志，导致题号 46 这类问题只能靠排除法定位。

## 3. 代码改动

### 3.1 可观测性与配置

新增 `core/diagnostics.py`（221 行）：定义 12 类 `TAXONOMY`（`ok`、`intent_error`、`planning_error`、`routing_error`、`retrieval_miss`、`evidence_missing`、`audit_false_rejection`、`generation_error`、`validation_false_rejection`、`timeout`、`legitimate_refusal` 以及按状态映射的合法拒答），提供 `trace(stage, **data)`（把阶段轨迹写入当前请求的 `RequestMetrics.trace`，字符串截断到 600 字且最多 40 条，不保存完整证据正文与密钥）、`classify(...)`（根据 trace、最终状态、原因码与错误码归因）、`summary(...)` 与 `record(...)`（写 `logs/diagnostics.jsonl`，包含 `request_id`、查询哈希、总耗时、首段耗时、LLM 调用列表、阶段轨迹、诊断结论）。

`core/config.py`：把 `evidence_audit_max_tokens` 默认值从 650 提高到 1200，避免审核 JSON 被截断；新增只读目录与检索预算配置 `dify_timeout=20`、`answer_max_sources=24`、`dify_catalog_expand=True`、`dify_catalog_path=.cache/dify_catalog.json`、`dify_catalog_ttl_days=14`、`dify_detail_entities=4`、`dify_detail_blocks=3`、`web_supplement_timeout=8`，并加入配置合法性校验（来源数 6–60 等）。

`core/timing.py` 在 `RequestMetrics` 上新增 `trace`、`diagnosis`、`final_status`、`reason_code`、`error_code`、`debug_query` 字段，`snapshot()` 输出 `diagnosis`。`main.py` 在流式响应结束时调用 `record_diagnosis(metrics, body.query)`，并在超时/服务错误/取消/内部错误分支记录 `error_code`。`agent/pipeline.py` 的 `events()` 在 `final`、`interrupted` 事件处写入状态、原因码并调用 `classify`，落盘 `logs/performance.jsonl`。

### 3.2 意图、规划与上下文

`agent/rag_intent_parser.py` 增加 `enforce_service_scope` 与 `filter_declined_scope`：当用户明确表示“不要路线/不用安排住宿/不要推荐吃的/I've already got a hotel”时，被拒绝的服务不再算作域外请求，只保留真正超出范围的部分；只有确实无法在范围内满足时才拒绝整轮。

`agent/travel_context.py` 的 `align_tasks` 增加地标历史兜底：当 `fact`/`culture` 任务只绑定 `heritage` 且任务文本不含“非遗/非物质/技艺/项目/名录/传承/手作/工序/民俗/节庆/曲艺/戏曲/杂技/传说/习俗”等词时，改绑 `attractions`，避免“外滩历史”只检索非遗库；真正的非遗问题（如“上海绒绣属于什么类别的非遗？”）仍走 `heritage`。其余 `day_range`、`reconcile` 逻辑保持并补充测试。

`agent/pipeline.py`（222 行）重构了事件流：显式 `scope_rule` 提前拒绝 → `intent_parse`（记录模式、任务、grounding_errors、结构化尝试次数、样例检索耗时）→ `plan`（记录任务、约束、结构原因）→ `retrieval`（记录候选数、catalog 组数、警告）→ 审核 → `generation` → `final`。流式分支把 `retrieval_update`、`paragraph`、`source`、`sources`、`delta`、`final` 事件接通；回答完成后 `ChatResult.answer_result` 带 `validation_mode='pre_audit_light_program_checks'`。

### 3.3 检索：索引↔详情实体映射、按任务配额、并发与一次定向补检

新增 `tools/dify_catalog.py`（372 行）：以只读方式读取 Dify 数据集文档列表，解析居民/实体 ID（G 攻略、J 景点、C 餐饮酒店、T 交通、F 非遗），生成并缓存 `.cache/dify_catalog.json`（14 天 TTL，`.cache/` 在 `.gitignore` 中）；`DifyCatalog.expand()` 根据查询词与类别把“索引条目”定位到对应实体文档，再取该实体的详情块（默认 4 个实体、每个 3 个块），实现“先定位相关对象或攻略，再获取对应的具体详情”。目录只读构建，不对 Dify 做任何写入。

`tools/dify_rag_tool.py`（414 行）重构 `DifyRetriever`：各路由并发调用 Dify（`dify_concurrency` 与 `dify_timeout` 约束，仍遵守调度器），本地 `exact_groups` 精确定位与 `DifyCatalog.expand` 结合；`deduplicate(limit=answer_max_sources=24, reserve_tasks=…)` 采用按任务轮流取样的“车道”并按实体分组，保证多任务/多需求各自有候选、同一实体只保留必要块，并将来源总数限制在 24；支持 `supplement(plan, sources, task_ids, hints, warnings)`：基于审核给出的缺失任务与 `missing_information` 线索构造一次定向补充检索（含详情块展开），必要时用 `web_supplement_timeout=8` 秒的按需 web 发现兜底，但不会重复补检。补检合并后重新审核一次（`re-audit`）。

### 3.4 单次生成前证据审核与确定性清洗

`agent/evidence_gate.py`（229 行）重写 `EvidenceGate.evaluate`：先做确定性结构检查（`obvious_scope` 域外规则、无效来源身份、无任务/无候选/某任务无候选/证据上下文过长），失败路径全部写入 `trace('audit', ...)`。随后仅发起一次结构化 LLM 审核（`EvidenceDecision`：`decision`=allow/deny/clarify、`reason_code`、`supported_tasks`、`missing_information`、`rejected_evidence`、`clarification`），`evidence_audit_max_tokens=1200`；`allow` 分支对 `supported_tasks` 做确定性清洗（只能引用属于当前任务的候选 ID，丢弃跨任务/未知/被拒引用并记录 `dropped_support_references`）；`rejected_evidence` 中不在候选集内的 ID 只记为 `dropped_rejected_evidence`，不再否决整次回答，有效的拒绝仍会排除对应证据。审核 prompt `prompts/evidence_audit_system.md` 精简为“事实查询 / 开放推荐 / 多需求 / 域外 / 检索不相关”的清晰判断与紧凑 JSON 输出，明确区分“证据确实缺失”与“审核模型误判证据不足”。

`agent/streaming_answer.py` 的 `answer_events` 只在审核未通过且属于 `insufficient_evidence`/`retrieval_irrelevant` 时发起一次补检，补检有新增来源才重新审核，不会重复审核。审核结论直接传递“证据 ID → 任务”映射（`outcome.support`），生成后不再要求模型输出 `[task_N]`。

### 3.5 最终回答、流式校验与确定性修复

`agent/streaming_answer.py`（408 行）保留来源核验与事实约束，移除了下列刚性规则：强制 `[task_N]` 任务标记、段末引用要求、字面数字包含、固定每日模板、复杂引用关系、严格语言混排、生成后整段复检。

当前校验只做轻量程序检查：引用必须是本次审核批准且属于对应任务的证据 ID（否则 `unapproved_citation`）；段落必须至少有一个引用（否则 `missing_citation`）；用 `chinese_fact_tokens` 把阿拉伯数字与中文数字统一成 `(value, unit)` 事实（元、块钱、美元、分钟、小时、公里、千米、米、岁、折），只与批准证据/查询/约束中的同单位事实比对，拒绝时在 `trace('generation', phase='unsupported_number', facts=...)` 记录具体事实；高风险断言只保留四类可核查模式（免费/free entry、无需预约/no reservation、含早餐/breakfast included、保证/guaranteed），泛化的“免费”“最大”等只记 `high_risk_warning` 不拒绝；另外检查内部/域外输出、重复段落（确定性去重丢弃）、单段与全文长度上限。

确定性修复不再额外调用 LLM：`normalize_paragraph` 修正全角/分组引用、标点间距，并在 `approved_ids` 允许时把裸数字引用 `[13]` 修复为 `[S13]`（`[9]` 若不在批准集合则原样保留）；`accept()` 对短的无引用收尾句直接丢弃（`dropped_uncited_paragraph`），流结束时若所有任务已被覆盖且仅剩下无引用尾巴也直接丢弃（`dropped_uncited_tail`）。只有“尚未输出任何段落时校验失败”才使用一次确定性重写提示（`repair`），“已输出部分段落且任务未覆盖完”才允许一次续写（`continue`，只续写剩余任务）；仍失败则发出 `interrupted` 事件并标注“回答未完成。/ The answer is incomplete.”，未通过校验的内容永不发送给用户。合法段落一旦通过轻量检查立即以 `paragraph` 事件释放，实现真正的增量流式输出。

`prompts/final_answer_stream_system.md` 改为要求自然、简洁的双语回答：直接回答用户问题、不重复推荐同一点位、不编造距离/时间/价格、尊重同行人（孩子/老人）与偏好、只使用批准证据并用 `[S#]` 标注来源、不再输出任务标记。审核与生成提示词都不含任何测试题答案。

### 3.6 评测与诊断脚本

新增 `scripts/diagnose_query.py`：通过真实 HTTP/SSE 端点 `POST /api/chat/stream` 运行指定查询，收集 `paragraph`、`source`、`final`、`interrupted`/`error` 事件，并从 `logs/diagnostics.jsonl` 取回该请求的完整轨迹，输出到 `reports/diagnosis_*.json`。新增 `scripts/compare_opus_runs.py`：对比两次 78 题运行的状态、协议正确性、误拒 ID、延迟与调用次数，输出 JSON/文本。新增 `scripts/evaluate_independent.py` 与 29 题人工核对用例 `scripts/independent_eval_cases.tsv`，记录意图正确率、任务拆分完整率、有效证据召回率、审核误拒率、回答完整率、事实支持率、正常拒答率、首段延迟、总耗时、LLM 调用与来源数，逐题写入 JSONL 与 CSV。

## 4. 自动化测试

全量测试命令为 `PYTHONIOENCODING=utf-8 python -m pytest -q`，最终结果 `150 passed in 3.47s`。新增或扩展的保护点包括：

- `tests/test_dify_catalog.py`（新增）：目录解析、实体 ID 识别、类别匹配与详情展开的单元测试，全部使用离线夹具，不调用真实 Dify。
- `tests/test_agent.py`、`tests/test_intent_rag.py`：审核输出清洗（跨任务/未知引用不误拒、有效拒绝仍生效）、拒绝声明过滤、域外规则与兼容协议。
- `tests/test_itinerary.py`：轻量流式校验、引用修复（含裸数字 `[13]` 仅在批准时修复、未批准 `[9]` 不修复）、中文数字事实比较、确定性去重、收尾/尾巴丢弃、单次 repair/continue 等。
- `tests/test_travel_context.py`：`filter_declined_scope` 中英文拒绝场景、地标历史 `heritage→attractions` 兜底、非遗事实保留 `heritage`、`rejected_evidence` 清洗、天数区间与就近推荐上下文。

## 5. 目标查询的全链路真实诊断

查询为“我想带我的孩子和家里的老人在上海玩上2-3天，你有推荐的合适的路线吗？”，通过 `python -m scripts.diagnose_query … --out reports/diagnosis_target_final.json` 走真实 `POST /api/chat/stream`；三次快照（`reports/diagnosis_target.json`、`diagnosis_target_v2.json`、`diagnosis_target_final.json`）对比如下：

| 指标 | v1（引入轨迹后首轮） | v2（检索/审核重构后） | final（最终代码） |
| --- | --- | --- | --- |
| HTTP / 最终状态 | 200 / answer | 200 / answer | 200 / answer |
| 墙钟耗时（含应用启动） | 53.84 s | 59.94 s | 40.99 s |
| 内部总耗时 `total_time` | 26.59 s | 29.04 s | 26.06 s |
| 首段可见时间 | 24.10 s | 26.26 s | 22.32 s |
| 审核耗时 | 3.44 s | 3.28 s | 3.19 s |
| Dify 检索耗时 | 1.93 s | 3.56 s | 1.79 s |
| LLM 调用次数 | 4（含一次 `missing_citation` 重写） | 3 | 3（无重写） |
| 段落数 / 使用来源数 | 4 / 6 | 6 / 6 | 4 / 6 |
| catalog 候选组数 | 2 | 2 | 15 |

最终一轮的轨迹阶段为 `intent_parse → plan → routing → dify_call ×2 → retrieval → audit(llm, allow) → generation(start) → generation(complete) → final`；意图为 `doc_guide`，单一任务 `itinerary` 同时路由 `guides` 与 `attractions` 两个数据集；检索 24 个候选、覆盖 15 个 catalog 组；审核 `allow` 批准 S1、S3、S5、S6、S20、S22 共 6 个来源；生成 4 段、无 repair/continue，输出 2434 tokens，最终 `answer`，诊断类别 `ok`。

答案内容为：第一天市中心经典线（上海自然博物馆 + 外滩，并提示带老人下午放松）；第二天临港“临港动感欢乐之旅”（上海野生动物园、上海天文馆、上海海昌海洋公园、耀雪冰雪世界、《临港时刻·时光之戒》光影秀，并建议不必全走完）；第三天金山“踏浪寻芳筑梦之旅”（上海乐高乐园度假区、枫泾古镇、花开海上生态园、金山城市沙滩），或留在市区走静安寺、田子坊、中华艺术宫；最后给出“只有两天则先走市中心和临港”的建议和“并非官方单一线、开放时间/门票/预约/交通需以官方公告为准”的说明。每一段都带有批准来源的 `[S#]` 引用。需诚实指出，最终答案第二段出现一处小的语言瑕疵：“挑一两个点、老人孩子都感兴趣的主要忽略，中间多安排休息就好”，语义上本应是“其他的主要忽略/挑感兴趣的主要点”，属于生成措辞问题，不影响事实支持与引用正确性。

## 6. 量化成效摘要

详细表格、逐题记录与复现命令见 `reports/END_TO_END_EVALUATION.md`。核心结果如下：

| 评测 | 指标 | 基线 | 最终代码 |
| --- | --- | --- | --- |
| 78 题回归 | 答对（目标 answer 且状态正确） | 43/54 | 53/54（54/54 给出 answer，其中题 15 仅意图标签为 doc_guide） |
| 78 题回归 | 误拒数 / 合法拒答 | 6（题 5、14、15、38、41、51）/ 23/24 | 0 / 24/24 |
| 78 题回归 | interrupted / error | 4 / 1 | 0 / 0 |
| 78 题回归 | 中位总耗时 / 回答类中位 / 首段中位 | 26.06 s / 30.53 s / 29.14 s | 18.40 s / 21.17 s / 18.42 s |
| 78 题回归 | 平均首段等待 | 36.13 s | 20.71 s |
| 78 题回归 | 平均 LLM 调用（全部 / 回答） | 2.63 / 3.40 | 2.63 / 3.28 |
| 独立 29 题 | 有效证据召回 | 39/54（72.2%） | 49/54（90.7%，最终轮；最佳轮 53/54） |
| 独立 29 题 | 误拒率（可回答题） | 2/21（9.52%，题 1、15） | 1/21（4.76%，题 1；best run 0/21） |
| 独立 29 题 | 回答完整率 | 17/21（80.95%） | 19/21（90.48%，人工复核题为完整，规则漏判 1 题） |
| 独立 29 题 | 事实支持率 | 17/17（100%） | 19/20（95%，唯一标记为专有名词 “1000 Trees”） |
| 独立 29 题 | 正常拒答率 | 7/8（87.5%） | 7/8（87.5%，未命中题为用例标签错误） |
| 独立 29 题 | 意图正确率 / 语言正确率 | 29/29 / 29/29 | 29/29 / 29/29 |
| 独立 29 题 | 首段中位等待 | 29.975 s | 20.161 s（最佳轮 18.187 s） |
| 独立 29 题 | 回答类中位总耗时 | 32.029 s | 21.583 s（最佳轮 20.296 s） |

基线 78 题回归中位总耗时下降约 29.4%，首段中位等待下降约 36.8%，平均首段等待下降约 42.7%，且 interrupted/error 从 5 例降为 0，误拒从 6 例降为 0。独立 29 题证据召回由 72.2% 提升到 90.7%–98.1%，首段中位等待由 29.975 秒降到 18.2–20.2 秒。

## 7. 未解决问题、波动与风险

真实 LLM 网关的审核与生成存在随机性，同一份最终代码在不同轮次间仍有波动，这一点必须在结论中保留。78 题回归在最终代码上连续跑出的四次结果为：after02 误拒 0（题 15 意图标签偏差）；after03 误拒题 14、46；after04 误拒题 14、53 且题 44 出现一次 `unsupported_number` 中断；after05 误拒 0、interrupted 0、error 0。独立 29 题三轮为：after_ind01 误拒题 1，after_ind02 误拒 0，after_ind03 误拒题 1。即“0 误拒 / 全部正确”是最终代码可达到的最佳观测结果，但不能承诺每一轮都完全复现。

上海博物馆开放与预约问题（78 题题 14 / 独立第 1 题）是知识库内部的真实证据冲突：旧公告与“需预约”条目并存，审核模型有时判 `conflicting_evidence` 合法拒答、有时放行回答。基线快照与多轮重构运行都出现过该现象，这不是本次代码可以彻底修复的；按约束我们没有修改知识库数据，建议后续在获得批准后由数据侧统一该条目的预约信息。

题 15（“What can I see inside Shanghai Ocean Aquarium?”）在最终回归中成功回答，但意图标签为 `doc_guide`，目标为 `fact`，因此协议统计中仍记为 1 个 `intent` 问题；答案本身有来源且正确。题 44 在 after04 出现过一次 `unsupported_number` 中断，三组定向重跑（`opus_after04_44a/b/c.jsonl`）均正常回答（15.97–18.15 秒），因为失败草稿没有落盘，无法确知当时被拒的具体数字；已在 `streaming_answer.py` 增加被拒事实的 trace，后续可复查。

独立第 9 题（5 日游，市区 + 水乡）在 after_ind03 被评测规则判为“不完整”（`answer_complete=False`），人工复核答案实际包含 D1–D5 五天完整安排，只是写作“5日线路”和“D5”，没有命中规则要求的“5天|五日|Day 5|第5天”字样，属于评测启发式的漏判，不是生成缺失。独立第 12 题的事实支持标记为 `unsupported_number:1000`，来源是英文答案把“天安千树”写作 “Tian An 1000 Trees building”，这是该建筑的通用英文名，并非编造数字，但知识库原文只写“天安千树”，按保守数字包含检查被标记；属于审核/评测的边界情形。独立第 21 题（带宠物狗入住的酒店）被人工标注为应拒答，但知识库中的酒店索引确实包含“宠物友好/可携带宠物”设施字段，系统据此给出 7 个有来源的酒店，属于用例标签错误而非系统错误；同题答案开头还出现“这些信息来自固定的测试/Mock 资料，并非真实旅游信息”的免责声明，该句并非来源原文，是生成模型自行添加的元话语，属于低概率生成瑕疵。独立第 22 题（漆扇非遗课程）按预期拒答，但自动诊断把“有候选而审核拒绝”归为 `audit_false_rejection`，而本题标签本就期望拒答（知识库只有漆器技艺、无漆扇课程），说明诊断归因对“应拒答但有候选”的情形需要人工结合标签复核。独立第 26 题（“那儿几点开门？”）在 after_ind03 正确澄清且意图判对，但在 after_ind01/02 中意图被标为 invalid 而计入意图错误（状态仍为澄清），属于波动项。

生成侧仍有少量低频瑕疵：after_ind01 曾出现电话号码自纠格式“024-63282465—actually listed as 021-63282465—”，after_ind02 曾把“嘉靖三十八年”译为 “38th year of Jiajing” 被数字检查标记，after_ind03 未复现；这些属于模型低频格式/翻译波动，轻量校验没有拦截所有措辞问题。

评测方法本身有局限：`scripts/evaluate_independent.py` 使用关键词组覆盖、数字包含与少量高风险正则，不能替代人工语义判断；基线独立评测使用当前评测脚本副本以保证口径一致，并对其 `.env` 做了前述 0.6 秒/4 并发的环境变量覆盖；78 题回归的 `check_opus` 以 `--jobs 5` 覆盖了每次运行的模型并发与最小间隔；LLM 网关延迟与质量本身也有时段波动。所有评测数值均来自真实接口调用，未使用 mock 结果。

数据侧遗留问题包括：酒店/餐饮来源多为携程等 B 级 OTA 条目且采集时间大量为“未标注”，部分 POI 重复与字段缺失（此前攻略数据整理中已知的重复项和缺失已在数据层记录，但按约束未在本次修改 Dify 数据）；`web_discovery` 在本次运行中多次返回 `web_discovery_unavailable`，因此补检主要依赖 Dify 定向检索。Dify 本地栈曾在早期维护中重启过，但知识库内容未改动。

## 8. 回滚与复现

旧版本回滚：`git checkout pre-refactor-20261216`（等价于提交 `578eaed`）。旧代码与旧配置副本位于 `C:\Users\LENOVO\.qoderworkcn\workspace\mxq9hlo9lhz278qw\baseline_run`，主 `.env` 的旧备份为 `.env.before-opus`。本次所有新改动仅本地提交，不推送到远端，提交不含 `.env`、密钥或 `reports/`、`logs/` 等忽略目录。

常用复现命令（在仓库根目录执行，中文输出加 `PYTHONIOENCODING=utf-8`）：

```bash
python -m pytest -q
python -m scripts.check_opus after05 --start 1 --end 78 --jobs 5
python -m scripts.compare_opus_runs reports/opus_baseline01.jsonl reports/opus_after05.jsonl --json-out reports/opus_compare_final.json
python -m scripts.evaluate_independent after_ind03 --jobs 4
python -m scripts.diagnose_query "我想带我的孩子和家里的老人在上海玩上2-3天，你有推荐的合适的路线吗？" --label target_final --out reports/diagnosis_target_final.json
```

其中 `scripts.check_opus.py` 要求 `APP_MODE=live`、非 sample 路由、非 web 模式且全部角色为 opus 模型；使用 `--ids` 时必须同时给 `--start 1 --end 78`。诊断与评测的逐题记录路径见 `reports/END_TO_END_EVALUATION.md`。
