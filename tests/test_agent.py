import asyncio
import json
from pathlib import Path
import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from core.config import Settings
from core.llm_client import LLMClient,ServiceError
from core.schemas import IntentResult,RetrievalQuery,QueryPlan,Constraints,ChatRequest,Evidence,Citation
from agent.intent_router import LLMIntentClassifier
from agent.query_parser import QueryParser
from agent.rag_classifier import RAGClassifier
from agent.pipeline import TourismAgent
from main import create_app
from tools.dify_rag_tool import DifyRetriever,deduplicate
from core.sessions import SessionStore


def run(coro): return asyncio.run(coro)


def intent(lang='en',kind='doc_guide'):
    return IntentResult(intent=kind,confidence=0.9,reason='test',input_language=lang,output_language=lang)


def test_schema_rejects_wrong_intent_and_english_retrieval():
    with pytest.raises(ValidationError): IntentResult(intent='mix',confidence=1,reason='x',input_language='zh',output_language='zh')
    with pytest.raises(ValidationError): RetrievalQuery(query_zh='Where is the Bund?',categories=['attractions'])
    with pytest.raises(ValidationError): ChatRequest(query=' ')


def test_client_url_payload_and_json_repair():
    calls=[]
    def handle(r):
        calls.append((str(r.url),json.loads(r.content)))
        content='not-json' if len(calls)==1 else intent().model_dump_json()
        return httpx.Response(200,json={'choices':[{'message':{'content':content},'finish_reason':'stop'}]})
    async def check():
        c=LLMClient(Settings(llm_api_key='test'),httpx.MockTransport(handle))
        try: assert (await LLMIntentClassifier(c).classify('Plan a Shanghai trip',[])).classification_mode=='llm_only'
        finally: await c.close()
    run(check())
    assert len(calls)==2
    assert all(u=='https://api.openlux.ai/v1/chat/completions' for u,_ in calls)
    assert all(d['model']=='claude-opus-5-5' and 'temperature' not in d and d['max_tokens']==512 for _,d in calls)
    assert 'response_format' not in calls[0][1]
    assert calls[0][1]['messages'][-1]['role']=='user'


@pytest.mark.parametrize('status',[401,429,500])
def test_upstream_error_never_exposes_body(status):
    async def check():
        c=LLMClient(Settings(llm_api_key='fake-secret'),httpx.MockTransport(lambda r:httpx.Response(status,text='private upstream secret')))
        try:
            with pytest.raises(ServiceError) as error: await c.complete('parser',[])
            assert str(error.value)=='llm_http_'+str(status)
        finally: await c.close()
    run(check())


def test_stream_incomplete_rejected():
    async def check():
        c=LLMClient(Settings(llm_api_key='test'),httpx.MockTransport(lambda r:httpx.Response(200,text='data: {"choices":[{"delta":{"content":"hello"}}]}\n\n')))
        try:
            with pytest.raises(ServiceError,match='incomplete'): [v async for v in c.stream([])]
        finally: await c.close()
    run(check())


def test_embedding_disabled_does_not_make_requests(tmp_path):
    def forbidden(r): raise AssertionError('Embedding request while disabled')
    async def check():
        idx=RAGClassifier(Settings(),cache_dir=tmp_path,transport=httpx.MockTransport(forbidden))
        assert not await idx.build_index()
        assert await idx.retrieve('上海')==[]
        assert not tmp_path.joinpath('shanghai_intent_index.json').exists()
    run(check())


def test_embedding_index_fingerprint_and_dimension_rebuild(tmp_path):
    sample=tmp_path/'samples.json';sample.write_text('[{"query":"上海","intent":"doc_guide"}]',encoding='utf-8')
    state={'dimension':2,'calls':0}
    def handle(r):
        state['calls']+=1;data=json.loads(r.content)
        return httpx.Response(200,json={'data':[{'index':i,'embedding':[1.0]*state['dimension']} for i,_ in enumerate(data['input'])]})
    async def check():
        s=Settings(embedding_enabled=True,embedding_base_url='https://embedding.example/v1',embedding_api_key='test',embedding_model='independent')
        idx=RAGClassifier(s,sample,tmp_path,httpx.MockTransport(handle))
        assert await idx.build_index()
        assert len((await idx.retrieve('上海')))==1
        state['dimension']=3
        assert await idx.retrieve('上海')
        assert len(idx.vectors[0])==3
        sample.write_text('[{"query":"外滩","intent":"fact"}]',encoding='utf-8')
        other=RAGClassifier(s,sample,tmp_path,httpx.MockTransport(handle))
        assert await other.build_index()
        assert other.fingerprint!=idx.fingerprint
    run(check())


def test_dify_chinese_queries_deduplicate_and_citations():
    seen=[]
    def handle(r):
        data=json.loads(r.content);seen.append(data)
        return httpx.Response(200,json={'records':[{'score':0.9,'segment':{'id':'seg','content':'来源：https://example.org/page\n模拟证据','document':{'id':'doc','name':'test'}}}]})
    async def check():
        s=Settings(dify_base_url='https://dify.example/v1',dify_api_key='test',datasets={'guides':'G','dining':'D'})
        client=DifyRetriever(s,httpx.MockTransport(handle))
        try:
            result,warnings=await client.retrieve(QueryPlan(constraints=Constraints(),retrieval_queries=[RetrievalQuery(query_zh='上海路线与餐饮',categories=['guides','dining'])]))
            assert len(result)==1 and len(result[0].citations)==2
            assert result[0].citations[0].url=='https://example.org/page'
        finally: await client.close()
    run(check())
    assert all(x['query']=='上海路线与餐饮' for x in seen)
    assert seen[0]['retrieval_model']['top_k']==8


def test_catalog_entities_get_fair_round_robin_lanes():
    def handle(r):
        return httpx.Response(200,json={'records':[
            {'score':0.9,'segment':{'id':'seg1','content':'G1｜豫园路线一\n模拟证据','document':{'id':'doc1','name':'guides'}}},
            {'score':0.8,'segment':{'id':'seg2','content':'G2｜豫园路线二\n模拟证据','document':{'id':'doc2','name':'guides'}}}]})
    class Catalog:
        def has_dataset(self, dataset_id): return dataset_id=='G'
        def expand(self, query, category, dataset_id, dify_entities=None, top_entities=4, max_blocks=3):
            rows=[]
            for entity_id in ['G1','G2','G3','G4','G5','G6','G7','G8']:
                rows.append({'dataset_id':dataset_id,'entity_id':entity_id,'title':entity_id,'url':'',
                             'document_id':'doc-'+entity_id,'document':'guides','layer':'index',
                             'section':'','text':f'索引 {entity_id} 豫园可逛点位','score':1.0})
                for n in range(1,4):
                    rows.append({'dataset_id':dataset_id,'entity_id':entity_id,'title':entity_id,'url':'',
                                 'document_id':'doc-'+entity_id,'document':'guides','layer':'detail',
                                 'section':f'段{n}','text':f'{entity_id} 豫园段{n}','score':1.0})
            return rows
    async def check():
        s=Settings(dify_base_url='https://dify.example/v1',dify_api_key='test',datasets={'guides':'G'})
        client=DifyRetriever(s,httpx.MockTransport(handle),catalog=Catalog())
        try:
            plan=QueryPlan(constraints=Constraints(),retrieval_queries=[RetrievalQuery(query_zh='豫园怎么逛',categories=['guides'])])
            result,_=await client.retrieve(plan)
            entities={c.metadata.get('entity_id') for item in result for c in item.citations}
            assert 'G8' in entities
            assert len(result)<=s.answer_max_sources
        finally: await client.close()
    run(check())


class ScriptedLLM:
    def __init__(self,kind='doc_guide'): self.calls=[]; self.kind=kind
    async def structured(self,role,messages,schema):
        self.calls.append((role,messages))
        if schema is IntentResult: return intent(kind=self.kind)
        if schema is QueryPlan: return QueryPlan(constraints=Constraints(duration_days=3,pace='relaxed'),entities=['外滩'],retrieval_queries=[RetrievalQuery(query_zh='上海三日轻松游攻略',categories=['guides'])])
        from agent.mock_services import MockLLM
        return await MockLLM().structured(role,messages,schema)
    async def stream(self,messages):
        self.calls.append(('generation',messages))
        yield 'Supported fixture answer [S1]'
    async def close(self): pass


class FixtureRetriever:
    def __init__(self,empty=False): self.seen=[]; self.empty=empty
    async def retrieve(self,plan):
        self.seen.extend(x.query_zh for x in plan.retrieval_queries)
        return ([] if self.empty else [Evidence(id='S1',content='人工模拟证据',citations=[Citation(dataset_id='mock',document='fixture')])]),[]
    async def close(self): pass


def legacy_agent(settings,llm,**kwargs):
    # Explicit old two-call dependencies: this suite also verifies rollback compatibility.
    settings.answer_mode='strict'
    return TourismAgent(settings,llm=llm,classifier=LLMIntentClassifier(llm),parser=QueryParser(llm),**kwargs)


def test_agent_keeps_english_query_chinese_retrieval_and_constraints():
    llm=ScriptedLLM(); retriever=FixtureRetriever()
    async def check():
        agent=legacy_agent(Settings(),llm=llm,retriever=retriever)
        final=[(e,d) async for e,d in agent.events(ChatRequest(query='Plan a relaxing 3-day trip in Shanghai'),[])]
        result=final[-1][1]
        assert result['original_query'].startswith('Plan')
        assert result['intent']['output_language']=='en'
        assert result['plan']['constraints']['duration_days']==3
        assert retriever.seen==['上海三日轻松游攻略']
        assert json.loads(llm.calls[-1][1][-1]['content'])['output_language']=='en'
        await agent.close()
    run(check())


def test_invalid_does_not_call_parser_or_dify():
    llm=ScriptedLLM('invalid');retriever=FixtureRetriever()
    async def check():
        agent=legacy_agent(Settings(),llm=llm,retriever=retriever)
        events=[x async for x in agent.events(ChatRequest(query='Write quicksort'),[])]
        assert events[-1][1]['intent']['intent']=='invalid'
        assert not retriever.seen and len(llm.calls)==2
        assert llm.calls[-1][0]=='answer_guard'
        await agent.close()
    run(check())


def test_empty_retrieval_never_generates():
    llm=ScriptedLLM();retriever=FixtureRetriever(empty=True)
    async def check():
        agent=legacy_agent(Settings(),llm=llm,retriever=retriever)
        events=[x async for x in agent.events(ChatRequest(query='Plan Shanghai'),[])]
        assert events[-1][1]['sources']==[]
        assert events[-1][1]['answer']=="Sorry, we're currently unable to help with this question."
        assert not any(role=='generation' for role,_ in llm.calls)
        await agent.close()
    run(check())


def test_http_and_sse_mock_are_explicit():
    with TestClient(create_app(Settings(mode='mock'))) as c:
        health=c.get('/api/health').json(); assert health['classifier']=='mock'
        result=c.post('/api/chat',json={'query':'Shanghai trip'}).json()['data']
        assert result['mode']=='mock' and 'Mock' in result['answer']
        stream=c.post('/api/chat/stream',json={'query':'上海'}).text
        assert 'event: final' in stream and 'event: sources' in stream
        assert c.post('/api/chat',json={'query':''}).status_code==422
        assert '上海文旅' in c.get('/').text


def test_missing_dify_is_explicit_and_english():
    llm=ScriptedLLM();agent=legacy_agent(Settings(),llm=llm)
    with TestClient(create_app(Settings(),agent)) as c:
        response=c.post('/api/chat',json={'query':'Plan Shanghai'})
        assert response.status_code==503
        assert response.json()['error']['code']=='dify_not_configured'
        assert 'configuration' in response.json()['error']['message']
        stream=c.post('/api/chat/stream',json={'query':'Plan Shanghai'}).text
        assert 'event: error' in stream and 'event: final' not in stream


def test_partial_dify_failure_preserves_good_evidence():
    def handle(r):
        if '/D/' in str(r.url): return httpx.Response(503,json={'error':'private'})
        return httpx.Response(200,json={'records':[{'score':0.9,'segment':{'content':'test evidence','document':{'name':'fixture'}}}]})
    async def check():
        c=DifyRetriever(Settings(dify_base_url='https://dify.example/v1',dify_api_key='test',datasets={'guides':'G','dining':'D'}),httpx.MockTransport(handle))
        try:
            result,warnings=await c.retrieve(QueryPlan(constraints=Constraints(),retrieval_queries=[RetrievalQuery(query_zh='上海攻略与餐饮',categories=['guides','dining','hotels'])]))
            assert len(result)==1 and 'dify_http_503' in warnings and 'missing_dataset:hotels' in warnings
        finally: await c.close()
    run(check())


def test_explicit_output_language_overrides_model():
    llm=ScriptedLLM();retriever=FixtureRetriever()
    async def check():
        agent=legacy_agent(Settings(),llm=llm,retriever=retriever)
        events=[x async for x in agent.events(ChatRequest(query='Where is the Bund?',output_language='zh'),[])]
        assert events[-1][1]['intent']['output_language']=='zh'
        assert json.loads(llm.calls[-1][1][-1]['content'])['output_language']=='zh'
        await agent.close()
    run(check())


def test_sessions_are_bounded_and_separate():
    async def check():
        store=SessionStore(limit=2)
        async with store.conversation('a','same') as item: store.remember(item,'q','a')
        async with store.conversation('b','same') as other: assert not other['turns']
        async with store.conversation('c','next'): pass
        assert len(store.items)==2
        async with store.conversation('a','') as anonymous: assert not anonymous['turns']
    run(check())


def test_merge_and_final_preserve_source_ids():
    from core.schemas import EvidenceSynthesis,EvidenceNote
    class MultiLLM(ScriptedLLM):
        async def structured(self,role,messages,schema):
            if schema is EvidenceSynthesis:
                self.calls.append((role,messages))
                return EvidenceSynthesis(notes=[EvidenceNote(source_ids=['S1','S2'],note_zh='仅模拟证据')])
            return await super().structured(role,messages,schema)
    class MultiRetriever(FixtureRetriever):
        async def retrieve(self,plan):
            return [Evidence(id='S1',content='模拟甲',citations=[Citation(dataset_id='A',document='甲')]),Evidence(id='S2',content='模拟乙',citations=[Citation(dataset_id='B',document='乙')])],[]
    async def check():
        llm=MultiLLM('multi_mix');agent=legacy_agent(Settings(),llm=llm,retriever=MultiRetriever())
        events=[x async for x in agent.events(ChatRequest(query='上海攻略和住宿'),[])]
        final=events[-1][1]
        assert len(final['sources'])==2
        assert any(e=='status' and d['stage']=='validate_and_generate' for e,d in events)
        generation=json.loads(llm.calls[-1][1][-1]['content'])
        assert len(generation['evidence'])==2
        assert {e['source_id'] for e in generation['guard_assessment']['task_support'][0]['evidence']}=={'S1','S2'}
        await agent.close()
    run(check())
