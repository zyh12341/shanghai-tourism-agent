import asyncio
from types import SimpleNamespace as NS

import pytest

from agent.evidence_gate import EvidenceGate, EvidenceDecision
from agent.streaming_answer import StreamingAnswerService, UnsafeParagraph, chinese_fact_tokens
from core.config import Settings
from core.schemas import ChatRequest, Evidence, EvidenceBinding, Citation, QueryPlan, Constraints, RetrievalQuery


def fixture():
    plan = QueryPlan(constraints=Constraints(), retrieval_queries=[
        RetrievalQuery(query_zh='景点开放时间', categories=['attractions']),
        RetrievalQuery(query_zh='酒店实时空房', categories=['hotels'])])
    source = Evidence(id='S1', content='景点09:00开放',
                      bindings=[EvidenceBinding(task_id='task_1', query_zh='景点开放时间', category='attractions', dataset_id='fixture')],
                      citations=[Citation(dataset_id='fixture', document='固定测试')])
    intent = NS(intent='multi_mix', output_language='zh', needs_clarification=False)
    return plan, source, intent


@pytest.mark.parametrize('decision',['partial','deny','allow'])
def test_partial_support_never_approves_missing_task(tmp_path, decision):
    p,s,i = fixture()
    class Judge:
        async def structured(self,*args):
            return EvidenceDecision(decision=decision,
                reason_code='insufficient_evidence' if decision=='deny' else None,
                supported_tasks={'task_1':['S1'], 'task_2':['S999']},
                missing_information={'task_2':'没有实时空房资料'})
    gate=EvidenceGate(Settings(),Judge())
    result=asyncio.run(gate.evaluate(ChatRequest(query='景点信息和住处'),i,p,[s],[],[]))
    assert result.decision=='proceed' and result.support=={'task_1':{'S1'}}
    assert 'task_2' in result.missing
    service=StreamingAnswerService(Settings(),Judge())
    assert 'task_2' not in service.messages(ChatRequest(query='旅游'),i,p,result,[])[1]['content'].split('missing_information')[0]


def test_all_requirements_explicitly_required_still_refuses():
    p,s,i=fixture()
    class Judge:
        async def structured(self,*args):
            return EvidenceDecision(decision='partial',supported_tasks={'task_1':['S1']},missing_information={'task_2':'空房缺证据'})
    gate=EvidenceGate(Settings(),Judge())
    result=asyncio.run(gate.evaluate(ChatRequest(query='必须全部满足，缺一不可'),i,p,[s],[],[]))
    assert result.decision=='refuse'


def test_cross_task_support_is_not_usable_as_partial():
    p,s,i=fixture()
    class Judge:
        async def structured(self,*args):
            return EvidenceDecision(decision='partial',supported_tasks={'task_2':['S1']},missing_information={'task_1':'缺少'})
    result=asyncio.run(EvidenceGate(Settings(),Judge()).evaluate(ChatRequest(query='旅游'),i,p,[s],[],[]))
    assert result.decision=='refuse'


def test_bilingual_measurements_do_not_depend_on_raw_numerals():
    assert chinese_fact_tokens('632 meters / 六百三十二米 / 632米')=={(632.,'米')}
    assert chinese_fact_tokens('Tian An 1000 Trees, 第三天, Day 3')==set()
    from agent.streaming_answer import clock_tokens
    assert clock_tokens('9:00-20-00')=={540,1200}
    assert clock_tokens('2026-12-10')==set()


def test_inferred_labels_are_not_presented_as_official_facts():
    from agent.streaming_answer import factual_context
    text='线路甲\n天数：3天（来源标注）｜适合：亲子/银发（规则推断）\n景点甲→景点乙\n来源：https://example.org'
    view=factual_context(text)
    assert '3天（来源标注）' in view and '景点甲→景点乙' in view
    assert '亲子/银发' not in view and 'https://example.org' in view
    assert '亲子/银发' in text


def test_uncited_connecting_prose_is_allowed_but_prices_and_hours_still_checked():
    from agent.answer_guard import GuardOutcome
    p,s,i=fixture()
    outcome=GuardOutcome('proceed',sources=[s],support={'task_1':{'S1'}})
    service=StreamingAnswerService(Settings(),None)
    assert service.check_paragraph('建议按体力慢慢逛，累了先休息。',i,p,outcome)[0]
    assert service.check_paragraph('The venue opens at 9 am.',NS(output_language='en'),p,outcome)[0]
    for bad,code in [('票价9999元。','unsupported_number'),('It opens at 8:15 am.','unsupported_opening_time')]:
        with pytest.raises(UnsafeParagraph,match=code):service.check_paragraph(bad,i,p,outcome)


def test_negative_recommendation_city_does_not_match_road():
    assert EvidenceGate(Settings(),None).obvious_scope(ChatRequest(query='南京路旅游怎么玩'),None,None) is None
    from agent.rag_intent_parser import filter_declined_scope
    assert filter_declined_scope(['酒店预订'], '静安逛半天，酒店已经订了')==[]


def test_unrelated_candidates_do_not_prove_false_rejection():
    from core.diagnostics import classify
    d=classify([{'stage':'plan','tasks':[{'type':'culture'}]},
                {'stage':'retrieval','source_count':4},
                {'stage':'audit','decision':'deny','reason_code':'insufficient_evidence'}],
               outcome='refuse',status='refuse',reason_code='insufficient_evidence')
    assert d['category']!='audit_false_rejection'


def test_multiple_missing_tasks_can_actually_reach_supplement():
    import httpx
    from tools.dify_rag_tool import DifyRetriever
    p,_,_=fixture()
    calls=[]
    def response(request):
        calls.append(request)
        return httpx.Response(200,json={'records':[]})
    s=Settings(dify_base_url='http://dify/v1',dify_api_key='fake',web_discovery=False,dify_catalog_expand=False)
    s.datasets={'attractions':'a','hotels':'h'}
    async def run():
        r=DifyRetriever(s,transport=httpx.MockTransport(response))
        try:
            return await r.supplement(p,[],task_ids=['task_1','task_2'])
        finally:
            await r.close()
    merged,added,_=asyncio.run(run())
    assert len(calls)==2 and merged==[] and added==0


def test_partial_answer_exposes_unconfirmed_information(tmp_path):
    from agent.answer_guard import GuardOutcome
    p,s,i=fixture()
    class Oracle:
        async def stream(self,messages):
            yield '景点09:00开放。[S1]\n\n'
    service=StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')),Oracle())
    async def evaluate(*a):
        return GuardOutcome('proceed',sources=[s],support={'task_1':{'S1'}},missing={'task_2':'酒店今晚的实时空房'})
    service.guard.evaluate=evaluate
    async def run():
        return [event async for event in service.answer_events(ChatRequest(query='景点和空房'),i,p,[s],[],[])]
    events=asyncio.run(run())
    result=events[-1][1][0]
    assert result.status=='answer' and result.partial
    assert result.supported_task_ids==['task_1'] and '无法确认' in result.answer
    assert len([1 for kind,_ in events if kind=='paragraph'])==2


def test_daily_writing_requirements_use_only_approved_sources():
    from agent.answer_guard import GuardOutcome
    import json
    p=QueryPlan(constraints=Constraints(duration_days=3),retrieval_queries=[
        RetrievalQuery(query_zh='游览',categories=['guides']),
        RetrievalQuery(query_zh='餐饮',categories=['dining']),
        RetrievalQuery(query_zh='住宿',categories=['hotels'])],tasks=[
        {'type':'itinerary','query_zh':'游览','categories':['guides'],'request_evidence':['游览']},
        {'type':'dining','query_zh':'餐饮','categories':['dining'],'request_evidence':['餐饮']},
        {'type':'hotel','query_zh':'住宿','categories':['hotels'],'request_evidence':['住宿']}])
    refs=[Citation(dataset_id='x',document='fixture')]
    sources=[Evidence(id='S1',content='外滩→豫园',citations=refs,bindings=[EvidenceBinding(task_id='task_1',category='guides',query_zh='游览',dataset_id='x')]),
             Evidence(id='S2',content='豫园路的餐厅',citations=refs,bindings=[EvidenceBinding(task_id='task_2',category='dining',query_zh='餐饮',dataset_id='x')]),
             Evidence(id='S3',content='示例酒店\n地址：示例街12号',citations=refs,bindings=[EvidenceBinding(task_id='task_3',category='hotels',query_zh='住宿',dataset_id='x')])]
    outcome=GuardOutcome('proceed',sources=sources,support={'task_1':{'S1'},'task_2':{'S2'},'task_3':{'S3'}})
    service=StreamingAnswerService(Settings(),None)
    data=json.loads(service.messages(ChatRequest(query='上海三天吃住游'),NS(output_language='zh'),p,outcome,[])[1]['content'])
    assert [r['day'] for r in data['daily_requirements']]==[1,2,3]
    assert all(r['base_hotel_address']=='示例街12号' for r in data['daily_requirements'])
    assert {sid for r in data['daily_requirements'] for sid in r['area_candidate']['meal_ids']}=={'S2'}


def test_truncated_structured_audit_has_only_one_larger_retry():
    import httpx,json
    from core.llm_client import LLMClient
    calls=[]
    def response(request):
        body=json.loads(request.content);calls.append(body)
        assert request.url.path.endswith('/messages') and body['output_config']['effort']=='low'
        return httpx.Response(200,json={'model':'claude-opus-5-5',
            'stop_reason':'max_tokens' if len(calls)==1 else 'end_turn',
            'content':[{'type':'thinking','thinking':'must never be parsed as JSON'},
                       {'type':'text','text':'{' if len(calls)==1 else json.dumps({'decision':'allow','supported_tasks':{'task_1':['S1']}})}]})
    async def run():
        l=LLMClient(Settings(llm_api_key='fake',llm_min_interval=0),httpx.MockTransport(response))
        try:
            return await l.structured('evidence_audit',[{'role':'user','content':'fixture'}],EvidenceDecision)
        finally:
            await l.close()
    assert asyncio.run(run()).decision=='allow'
    assert len(calls)==2 and calls[1]['max_tokens']>calls[0]['max_tokens']


def test_prose_in_source_list_is_repaired_before_it_is_treated_as_missing():
    import httpx,json
    from core.llm_client import LLMClient
    calls=[]
    def response(request):
        calls.append(json.loads(request.content))
        out={'decision':'partial','supported_tasks':{'task_1':['开放时间是9点'] if len(calls)==1 else ['S1']},
             'missing_information':{'task_1':'预约要求无法确认'}}
        return httpx.Response(200,json={'model':'claude-opus-5-5','stop_reason':'end_turn',
            'content':[{'type':'text','text':json.dumps(out,ensure_ascii=False)}]})
    async def run():
        l=LLMClient(Settings(llm_api_key='fake',llm_min_interval=0),httpx.MockTransport(response))
        try:return await l.structured('evidence_audit',[{'role':'user','content':'fixture'}],EvidenceDecision)
        finally:await l.close()
    result=asyncio.run(run())
    assert len(calls)==2 and result.supported_tasks=={'task_1':['S1']}


@pytest.mark.parametrize('persistent',[True,False])
def test_connection_recovery_is_bounded_and_preserves_sanitized_errors(persistent):
    import httpx
    from core.llm_client import LLMClient,ServiceError
    calls=[]
    def respond(request):
        calls.append(1)
        if len(calls)==1 or persistent:raise httpx.ConnectError('private provider detail')
        return httpx.Response(200,json={'choices':[{'message':{'content':'ok'},'finish_reason':'stop'}]})
    async def run():
        client=LLMClient(Settings(llm_api_key='fake',llm_min_interval=0),httpx.MockTransport(respond))
        try:
            if persistent:
                with pytest.raises(ServiceError,match='^llm_connection_failed$'):
                    await client.complete('classify',[])
            else:assert await client.complete('classify',[])=='ok'
        finally:await client.close()
    asyncio.run(run());assert len(calls)==2


def test_closing_native_stream_releases_the_actual_transport_and_slot():
    import httpx,json
    from core.llm_client import LLMClient
    class Native(httpx.AsyncByteStream):
        closed=False
        async def __aiter__(self):
            yield ('data: '+json.dumps({'type':'content_block_delta','delta':{'type':'text_delta','text':'hello'}})+'\n\n').encode()
        async def aclose(self):self.closed=True
    data=Native()
    async def run():
        client=LLMClient(Settings(llm_api_key='fake',llm_min_interval=0),httpx.MockTransport(lambda r:httpx.Response(200,stream=data)))
        try:
            stream=client.stream([])
            assert await stream.__anext__()=='hello'
            await stream.aclose()
            assert data.closed and client.semaphore._value==client.s.llm_max_concurrency
        finally:await client.close()
    asyncio.run(run())


@pytest.mark.parametrize('after_text',[True,False])
def test_stream_connection_retry_never_repeats_visible_text(after_text):
    import httpx,json
    from core.llm_client import LLMClient,ServiceError
    calls=[]
    class Native(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield ('data: '+json.dumps({'type':'content_block_delta','delta':{'type':'text_delta','text':'once'}})+'\n\n').encode()
            if after_text:raise httpx.ReadError('disconnected')
            yield b'data: {"type":"message_stop"}\n\n'
    def response(request):
        calls.append(1)
        if not after_text and len(calls)==1:raise httpx.ConnectError('disconnected')
        return httpx.Response(200,stream=Native())
    async def run():
        client=LLMClient(Settings(llm_api_key='fake',llm_min_interval=0),httpx.MockTransport(response))
        seen=[]
        try:
            if after_text:
                with pytest.raises(ServiceError,match='llm_connection_failed'):
                    async for text in client.stream([]):seen.append(text)
            else:seen.extend([text async for text in client.stream([])])
            assert seen==['once'] and len(calls)==(1 if after_text else 2)
        finally:await client.close()
    asyncio.run(run())


@pytest.mark.parametrize('finished',[True,False])
def test_native_stream_does_not_leak_thinking_or_fake_completion(finished):
    import httpx,json
    from core.llm_client import LLMClient,ServiceError
    class Native(httpx.AsyncByteStream):
        async def __aiter__(self):
            parts=[{'type':'content_block_delta','delta':{'type':'thinking_delta','thinking':'private analysis'}},
                   {'type':'content_block_delta','delta':{'type':'text_delta','text':'上海游览'}}]
            if finished:parts.append({'type':'message_stop'})
            for part in parts:yield ('data: '+json.dumps(part)+'\n\n').encode()
    async def run():
        l=LLMClient(Settings(llm_api_key='fake',llm_min_interval=0),httpx.MockTransport(lambda r:httpx.Response(200,stream=Native())))
        seen=[]
        try:
            if finished:
                seen=[s async for s in l.stream([{'role':'user','content':'上海'}])]
            else:
                with pytest.raises(ServiceError,match='llm_stream_incomplete'):
                    async for s in l.stream([{'role':'user','content':'上海'}]):seen.append(s)
            assert seen==['上海游览']
        finally:await l.close()
    asyncio.run(run())
