"""Development diagnostics. Machine expectations only; no frozen dataset access."""
import asyncio
import json
from agent.rag_intent_parser import RAGIntentParser
from core.config import Settings, ROOT
from core.llm_client import LLMClient, ServiceError
from intent_rag.check_live import PROBES

EXTRA = [
    ['东方明珠附近该怎么逛', 'doc_guide', ['guides'], '东方明珠'],
    ['武康路周边随便走走，别太累', 'doc_guide', ['guides'], '武康路'],
    ["What can I explore around People's Square?", 'doc_guide', ['guides'], '人民广场'],
    ['去外滩怎么走？从人民广场出发', 'fact', ['transport'], '外滩'],
    ['上海博物馆几点开放，需要预约吗', 'fact', ['attractions'], '上海博物馆'],
    ['徐家汇附近有啥好吃的？', 'doc_guide', ['dining'], '徐家汇'],
    ['帮我排个city walk，酒店订好了，不用管吃饭', 'doc_guide', ['guides'], ''],
    ['给我一个上海三天游玩的具体行程，以及每天的推荐住宿，还有相关景点附近的推荐餐饮', 'multi_mix', ['guides', 'dining', 'hotels'], ''],
    ['我想在徐汇区玩个2-3天，你有什么推荐的地方吗；另外，景区附近都有什么好吃的', 'multi_mix', ['guides', 'dining'], '徐汇'],
    ['3天左右，景点，我想打卡一些出名的', 'multi_mix', ['guides', 'dining'], '徐汇', '我想在徐汇区玩个2-3天，你有什么推荐的地方吗；另外，景区附近都有什么好吃的'],
    ['改成一天，吃饭就不用了', 'doc_guide', ['guides'], '徐汇', '我想在徐汇区玩个2-3天，你有什么推荐的地方吗；另外，景区附近都有什么好吃的'],
    ['I have two days near the Bund. Suggest a walk and a place to eat.', 'multi_mix', ['guides', 'dining'], '外滩'],
    ['去上海办护照需要哪些证件', 'invalid', [], ''],
    ['上海哪里可以借书办读者证', 'invalid', [], ''],
    ['我在上海，帮我做一份成都旅游攻略', 'invalid', [], ''],
    ['南京路步行街怎么玩', 'doc_guide', ['guides'], '南京路'],
    ['那儿呢？', None, [], ''],
    ['还有小朋友能玩的地方吗？', 'doc_guide', ['attractions'], '外滩', '想逛逛外滩周围'],
    ['那附近有啥好吃的', 'doc_guide', ['dining'], '豫园', '豫园几点开门'],
    ['老街和寺庙都想看，三天能安排吗', 'doc_guide', ['guides'], ''],
]


async def run(name):
    s = Settings.load()
    llm = LLMClient(s)
    parser = RAGIntentParser(s,llm)
    await parser.start()
    rows = [(p['query'],p['intent'],[],None,p.get('history',[]),p['tasks'],p['output']) for p in PROBES]
    for q,label,cats,anchor,*prev in EXTRA:
        history = [{'role':'user','content':prev[0]}] if prev else []
        rows.append((q,label,cats,anchor,history,len(cats),'en' if q.isascii() else 'zh'))
    sem = asyncio.Semaphore(3)
    path = ROOT/'reports'/('intent_flow_'+name+'.jsonl')
    path.parent.mkdir(exist_ok=True)
    async def check(i,row):
        q,label,cats,anchor,history,count,lang = row
        record = dict(id=i,query=q,expected=label,expected_categories=cats)
        async with sem:
            try:
                result,debug = await parser.parse_with_debug(q,history)
                actual = {k for t in result.tasks for k in t.categories}
                errors = []
                if label and result.intent!=label: errors.append('intent')
                if result.needs_clarification != (label is None): errors.append('clarify')
                if len(result.tasks)!=count: errors.append('count')
                if not set(cats)<=actual: errors.append('routing')
                if anchor and not any(anchor in t.query_zh for t in result.tasks): errors.append('anchor')
                if result.output_language!=lang: errors.append('language')
                record.update(result=result.model_dump(),errors=errors,grounding=debug['grounding_errors'])
            except ServiceError as exc:
                record.update(errors=[exc.code])
            with path.open('a',encoding='utf8') as f:
                f.write(json.dumps(record,ensure_ascii=False)+'\n')
    try:
        if path.exists(): raise FileExistsError(path)
        await asyncio.gather(*(check(i,row) for i,row in enumerate(rows)))
    finally:
        await llm.close()


if __name__=='__main__':
    import sys
    asyncio.run(run(sys.argv[1]))

