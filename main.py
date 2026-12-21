from __future__ import annotations

import json
import re
import logging
import asyncio
import hashlib
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from agent.travel_context import scoped_history
from agent.sample import DemoAgent
from core.config import ROOT,Settings
from core.llm_client import ServiceError
from core.schemas import ChatRequest
from core.sessions import SessionStore
from agent.pipeline import TourismAgent,fallback_language,localized
from core.timing import RequestMetrics,current_metrics
from core.diagnostics import record as record_diagnosis


def error_payload(error,lang):
    kind='configuration' if error.status==503 and 'configur' in error.code or error.code=='dify_selected_datasets_missing' else 'error'
    return {'error':{'code':error.code,'message':localized(kind,lang)}}


def create_app(settings=None,agent=None):
    settings=settings or Settings.load()
    agent=agent or (DemoAgent() if settings.mode == "demo" else TourismAgent(settings))
    sessions=SessionStore()
    # Capture this build at app creation. Reading Git HEAD in /health would
    # falsely describe an old Python process as running freshly edited code.
    build_files = sorted((ROOT/'agent').glob('*.py')) + sorted((ROOT/'tools').glob('*.py'))
    build_files += sorted((ROOT/'core').glob('*.py')) + sorted((ROOT/'prompts').glob('*.md'))
    build_id = hashlib.sha256(b''.join(p.name.encode()+p.read_bytes() for p in build_files)).hexdigest()[:16]

    @asynccontextmanager
    async def lifespan(app):
        logging.basicConfig(level=logging.INFO)
        await agent.start()
        try: yield
        finally: await agent.close()

    app=FastAPI(title='Shanghai Tourism Agent',version='0.1.0',lifespan=lifespan)
    app.state.agent=agent
    app.mount('/static', StaticFiles(directory=ROOT/'static'), name='static')

    @app.get('/')
    async def root(): return FileResponse(ROOT/'static/index.html')

    @app.get('/api/health')
    async def health():
        return {'status':'ok','mode':settings.mode,'build_id':build_id,'llm_configured':bool(settings.llm_api_key and settings.llm_base_url),
            'models':{'classify':settings.classify_model,'parser':settings.parser_model,'generation':settings.generation_model,
                      'web':settings.web_model,'evidence_audit':settings.evidence_audit_model,
                      'answer_guard':settings.answer_guard_model,'answer_review':settings.answer_review_model},
            'web_discovery':settings.web_discovery,
            'sample_routes':settings.sample_routes,
            'classifier':settings.mode if settings.mode in ('mock','demo') else (settings.classifier_mode if settings.classifier_mode!='llm' else ('rag_enhanced' if getattr(agent.index,'ready',False) else 'llm_only')),
            'embedding_requested':settings.embedding_enabled,'dify_configured':bool(settings.dify_base_url and settings.dify_api_key),
            'intent_examples':{'enabled':settings.mode=='live' and settings.classifier_mode=='rag_llm','ready':getattr(agent.index,'ready',False),
                               'embedding':'local_pretrained_minilm' if settings.classifier_mode=='rag_llm' else None,
                               'fallback_reason':getattr(agent.index,'last_error','')},
            'datasets_configured':{k:bool(v) for k,v in settings.datasets.items()}}

    async def managed_events(body,request=None):
        queue=asyncio.Queue(maxsize=16)
        metrics=RequestMetrics(settings.request_timeout)
        lang=fallback_language(body)
        partial=[]

        async def work():
            async with sessions.conversation(body.user_id,body.session_id) as item:
                history=[m.model_dump() for m in body.history] if body.history else item['turns']
                history=scoped_history(body.query,history)
                item['turns']=scoped_history(body.query,item['turns'])
                async for event,data in agent.events(body,history):
                    if metrics.expired():raise ServiceError('request_timeout',504)
                    if event=='final':sessions.remember(item,body.query,data['answer'])
                    await queue.put((event,data))

        async def produce():
            token=current_metrics.set(metrics)
            async def heartbeat():
                previous=time.perf_counter()
                while True:
                    await asyncio.sleep(.25)
                    now=time.perf_counter();metrics.event_loop_max_lag=max(metrics.event_loop_max_lag,max(0,now-previous-.25));previous=now
            pulse=asyncio.create_task(heartbeat())
            try:
                await asyncio.wait_for(work(),timeout=metrics.remaining())
            except asyncio.TimeoutError:
                metrics.outcome='request_timeout';metrics.error_code='request_timeout'
                await queue.put(('error',{**error_payload(ServiceError('request_timeout',504),lang),'http_status':504}))
            except ServiceError as error:
                if metrics.expired():error=ServiceError('request_timeout',504)
                metrics.outcome=error.code;metrics.error_code=error.code
                await queue.put(('error',{**error_payload(error,lang),'http_status':error.status}))
            except asyncio.CancelledError:
                metrics.outcome='client_cancelled';metrics.error_code='client_cancelled';raise
            except Exception:
                metrics.outcome='internal_error';metrics.error_code='internal_error'
                logging.getLogger(__name__).error('Agent unexpected internal error (details suppressed)')
                await queue.put(('error',{**error_payload(ServiceError('internal_error'),lang),'http_status':500}))
            finally:
                pulse.cancel();await asyncio.gather(pulse,return_exceptions=True)
                current_metrics.reset(token)
                try:queue.put_nowait(None)
                except asyncio.QueueFull:pass

        producer=asyncio.create_task(produce())
        interrupted=False
        try:
            while True:
                if request and await request.is_disconnected():return
                try:item=await asyncio.wait_for(queue.get(),timeout=.25)
                except asyncio.TimeoutError:
                    if producer.done() and queue.empty():break
                    continue
                if item is None:break
                event,data=item
                if event=='intent':lang=data['output_language']
                if event=='paragraph':partial.append(data['text'])
                if event=='error' and partial and not interrupted:
                    interrupted=True
                    yield 'interrupted',{'partial_answer':''.join(partial),'message':'回答未完成。' if lang=='zh' else 'The answer is incomplete.',
                                         'reason_code':data['error']['code'],'metrics':metrics.snapshot()}
                if event=='interrupted':
                    interrupted=True;metrics.outcome='interrupted';data={**data,'metrics':metrics.snapshot()}
                if event=='error':data={**data,'metrics':metrics.snapshot()}
                yield event,data
                if event=='final':yield 'done',{'status':(data.get('answer_result') or {}).get('status','answer' if data.get('sources') else 'clarify'),'metrics':data.get('metrics')}
        finally:
            if not producer.done():producer.cancel()
            await asyncio.gather(producer,return_exceptions=True)
            if settings.answer_debug_content:metrics.debug_query=True
            try:record_diagnosis(metrics,body.query)
            except Exception:logging.getLogger(__name__).warning('diagnostics_record_failed')
            try:
                path=ROOT/'logs/request_timings.jsonl';path.parent.mkdir(parents=True,exist_ok=True)
                with path.open('a',encoding='utf-8') as f:f.write(json.dumps({'query_sha256':hashlib.sha256(body.query.encode()).hexdigest(),**metrics.snapshot()},ensure_ascii=False)+'\n')
            except OSError:logging.getLogger(__name__).warning('request_timing_log_unavailable')

    @app.post('/api/chat')
    async def chat(body:ChatRequest,request:Request):
        result=None;failure=None;partial=None
        async for event,data in managed_events(body,request):
            if event=='final':result=data
            elif event=='error':failure=data
            elif event=='interrupted':partial=data
        if partial:
            return JSONResponse(status_code=(failure or {}).get('http_status',502),content={
                'error':{'code':'answer_interrupted','message':partial['message']},'partial':partial})
        if failure:
            return JSONResponse(status_code=failure.pop('http_status',502),content=failure)
        if result is None:return JSONResponse(status_code=502,content=error_payload(ServiceError('agent_incomplete'),fallback_language(body)))
        return {'code':200,'data':result}

    @app.post('/api/chat/stream')
    async def stream(body:ChatRequest,request:Request,reader:bool=False):
        async def events():
            # Reader deltas may split a reference across chunks (buffered mode).
            tail = ''
            async for event,data in managed_events(body,request):
                if reader:
                    if event in ('source','sources','intent','plan'):
                        continue
                    if event=='paragraph':
                        data={'text': re.sub(r'[ \t]*\[S\d+\]', '', data['text']).rstrip()}
                    elif event=='delta' and data.get('alias_of'):
                        continue
                    elif event=='delta':
                        chunk = tail + data['text']
                        suffix = re.search(r'\[(?:S\d*)?$', chunk)
                        cut = suffix.start() if suffix else len(chunk)
                        tail = chunk[cut:]
                        data = {'text':re.sub(r'[ \t]*\[S\d+\]', '', chunk[:cut])}
                    elif event=='final':
                        data={'answer': re.sub(r'\n{3,}', '\n\n', re.sub(r'[ \t]*\[S\d+\]', '', data['answer'])).strip()}
                    elif event=='interrupted':
                        data={'message':data.get('message','')}
                yield 'event: '+event+'\ndata: '+json.dumps(data,ensure_ascii=False)+'\n\n'
        return StreamingResponse(events(),media_type='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})

    return app


app=create_app()

if __name__=='__main__':
    import uvicorn
    uvicorn.run('main:app',host='127.0.0.1',port=8001)
