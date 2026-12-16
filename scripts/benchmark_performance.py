"""Real local Embedding + real LLM + fictional retriever, over real localhost TCP.

Never uses frozen data or real Dify. Captures client arrival times, not buffered TestClient times.
"""
import argparse
import asyncio
import json
import socket
import hashlib
import re
from pathlib import Path
import time
from dataclasses import replace
import httpx
import uvicorn
from core.config import ROOT,Settings
from core.llm_client import LLMClient
from core.timing import current_metrics
from agent.pipeline import TourismAgent
from main import create_app
from scripts.performance_fixtures import fixed_case,FixedKnowledgeRetriever


class FixtureAgent(TourismAgent):
    async def _events(self,request,history):
        if current_metrics.get():current_metrics.get().fixture_name=request.user_id.split('.')[1]
        async for event,data in super()._events(request,history):yield event,data


async def start_server(app):
    sock=socket.socket();sock.bind(('127.0.0.1',0));sock.listen(128);sock.setblocking(False)
    port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(app,log_level='warning',lifespan='on'))
    task=asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        if task.done():await task
        await asyncio.sleep(.05)
    return server,task,'http://127.0.0.1:'+str(port)


async def request_case(client,base,name,mode,cohort,disconnect=False,group_size=1):
    request,_,_,_,history=fixed_case(name)
    payload=request.model_dump();payload.update(user_id='bench.'+name+'.'+cohort,history=history)
    start=time.perf_counter();events=[];final=None;metrics=None;first=None;request_id=None
    async with client.stream('POST',base+'/api/chat/stream',json=payload) as response:
        kind=None
        async for line in response.aiter_lines():
            if line.startswith('event: '):kind=line[7:]
            elif line.startswith('data: '):
                data=json.loads(line[6:]);at=time.perf_counter()-start
                events.append({'event':kind,'at':at,'data':data})
                if kind=='status' and data.get('request_id'):request_id=data['request_id']
                if kind=='paragraph' or (kind=='delta' and first is None):
                    if first is None:first=at
                    if disconnect:break
                if kind=='final':final=data;metrics=data.get('metrics')
                elif kind in ('error','interrupted'):metrics=data.get('metrics',metrics)
    expected='answer' if name in ('T1','T2','T3','T4','T13','T18','T19') else 'refuse'
    actual=(final or {}).get('answer_result',{}).get('status')
    return {'id':name,'mode':mode,'cohort':cohort,'actual_llm':True,'actual_embedding':True,'actual_dify':False,
            'evidence_origin':'fixed_fictional_fixture','client_http_status':response.status_code,
            'expected':expected,'status':actual,'matches_design':actual==expected,'complete':final is not None,
            'client_first_visible_time':first,'client_total_time':time.perf_counter()-start,
            'request_id':request_id,'metrics':metrics,'final':final,'events':events,'client_disconnected':disconnect,'concurrency_group_size':group_size}


async def main(version='v1',only=None,provider=None):
    folder=ROOT/'reports/performance';folder.mkdir(parents=True,exist_ok=True)
    path=folder/('LIVE_BENCHMARK_'+version+'.jsonl')
    previous=[json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []
    done={(row['mode'],row['cohort'],row['id']) for row in previous}
    settings=Settings.load();settings.llm_min_interval=2
    if provider=='chatanywhere':
        if settings.llm_base_url != 'https://api.chatanywhere.tech/v1':
            raise ValueError('Configure the provider in .env first')
        settings.reasoning_effort='';settings.thinking_mode='disabled'
    settings.answer_audit_path=str(folder/('AUDIT_'+version+'.jsonl'))
    settings.answer_debug_content=True
    client=LLMClient(settings)
    fast=FixtureAgent(settings,llm=client,retriever=FixedKnowledgeRetriever())
    strict_settings=replace(settings,answer_mode='strict')
    strict=FixtureAgent(strict_settings,llm=client,retriever=FixedKnowledgeRetriever())
    fast.answer_service.origin='fixture';strict.answer_service.origin='fixture'
    if strict.unified and fast.unified:strict.unified.index=fast.unified.index;strict.index=fast.index
    config={'base_url':settings.llm_base_url,'model':settings.generation_model,'llm_concurrency':settings.llm_max_concurrency,
            'start_interval':settings.llm_min_interval,'request_budget':settings.request_timeout,'actual_dify':False,
            'warm_embedding':True,'cold_start_included':False,'reasoning_effort':settings.reasoning_effort,'thinking_mode':settings.thinking_mode,
            'source_hashes':{name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in ['agent/evidence_gate.py','agent/streaming_answer.py','agent/pipeline.py','core/llm_client.py','main.py','prompts/evidence_audit_system.md','prompts/final_answer_stream_system.md']}}
    config_path=folder/('BENCHMARK_CONFIG_'+version+'.json')
    if config_path.exists() and json.loads(config_path.read_text(encoding='utf-8'))!=config:raise ValueError('Use a new benchmark version after changing configuration or code')
    config_path.write_text(json.dumps(config,indent=2)+'\n',encoding='utf-8')
    servers=[]
    def save(row):
        with path.open('a',encoding='utf-8') as handle:handle.write(json.dumps(row,ensure_ascii=False)+'\n')
        print(json.dumps({k:row.get(k) for k in ['id','mode','cohort','complete','status','matches_design','client_first_visible_time','client_total_time']} |
                         {'calls':(row.get('metrics') or {}).get('llm_call_count'),'errors':[event['data'].get('error',{}).get('code') for event in row['events'] if event['event']=='error']},ensure_ascii=False),flush=True)
    try:
        servers.append(await start_server(create_app(settings,fast)))
        servers.append(await start_server(create_app(strict_settings,strict)))
        async with httpx.AsyncClient(timeout=None,trust_env=False) as http:
            # Same provider/model/data under both modes; no deployment or Dify claims.
            for mode,base,names in [('strict',servers[1][2],['T1','T4']),
                                    ('fast',servers[0][2],['T1','T2','T3','T4','T13','T18','T19','T7','T8','T9','T10','T11','T12','T14','T5','T6'])]:
                for name in names:
                    if only and name not in only:continue
                    if (mode,'single',name) in done:continue
                    row=await request_case(http,base,name,mode,'single');save(row)
                    if any(event['event']=='error' and event['data'].get('error',{}).get('code') in ('llm_http_429','llm_rate_limited','llm_http_401') for event in row['events']):return
            for count,names in [(2,['T1','T3']),(3,['T1','T2','T3'])]:
                cohort='concurrent_'+str(count)
                remaining=[name for name in names if ('fast',cohort,name) not in done]
                rows=await asyncio.gather(*(request_case(http,servers[0][2],name,'fast',cohort,group_size=len(remaining)) for name in remaining))
                for row in rows:save(row)
            if (not only or 'T4' in only) and ('fast','disconnect','T4') not in done:
                row=await request_case(http,servers[0][2],'T4','fast','disconnect',True)
                for _ in range(100):
                    if client.semaphore is None or client.semaphore._value==settings.llm_max_concurrency:break
                    await asyncio.sleep(.05)
                row['all_llm_permits_released']=client.semaphore is None or client.semaphore._value==settings.llm_max_concurrency
                save(row)
    finally:
        for server,task,_ in servers:server.should_exit=True
        await asyncio.gather(*(task for _,task,_ in servers),return_exceptions=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--version',default='v1');parser.add_argument('--only',default='');parser.add_argument('--provider',choices=['chatanywhere']);args=parser.parse_args()
    asyncio.run(main(args.version,set(args.only.split(',')) if args.only else None,args.provider))
