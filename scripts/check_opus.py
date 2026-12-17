"""Explicit, billable end-to-end development checks. Never run under CI."""
import argparse
import asyncio
import json
import time
from collections import defaultdict
from pathlib import Path
import httpx
from core.config import ROOT, Settings
from main import create_app


async def run(args):
    s = Settings.load()
    expected = 'claude-opus-5-5'
    if s.mode != 'live' or s.sample_routes or not s.web_discovery:
        raise ValueError('Requires live Dify and web discovery')
    if not all(getattr(s, field+'_model')==expected for field in
               ['classify','parser','generation','answer_guard','answer_review','evidence_audit','web']):
        raise ValueError('Check all Opus model roles')
    s.llm_max_concurrency = args.jobs
    s.llm_min_interval = .6
    s.llm_queue_timeout = 60
    cases = Path(__file__).with_name('opus_probes.tsv').read_text('utf8').splitlines()
    groups = defaultdict(list)
    target = ROOT/'reports'/('opus_'+args.run+'.jsonl')
    target.parent.mkdir(exist_ok=True)
    if target.exists():
        raise FileExistsError(target)
    for n,line in enumerate(cases,1):
        if args.start<=n<=args.end and (not args.ids or n in args.ids):
            cat,lang,libs,place,q,session,want=(line.split('|')+['',''])[:7]
            groups[session or str(n)].append((n,cat,lang,libs,place,q,want))
    app = create_app(s)
    slots = asyncio.Semaphore(args.jobs)
    stop = asyncio.Event()
    failures = []
    async def conversation(session,rows):
        async with slots:
            for n,cat,lang,libs,place,q,want in rows:
                if stop.is_set(): return
                t = time.perf_counter()
                resp = await client.post('/api/chat/stream',json={'query':q,'session_id':session})
                packet = {}
                pieces = []
                for line in resp.text.splitlines():
                    if line.startswith('event: '): kind=line[7:]
                    if line.startswith('data: '):
                        packet[kind]=data=json.loads(line[6:])
                        if kind=='paragraph' or kind=='delta' and not data.get('alias_of'):
                            pieces.append(data['text'])
                final=packet.get('final',{})
                result=final.get('answer_result') or {}
                status=packet.get('done',{}).get('status','interrupted' if 'interrupted' in packet else 'error')
                actual=packet.get('intent',{}).get('intent')
                tasks=packet.get('plan',{}).get('tasks',[])
                cats={k for task in tasks for k in task['categories']}
                answer=final.get('answer',packet.get('interrupted',{}).get('partial_answer',''))
                reason=(result.get('reason_code') or packet.get('error',{}).get('error',{}).get('code')
                        or packet.get('interrupted',{}).get('reason_code'))
                goal=want or ('refuse' if cat=='invalid' else 'clarify' if cat=='clarify' else 'answer')
                issues=[]
                if cat!='clarify' and actual!=cat: issues.append('intent')
                if status!=goal: issues.append('status')
                if libs and not set(libs.split(','))<=cats: issues.append('routing')
                if place and not any(place in task['query_zh'] for task in tasks): issues.append('place')
                if packet.get('intent',{}).get('output_language')!=lang: issues.append('language')
                if final and ''.join(pieces)!=answer: issues.append('stream')
                if status=='answer' and not final.get('sources'): issues.append('sources')
                metrics=final.get('metrics') or packet.get('error',{}).get('metrics') or packet.get('interrupted',{}).get('metrics') or {}
                calls=metrics.get('calls',[])
                if any(x.get('response_model') not in (expected,None) for x in calls): issues.append('model')
                row=dict(id=n,query=q,expected=cat,intent=actual,target=goal,status=status,reason=reason,issues=issues,
                         elapsed=round(time.perf_counter()-t,2),tasks=tasks,answer=answer,source_count=len(final.get('sources',[])),
                         warnings=final.get('warnings',[]),calls=calls,first=metrics.get('first_visible_time'))
                with target.open('a',encoding='utf8') as f:
                    f.write(json.dumps(row,ensure_ascii=False)+'\n')
                print(n,status,reason,issues,row['elapsed'],flush=True)
                failures.append(status=='error')
                if reason in ('llm_http_401','llm_http_403','llm_http_429','llm_http_402') or failures[-4:]==[True]*4:
                    stop.set()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://localhost') as client:
            health=(await client.get('/api/health')).json()
            target.with_name(target.stem+'_meta.json').write_text(json.dumps({
                'run':args.run,'health':health,'parallel_requests':args.jobs,
                'llm_concurrency':s.llm_max_concurrency,'llm_min_interval':s.llm_min_interval,
                'dify_top_k':s.dify_top_k,'dify_score':s.dify_score,
                'evidence_budget':s.answer_max_sources,'expected_rows':sum(len(v) for v in groups.values())
            },ensure_ascii=False,indent=2),'utf8')
            await asyncio.gather(*(conversation(k,v) for k,v in groups.items()))
        print('web_candidates', [len(v[1]) for v in app.state.agent.retriever.web.cache.values()])


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('run')
    parser.add_argument('--ids',type=int,nargs='+')
    parser.add_argument('--jobs',type=int,choices=range(1,7),default=4)
    parser.add_argument('--start',type=int,default=1)
    parser.add_argument('--end',type=int,default=6)
    asyncio.run(run(parser.parse_args()))
