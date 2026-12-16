# 最终回答：严格证据门禁

> 本文保留上一轮严格模式的设计记录。2026-12-12起默认链路已改为`ANSWER_MODE=fast`，模型统一为新接口`deepseek-v4.1-flash`。当前行为、原生流式、并发和切回严格模式的方法见[性能与流式说明](PERFORMANCE_AND_STREAMING.md)，实际计时见[本轮报告](../reports/PERFORMANCE_OPTIMIZATION_REPORT.md)。下文旧交大参数及整答缓冲描述不代表当前默认配置。

本模块复用原Agent、DifyRetriever与交大OpenAI兼容LLMClient。保留原请求、intent/plan/sources/answer结构，新增`answer_result`，不改意图案例、Embedding或模型权重。

## 执行顺序

`原始问题＋用户历史 → 已有意图/需求解析 → 任务ID与Dify来源绑定 → AnswerGuard → 结构化回答草稿 → 程序校验＋独立证据复核 → 已验证的HTTP/SSE输出`

原`EvidenceMerger`不再在实际回答链中另行调用，回答上下文由原`merge_chain.answer_messages`统一组织。最终回答只走`FinalAnswerService`这一条路径，避免旧自由生成流绕过门禁。

## 输入与证据

- 原始问题、意图完整字段、原始解析、实体/约束、全部任务和中文查询、最近历史一起传入，当前要求优先于历史。
- 任务由程序编号`task_1`等，按QueryPlan查询顺序稳定生成；`plan.task_ids`与查询顺序对齐。
- Dify每次命中保留任务ID、查询、类别、数据集、文档/片段ID、标题、URL、分数及可取得的有效期元数据。
- 去重后同一片段的多个任务命中保存在`Evidence.bindings`，不会因文本合并丢失对应关系。语义支持关系由Guard另行建立，一个真实片段可支持多个任务。

## 回答资格

`agent/answer_guard.py`包含独立门禁；规则Prompt在`prompts/answer_guard_system.md`。

1. 范围：上海文旅；没有上海但已有本地上下文可有效，上海金融/编程等无效。**新最终回答策略严格拒绝含域外独立需求的整条请求。** 既有解析器可保留域内任务及out_of_scope_requests作诊断，但最终层不再给混合部分答案。
2. 解析：根据原始问题独立检查标签/实体/约束/任务。多个事实仍fact，多日多约束仍doc_guide；实质性冲突直接记录intent_conflict，不偷偷改标签或重新规划。
3. 语义证据：逐任务检查城市、对象、属性、条件及真正的答案信息；分数高不等于相关。有一个关键任务缺证据就拒答。不得将餐厅介绍用作景点开放时间、住宿介绍用作房价。
4. 冲突/时效：关键事实矛盾不能任选，已明确过期的资料过滤；当前没有可信实时数据通道，实时空房/房价/余票/营业状态等无法凭静态介绍确认。
5. 注入：可识别的文档恶意指令片段先过滤，其余外部资料仍仅作数据，由语义门禁和最终复核防护。不能声称穷尽了所有注入方式。

Guard引用必须是本次source.content真实原文，任务与来源ID必须有效；关键事实锚点提供同条件冲突的程序检查。缺知识和检索错配不假装成用户需补信息；用户指代本身不清可进入独立确认的澄清流程。

程序还在检索前检查任务与查询是否一致、单一fact任务却标multi_mix、原文明示追加酒店/餐饮但计划缺相关类别，以及显式编程独立需求。追加服务检查采用保守的中英文表达锚点，避开“酒店已订”“不要再推荐酒店”“酒店附近餐厅”等反例。它们是解析一致性兜底，**不是穷尽自然语言的分类器**；其余实体、否定、复杂约束和任务完整性仍依赖语义审查。真实接口首次发现LLM多阶段共同漏审的记录及修复见报告。

## 生成与校验

`prompts/final_answer_system.md`为独立可维护的最终System Prompt。模型返回`AnswerDraft`，其中claims逐段组成完整answer，禁止另塞未归属claims的内容。

程序检查：

- 四类意图不被回答层悄悄改写；关键任务全覆盖。
- claim引用的source确实存在、原文引语确实出现，并属于该任务已通过Guard的来源集合。
- 不存在未知来源编号/编造URL；数值不能超出所引原文（允许明确行程天数的组织标题）。这是保守校验，不是所有数字语义的形式化证明。
- `answer_review_system.md`单独审查每个完整claim的语义蕴含、范围、任务覆盖、语言和冲突，避免“引语存在却不能推出回答”。
- 最终引用对象由程序从实际返回的Citation构造，标题、URL不由回答模型自由生成。

三段通过才为answer；中间文本不会发给用户。正常合格回答最多经过Guard、生成、复核三次结构化调用；这是替代旧merge＋自由stream后的安全链路，不按每个任务额外调用。明显结构拒答/无证据/全注入可零次，语义拒答通常一次。每个结构调用沿用已有最多一次JSON修复，网络错误不靠重试伪装成功。

## 拒答与异常

统一话术只由`core/answer_schemas.py:REFUSALS`维护：

- 中文：抱歉，目前这个问题我们还无法为您解决。
- 英文：Sorry, we're currently unable to help with this question.

拒答status=refuse、evidence_sufficient=false、supported_task_ids=[]、citations=[]，不再加实质性事实。reason_code仅用于后端/调试API，普通前端不展示标签、阈值或原因码。

非法结构或无法确认安全性按受控拒答处理；鉴权、限流、超时、Dify配置/检索故障仍按现有ServiceError返回，不冒充知识不足或成功检索。澄清不是refuse，`answer_result`留空并沿用plan.needs_clarification。

## HTTP与SSE

原`POST /api/chat`和`POST /api/chat/stream`保持。SSE现在是**非流式结构化生成全部验证完后再分段发送**，不是模型原生Token流。可能先收到处理中status；首个答案delta之前已完成资格、草稿和复核。被拒绝草稿、无关证据和恶意片段不会作为答案或最终sources推给用户。

前端不展示内部拒答码、分类模式、Prompt或密钥；开发者仍可通过结构化`answer_result`和本地审计记录排查。拒答只显示统一话术。

## 配置

当前`.env`密钥与参数不被工具覆盖。以下变量可在需要时配置，密钥仍仅使用现有LLM_API_KEY：

```dotenv
LLM_GENERATION_MODEL=deepseek-chat
LLM_GENERATION_TEMPERATURE=0.1
LLM_GENERATION_MAX_TOKENS=2500
LLM_GENERATION_TIMEOUT_SECONDS=90
ANSWER_GUARD_MODEL=deepseek-chat
ANSWER_GUARD_TEMPERATURE=0
ANSWER_GUARD_MAX_TOKENS=3000
ANSWER_GUARD_TIMEOUT_SECONDS=90
ANSWER_REVIEW_MODEL=deepseek-chat
ANSWER_REVIEW_TEMPERATURE=0
ANSWER_REVIEW_MAX_TOKENS=1800
ANSWER_REVIEW_TIMEOUT_SECONDS=90
ANSWER_MAX_EVIDENCE_CHARS=60000
ANSWER_DEBUG_CONTENT=false
```

模型、温度、长度、超时集中在Settings，与分类解析分别配置但共用同一交大客户端。输出截断返回服务错误，不发送半截文本。大规模上下文超过上限时保守拒答，不随便截掉关键任务。

默认审计`logs/final_answer_audit.jsonl`保留状态、原因、任务/来源映射和片段内容指纹，不记录原问题、候选回答或完整片段；中文检索表达及来源元数据仍可能含用户需求信息。只有显式启用ANSWER_DEBUG_CONTENT才保存完整测试上下文。日志不含API密钥，logs已在gitignore中。

## 验证

```powershell
training/intent_classifier/.venv/Scripts/python.exe -m pytest -q tests
# 下面会真实调用现有DeepSeek，资料是明确标记的虚构固定资料，不是真实Dify：
training/intent_classifier/.venv/Scripts/python.exe -m scripts.check_final_answer_live --version v2
# 固定上游的HTTP/SSE协议联调，最终回答部分真实调用DeepSeek：
training/intent_classifier/.venv/Scripts/python.exe -m scripts.check_final_answer_http --version v2
```

测试资料在`scripts/final_answer_fixtures.py`，不会混入意图案例库或旅游知识库。真实结果、Dify配置状态、端到端覆盖边界见[FINAL_ANSWER_REPORT.md](../reports/FINAL_ANSWER_REPORT.md)。

真实调用脚本按版本保存JSONL并跳过已运行案例，避免无意重复计费。修改Prompt后必须用新的`--version`，不可把不同版本结果混写。HTTP/SSE脚本同样保存独立记录；这些工具只用于开发验证，不是正式准确率评估。
