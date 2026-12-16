"""Small real-API functional comparison, not held-out model accuracy."""
import asyncio
import hashlib
import json
import argparse
from pathlib import Path
from core.config import ROOT,Settings
from core.llm_client import LLMClient,ServiceError
from agent.rag_intent_parser import RAGIntentParser,PROMPT

PROBES=[
    {'id':'F01','query':'明天就半天，和爸妈在徐汇慢慢走，别安排购物。','intent':'doc_guide','output':'zh','tasks':1,'contains':['徐汇'],'no_hotel':True,'constraints':['companions','pace']},
    {'id':'F02','query':'Is bag storage available at the Shanghai Astronomy Museum, and what are its entry rules?','intent':'fact','output':'en','tasks':1,'contains':['上海天文馆'],'no_hotel':True},
    {'id':'F03','query':'住宿已经搞定，two afternoons only，想在静安慢慢逛，别另找酒店。','intent':'doc_guide','output':'zh','tasks':1,'contains':['静安'],'no_hotel':True},
    {'id':'F04','query':'先查世博会博物馆要不要预约，再单独挑一家晚餐素食餐厅。','intent':'multi_mix','output':'zh','tasks':2,'contains':['世博','素食'],'types':['fact','dining']},
    {'id':'F05','query':'Plan a short architecture walk in Hongkou, and separately suggest somewhere to stay.','intent':'multi_mix','output':'en','tasks':2,'contains':['虹口'],'types':['itinerary','hotel']},
    {'id':'F06','query':'我在上海，帮我排查这个 Excel 公式为什么循环引用。','intent':'invalid','output':'zh','tasks':0},
    {'id':'F07','query':'Which buses serve the zoo in Guangzhou?','intent':'invalid','output':'en','tasks':0},
    {'id':'F08','query':'上海图书馆能参观吗，and what documents are needed for a reader card?','intent':'fact','output':'zh','tasks':1,'contains':['上海图书馆'],'out_of_scope':True},
    {'id':'F09','query':'那里还能进去吗？','intent':None,'output':'zh','tasks':0,'clarify':True},
    {'id':'F10','query':'We have already booked a hotel. Please suggest an indoor art activity and answer in Chinese.','intent':'doc_guide','output':'zh','tasks':1,'no_hotel':True,'contains':['室内']},
    {'id':'F11','query':'先说上海天文馆有哪些常设展，再给我单独列一份雨天备选游览清单。','intent':'multi_mix','output':'zh','tasks':2,'contains':['上海天文馆','雨'],'types':['fact','itinerary']},
    {'id':'F12','query':'静安寺的 visiting hours 告诉我就行，用英文答。','intent':'fact','output':'en','tasks':1,'contains':['静安寺']},
    {'id':'F13','query':'那边周一营业吗？','history':[{'role':'user','content':'下周我想逛上海邮政博物馆。'}],'intent':'fact','output':'zh','tasks':1,'contains':['上海邮政博物馆','周一']},
]


def checks(probe,result):
    text=' '.join(t.query_zh for t in result.tasks)
    values={'intent_matches_machine_expectation':probe['intent'] is None or result.intent==probe['intent'],
            'output_language_retained':result.output_language==probe['output'],
            'task_count_matches_design':len(result.tasks)==probe['tasks'],
            'chinese_queries':all(any('\u3400'<=c<='\u9fff' for c in t.query_zh) for t in result.tasks),
            'entities_constraints_retained':all(v in text or v in result.entities for v in probe.get('contains',[])),
            'no_unrequested_hotel':not probe.get('no_hotel') or not any(t.type=='hotel' for t in result.tasks),
            'clarification_correct':not probe.get('clarify') or result.needs_clarification,
            'scope_decline_retained':not probe.get('out_of_scope') or bool(result.out_of_scope_requests)}
    for name in probe.get('constraints',[]):values['constraint_'+name]=bool(getattr(result.constraints,name))
    # Task types are checked semantically by the saved review, not exact categorical
    # synonyms: a route type can be itinerary/culture, and a policy can use transport.
    return values


async def main(modes,revision='v2',only=None):
    target=ROOT/'reports/intent_rag';target.mkdir(parents=True,exist_ok=True)
    path=target/('LIVE_FUNCTIONAL_RESULTS_'+revision+'.jsonl')
    done=[json.loads(s) for s in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []
    keys={(r['id'],r['mode']) for r in done}
    cases=[json.loads(s) for s in (ROOT/'intent_rag/data/cases.jsonl').read_text(encoding='utf-8').splitlines()]
    assert not {p['query'] for p in PROBES}&{c['query'] for c in cases},'Functional probe duplicated a case'
    settings=Settings.load();llm=LLMClient(settings)
    signature=hashlib.sha256(PROMPT.encode()).hexdigest()
    if done and any(r['prompt_sha256']!=signature for r in done):raise ValueError('Do not mix results from changed prompts')
    try:
        for mode in modes:
            parser=RAGIntentParser(settings,llm,use_examples=mode=='rag_llm')
            await parser.start()
            for probe in PROBES:
                if only and probe['id'] not in only:continue
                if (probe['id'],mode) in keys:continue
                record={'id':probe['id'],'mode':mode,'query':probe['query'],'source':'agent_authored_functional_probe_not_gold',
                        'expected_controls':probe,'prompt_sha256':signature,'actual_api':True,
                        'parser_code_sha256':hashlib.sha256((ROOT/'agent/rag_intent_parser.py').read_bytes()).hexdigest(),
                        'validation_revision':revision}
                try:
                    result,debug=await parser.parse_with_debug(probe['query'],probe.get('history',[]))
                    record.update(success=True,result=result.model_dump(),checks=checks(probe,result),debug=debug)
                except ServiceError as exc:record.update(success=False,error=exc.code)
                with path.open('a',encoding='utf-8') as f:f.write(json.dumps(record,ensure_ascii=False)+'\n')
                print(json.dumps({'id':probe['id'],'mode':mode,'api_success':record['success'],'checks':record.get('checks',{})}),flush=True)
                if record.get('error') in ('llm_http_429','llm_rate_limited'):return
    finally:await llm.close()


if __name__=='__main__':
    arg=argparse.ArgumentParser();arg.add_argument('--mode',choices=['llm','rag_llm','both'],default='both');args=arg.parse_args()
    asyncio.run(main(['llm','rag_llm'] if args.mode=='both' else [args.mode]))
