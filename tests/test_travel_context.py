import asyncio
from types import SimpleNamespace as Obj
from agent.travel_context import refinement, day_range, reconcile
from intent_rag.schemas import IntentTask, ParsedIntent
from tools.web_discovery import WebDiscovery, search_terms, local_hit
from core.config import Settings

FIRST = '我想在徐汇区玩个2-3天，你有什么推荐的地方吗；另外，景区附近都有什么好吃的'
NEXT = '3天左右，景点，我想打卡一些出名的'


def test_range_and_refinement():
    assert day_range(FIRST)==(2,3,'2-3天')
    assert day_range('two to three days')[:2]==(2,3)
    assert day_range('两到三天')[:2]==(2,3)
    assert day_range('3天左右') is None
    history=[{'role':'user','content':FIRST},{'role':'assistant','content':'偏好哪类景点？'}]
    assert refinement(NEXT,history)==FIRST
    assert not refinement('只看出名的景点，不用推荐餐厅',history)
    assert not refinement('去静安区玩3天',history)
    assert not refinement(NEXT,[])
    obj=ParsedIntent(intent='doc_guide',confidence=.9,reason='fixture',input_language='zh',output_language='zh',
                     tasks=[IntentTask(type='itinerary',query_zh='徐汇区景点',categories=['guides'],request_evidence=['景点'])])
    reconcile(obj,FIRST,'')
    assert obj.constraints.duration_days==3 and obj.constraints.additional['day_range']=='2-3天'
    reconcile(obj,NEXT,FIRST)
    assert obj.intent=='multi_mix' and obj.tasks[-1].categories==['dining']
    reconcile(obj,NEXT,FIRST)
    assert len(obj.tasks)==2


def test_web_hints_need_search_and_reference():
    output=[{'type':'message','content':[{'text':'「武康大楼」https://www.shanghai.gov.cn/test\n「无出处」'}]}]
    assert not search_terms({'output':output})
    output.append({'type':'web_search_call','status':'completed'})
    assert search_terms({'output':output})=={'武康大楼':'www.shanghai.gov.cn','无出处':''}
    assert not asyncio.run(WebDiscovery(Settings(),None).search('徐汇'))


def test_district_scope():
    def hit(category,content):
        return local_hit(Obj(content=content,bindings=[Obj(category=category)]),'徐汇')
    assert not hit('dining','区域：徐汇区 类别：酒店')
    assert not hit('guides','浦东新区：上海中心')
    assert hit('dining','区域：徐汇区 类别：餐饮')



def test_search_hints_cached_and_no_chat_sent():
    class Client:
        calls = []
        async def post(self,url,**kwargs):
            self.calls.append(kwargs['json'])
            def packet():
                return {'output':[{'type':'web_search_call','status':'completed'},
                         {'type':'message','content':[{'text':'「徐家汇源」https://www.shanghai.gov.cn/a'}]}]}
            return Obj(raise_for_status=lambda:None,json=packet)
    client=Client()
    web=WebDiscovery(Settings(web_discovery=True,llm_api_key='fake',web_model='legacy'),client)
    async def run():
        assert not await web.search(FIRST)
        assert await web.search('徐汇') == await web.search('徐汇') == {'徐家汇源':'www.shanghai.gov.cn'}
    asyncio.run(run())
    assert len(client.calls)==1 and FIRST not in client.calls[0]['input']


def test_reference_place_is_not_a_departure_and_services_define_label():
    from agent.travel_context import align_tasks
    result=ParsedIntent(intent='doc_guide',confidence=.9,reason='test',input_language='zh',output_language='zh',
                        constraints={'start_location':'地标甲'},constraint_evidence={'start_location':'地标甲附近'},
                        tasks=[IntentTask(type='attraction',query_zh='地标甲周边逛逛',categories=['attractions'],request_evidence=['地标甲附近']),
                               IntentTask(type='dining',query_zh='地标甲附近餐厅',categories=['dining'],request_evidence=['找吃的'])])
    align_tasks(result,'地标甲附近怎么逛，再找吃的')
    assert result.intent=='multi_mix' and result.constraints.start_location is None
    assert set(result.tasks[0].categories)=={'guides','attractions'}
    result.constraints.start_location='地标甲'
    align_tasks(result,'从地标甲出发，附近怎么逛，再找吃的')
    assert result.constraints.start_location=='地标甲'


def test_route_evidence_requires_a_real_anchor():
    from tools.route_context import recommendation_links
    task=Obj(type='attraction',id='task_1')
    rows=[Obj(id=f'S{i}',content=content,bindings=[Obj(task_id='task_1')]) for i,content in enumerate([
        '景点乙毗邻地标甲','地标甲→景点丙','同区景点丁','地标甲｜仅有标题','地标戊→景点己'])]
    assert set(recommendation_links([task],['地标甲'],rows))=={'S0','S1'}
    task.type='fact'
    assert not recommendation_links([task],['地标甲'],rows)


def test_one_fact_with_multiple_attributes():
    from agent.travel_context import align_tasks
    q='上海博物馆几点开放，需要预约吗'
    plan=ParsedIntent(intent='multi_mix',confidence=.9,reason='test',input_language='zh',output_language='zh',
                      tasks=[IntentTask(type='fact',query_zh='上海博物馆开放时间及预约要求',
                                        categories=['attractions'],request_evidence=['上海博物馆几点开放','需要预约吗'])])
    align_tasks(plan,q)
    assert plan.intent=='fact'
    plan.intent='multi_mix'
    align_tasks(plan,q+'，再推荐附近酒店')
    assert plan.intent=='multi_mix'


def test_missing_nearby_entity_requires_query_overlap():
    from agent.travel_context import align_tasks
    plan=ParsedIntent(intent='doc_guide',confidence=.9,reason='test',input_language='zh',output_language='zh',
                      tasks=[IntentTask(type='attraction',query_zh='地标乙周边游览推荐',
                                        categories=['attractions'],request_evidence=['地标乙附近该怎么逛'])])
    align_tasks(plan,'地标丙附近该怎么逛')
    assert not plan.entities
    align_tasks(plan,'地标乙附近该怎么逛')
    assert plan.entity_evidence=={'地标乙':'地标乙'} and plan.entities==['地标乙']


def test_single_audit_call_fails_closed_on_malformed_support():
    from agent.evidence_gate import EvidenceGate, EvidenceDecision
    from core.schemas import Citation, Evidence, EvidenceBinding, ChatRequest, IntentResult
    q='地标甲附近怎么逛'
    parsed=ParsedIntent(intent='doc_guide',confidence=.9,reason='fixture',input_language='zh',output_language='zh',
                        entities=['地标甲'],tasks=[IntentTask(type='itinerary',query_zh=q,categories=['guides'],request_evidence=[q])])
    intent,plan=parsed.legacy('llm_only')
    records=[Evidence(id=f'S{i}',content=text,citations=[Citation(dataset_id='g',document='guide')],
                     bindings=[EvidenceBinding(task_id='task_1',category='guides',query_zh=q,dataset_id='g')])
             for i,text in enumerate(['地标甲→景点乙','其他景点'],1)]
    class Judge:
        def __init__(self,decision):
            self.calls=0
            self.decision=decision
        async def structured(self,role,messages,schema):
            self.calls+=1
            return self.decision
    judge=Judge(EvidenceDecision(decision='deny',reason_code='insufficient_evidence'))
    outcome=asyncio.run(EvidenceGate(Settings(),judge).evaluate(ChatRequest(query=q),intent,plan,records,[],[]))
    assert judge.calls==1 and outcome.decision=='refuse' and outcome.reason_code=='insufficient_evidence'
    judge=Judge(EvidenceDecision(decision='allow',supported_tasks={'task_1':['S9']}))
    outcome=asyncio.run(EvidenceGate(Settings(),judge).evaluate(ChatRequest(query=q),intent,plan,records,[],[]))
    assert judge.calls==1 and outcome.decision=='refuse'


def test_opus_search_requires_actual_cited_results():
    from tools.web_discovery import claude_terms
    model = 'claude-opus-5-5'
    link = 'https://example.org/abc'
    packet = {'model':model, 'stop_reason':'end_turn','content':[
        {'type':'text','text':'「徐家汇源」','citations':[{'url':link}]},
        {'type':'text','text':'「无关地点」','citations':[{'url':link+'2'}]}]}
    assert not claude_terms(packet,model)
    packet['content'].append({'type':'web_search_tool_result',
                              'content':[{'type':'web_search_result','url':link}]})
    assert not claude_terms(packet,'other')
    assert not claude_terms(dict(packet,stop_reason='max_tokens'),model)
    class Client:
        async def post(self,url,**kwargs):
            assert url.endswith('/messages') and kwargs['json']['model']==model
            assert kwargs['json']['tools'][0]['max_uses']==1
            return Obj(raise_for_status=lambda:None,json=lambda:packet)
    web=WebDiscovery(Settings(web_discovery=True,llm_api_key='fake'),Client())
    assert asyncio.run(web.search('徐汇'))=={'徐家汇源':'example.org'}


def test_opus_search_timeout_no_provider_fallback():
    import httpx
    calls=[]
    class Client:
        async def post(self,url,**kwargs):
            calls.append(url)
            raise httpx.ReadTimeout('timeout')
    web=WebDiscovery(Settings(web_discovery=True,llm_api_key='fake'),Client())
    assert not asyncio.run(web.search(''))
    assert len(calls)==1 and calls[0].endswith('/messages')


def test_explicit_day_without_inferred_hours():
    from intent_rag.grounding import quantity
    assert quantity('a day', r'天|日|days?')==1
    assert quantity('half a day', r'天|日|days?') is None
    assert quantity('a day', '小时') is None


def test_audit_cross_task_or_unknown_references_are_sanitized_not_refused():
    from agent.evidence_gate import EvidenceGate, EvidenceDecision
    from core.schemas import (Citation, Evidence, EvidenceBinding, ChatRequest, QueryPlan,
                              Constraints, RetrievalQuery)
    q1, q2 = '徐汇区游玩路线', '徐汇区美食推荐'
    plan = QueryPlan(constraints=Constraints(), retrieval_queries=[
        RetrievalQuery(query_zh=q1, categories=['guides']),
        RetrievalQuery(query_zh=q2, categories=['dining'])])
    records = [
        Evidence(id='S1', content='徐汇区游览路线', citations=[Citation(dataset_id='g', document='guide')],
                 bindings=[EvidenceBinding(task_id='task_1', category='guides', query_zh=q1, dataset_id='g')]),
        Evidence(id='S2', content='徐汇区餐厅地址', citations=[Citation(dataset_id='d', document='food')],
                 bindings=[EvidenceBinding(task_id='task_2', category='dining', query_zh=q2, dataset_id='d')]),
    ]
    class Judge:
        def __init__(self, decision):
            self.decision = decision
            self.calls = 0
        async def structured(self, role, messages, schema):
            self.calls += 1
            return self.decision
    intent = Obj(intent='multi_mix', output_language='zh', needs_clarification=False)
    request = ChatRequest(query='徐汇区玩两天，再推荐附近餐厅')
    # The auditor accidentally lists task_2's evidence (and a hallucinated ID) under task_1.
    judge = Judge(EvidenceDecision(decision='allow', supported_tasks={
        'task_1': ['S1', 'S2', 'S99'], 'task_2': ['S2']}))
    outcome = asyncio.run(EvidenceGate(Settings(), judge).evaluate(request, intent, plan, records, [], []))
    assert judge.calls == 1 and outcome.decision == 'proceed'
    assert outcome.support == {'task_1': {'S1'}, 'task_2': {'S2'}}
    assert outcome.debug['dropped_support_references']['task_1'] == ['S2', 'S99']
    assert [s.id for s in outcome.sources] == ['S1', 'S2']
    # If a task has no valid reference left, the audit result is mapped to
    # insufficient_evidence (deterministic refusal), not unsupported_information.
    judge = Judge(EvidenceDecision(decision='allow', supported_tasks={'task_1': ['S2'], 'task_2': ['S2']}))
    outcome = asyncio.run(EvidenceGate(Settings(), judge).evaluate(request, intent, plan, records, [], []))
    assert outcome.decision == 'proceed' and outcome.support == {'task_2': {'S2'}}
    assert 'task_1' in outcome.missing
    assert outcome.debug['missing_tasks'] == ['task_1']
    # Unknown rejected_evidence IDs are advisory noise, not a veto: drop them
    # deterministically and keep the auditor's approval for the valid evidence.
    judge = Judge(EvidenceDecision(decision='allow', supported_tasks={'task_1': ['S1'], 'task_2': ['S2']},
                                   rejected_evidence=['S99']))
    outcome = asyncio.run(EvidenceGate(Settings(), judge).evaluate(request, intent, plan, records, [], []))
    assert outcome.decision == 'proceed' and outcome.debug['dropped_rejected_evidence'] == ['S99']
    # A valid rejection still excludes that evidence from support.
    judge = Judge(EvidenceDecision(decision='allow', supported_tasks={'task_1': ['S1'], 'task_2': ['S2']},
                                   rejected_evidence=['S2']))
    outcome = asyncio.run(EvidenceGate(Settings(), judge).evaluate(request, intent, plan, records, [], []))
    assert outcome.decision == 'proceed' and outcome.support == {'task_1': {'S1'}}
    assert 'task_2' in outcome.missing


def test_diagnostics_classifies_refusals_before_interruption_branch():
    from core.diagnostics import classify
    scope = [{'stage': 'scope_rule', 'reason': 'out_of_scope'},
             {'stage': 'plan', 'structural_reason': 'out_of_scope', 'tasks': []}]
    assert classify(scope, 'refuse', status='refuse', reason_code='out_of_scope')['category'] == 'legitimate_refusal'
    audit = [{'stage': 'intent_parse', 'intent': 'doc_guide'},
             {'stage': 'plan', 'tasks': [{'type': 'itinerary'}], 'structural_reason': None},
             {'stage': 'routing', 'missing_datasets': []},
             {'stage': 'retrieval', 'source_count': 5},
             {'stage': 'audit', 'phase': 'llm', 'decision': 'deny', 'reason_code': 'insufficient_evidence'}]
    result = classify(audit, 'refuse', status='refuse', reason_code='insufficient_evidence')
    assert result['category'] == 'evidence_missing'


def test_declined_services_are_not_treated_as_out_of_scope():
    from agent.rag_intent_parser import filter_declined_scope
    # The parser sometimes lists a service the user explicitly declined; that is
    # a decision, not an out-of-scope demand, and must not refuse the whole turn.
    assert filter_declined_scope(['行程路线规划（用户明确表示不要）', '实时排队情况'],
                                 '想住外滩附近，不要排路线，给家酒店就好') == ['实时排队情况']
    assert filter_declined_scope(['住宿安排'],
                                 '南京路步行街 citywalk 怎么走？不用安排住宿') == []
    # A genuine external request is kept when nothing similar was declined.
    assert filter_declined_scope(['护照补办材料'], '上海博物馆几点开放') == ['护照补办材料']
    # English declinations are handled the same way.
    assert filter_declined_scope(['hotel booking'], "Plan a day in Pudong. I've already got a hotel.") == []


def test_landmark_fact_mislabeled_heritage_routes_to_attractions():
    from agent.travel_context import align_tasks
    obj = ParsedIntent(intent='multi_mix', confidence=.9, reason='fixture',
                       input_language='en', output_language='en',
                       tasks=[IntentTask(type='fact', query_zh='外滩的历史沿革与介绍',
                                         categories=['heritage'], request_evidence=['history'])])
    align_tasks(obj, "Tell me about the Bund's history")
    assert obj.tasks[0].categories == ['attractions']
    culture = ParsedIntent(intent='multi_mix', confidence=.9, reason='fixture',
                           input_language='en', output_language='en',
                           tasks=[IntentTask(type='culture', query_zh='外滩的历史介绍',
                                             categories=['heritage'], request_evidence=['history'])])
    align_tasks(culture, "Tell me about the Bund's history")
    assert culture.tasks[0].categories == ['attractions']
    # Genuine intangible-heritage facts keep the heritage route.
    she = ParsedIntent(intent='fact', confidence=.9, reason='fixture',
                       input_language='zh', output_language='zh',
                       tasks=[IntentTask(type='fact', query_zh='上海绒绣属于什么类别的非遗？',
                                         categories=['heritage'], request_evidence=['上海绒绣'])])
    align_tasks(she, '上海绒绣属于什么类别的非遗？')
    assert she.tasks[0].categories == ['heritage']


def test_topic_scope_across_recommendation_revision_and_reset():
    from agent.travel_context import scoped_history
    def turn(q):
        return [dict(role='user',content=q),dict(role='assistant',content='旧答案')]
    old=turn('上海博物馆怎么预约？')+turn('上海和平饭店的龙凤厅在哪一层？坐地铁从哪个站下车方便？')
    fresh='就半天，带爸妈，不想走太多，在人民广场附近看点有上海特色的东西，顺便吃个饭，咋安排？'
    change='刚才那个方案改一下，下雨了，尽量都在室内，预算还是每人100元以内。'
    reset='不用管之前的，给我推荐上海的一个景点和一个餐厅'
    assert not scoped_history(fresh,old)
    assert scoped_history(change,old+turn(fresh))==turn(fresh)
    full=old+turn(fresh)+turn(change)
    assert not scoped_history(reset,full)
    assert not scoped_history('Forget the previous plan. Pick a sight and a restaurant.',full)
    assert scoped_history('那附近有地铁吗？',full+turn(reset))==turn(reset)
    assert scoped_history('What about dinner there?',full)==turn(fresh)+turn(change)
