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



def test_one_repair_only_resumes_unseen_day(tmp_path):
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
        if len(calls)==2:
            assert json.loads(messages[-1]['content'])['resume_at_day']==2
        yield f'[task_1,task_2,task_3]第{len(calls)}天 · 行程\n逛景点\n吃：餐馆\n住：酒店天津路224号[S1][S2][S3]\n\n'
        if len(calls)==1:
            yield '[task_1]第2天 · 漏写吃住[S1]'
    service = StreamingAnswerService(Settings(answer_audit_path=str(tmp_path/'audit')),Obj(stream=stream))
    service.guard.evaluate = evaluate
    service.audit = lambda *a: None
    async def run():
        return [event async for event in service.answer_events(ChatRequest(query='每天吃住游'),
                Obj(output_language='zh'),plan,sources,[],[])]
    events = asyncio.run(run())
    assert [kind for kind,_ in events]==['status','paragraph','paragraph','complete']
    assert calls==[2,3]
