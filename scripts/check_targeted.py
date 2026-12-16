"""Recheck observed semantic defects after prompt fixes; real LLM only."""
import asyncio,json
from core.config import ROOT,Settings
from core.llm_client import LLMClient,ServiceError
from agent.intent_router import LLMIntentClassifier
from agent.query_parser import QueryParser


async def main():
    c=LLMClient(Settings.load());classifier=LLMIntentClassifier(c);parser=QueryParser(c);report=[]
    cases=[('三天游玩、住景点附近、安排餐饮','multi_mix'),('The Bund 附近有什么好吃的？','doc_guide'),('带爸妈玩三天，不想太赶','doc_guide')]
    try:
        for query,label in cases:
            row={'query':query,'expected_intent':label}
            try:
                result=await classifier.classify(query,[])
                plan=await parser.parse(query,[],result)
                row.update(intent=result.model_dump(),plan=plan.model_dump(),classification_passed=result.intent==label)
                if 'The Bund' in query: row['mixed_language_passed']=result.input_language=='mixed' and result.output_language=='zh'
                if '爸妈' in query:
                    row['constraints_passed']=plan.constraints.duration_days==3 and bool(plan.constraints.companions) and bool(plan.constraints.pace)
                    row['no_inferred_age']=not any(term in json.dumps(plan.model_dump(),ensure_ascii=False) for term in ('老年','老人','高龄'))
                print(json.dumps({'query':query,'checks':{k:v for k,v in row.items() if isinstance(v,bool)}},ensure_ascii=True),flush=True)
            except ServiceError as e: row['error_code']=e.code
            report.append(row)
            if row.get('error_code') in ('llm_http_429','llm_rate_limited'): break
    finally:
        await c.close()
        (ROOT/'docs/LLM_TARGETED_CHECK.json').write_text(json.dumps({'test_type':'REAL_LLM_ONLY_TARGETED','cases':report,'real_dify':False},ensure_ascii=False,indent=2),encoding='utf-8')


if __name__=='__main__': asyncio.run(main())
