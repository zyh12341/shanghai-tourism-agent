"""New independent functional fixtures; no frozen evaluation records are loaded."""
import asyncio
import json
from pathlib import Path
import httpx
import numpy as np
import pytest
from core.config import Settings
from core.schemas import ChatRequest, Evidence, Citation
from core.llm_client import LLMClient
from agent.rag_intent_parser import RAGIntentParser, grounding_errors
from agent.pipeline import TourismAgent
from intent_rag.schemas import IntentCase, ParsedIntent
from intent_rag.index import LocalCaseIndex
from intent_rag.embedding import LocalEmbedding, EmbeddingUnavailable


def run(coro):return asyncio.run(coro)


def test_default_mode_is_local_example_rag_with_cpu():
    settings=Settings()
    assert settings.classifier_mode=='rag_llm' and settings.intent_embedding_device=='cpu'


def parsed(query, intent='fact', lang='zh', tasks=None, **kwargs):
    return ParsedIntent(intent=intent,confidence=.8,reason='independent functional fixture',input_language=lang,
                        output_language='en' if lang=='en' else 'zh',
                        tasks=tasks if tasks is not None else [{'type':'fact','query_zh':'上海文化场馆无障碍设施','categories':['attractions'],'request_evidence':[query]}],**kwargs)


class FixtureLLM:
    def __init__(self, outputs):self.outputs=list(outputs);self.calls=[]
    async def structured(self,role,messages,schema):
        self.calls.append((role,messages,schema))
        if schema is not ParsedIntent:
            from agent.mock_services import MockLLM
            return await MockLLM().structured(role,messages,schema)
        return self.outputs.pop(0) if len(self.outputs)>1 else self.outputs[0].model_copy(deep=True)
    async def close(self):pass
    async def stream(self,messages):yield 'Fixture answer [S1]'


class EmptyIndex:
    async def retrieve_debug(self,q):return {'examples':[],'candidates':[],'fallback_reason':'no_relevant_examples'}
    async def build_index(self):return True


@pytest.mark.parametrize('q,lang,out',[('这个展馆有无障碍通道没？','zh','zh'),
    ('Does this exhibition hall have an accessible entrance?','en','en'),
    ('这个展馆有没有 an accessible entrance？','mixed','zh')])
def test_one_call_language_and_chinese_query(q,lang,out):
    llm=FixtureLLM([parsed(q,lang=lang)])
    result,debug=run(RAGIntentParser(Settings(classifier_mode='rag_llm'),llm,EmptyIndex()).parse_with_debug(q,[]))
    assert len(llm.calls)==1 and result.input_language==lang and result.output_language==out
    assert result.tasks[0].query_zh=='上海文化场馆无障碍设施'
    assert debug['classification_mode']=='llm_only'


def test_multiple_facts_remain_fact_and_multi_tasks_do_not_depend_on_label():
    q='这个展馆周二开放吗，里面有没有寄存柜？'
    result=parsed(q,tasks=[{'type':'fact','query_zh':'上海该展馆周二开放及寄存柜设施','categories':['attractions'],'request_evidence':[q]}])
    assert not grounding_errors(result,q,[])
    # An uncertain label is not a reason to drop two already identified deliveries.
    q2='先查展馆是否开放，再另外推荐晚上吃饭的餐厅。'
    result=parsed(q2,intent='doc_guide',intent_uncertain=True,tasks=[
        {'type':'fact','query_zh':'上海展馆开放安排','categories':['attractions'],'request_evidence':['查展馆是否开放']},
        {'type':'dining','query_zh':'上海晚饭餐厅推荐','categories':['dining'],'request_evidence':['另外推荐晚上吃饭的餐厅']}])
    llm=FixtureLLM([result]);out=run(RAGIntentParser(Settings(),llm,use_examples=False).parse(q2,[]))
    assert out.intent_uncertain and len(out.tasks)==2


def test_example_slots_cannot_override_user_and_semantic_repair():
    q='帮我挑一个适合雨天参观的艺术馆。'
    bad=parsed(q, intent='doc_guide',entities=['豫园'],entity_evidence={'豫园':'豫园'},
               constraints={'duration_days':3,'budget':'500元'},constraint_evidence={'duration_days':'三天','budget':'500元'})
    good=parsed(q,intent='doc_guide')
    llm=FixtureLLM([bad,good]);out,debug=run(RAGIntentParser(Settings(),llm,use_examples=False).parse_with_debug(q,[]))
    assert len(llm.calls)==2 and out.entities==[] and out.constraints.duration_days is None
    assert debug['structured_attempts']==2


def test_unrequested_hotel_and_duration_are_rejected():
    q='帮我排一条街区游览路线。'
    bad=parsed(q,intent='doc_guide',tasks=[{'type':'hotel','query_zh':'上海三日游附近酒店推荐','categories':['hotels'],'request_evidence':[q]}])
    errors=grounding_errors(bad,q,[])
    assert any('unrequested_hotel' in e for e in errors) and 'unsupported_query_duration' in errors


def test_repair_exhausted_sanitizes_without_forcing_clarification():
    q='查这个展馆的预约规定。'
    bad=parsed(q,entities=['未知复制地点'],entity_evidence={'未知复制地点':'不在原文'})
    out,debug=run(RAGIntentParser(Settings(),FixtureLLM([bad]),use_examples=False).parse_with_debug(q,[]))
    assert not out.needs_clarification and out.intent_uncertain and len(out.tasks)==1 and not out.entities
    assert debug['fallback_reason']=='grounding_sanitized' and debug['grounding_errors']


def test_invalid_label_with_recognized_task_is_not_silently_discarded():
    q='这个展馆周三是否开门？'
    out=run(RAGIntentParser(Settings(),FixtureLLM([parsed(q,intent='invalid')]),use_examples=False).parse(q,[]))
    assert out.needs_clarification and len(out.tasks)==1 and out.intent_uncertain


def test_explicit_output_language_and_context_user_evidence():
    q='那边有储物柜吗？请用英文回答。'
    p=parsed(q,entities=['上海展览中心'],entity_evidence={'上海展览中心':'上海展览中心'})
    history=[{'role':'user','content':'我在看上海展览中心的参观信息。'}]
    out=run(RAGIntentParser(Settings(),FixtureLLM([p]),use_examples=False).parse(q,history))
    assert out.output_language=='en'
    assert grounding_errors(p,q,[{'role':'assistant','content':'上海展览中心'}])


def test_embedding_failure_falls_back_to_one_direct_llm(tmp_path):
    q='推荐一个可以看戏的地方。'
    settings=Settings(classifier_mode='rag_llm',intent_embedding_path=str(tmp_path/'missing'))
    llm=FixtureLLM([parsed(q,intent='doc_guide')])
    out,debug=run(RAGIntentParser(settings,llm).parse_with_debug(q,[]))
    assert len(llm.calls)==1 and debug['fallback_reason']=='local_embedding_or_index_unavailable'
    assert debug['classification_mode']=='llm_only'


def test_json_repair_is_bounded_and_real_transport_role_is_opus():
    q='附近展馆可以寄存行李吗？';calls=[]
    def handle(request):
        data=json.loads(request.content);calls.append(data)
        content='not json' if len(calls)==1 else parsed(q).model_dump_json()
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':content}}]})
    async def check():
        settings=Settings(llm_api_key='test',classifier_mode='llm')
        llm=LLMClient(settings,httpx.MockTransport(handle))
        try:return await RAGIntentParser(settings,llm).parse(q,[])
        finally:await llm.close()
    assert run(check()).intent=='fact'
    assert len(calls)==2 and calls[0]['model']=='claude-opus-5-5' and calls[0]['max_tokens']==4096


def test_invalid_json_twice_yields_explicit_clarification():
    calls=[]
    def handle(request):
        calls.append(1);return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':'[]'}}]})
    async def check():
        llm=LLMClient(Settings(llm_api_key='test'),httpx.MockTransport(handle))
        try:return await RAGIntentParser(Settings(),llm,use_examples=False).parse('I need some travel help.',[])
        finally:await llm.close()
    out=run(check());assert len(calls)==2 and out.needs_clarification and out.output_language=='en'


def case(i,group=None,intent='fact'):
    query='独立索引测试问题'+str(i)
    return IntentCase(id=str(i),query=query,language='zh',intent=intent,entities=[],constraints={},
                      tasks=[{'type':'fact','query_zh':query,'categories':['attractions'],'request_evidence':[query]}],
                      retrieval_queries_zh=[query],semantic_group_id=group or str(i),source={'test_fixture':True},review_status='machine_verified')


class FixtureEmbedding:
    """Synthetic 384-D vectors are isolated unit fixtures, never production artifacts."""
    model_id='test-only-fixture';revision='test';version='v1'
    def fingerprint(self):return self.version
    def encode(self,texts):
        out=[]
        for text in texts:
            v=np.zeros(384,dtype=np.float32)
            if text=='no match':v[383]=1
            else:v[0]=1;v[1+int(text[-1])%10]=.3
            out.append(v/np.linalg.norm(v))
        return np.array(out)


def fixture_index(tmp_path):
    path=tmp_path/'cases.jsonl';path.write_text('\n'.join(case(i,group='same' if i<2 else None).model_dump_json() for i in range(6)),encoding='utf-8')
    settings=Settings(intent_case_path=str(path),intent_index_path=str(tmp_path/'index'))
    return LocalCaseIndex(settings,FixtureEmbedding()),path


def test_index_add_edit_delete_model_change_and_1024_cache_rejection(tmp_path):
    idx,path=fixture_index(tmp_path);idx.build();assert idx.vectors.shape==(6,384)
    rows=path.read_text(encoding='utf-8').splitlines();path.write_text('\n'.join(rows[:-1]),encoding='utf-8')
    idx.build();assert len(idx.cases)==5 and idx.build_count==2
    idx.embedder.version='v2';idx.build();assert idx.build_count==3
    np.save(idx.cache/'vectors.npy',np.ones((5,1024),dtype=np.float32))
    idx.signature='';idx.build();assert idx.vectors.shape==(5,384) and idx.build_count==4


def test_retrieval_deduplicates_family_and_exposes_selection(tmp_path):
    idx,_=fixture_index(tmp_path);result=idx.search('独立索引测试问题0')
    groups=[r['semantic_group_id'] for r in result['examples']]
    assert len(groups)==len(set(groups)) and len(result['candidates'])==6
    assert all('selection_reason' in r for r in result['candidates'])
    assert idx.search('no match')['examples']==[]
    assert idx.search('~~~~')['fallback_reason']=='query_has_no_language_signal'


def test_finetuned_checkpoint_cannot_be_used_for_embedding(tmp_path):
    (tmp_path/'classifier.pt').write_bytes(b'not a real weight')
    with pytest.raises(EmbeddingUnavailable,match='Classifier'):LocalEmbedding(tmp_path).fingerprint()


def test_case_schema_rejects_fake_human_and_tasks_not_quoting_query():
    raw=case(0).model_dump();raw['review_status']='human_approved'
    with pytest.raises(ValueError):IntentCase.model_validate(raw)
    raw=case(0).model_dump();raw['tasks'][0]['request_evidence']=['其他题']
    with pytest.raises(ValueError):IntentCase.model_validate(raw)


def test_reader_card_policy_cannot_be_overridden_by_llm_and_visit_task_survives():
    q='图书馆可以参观吗，办读者证带什么？'
    bad=parsed(q,tasks=[{'type':'fact','query_zh':'图书馆参观开放情况','categories':['attractions'],'request_evidence':['图书馆可以参观吗']},
                         {'type':'fact','query_zh':'图书馆读者证办理资料','categories':['guides'],'request_evidence':['办读者证带什么']}])
    out=run(RAGIntentParser(Settings(),FixtureLLM([bad]),use_examples=False).parse(q,[]))
    assert out.intent=='fact' and len(out.tasks)==1 and out.out_of_scope_requests==['办读者证带什么']


def test_library_visitor_entry_policy_is_not_reader_card_administration():
    q='不办读者证能不能参观这个图书馆？'
    p=parsed(q,tasks=[{'type':'fact','query_zh':'不办理读者证是否可以入馆参观','categories':['attractions'],'request_evidence':[q]}])
    out=run(RAGIntentParser(Settings(),FixtureLLM([p]),use_examples=False).parse(q,[]))
    assert out.intent=='fact' and len(out.tasks)==1 and not out.out_of_scope_requests


def test_agent_uses_one_parse_call_and_forwards_tasks_to_dify():
    q='先看看展馆能不能带推车，再单独推荐一条游览路线。'
    result=parsed(q,intent='multi_mix',tasks=[
        {'type':'fact','query_zh':'上海展馆推车准入政策','categories':['attractions'],'request_evidence':['展馆能不能带推车']},
        {'type':'itinerary','query_zh':'上海展馆游览路线推荐','categories':['guides'],'request_evidence':['单独推荐一条游览路线']}])
    class Retriever:
        plan=None
        async def retrieve(self,plan):self.plan=plan;return [],[]
        async def close(self):pass
    async def check():
        llm=FixtureLLM([result]);retriever=Retriever()
        agent=TourismAgent(Settings(classifier_mode='llm'),llm=llm,retriever=retriever)
        events=[v async for v in agent.events(ChatRequest(query=q),[])]
        assert len(llm.calls)==1 and len(retriever.plan.tasks)==2 and len(retriever.plan.retrieval_queries)==2
        assert events[-1][1]['intent']['classification_mode']=='llm_only'
        await agent.close()
    run(check())


def test_unified_http_and_sse_interfaces_keep_additive_task_fields():
    from fastapi.testclient import TestClient
    from main import create_app
    q='这个展馆的寄存柜可以用到几点？'
    class Retriever:
        async def retrieve(self,plan):return [],[]
        async def close(self):pass
    llm=FixtureLLM([parsed(q)]);settings=Settings(classifier_mode='llm')
    agent=TourismAgent(settings,llm=llm,retriever=Retriever())
    with TestClient(create_app(settings,agent)) as client:
        response=client.post('/api/chat',json={'query':q})
        assert response.status_code==200 and len(response.json()['data']['plan']['tasks'])==1
        sse=client.post('/api/chat/stream',json={'query':q}).text
        assert 'event: plan' in sse and 'request_evidence' in sse and 'event: final' in sse
    assert len(llm.calls)==2


def test_half_day_is_not_fabricated_as_four_hours():
    q='明天和爸妈玩半天，慢一点。'
    bad=parsed(q,intent='doc_guide',constraints={'duration_hours':4,'companions':['父母'],'pace':'慢'},
               constraint_evidence={'duration_hours':'半天','companions':'爸妈','pace':'慢一点'})
    out=run(RAGIntentParser(Settings(),FixtureLLM([bad]),use_examples=False).parse(q,[]))
    assert out.constraints.duration_hours is None and out.constraints.additional['duration_text']=='半天'
    assert out.constraints.travel_time=='明天' and out.constraints.companions==['父母']


def test_partial_grounding_failure_does_not_discard_valid_constraints():
    q='和爸妈玩三天，帮我排个行程。'
    bad=parsed(q,intent='doc_guide',entities=['案例里的地点'],entity_evidence={'案例里的地点':'没有这个原文'},
               constraints={'duration_days':3,'companions':['父母']},constraint_evidence={'duration_days':'三天','companions':'爸妈'})
    out=run(RAGIntentParser(Settings(),FixtureLLM([bad]),use_examples=False).parse(q,[]))
    assert not out.needs_clarification and out.constraints.duration_days==3 and out.constraints.companions==['父母']
    assert not out.entities and len(out.tasks)==1


def test_uncertain_invalid_label_cannot_override_clarification_in_agent():
    q='那里还能进去吗？'
    llm=FixtureLLM([parsed(q,intent='invalid',tasks=[],needs_clarification=True,clarification='请说明你指的是哪里。')])
    class Retriever:
        async def retrieve(self,plan):raise AssertionError('Should clarify first')
        async def close(self):pass
    async def check():
        agent=TourismAgent(Settings(classifier_mode='llm'),llm=llm,retriever=Retriever())
        events=[v async for v in agent.events(ChatRequest(query=q),[])]
        assert events[-1][1]['answer']=='请说明你指的是哪里。'
        assert events[-1][1]['intent']['intent_uncertain']
        await agent.close()
    run(check())
