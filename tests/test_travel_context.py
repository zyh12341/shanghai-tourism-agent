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
    web=WebDiscovery(Settings(web_discovery=True,llm_api_key='fake'),client)
    async def run():
        assert not await web.search(FIRST)
        assert await web.search('徐汇') == await web.search('徐汇') == {'徐家汇源':'www.shanghai.gov.cn'}
    asyncio.run(run())
    assert len(client.calls)==1 and FIRST not in client.calls[0]['input']
