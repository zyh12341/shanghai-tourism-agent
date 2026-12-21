# 意图案例检索

案例用于理解问法，旅游事实交给 Dify 检索。data/cases.jsonl 含 161 条机器复核案例，覆盖 145 个语义组。保留原文、语种、意图、约束、任务、中文查询和复核标记。案例不充当评测真值。

## 本地构建

按[主项目说明](../README.md)配置 INTENT_EMBEDDING_PATH，在仓库根目录执行

```sh
python -m pip install -r requirements-intent-rag.txt
python -m intent_rag.cli build
python -m intent_rag.cli retrieve --query "Two days in Yangpu, 带爸妈"
```

预训练多语言 MiniLM 产生 384 维单位向量。先召回 15 条，再按语义组去重，通过最大边际相关性和边界对照选择至多 5 条。索引按数据与模型指纹在本地重建。无匹配或模型不可用时，在线解析可以退回直接调用语言模型。

配置真实模型后可用 `python -m intent_rag.cli parse --query "上海三天，另找间酒店"` 查看任务，添加 `--no-examples` 可关闭案例检索。两种解析都会产生 API 用量。
