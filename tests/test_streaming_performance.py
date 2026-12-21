import asyncio
import json
import time
import httpx
import pytest
from fastapi.testclient import TestClient
from core.config import Settings
from core.llm_client import LLMClient,ServiceError
from core.timing import RequestMetrics,current_metrics
from core.answer_schemas import REFUSALS
from agent.evidence_gate import EvidenceDecision
from agent.streaming_answer import StreamingAnswerService
from agent.pipeline import TourismAgent
from agent.rag_intent_parser import RAGIntentParser
from intent_rag.schemas import ParsedIntent
from scripts.performance_fixtures import fixed_case
from tests.test_intent_rag import EmptyIndex
from main import create_app


def run(coro):return asyncio.run(coro)


def allow(plan,sources):
    return EvidenceDecision(decision='allow',supported_tasks={f'task_{i}':[s.id for s in sources if any(b.task_id==f'task_{i}' for b in s.bindings)] for i,_ in enumerate(plan.retrieval_queries,1)})


class Oracle:
    """Program-protocol oracle; never a claim about real model semantics."""
    def __init__(self,decision,parts):self.decision=decision;self.parts=parts;self.calls=[];self.closed=False;self.finished=False
    async def structured(self,role,messages,schema):self.calls.append(role);return self.decision
    async def stream(self,messages):
        self.calls.append('generation')
        try:
            for part in self.parts:
                if isinstance(part,Exception):raise part
                yield part
                await asyncio.sleep(0)
            self.finished=True
        finally:self.closed=True
    async def close(self):pass


@pytest.mark.parametrize('name',['T1','T2','T3','T4','T13','T18','T19'])
def test_default_stream_covers_tasks_without_post_answer_llm(tmp_path,name):
    r,i,p,s,h=fixed_case(name)
    parts=[]
    for n,_ in enumerate(p.retrieval_queries,1):
        sid=next(x.id for x in s if any(b.task_id==f'task_{n}' for b in x.bindings))
        text='Fixture venue opens at 09:00.' if i.output_language=='en' else ('固定测试：09:00开放。' if name=='T1' else '固定测试示例，按资料安排游览。')
        parts.append(f'[task_{n}]'+text+f'[{sid}]\n\n')
    oracle=Oracle(allow(p,s),parts)
    service=StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')),oracle,'fixture')
    async def check():
        events=[]
        async for event,data in service.answer_events(r,i,p,s,h,[]):
            if event=='paragraph':assert not oracle.finished
            events.append((event,data))
        return events
    events=run(check());result=next(data[0] for event,data in events if event=='complete')
    assert result.status=='answer' and len(result.supported_task_ids)==len(p.tasks)
    assert oracle.calls==['evidence_audit','generation'] and oracle.closed
    assert all('task_' not in data['text'] for event,data in events if event=='paragraph')


@pytest.mark.parametrize('name,reason',[('T5','out_of_scope'),('T6','out_of_scope'),('T10','insufficient_evidence'),('T12','retrieval_irrelevant'),('T15','intent_conflict'),('T16','intent_conflict'),('T17','out_of_scope')])
def test_deterministic_rejection_does_not_invoke_generation(tmp_path,name,reason):
    r,i,p,s,h=fixed_case(name);oracle=Oracle(None,[])
    service=StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'a')),oracle,'fixture')
    async def check():return [e async for e in service.answer_events(r,i,p,s,h,[])]
    final=run(check())[-1][1][0]
    assert final.status=='refuse' and final.reason_code==reason and not oracle.calls


@pytest.mark.parametrize('name,reason',[('T7','retrieval_irrelevant'),('T8','insufficient_evidence'),('T11','conflicting_evidence'),('T14','unsupported_information')])
def test_one_semantic_audit_denies_without_generating(tmp_path,name,reason):
    r,i,p,s,h=fixed_case(name)
    # T7 has a deliberately wrong category binding; this is already deterministically invalid.
    if name=='T7':s[0].bindings[0].category='attractions'
    oracle=Oracle(EvidenceDecision(decision='deny',reason_code=reason),[])
    async def check():return [e async for e in StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'a')),oracle,'fixture').answer_events(r,i,p,s,h,[])]
    events=run(check());assert events[-1][1][0].reason_code==reason and oracle.calls==['evidence_audit']


@pytest.mark.parametrize('bad',['[task_1]票价9999元。[S1]','[task_1]票价九千元。[S1]','[task_1]场馆09:00开门。[S99]','[task_1]场馆免费入场。[S1]','[task_1]见https://invented.example。[S1]'])
def test_unsafe_first_paragraph_never_leaks(tmp_path,bad):
    r,i,p,s,h=fixed_case('T1');oracle=Oracle(allow(p,s),[bad+'\n\n'])
    async def check():return [e async for e in StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'a')),oracle,'fixture').answer_events(r,i,p,s,h,[])]
    events=run(check())
    assert not any(e=='paragraph' for e,_ in events) and events[-1][1][0].answer==REFUSALS['zh'] and oracle.closed


@pytest.mark.parametrize('failure',[ServiceError('llm_stream_incomplete'),'[task_1]再收取9999元。[S1]\n\n'])
def test_late_failure_preserves_partial_and_marks_interrupted(tmp_path,failure):
    r,i,p,s,h=fixed_case('T1');oracle=Oracle(allow(p,s),['[task_1]09:00开放。[S1]\n\n',failure])
    async def check():return [e async for e in StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'a')),oracle,'fixture').answer_events(r,i,p,s,h,[])]
    events=run(check());assert events[-1][0]=='interrupted'
    assert not any(e=='complete' for e,_ in events) and REFUSALS['zh'] not in events[-1][1]['partial_answer']
    assert '9999' not in events[-1][1]['partial_answer'] and oracle.closed


def test_malformed_audit_ids_fail_closed(tmp_path):
    r,i,p,s,h=fixed_case('T1')
    for support in [{'task_1':['S99']},{'task_2':['S1']}]:
        oracle=Oracle(EvidenceDecision(decision='allow',supported_tasks=support),[])
        async def check():return [e async for e in StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'a')),oracle,'fixture').answer_events(r,i,p,s,h,[])]
        events=run(check());assert events[-1][1][0].status=='refuse' and oracle.calls==['evidence_audit']


def test_clients_use_bounded_concurrency_and_release_after_cancel():
    async def check():
        active=0;peak=0
        async def handle(request):
            nonlocal active,peak
            active+=1;peak=max(peak,active)
            try:await asyncio.sleep(.06)
            finally:active-=1
            return httpx.Response(200,json={'choices':[{'message':{'content':'ok'},'finish_reason':'stop'}]})
        client=LLMClient(Settings(llm_api_key='test',llm_max_concurrency=2),httpx.MockTransport(handle))
        try:
            await asyncio.gather(*(client.complete('generation',[]) for _ in range(3)))
            assert peak==2 and client.semaphore._value==2
            task=asyncio.create_task(client.complete('generation',[]));await asyncio.sleep(.01);task.cancel()
            await asyncio.gather(task,return_exceptions=True)
            assert client.semaphore._value==2
        finally:await client.close()
    run(check())


def test_queue_timeout_is_explicit_and_cancellation_does_not_leak_permits():
    async def check():
        async def handle(request):await asyncio.sleep(.08);return httpx.Response(200,json={'choices':[{'message':{'content':'ok'}}]})
        client=LLMClient(Settings(llm_api_key='test',llm_max_concurrency=1,llm_queue_timeout=.01),httpx.MockTransport(handle))
        first=asyncio.create_task(client.complete('generation',[]));await asyncio.sleep(.005)
        try:
            with pytest.raises(ServiceError,match='llm_queue_timeout'):await client.complete('generation',[])
            await first;assert client.semaphore._value==1
        finally:await client.close()
    run(check())


def test_queue_budget_includes_start_interval_wait():
    async def check():
        client=LLMClient(Settings(llm_api_key='test',llm_min_interval=.1,llm_queue_timeout=.01),
            httpx.MockTransport(lambda request:httpx.Response(200,json={'choices':[{'message':{'content':'ok'}}]})))
        try:
            await client.complete('generation',[])
            with pytest.raises(ServiceError,match='llm_queue_timeout'):await client.complete('generation',[])
            assert client.semaphore._value==2 and not client.lock.locked()
        finally:await client.close()
    run(check())


class ByteStream(httpx.AsyncByteStream):
    def __init__(self,parts):self.parts=parts;self.closed=False
    async def __aiter__(self):
        yield ('data: '+json.dumps({'type':'message_start','message':{'model':'claude-opus-5-5',
                    'usage':{'input_tokens':100}}})+'\n\n').encode()
        for text in self.parts:
            yield ('data: '+json.dumps({'type':'content_block_delta','delta':{'type':'text_delta','text':text}})+'\n\n').encode()
            await asyncio.sleep(.001)
        yield b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":20}}\n\n'
        yield b'data: {"type":"message_stop"}\n\n'
    async def aclose(self):self.closed=True


def test_normal_full_chain_is_three_actual_transport_calls_and_http_reuses_stream(tmp_path):
    r,i,p,s,h=fixed_case('T1')
    for endpoint in ['/api/chat','/api/chat/stream']:
        sent=[]
        async def handle(request):
            data=json.loads(request.content);sent.append(data)
            if data.get('stream'):return httpx.Response(200,stream=ByteStream(['[task_1]09:00开放。[S1]\n\n']))
            if len(sent)==1:
                out=ParsedIntent(intent='fact',confidence=.9,reason='fixture',input_language='zh',output_language='zh',tasks=[t.model_dump() for t in p.tasks]).model_dump()
            else:out=allow(p,s).model_dump()
            if request.url.path.endswith('/messages'):
                return httpx.Response(200,json={'model':'claude-opus-5-5','stop_reason':'end_turn',
                    'content':[{'type':'text','text':json.dumps(out,ensure_ascii=False)}],
                    'usage':{'input_tokens':100,'output_tokens':50}})
            return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(out,ensure_ascii=False)},'finish_reason':'stop'}],'usage':{'prompt_tokens':100,'completion_tokens':50}})
        settings=Settings(classifier_mode='llm',llm_api_key='test',answer_audit_path=str(tmp_path/'a'))
        llm=LLMClient(settings,httpx.MockTransport(handle))
        class Retriever:
            async def retrieve(self,plan):return s,[]
            async def close(self):pass
        agent=TourismAgent(settings,llm=llm,retriever=Retriever())
        with TestClient(create_app(settings,agent)) as client:
            response=client.post(endpoint,json={'query':r.query})
            assert response.status_code==200
            if endpoint.endswith('stream'):
                assert 'event: paragraph' in response.text and 'event: done' in response.text
                final=json.loads(next(line[6:] for block in response.text.split('\n\n') if block.startswith('event: final') for line in block.splitlines() if line.startswith('data: ')))
            else:final=response.json()['data']
            assert final['answer_result']['status']=='answer' and final['metrics']['llm_call_count']==3
            assert final['metrics']['output_tokens']==120
        assert len(sent)==3 and sent[-1]['stream'] is True


def test_whole_request_deadline_also_limits_waiting_before_first_model(tmp_path):
    class Slow:
        index=None
        async def start(self):pass
        async def close(self):pass
        async def events(self,r,h):
            await asyncio.sleep(.2)
            yield 'final',{}
    settings=Settings(request_timeout=.02)
    with TestClient(create_app(settings,Slow())) as client:
        response=client.post('/api/chat',json={'query':'上海旅游'})
        assert response.status_code==504 and response.json()['error']['code']=='request_timeout'
        text=client.post('/api/chat/stream',json={'query':'上海旅游'}).text
        assert 'event: error' in text and 'event: final' not in text


def test_expired_wall_budget_is_rechecked_after_event_loop_stall():
    class Blocking:
        index=None
        async def start(self):pass
        async def close(self):pass
        async def events(self,r,h):
            time.sleep(.04)  # Deliberately block the loop; a scheduled timer alone is not enough.
            yield 'final',{'answer':'must not escape'}
    with TestClient(create_app(Settings(request_timeout=.01),Blocking())) as client:
        response=client.post('/api/chat',json={'query':'上海旅游'})
        assert response.status_code==504 and 'must not escape' not in response.text


def test_wrong_city_and_bad_bindings_are_filtered_before_llm(tmp_path):
    r,i,p,s,h=fixed_case('T1')
    for bad in ['city','binding']:
        items=[source.model_copy(deep=True) for source in s]
        if bad=='city':items[0].citations[0].metadata['city']='北京'
        else:items[0].bindings[0].task_id='task_9'
        oracle=Oracle(None,[])
        async def check():return [e async for e in StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'a')),oracle,'fixture').answer_events(r,i,p,items,h,[])]
        assert run(check())[-1][1][0].status=='refuse' and not oracle.calls


def test_response_support_does_not_claim_semantic_coverage_from_citations(tmp_path):
    r,i,p,s,h=fixed_case('T4')
    oracle=Oracle(allow(p,s),['[task_1]固定测试，按资料安排三日路线。[S1]\n\n'])
    async def check():return [e async for e in StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'a')),oracle,'fixture').answer_events(r,i,p,s,h,[])]
    events=run(check());assert events[-1][0]=='complete'
    assert events[-1][1][0].provenance_mode=='audited_answer_context'
    from scripts.evaluate_independent import group_coverage
    assert not all(group_coverage([['restaurant'],['hotel']],events[-1][1][0].answer))


def test_numeric_repair_only_before_delivery(tmp_path):
    r,i,p,s,h=fixed_case('T1')
    class Retry(Oracle):
        async def stream(self,messages):
            self.calls.append('generation')
            if self.calls.count('generation')==1:
                yield '[task_1]票价9999元。[S1]'
            else:
                assert '9999' not in messages[-1]['content']
                yield '[task_1]09:00开放。[S1]'
    oracle=Retry(allow(p,s),[])
    service=StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')),oracle,'fixture')
    async def check():
        return [e async for e in service.answer_events(r,i,p,s,h,[])]
    events=run(check())
    assert oracle.calls==['evidence_audit','generation','generation']
    assert [d['text'] for e,d in events if e=='paragraph']==['09:00开放。[S1]']


@pytest.mark.parametrize('failure',[ServiceError('llm_stream_incomplete'),'预算9999元。[S1]'])
def test_resume_without_stale_context(tmp_path,failure):
    r,i,p,s,h=fixed_case('T1')
    class Resume(Oracle):
        async def stream(self,messages):
            if len(self.calls)==1:
                self.calls.append('generation')
                yield '09:00开放。[S1]\n\n'
                if isinstance(failure,Exception):
                    raise failure
                yield failure
            else:
                context=json.loads(messages[1]['content'])
                assert 'user_context' not in context
                assert len(context['continuation']['already_sent'])==1
                yield '请按开放时间安排参观。[S1]'
    service=StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')),Resume(allow(p,s),[]),'fixture')
    async def check():
        return [e async for e in service.answer_events(r,i,p,s,h,[])]
    events=run(check())
    assert events[-1][0]=='complete'
    answer=events[-1][1][0].answer
    assert answer.count('09:00')==1 and '9999' not in answer and '安排参观' in answer


def test_writing_view_prefers_explicit_area_and_preserves_requested_policy():
    from agent.streaming_answer import focus_recommendation
    def sample():
        return dict(approved_tasks=[dict(type='attraction',evidence_ids=['S1']),
                                    dict(type='dining',evidence_ids=['S2','S3'])],
                    approved_evidence=[dict(id='S1',content='人民广场馆｜2025年取消预约。｜周一闭馆'),
                                       dict(id='S2',content='外滩餐厅'),
                                       dict(id='S3',content='餐厅人民广场店')])
    ctx=sample()
    focus_recommendation(ctx,'在人民广场附近吃饭，少走路')
    assert [r['id'] for r in ctx['approved_evidence']]==['S1','S3']
    assert '取消预约' not in str(ctx) and '周一闭馆' in str(ctx)
    ctx=sample()
    focus_recommendation(ctx,'给我一个景点和餐厅，景点需要预约吗')
    assert '取消预约' in str(ctx) and ctx['area_pairs']==[('S1','S3',['人民广场'])]
