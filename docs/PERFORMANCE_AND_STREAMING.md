# 性能、证据审核与原生流式

默认运行方式仍为本地案例RAG＋统一需求解析，未更换案例、Embedding、索引或MiniLM权重。

## 当前模型和配置

2026-12-12按用户提供的本地文档与密钥文件更新。当前默认`https://api.chatanywhere.tech/v1`，所有活动角色均为`deepseek-v4.1-flash`，包括意图解析、证据审核、流式生成及严格模式Guard/Review。密钥只在`.env`，不要用模板覆盖现有文件。ChatAnywhere与OpenLux都已真实连通；本轮有限对照中ChatAnywhere更快，因此选为默认，未启用自动供应商轮转。

ChatAnywhere使用已实测的`thinking: {type: disabled}`；OpenLux已实测可用的是`reasoning_effort: none`，另一种关闭思考探针未通过，保留记录。不要盲目同时套用不同网关参数。API usage是网关报告值，部分OpenLux记录标为估算，不能当独立校准的Token计数。参数依据参见[DeepSeek官方说明](https://api-docs.deepseek.com/guides/thinking_mode/)，网关兼容性以本轮真实记录为准。

```dotenv
ANSWER_MODE=fast
LLM_MAX_CONCURRENCY=2
LLM_MIN_INTERVAL_SECONDS=2
LLM_QUEUE_TIMEOUT_SECONDS=25
REQUEST_TIMEOUT_SECONDS=90
LLM_STREAM_INCLUDE_USAGE=true
LLM_THINKING_MODE=disabled
LLM_REASONING_EFFORT=
EVIDENCE_AUDIT_MODEL=deepseek-v4.1-flash
EVIDENCE_AUDIT_MAX_TOKENS=650
EVIDENCE_AUDIT_TIMEOUT_SECONDS=45
DIFY_CONCURRENCY=3
```

## 默认调用链

`本地案例检索 → ①意图/需求/中文查询 → 程序范围检查 → Dify检索 → 去重/有效来源/任务候选检查 → ②精简语义审核 → ③原生流式生成 → 段落校验 → SSE`

正常无修复路径3次LLM调用；明确域外可0次，空证据/无任务候选可在意图解析后结束。保留原解析器有限的JSON/语义修复，所以异常修复可能超过3次，实际次数全部计入metrics，不能宣称每个请求硬性恰好3次。默认不执行生成后LLM复核。

`EvidenceGate`复用原范围/注入/时效规则，在LLM前检查证据ID、真实来源、绑定任务ID/查询/类别/数据集、重复、明确错误城市和任务无候选。模糊实体/属性相关性仍由一次语义审核判断，不能靠地名关键词替代。紧凑输出仅decision、reason_code、任务→证据ID、被拒ID和必要澄清，不生成答案/长引语/解释。任何关键任务不足整条拒答。

## 原生流式协议

最终请求实际发送`stream=true`，客户端读取上游SSE content delta并立即处理。仅在内存缓存到完整段落，经过轻量检查即发送，不等待整篇生成完成。

生成Prompt在`prompts/final_answer_stream_system.md`，输入只含原问题、必要用户历史、约束、批准任务和证据/来源。没有Few-shot案例、被拒片段、长审核解释、重复answer/claims全文。每段带轻量`[task_1]`和`[S1]`边界；程序移除任务标记，检查任务、批准来源、URL、明显新增数值/中文数值、若干高风险无依据表述、语言和长度，再输出正文。所有段落结束后检查任务覆盖。

这些规则**不证明每个句子的语义蕴含**，不能把“通过轻量检查”写成逐事实金标准。前置审核也会误判，剩余风险见实际报告。

接口保留`intent/plan/sources/delta/final`，新增`paragraph/source/done/interrupted`。`delta`是paragraph的兼容别名；新前端优先处理paragraph，避免重复显示。单段短答案可能接近生成完成才出现；多段答案已真实验证首段早于结束，不能将所有短问题描述为显著提前。

失败行为：

- 首段前发现不安全内容：统一中英文拒答；服务错误仍为错误。
- 首段后出现不支持内容、漏任务或上游异常：保留已显示部分、发送interrupted，**不发送成功final/done，不追加完整拒答**。
- HTTP接口收集同一条原生流，不再调用另一个回答模型。中断返回错误及明确partial结构，不伪装完整成功。
- 客户端断开：取消请求生产任务、关闭上游HTTP流并释放Semaphore；不把部分答案写入会话。

## 并发和时间预算

复用进程内AsyncClient连接池。Semaphore默认2；短锁只负责起始间隔调度，网络调用不持有全局串行锁。Dify默认有限并发3。原本地Embedding的`asyncio.to_thread`保留，已在启动预热，未改模型或索引算法。

90秒预算包括会话锁、Embedding、LLM排队、检索、审核、生成；排队另有25秒上限。记录单调时钟，恢复执行时再检查截止时间。事件循环/宿主若暂停，无法靠异步计时器保证暂停期间按墙钟主动响应；曾发生的异常已保留，新增event_loop_max_lag用于定位。部署需维持服务进程正常运行，不能从本轮有限测试承诺硬SLA。

每请求metrics含embedding_time、intent_llm_time、dify_time、evidence_filter_time、evidence_llm_time、llm_queue_time、generation_ttft、first_visible_time、generation_time、total_time、llm_call_count和逐次usage/错误/结构修复数。时间单位均秒；TTFT从生成HTTP实际启动到首个非空content；首段从请求进入到程序放行；真正客户端到达另在TCP基准记录。错误日志不含密钥。`logs/request_timings.jsonl`记录最终结局，`logs/performance.jsonl`为Agent层诊断。

2是每进程模型并发限制，不是已验证的供应商最大配额。默认不自动重试429，不无限重试网络错误；配额不足明确返回错误。未知部署反向代理仍需配置关闭缓冲；本机直连TCP已验证，未宣称验证所有代理。

## 回滚和运行

将`ANSWER_MODE=strict`显式切回上一轮整答JSON生成＋LLM复核＋缓冲SSE，新模型配置仍沿用当前值。`reports/performance/baseline/`保留修改前源文件快照，历史`FINAL_ANSWER_REPORT.md`保留。严格模式存在过度拒答样本，见报告，不作为默认生产链路。

```powershell
training/intent_classifier/.venv/Scripts/python.exe -m pytest -q tests
training/intent_classifier/.venv/Scripts/python.exe -m uvicorn main:app --host 127.0.0.1 --port 8001
```

性能复测会真实计费，请使用新版本名，不覆盖旧异常记录：

```powershell
training/intent_classifier/.venv/Scripts/python.exe -m scripts.benchmark_performance --version fresh_run
```

该脚本使用真实本地案例检索/LLM与明确虚构的固定知识资料，并非真实Dify。前端隔离测试另在`scripts/serve_performance_ui.py`和`check_frontend_stream.cjs`，固定解析计划，仅证明真实审核/生成下的DOM渲染与取消行为。所有测试资料均不进入训练集/案例库/旅游知识库。
