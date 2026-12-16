"""Real DeepSeek + explicitly fixed fictional evidence. Never claims real Dify integration."""
import argparse
import asyncio
import hashlib
import json
import time
from core.config import ROOT,Settings
from core.llm_client import LLMClient,ServiceError
from core.answer_schemas import REFUSALS
from agent.final_answer import FinalAnswerService
from scripts.final_answer_fixtures import case


class CountingClient(LLMClient):
    def __init__(self,settings):
        super().__init__(settings);self.sent=0;self.roles=[]
        async def count(request):self.sent+=1
        self.http.event_hooks['request'].append(count)
    async def complete(self,role,messages):
        self.roles.append(role)
        return await super().complete(role,messages)


async def main(version='v2',only=None):
    folder=ROOT/'reports/final_answer';folder.mkdir(parents=True,exist_ok=True)
    path=folder/('LIVE_FIXED_EVIDENCE_'+version+'.jsonl')
    previous=[json.loads(s) for s in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []
    done={r['id'] for r in previous}
    settings=Settings.load();settings.answer_debug_content=True;settings.answer_audit_path=str(folder/('LIVE_AUDIT_'+version+'.jsonl'))
    client=CountingClient(settings);service=FinalAnswerService(settings,client,evidence_origin='fixture')
    prompt_hashes={name:hashlib.sha256((ROOT/'prompts'/name).read_bytes()).hexdigest() for name in ['answer_guard_system.md','final_answer_system.md','answer_review_system.md']}
    if previous and any(r['prompt_hashes']!=prompt_hashes for r in previous):raise ValueError('Do not mix prompt revisions')
    try:
        for n in range(1,18):
            name='T'+str(n)
            if name in done or (only and name not in only):continue
            request,intent,plan,sources,history=case(name)
            start=time.perf_counter();sent=client.sent;roles=len(client.roles)
            record={'id':name,'evidence_origin':'fixed_fictional_fixture','actual_dify':False,'expected_status':'answer' if name in ('T1','T2','T3','T4','T13') else 'refuse',
                    'original_query':request.query,'prompt_hashes':prompt_hashes}
            try:
                result,used,debug=await service.generate(request,intent,plan,sources,history,[])
                record.update(completed=True,result=result.model_dump(),used_source_ids=[s.id for s in used],
                              matches_design=result.status==record['expected_status'],
                              canonical_refusal=result.status!='refuse' or result.answer==REFUSALS[intent.output_language],
                              all_tasks_supported=result.status!='answer' or set(result.supported_task_ids)=={'task_'+str(i+1) for i in range(len(plan.retrieval_queries))})
            except ServiceError as exc:record.update(completed=False,error=exc.code,status=exc.status)
            record.update(http_requests=client.sent-sent,actual_deepseek_invoked=client.sent>sent,
                          roles=client.roles[roles:],elapsed_ms=(time.perf_counter()-start)*1000)
            with path.open('a',encoding='utf-8') as f:f.write(json.dumps(record,ensure_ascii=False)+'\n')
            print(json.dumps({k:record[k] for k in ['id','completed','http_requests','elapsed_ms']} | {'matches_design':record.get('matches_design'),'reason':record.get('result',{}).get('reason_code'),'error':record.get('error')},ensure_ascii=False),flush=True)
            if record.get('error') in ('llm_http_429','llm_rate_limited','llm_http_401'):break
    finally:await client.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--version',default='v2');parser.add_argument('--only',default='');args=parser.parse_args()
    asyncio.run(main(args.version,set(args.only.split(',')) if args.only else None))
