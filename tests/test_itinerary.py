from types import SimpleNamespace as Obj

from fastapi.testclient import TestClient
from core.config import Settings
from main import create_app
from agent.daily_plan import daily_error
from tools.route_context import areas, area_links


def test_reader_prose_preserves_developer_api():
    with TestClient(create_app(Settings(mode='demo'))) as client:
        for q in ['杨浦两日游', 'Pudong walk']:
            response = client.post('/api/chat/stream?reader=true', json={'query':q}).text
            assert 'event: final' in response and 'event: sources' not in response
            assert '[S1]' not in response and 'citations' not in response
            assert client.post('/api/chat',json={'query':q}).json()['data']['sources']


def test_multi_guide_links_and_day_validation():
    def source(n, category, content):
        return Obj(id=f'S{n}', content=content, bindings=[Obj(category=category)])

    sources = [source(1,'guides','上海外滩\n来源：https://example.org'),
               source(2,'guides','上海豫园商城→迪士尼'),
               source(3,'dining','豫园店 福佑路242号'),
               source(4,'hotels','示例酒店 天津路224号')]
    assert area_links(sources)==[dict(area='豫园',guide_ids=['S2'],meal_ids=['S3'])]
    assert areas('北外滩') == ['北外滩']
    groups = {'guides':{'a'}, 'dining':{'b'}, 'hotels':{'c'}}
    outcome = Obj(sources=sources, support={'a':{'S2'},'b':{'S3'},'c':{'S4'}})
    def check(text):
        return daily_error(text,1,groups,{'a','b','c'},{'S2','S3','S4'},outcome,'zh')
    day = '第1天 · 豫园\n上午逛豫园商城\n吃：豫园店 福佑路242号\n住：示例酒店 天津路224号'
    assert not check(day)
    assert check(day.replace('第1天','第2天')) == 'wrong_day_sequence'
    assert check(day.replace('豫园','迪士尼')) == 'unmatched_daily_meal'
    assert check(day.replace('天津路','北京路')) == 'unsupported_street_number'
    assert check(day.split('住：')[0]) == 'missing_daily_detail'



def test_one_continuation_only_resumes_unseen_tasks(tmp_path):
    import asyncio
    import json
    from agent.streaming_answer import StreamingAnswerService
    from core.schemas import QueryPlan, Constraints, RetrievalQuery, ChatRequest, Evidence, Citation

    plan = QueryPlan(constraints=Constraints(duration_days=2), retrieval_queries=[
        RetrievalQuery(query_zh='上海', categories=[key]) for key in ('guides','hotels','dining')])
    sources = [Evidence(id=f'S{i}',content=content,citations=[Citation(dataset_id='fixture',document='fixture')])
               for i,content in enumerate(['景点','地址：天津路224号','餐馆'],1)]
    outcome = Obj(decision='proceed', debug={}, sources=sources,
                  support={f'task_{i}':{f'S{i}'} for i in range(1,4)})
    async def evaluate(*args):
        return outcome
    calls = []
    async def stream(messages):
        calls.append(len(messages))
        if len(calls)==1:
            yield '[task_1]逛景点[S1]\n\n'
        else:
            payload = json.loads(messages[-1]['content'])
            assert set(payload['remaining']) == {'task_2','task_3'}
            assert 'resume_at_day' not in payload
            yield '[task_2,task_3]吃：餐馆，住：酒店天津路224号[S2][S3]\n\n'
    service = StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')),Obj(stream=stream))
    service.guard.evaluate = evaluate
    service.audit = lambda *a: None
    async def run():
        return [event async for event in service.answer_events(ChatRequest(query='每天吃住游'),
                Obj(output_language='zh'),plan,sources,[],[])]
    events = asyncio.run(run())
    assert [kind for kind,_ in events]==['status','paragraph','paragraph','complete']
    assert calls==[2,3]


def test_paragraph_constraint_uses_all_approved_evidence(tmp_path):
    from agent.streaming_answer import StreamingAnswerService, UnsafeParagraph
    from core.schemas import QueryPlan, Constraints, RetrievalQuery, Evidence, Citation

    plan = QueryPlan(constraints=Constraints(), retrieval_queries=[
        RetrievalQuery(query_zh='武康路', categories=['guides'])])
    sources = [Evidence(id='S1', content='武康路CityWalk共16站，慢游线路',
                        citations=[Citation(dataset_id='guides', document='guide')]),
               Evidence(id='S2', content='武康路适合半日漫步',
                        citations=[Citation(dataset_id='guides', document='guide')])]
    outcome = Obj(decision='proceed', debug={}, sources=sources,
                  support={'task_1': {'S1', 'S2'}})
    service = StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')), Obj(stream=None))
    intent = Obj(output_language='zh')
    # S1 is cited in another paragraph, but it is approved evidence for the task.
    text, tasks, ids = service.check_paragraph('这条线路共16站，适合慢慢走[S2]。', intent, plan, outcome, '武康路怎么玩')
    assert text and tasks == {'task_1'} and ids == {'S2'}
    # Literal numeric containment is a soft diagnostic now: reformatting or a
    # mismatched number must not interrupt an otherwise sourced paragraph.
    text, tasks, ids = service.check_paragraph('这条线路共99站，适合慢慢走[S2]。', intent, plan, outcome, '武康路怎么玩')
    assert text and tasks == {'task_1'} and ids == {'S2'}
    # Source verification remains mandatory.
    try:
        service.check_paragraph('这条线路共16站，适合慢慢走[S9]。', intent, plan, outcome, '武康路怎么玩')
        raise AssertionError('unapproved citation was accepted')
    except UnsafeParagraph as error:
        assert str(error) == 'unapproved_citation'


def test_one_supplement_and_single_retrieval_update(tmp_path):
    import asyncio
    from types import SimpleNamespace as NS
    from agent.streaming_answer import StreamingAnswerService
    from core.schemas import QueryPlan, Constraints, RetrievalQuery, ChatRequest, Evidence, Citation

    plan = QueryPlan(constraints=Constraints(), retrieval_queries=[
        RetrievalQuery(query_zh='武康路', categories=['guides'])])
    first = [Evidence(id='S1', content='无关内容',
                      citations=[Citation(dataset_id='guides', document='guide')])]
    merged = first + [Evidence(id='S2', content='武康路适合半日漫步，沿途有多处历史建筑',
                               citations=[Citation(dataset_id='guides', document='guide2')])]
    denied = NS(decision='deny', reason_code='insufficient_evidence', debug={
        'missing_tasks': ['task_1'], 'missing_information': {'task_1': '缺少武康路细节'}, 'excluded_sources': {}})
    allowed = NS(decision='proceed', reason_code=None, debug={}, sources=merged,
                 support={'task_1': {'S2'}})
    async def evaluate(request, intent, plan, sources, history, warnings, parsed_intent, origin):
        evaluate.calls += 1
        return denied if evaluate.calls == 1 else allowed
    evaluate.calls = 0
    supplement_calls = []
    class Retriever:
        async def supplement(self, plan, sources, task_ids=None, hints=None, warnings=None):
            supplement_calls.append((task_ids, hints))
            return merged, 1, list(warnings or []) + ['supplement_used']
    async def stream(messages):
        yield '武康路适合慢慢走【S2】。'
    service = StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')), Obj(stream=stream))
    service.guard.evaluate = evaluate
    service.audit = lambda *a: None
    async def run():
        return [event async for event in service.answer_events(
            ChatRequest(query='武康路怎么玩'), Obj(output_language='zh'), plan, first, [], [], retriever=Retriever())]
    events = asyncio.run(run())
    assert [kind for kind, _ in events] == ['retrieval_update', 'status', 'paragraph', 'complete']
    assert evaluate.calls == 2 and supplement_calls == [(['task_1'], {'task_1': '缺少武康路细节'})]
    result, used, debug = events[-1][1]
    assert result.status == 'answer' and result.answer == '武康路适合慢慢走。[S2]'
    assert [s.id for s in used] == ['S2'] and debug['supplement']['added'] == 1


def test_short_uncited_closing_is_dropped_but_substantive_uncited_interrupts(tmp_path):
    import asyncio
    from agent.streaming_answer import StreamingAnswerService
    from core.schemas import QueryPlan, Constraints, RetrievalQuery, ChatRequest, Evidence, Citation

    plan = QueryPlan(constraints=Constraints(), retrieval_queries=[
        RetrievalQuery(query_zh='上海', categories=['guides'])])
    sources = [Evidence(id='S1', content='上海适合亲子游', citations=[Citation(dataset_id='guides', document='guide')])]
    outcome = Obj(decision='proceed', debug={}, sources=sources, support={'task_1': {'S1'}})
    async def evaluate(*args):
        return outcome

    async def short_stream(messages):
        yield '上海适合带孩子慢慢游玩[S1]。\n\n祝你们玩得开心。'
    service = StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')), Obj(stream=short_stream))
    service.guard.evaluate = evaluate
    service.audit = lambda *a: None
    async def short_run():
        return [event async for event in service.answer_events(ChatRequest(query='上海亲子游'),
                Obj(output_language='zh'), plan, sources, [], [])]
    events = asyncio.run(short_run())
    assert [kind for kind, _ in events] == ['status', 'paragraph', 'complete']
    answer = [data for kind, data in events if kind == 'complete'][0][0].answer
    assert '[S1]' in answer and '祝你们玩得开心' not in answer

    # A long uncited final tail is dropped deterministically once every approved
    # task is covered; the unverified tail is never emitted and the answer stays
    # complete instead of becoming "回答未完成".
    async def long_tail_stream(messages):
        yield '上海适合带孩子慢慢游玩[S1]。\n\n' + '这条路线非常精彩，适合全家一起出行，' * 8
    service2 = StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')), Obj(stream=long_tail_stream))
    service2.guard.evaluate = evaluate
    service2.audit = lambda *a: None
    async def long_tail_run():
        return [event async for event in service2.answer_events(ChatRequest(query='上海亲子游'),
                Obj(output_language='zh'), plan, sources, [], [])]
    events2 = asyncio.run(long_tail_run())
    assert [kind for kind, _ in events2] == ['status', 'paragraph', 'complete']
    answer2 = [data for kind, data in events2 if kind == 'complete'][0][0].answer
    assert '这条路线非常精彩' not in answer2

    # If the uncited paragraph is where a missing task should have been answered,
    # the tail is substantive and the stream must still be interrupted.
    plan3 = QueryPlan(constraints=Constraints(), retrieval_queries=[
        RetrievalQuery(query_zh='上海', categories=['guides']),
        RetrievalQuery(query_zh='餐厅', categories=['dining'])])
    sources3 = [Evidence(id='S1', content='上海适合亲子游', citations=[Citation(dataset_id='guides', document='guide')]),
                Evidence(id='S2', content='餐厅推荐', citations=[Citation(dataset_id='dining', document='dining')])]
    outcome3 = Obj(decision='proceed', debug={}, sources=sources3,
                   support={'task_1': {'S1'}, 'task_2': {'S2'}})
    async def evaluate3(*args):
        return outcome3
    async def incomplete_stream(messages):
        yield '上海适合带孩子慢慢游玩[S1]。\n\n' + '餐厅这一段没有引用，但仍然是实质内容，' * 8
    service3 = StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')), Obj(stream=incomplete_stream))
    service3.guard.evaluate = evaluate3
    service3.audit = lambda *a: None
    async def incomplete_run():
        return [event async for event in service3.answer_events(ChatRequest(query='上海亲子游和餐厅'),
                Obj(output_language='zh'), plan3, sources3, [], [])]
    events3 = asyncio.run(incomplete_run())
    assert events3[-1][0] == 'interrupted'
    assert events3[-1][1]['reason_code'] == 'missing_citation'


def test_superlatives_and_free_time_are_warnings_not_interruptions(tmp_path):
    from agent.streaming_answer import StreamingAnswerService, UnsafeParagraph
    from core.schemas import QueryPlan, Constraints, RetrievalQuery, Evidence, Citation

    plan = QueryPlan(constraints=Constraints(), retrieval_queries=[
        RetrievalQuery(query_zh='浦东建筑一日游', categories=['guides'])])
    sources = [Evidence(id='S1', content='浦东建筑游览线路与滨江漫步建议',
                        citations=[Citation(dataset_id='guides', document='guide')])]
    outcome = Obj(decision='proceed', debug={}, sources=sources, support={'task_1': {'S1'}})
    service = StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')), Obj(stream=None))
    intent = Obj(output_language='en')
    text, tasks, ids = service.check_paragraph(
        'This is the best stretch for architecture lovers, with free time to walk the riverside[S1].',
        intent, plan, outcome, 'Plan a day in Pudong for architecture lovers')
    assert text and tasks == {'task_1'} and ids == {'S1'}
    # Factual free-admission claims still require evidence.
    try:
        service.check_paragraph('The museum offers free admission every Tuesday[S1].',
                                intent, plan, outcome, 'Plan a day in Pudong')
        raise AssertionError('unsupported free-admission claim was accepted')
    except UnsafeParagraph as error:
        assert str(error) == 'unsupported_high_risk_claim'
    try:
        service.check_paragraph('这座展馆免费开放[S1]。', Obj(output_language='zh'), plan, outcome, '浦东建筑一日游')
        raise AssertionError('unsupported Chinese free-admission claim was accepted')
    except UnsafeParagraph as error:
        assert str(error) == 'unsupported_high_risk_claim'


def test_bare_numeric_citation_is_repaired_only_when_approved(tmp_path):
    from agent.streaming_answer import StreamingAnswerService
    from core.schemas import QueryPlan, Constraints, RetrievalQuery, Evidence, Citation

    plan = QueryPlan(constraints=Constraints(), retrieval_queries=[
        RetrievalQuery(query_zh='豫园美食', categories=['dining'])])
    sources = [Evidence(id='S13', content='绿波廊 豫园路115号 人均162元',
                        citations=[Citation(dataset_id='dining', document='dining')])]
    outcome = Obj(decision='proceed', debug={}, sources=sources, support={'task_1': {'S13'}})
    service = StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')), Obj(stream=None))
    text, tasks, ids = service.check_paragraph('绿波廊在豫园路115号，人均162元[13]。',
                                              Obj(output_language='zh'), plan, outcome, '豫园附近本帮菜')
    assert '[S13]' in text and '[13]' not in text
    assert tasks == {'task_1'} and ids == {'S13'}
    # Unrelated bracketed numbers are not rewritten into citations.
    assert StreamingAnswerService.normalize_paragraph('见[9]', {'S13'}) == '见[9]'
