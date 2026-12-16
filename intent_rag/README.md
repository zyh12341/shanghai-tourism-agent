# 本地案例RAG增强意图解析

本模块只检索“如何理解用户需求”的案例。Dify另行检索旅游事实，两套RAG的数据、向量和结果互不混用。

默认链路为原始预训练多语言MiniLM句向量 → 本地NumPy余弦召回 → 去重/MMR/相关边界对照 → DeepSeek Flash一次输出意图、实体、约束、独立任务、中文查询及回答语言。旧MiniLM分类器代码与检查点继续保留，不作为默认模型。

## 运行

在`shanghai_tourism_agent`目录执行，优先复用现有环境：

```powershell
$py = '.venv/Scripts/python.exe'
& $py -m intent_rag.cli build
& $py -m intent_rag.cli retrieve --query 'I have a hotel already. Suggest a gentle walk in Xuhui.'
& $py -m intent_rag.cli parse --query '先查展馆是否需要预约，再另外推荐晚饭餐厅。'
& $py -m intent_rag.cli parse --no-examples --query 'Can I take a stroller into this museum?'
& $py -m intent_rag.cli review
& $py -m pytest -q tests
& $py main.py
```

真实API密钥只从项目`.env`读取，不要粘进命令或案例。`parse`调试会显示用户问题与返回结构，但不会打印密钥。完整启动继续使用现有FastAPI `/api/chat`、`/api/chat/stream`，默认端口8001。

## 配置与回滚

```dotenv
INTENT_CLASSIFIER_MODE=rag_llm
INTENT_EMBEDDING_DEVICE=cpu
INTENT_RAG_RECALL_K=15
INTENT_RAG_EXAMPLE_K=5
INTENT_RAG_MIN_SCORE=0.25
INTENT_RAG_MMR_LAMBDA=0.75
INTENT_RAG_EXAMPLE_MAX_CHARS=9000
INTENT_PARSE_MAX_TOKENS=2400
```

`INTENT_EMBEDDING_PATH`默认指向`training/intent_classifier/models/pretrained_minilm`。该目录只有原始Transformer缓存，代码用SentenceTransformer按原模型卡的mean pooling和128长度组装；没有下载新权重或微调。不允许把带`classifier.pt`的分类检查点当句向量模型。CPU默认，也可配置CUDA。环境缺依赖时参考根目录`requirements-intent-rag.txt`，本轮已复用现有依赖，没有批量安装。

模式：`rag_llm`启用本地案例，`llm`不检索案例、直接统一LLM解析；`local`保留原MiniLM+旧需求解析器，仅在显式配置合法可用的本地分类器后使用。现有首轮模型尚未通过正式验证，`local`仍会被其验证门禁拒绝，不能绕过门禁称其可上线。旧`hybrid`仅保留兼容，不推荐新配置使用。修改环境后重启服务。原两次调用的旧类也保留，可通过依赖注入回滚测试。

## 数据、索引维护与审查

`data/cases.jsonl`为活动案例库，`data/selected_inputs.jsonl`保留筛选来源，`data/annotation_progress.jsonl`为真实DeepSeek结构提取记录，`data/pending_review.jsonl`为争议/不符合证据门禁的记录。机器案例标为`machine_verified`，不伪装成`human_approved`。集中只读审核表由`review`命令生成至`reports/INTENT_RAG_REVIEW.html`，高风险优先。

增删改`cases.jsonl`后执行`build --force`显式更新。请求时也会检查案例指纹、模型权重/Tokenizer指纹；变化后重建。仅`machine_verified`或带真实签核记录的`human_approved`进入索引，pending/rejected不入。保留稳定ID与原语义组，翻译不能改任务含义。不要导入开发、测试、诊断题或旧实习数据。重跑案例标注使用`python -m intent_rag.build_cases`，会调用真实API并复用进度，日常维护不必重跑生成。

索引在`index/vectors.npy`与`index/meta.json`，保存384维float32、L2归一化矩阵、ID顺序、数据/模型指纹、文件内容校验与模型revision。旧BGE-M3或API缓存不兼容，也不读取。批量原子替换文件；建议本地单worker运行，跨进程并发更新不一致会因指纹/矩阵校验失败重建，而不会静默用错误ID。

先召回15条，再按原语义组与同类近重复去重，MMR选择最多5条；只有相关性足够才加入另一标签边界例。0.25是当前案例分布下的保守示例门槛，非意图判决阈值，不沿用BGE的0.6。调试输出每条相似度、标签、语种、选取状态和原因。没有匹配或Embedding失败时使用无案例的同一LLM解析，并在plan/health显示降级。

## 结构与边界

四类仍是fact/doc_guide/multi_mix/invalid；多个事实仍fact，多约束行程仍doc_guide，只有独立交付才multi_mix。分类不确定也保留已识别任务。上海专属范围下，明确其他城市旅游属域外；未写上海不是域外。参观与图书馆办证业务分开。没有证据可回答时仍走现有Dify空检索拒答，不把知识覆盖不足变成invalid。

`ParsedIntent`用Pydantic验证，tasks含type/query_zh/categories/request_evidence；实体、非空约束分别要求引用原问题/用户历史的证据。只引用助手历史不构成用户约束。英文输入仍生成中文检索query，同时保留英文回答语言。类型校验与原文引用不能证明所有语义蕴含，案例机器审核和线上LLM仍有剩余错误风险，实际结果见运行报告。

一般一次LLM完成分类和解析。JSON不合法最多修复一次，字段证据错误最多语义修复一次；极端情况下可至4次调用，不无限重试。仍不可靠则明确澄清，保留能逐字支持的独立任务；上游连接、鉴权或限流失败返回现有ServiceError，不以Mock替代。案例不提供旅游事实，不能覆盖当前用户的地点、预算、天数和其他要求。

## 参考与实验范围

借鉴[NAACL 2021论文](https://aclanthology.org/2021.naacl-main.59/)中的带标签案例检索、领域适应思路。本项目是预训练Embedding+LLM Few-shot；没有复现论文的相似度训练、span级检索与解码。

本轮真实功能探针独立于案例，不读冻结测试；LLM与RAG的功能对照仅是开发参考，不是正式准确率或RAG必然提升的证明。真实API、检索分布和剩余问题汇总在本地运行报告（未随仓库发布）。

