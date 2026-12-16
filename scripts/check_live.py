"""Real LLM checks only. Never claim this tests Dify or end-to-end retrieval."""
import argparse
import asyncio
import json
import time
from datetime import datetime,timezone
from core.config import Settings,ROOT
from core.llm_client import LLMClient,ServiceError
from core.schemas import ChatRequest,Evidence,Citation,Constraints,QueryPlan,RetrievalQuery
from agent.intent_router import LLMIntentClassifier
from agent.query_parser import QueryParser
from agent.merge_chain import EvidenceMerger,answer_messages

CASES=[
    ('上海博物馆在哪里？','fact','zh'),
    ('外滩晚上有啥好逛的？','doc_guide','zh'),
    ('带爸妈玩三天，不想太赶','doc_guide','zh'),
    ('Where is the Bund?','fact','en'),
    ('Plan a 3-day trip in Shanghai','doc_guide','en'),
    ('The Bund 附近有什么好吃的？','doc_guide','zh'),
    ('请用英文介绍豫园','fact','en'),
    ('帮我写个排序算法','invalid','zh'),
    ('三天游玩、住景点附近、安排餐饮','multi_mix','zh'),
]


async def main(full):
    s=Settings.load();client=LLMClient(s)
    classifier=LLMIntentClassifier(client);parser=QueryParser(client)
    result={'timestamp':datetime.now(timezone.utc).isoformat(),'test_type':'REAL_LLM_ONLY',
        'models':{'classification':s.classify_model,'parsing':s.parser_model,'generation':s.generation_model},
        'temperature_sent':s.send_temperature,'classification_temperature':s.classify_temperature,
        'max_tokens_sent':s.send_max_tokens,'embedding_tested':False,'dify_tested':False,'real_end_to_end':False,'cases':[]}
    try:
        start=time.monotonic()
        text=await client.complete('classify',[{'role':'user','content':'Reply only OK.'}])
        result['connectivity']={'status':'passed','latency_s':round(time.monotonic()-start,2),'content_present':bool(text)}
        print('REAL chat completions: passed',flush=True)
        if full:
            sem=asyncio.Semaphore(1)
            async def test_case(query,expected,language):
                async with sem:
                    case={'query':query,'expected_intent':expected,'expected_language':language}
                    try:
                        intent=await classifier.classify(query,[])
                        case['intent']=intent.model_dump()
                        case['classification_passed']=intent.intent==expected and intent.output_language==language
                        if intent.intent!='invalid':
                            plan=await parser.parse(query,[],intent)
                            case['plan']=plan.model_dump()
                            case['planning_schema_passed']=True
                        print('REAL case:',query,case['classification_passed'],flush=True)
                    except ServiceError as e: case['error_code']=e.code;print('REAL case failed:',query,e.code,flush=True)
                    return case
            for values in CASES:
                case=await test_case(*values)
                result['cases'].append(case)
                (ROOT/'docs/LLM_LIVE_CHECK.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
                if case.get('error_code') in ('llm_http_429','llm_rate_limited'):
                    result['stopped_due_to_rate_limit']=True
                    return
            # Synthetic evidence is clearly labelled: this tests model integration, not factual travel quality.
            sources=[Evidence(id='S1',content='模拟证据：测试路线只有虚构的甲站与乙站。',citations=[Citation(dataset_id='fixture',document='SYNTHETIC integration fixture')]),
                     Evidence(id='S2',content='模拟证据：乙站之后建议休息。',citations=[Citation(dataset_id='fixture',document='SYNTHETIC integration fixture 2')])]
            try:
                synthesis=await EvidenceMerger(client).merge('整合模拟路线，不要加入真实旅游事实',sources)
                result['merge']={'status':'passed','note_count':len(synthesis.notes),'synthetic_evidence':True}
                request=ChatRequest(query='In English, describe only the synthetic test route. Clearly label it as synthetic.')
                intent=await classifier.classify(request.query,[])
                # This query is a test instruction rather than a real tourism question; force output language only for this generation probe.
                intent.output_language='en'
                plan=QueryPlan(constraints=Constraints(),retrieval_queries=[RetrievalQuery(query_zh='模拟路线',categories=['guides'])])
                parts=[v async for v in client.stream(answer_messages(request,intent,plan,sources,synthesis,[],[]))]
                answer=''.join(parts)
                result['stream_generation']={'status':'passed' if answer else 'failed','synthetic_evidence':True,'answer':answer,'chunk_count':len(parts)}
                print('REAL merge and SSE generation: passed (synthetic evidence)',flush=True)
            except ServiceError as e: result['merge_or_generation_error']=e.code
    except ServiceError as e:
        result['connectivity']={'status':'failed','error_code':e.code}
        print('REAL chat completions: failed',e.code,flush=True)
    finally:
        await client.close()
        path=ROOT/'docs/LLM_LIVE_CHECK.json'
        path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print('Saved docs/LLM_LIVE_CHECK.json (no credentials)',flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--all',action='store_true')
    asyncio.run(main(p.parse_args().all))
