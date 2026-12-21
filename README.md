# 上海漫游 · Shanghai Tourism Agent

面向中英文游客的上海文旅问答与行程规划课程项目。用自然语言描述天数、预算、同行人和偏好，助手将独立需求拆为中文检索任务，按证据筛选并生成旅行建议。支持中英文混合提问、连续追问、流式输出和中断。

[本轮审核与回答改进报告](docs/AGENT_REVIEW_AND_IMPROVEMENT.md) · [历史 Opus 回归报告](docs/OPUS_EVALUATION.md)

![桌面端首页](docs/home.png)

[English UI](docs/english.png) · [手机页面](docs/mobile.png) · [意图案例检索](intent_rag/README.md) · [流式回答](docs/PERFORMANCE_AND_STREAMING.md) · [环境变量模板](.env.example)

## 快速启动

**提交包使用方法**　解压到可写目录，Windows 安装 Python 3.11 后双击 RunDemo.bat，首次运行需联网安装依赖。启动后访问 [离线聊天页](http://127.0.0.1:8010/)。正式版按下文配置。

推荐 Python 3.11，无需 Node 构建前端。新克隆默认运行离线演示，无需密钥。已有本地配置的用户可以用下方环境变量临时覆盖模式。

```powershell
git clone https://github.com/zyh12341/shanghai-tourism-agent.git
cd shanghai-tourism-agent
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\scripts\demo.bat
```

macOS 或 Linux 在仓库根目录运行

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
APP_MODE=demo python -m uvicorn main:app --host 127.0.0.1 --port 8001
```

打开 [聊天页](http://127.0.0.1:8001/)。右上角切换中文或 English，回答可跟随提问或指定语言。点击路线填入问题，按 Enter 发送，Shift+Enter 换行。访客页面和复制内容只展示正文。证据编号用于后台核验。用 Ctrl+C 停止服务。端口占用时可改用 `python -m uvicorn main:app --port 8027`。

## 三种展示方式

| 运行方式 | 配置 | 适用范围 |
| --- | --- | --- |
| 离线路线浏览 | APP_MODE=demo | 根据地名或主题匹配杨浦、金山、浦东三条双语节选，无模型调用。追问“这条路线”可以找回上一条线路 |
| 真实 AI 小样 | APP_MODE=live，SAMPLE_ROUTES=true | 本地三条节选，真实模型解析、审核和生成。Windows 可双击 scripts/sample_ai.bat |
| 正式知识库 | APP_MODE=live，SAMPLE_ROUTES=false | 通过 Dify 检索真实文档，需配置模型、知识库密钥和各库 ID。Windows 双击 scripts/start_windows.bat |

另有 APP_MODE=mock 供协议测试。离线演示不提供任意问题推理。小样模式使用关键词筛选，资料只覆盖部分路线和景点，缺失的酒店、餐饮、实时票价等不能保证回答。三条节选来自组内 2026-12-09 路线资料，原始出处保留在开发接口中，游玩建议仅供参考。

## 配置真实模型

仅在没有 .env 时复制模板。已有的 .env 请保留。

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

在本地 .env 填写 LLM_API_KEY 并确认 LLM_BASE_URL 与密钥所属服务一致。本项目通过 OpenLux 使用 Claude Opus 5.5，网关模型 ID 为 `claude-opus-5-5`。意图解析、证据审核、可选复核和流式回答均使用该模型。使用与该网关匹配的密钥。真实模型会接收问题、相关历史和选中的资料，产生 API 用量。设置 APP_MODE=live、SAMPLE_ROUTES=true 后执行 `python main.py`。切换配置后重启服务。

- INTENT_CLASSIFIER_MODE=llm 可直接用模型解析。默认 rag_llm 先检索本地案例，模型文件缺失时降级为直接解析。检查健康接口中的 intent_examples.ready。
- 如需本地案例检索，激活虚拟环境后安装 `python -m pip install -r requirements-intent-rag.txt`。将原始 [多语言 MiniLM](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2) 放入 INTENT_EMBEDDING_PATH 指定目录，包含 model.safetensors、config.json 和 tokenizer 文件。执行 `python -m intent_rag.cli build`，再用 `python -m intent_rag.cli retrieve --query "A two-day trip in Yangpu"` 检查。默认 CPU，索引本地生成。
- ANSWER_MODE=fast 按段审核后显示，strict 先完整审核再分段发送。REQUEST_TIMEOUT_SECONDS 控制请求预算。
- 正式运行时设置 APP_MODE=live、SAMPLE_ROUTES=false，在 .env 填写 DIFY_BASE_URL（含 /v1）、DIFY_DATASET_API_KEY 和 DIFY_DATASET_* 各库 ID。关闭 SAMPLE_ROUTES 再启动。健康接口只检查配置是否存在，连通性需单独测试。

## 与开题对应的模块

| 模块 | 实现 | 验证重点 |
| --- | --- | --- |
| 意图与需求解析 | agent/rag_intent_parser.py、intent_rag/ | 161 条机器复核案例，四分类、约束保留、独立任务拆分及中文查询 |
| 多类检索 | tools/dify_rag_tool.py、agent/sample.py | 景点、攻略、住宿、餐饮、交通、非遗的证据归属与去重 |
| 回答生成 | agent/evidence_gate.py、agent/streaming_answer.py、prompts/ | 证据不足时拒答或澄清，保留引用，中断时标注未完成 |
| 会话与展示 | main.py、core/sessions.py、static/ | 浏览器多轮聊天、逐日排版、复制、取消和重置 |

例如“上海三天，带娃别太赶”属于单项攻略需求。加上“另外推荐一家酒店”后，应为住宿建立独立任务。案例检索只辅助理解问题，旅游事实来自资料检索。项目不处理酒店交易或实时导航。机器复核案例不作为人工测试金标准。

## 接口与测试

[交互式接口文档](http://127.0.0.1:8001/docs) 提供请求字段说明。GET /api/health 查看状态，POST /api/chat 返回 JSON，POST /api/chat/stream 返回 SSE。两种问答请求共用以下格式。

```json
{"query":"杨浦区两日游路线怎么安排？","session_id":"demo-1","user_id":"visitor-1","output_language":"zh"}
```

省略 output_language 自动跟随问题。网页使用 POST /api/chat/stream?reader=true，仅呈现正文。默认接口仍返回引用供开发核验。组合行程支持按攻略地点补查餐饮，地名匹配不代表已核实步行距离或实时路况。流式客户端按 status、sources、paragraph 或 delta、final 更新，忽略标记 alias_of=paragraph 的重复 delta。遇到 interrupted 或 error 保留已显示部分。会话仅保存在进程内，最多保留 12 条消息，空闲 30 分钟过期。默认仅在本机演示。

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

GitHub Actions 运行离线测试和 JS 语法检查。Windows 安装 Chrome 和 Node 22+ 后，启动离线演示，另开终端运行 `node scripts/check_frontend_stream.cjs --demo` 检查桌面和手机交互并更新截图。真实模型脚本不在 CI 自动运行。

本地 Dify 已验证 5 个知识库、6 次直接召回和杨浦两日游端到端问答。餐饮和酒店共库时 DINING、HOTELS 填相同 ID，HERITAGE 填非遗库 ID。尚未完成全库相关性评测及开题中的检索对照实验。训练资料、旧检查点、运行日志、个人密钥和本地审计报告均不随仓库发布。

## 联网辅助推荐与追问

正式服务可在本地 .env 启用 WEB_DISCOVERY=true，并指定 WEB_MODEL=claude-opus-5-5。通过 /messages 调用 web_search_20250305，每次最多搜索一次，仅使用带搜索结果引文的候选名称辅助本地检索和排序。可能额外计费，分发模板默认关闭。搜索请求仅发送白名单中的上海行政区和固定主题，不附原始提问或会话。成功的同区候选缓存在进程内一小时，失败短暂缓存一分钟。搜索不可用时回退到原有知识来源。

网页线索只用于检索扩展和同名候选排序，不直接采信模型撰写的搜索摘要，不用搜索排名证明知名度。data/district_sources.json 含本轮整理的徐汇区公开资料摘要及原始网址，和 Dify 结果一起接受审核。静态报道不能证明实时营业。地名筛选不能替代地图测距。

在同一对话中输入“我想在徐汇区玩个2-3天，有哪些景点和附近美食？”再说“3天左右，想打卡出名的景点”。天数区间按短版加可选延伸，追问继承尚未取消的需求。页面刷新、新建对话、30 分钟无操作或服务重启会丢失当前上下文。服务保留最多 12 条消息，意图解析读取最近 6 条。

[意图与误拒答复核](docs/INTENT_CHECK.md) 说明功能探针的运行方式、分类边界和实测限制。

## 分享到公网

电脑和Dify运行时，双击 `ShareWebsite.bat` 即可启动HTTPS分享入口。在 `Website-Address.txt` 查看当前可分享的网址。双击 `StopSharing.bat` 关闭分享。固定域名采用免费ngrok账号，首次使用 `ConfigureNgrok.bat` 在本机完成授权。当前用户已配置登录后先启动网站，Dify与助手就绪后开放问答。未配置ngrok时手动启动仍可使用免费临时域名，详细限制见 [网站分享说明](docs/SHARE_WEBSITE.md)。
