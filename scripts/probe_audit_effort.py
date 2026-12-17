"""Explicit real API diagnostic of the same audit through two provider protocols."""
import asyncio,json,time
from pathlib import Path
import httpx
from core.config import Settings
from core.schemas import QueryPlan,Constraints,RetrievalQuery,ChatRequest,IntentResult
from core.retrieval_context import task_specs
from agent.evidence_gate import EvidenceGate,EvidenceDecision
from agent.merge_chain import prompt_text
from tools.dify_rag_tool import DifyRetriever


async def run():
    s=Settings.load()
    rows=[json.loads(l) for l in Path('reports/opus_review_after.jsonl').read_text('utf8').splitlines()]
    row=next(r for r in rows if r['id']==13)
    tasks=[{k:v for k,v in t.items() if k!='id'} for t in row['tasks']]
    p=QueryPlan(entities=['上海'],constraints=Constraints(duration_days=3),tasks=tasks,
                retrieval_queries=[RetrievalQuery(query_zh=t['query_zh'],categories=t['categories']) for t in tasks])
    retriever=DifyRetriever(s)
    try:
        evidence,w=await retriever.retrieve(p)
    finally:
        await retriever.close()
    i=IntentResult(intent='multi_mix',confidence=.9,reason='diagnostic',input_language='zh',output_language='zh')
    context=EvidenceGate(s,None)._audit_context(ChatRequest(query=row['query']),i,p,evidence,[],None,'dify',False,task_specs(p))
    system='只输出JSON。'+json.dumps(EvidenceDecision.model_json_schema(),ensure_ascii=False)+'\n'+prompt_text('evidence_audit_system.md')
    user=json.dumps(context,ensure_ascii=False)
    async with httpx.AsyncClient(timeout=80,trust_env=False) as http:
        for native in [True,False]:
            started=time.perf_counter()
            if native:
                path='/messages';headers={'x-api-key':s.llm_api_key,'anthropic-version':'2023-06-01'}
                data={'model':s.evidence_audit_model,'system':system,'messages':[{'role':'user','content':user}],
                      'thinking':{'type':'adaptive'},'output_config':{'effort':'low'},'max_tokens':2400}
            else:
                path='/chat/completions';headers={'Authorization':'Bearer '+s.llm_api_key}
                data={'model':s.evidence_audit_model,'messages':[{'role':'system','content':system},{'role':'user','content':user}],
                      'thinking':{'type':'adaptive'},'output_config':{'effort':'low'},'max_tokens':2400}
            response=await http.post(s.llm_base_url.rstrip('/')+path,headers=headers,json=data)
            packet=response.json()
            if response.status_code==200:
                Path('reports/effort_'+str(native)+'.json').write_text(json.dumps(packet,ensure_ascii=False,indent=2),'utf8')
            print(native,response.status_code,round(time.perf_counter()-started,2),packet.get('stop_reason'),
                  [(b.get('type'),len(b.get('text',''))) for b in packet.get('content',[])],
                  [(c.get('finish_reason'),len(c.get('message',{}).get('content') or '')) for c in packet.get('choices',[])],flush=True)


if __name__=='__main__':asyncio.run(run())
