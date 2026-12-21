"""Resolve short travel refinements only from previous user text."""
import re

from intent_rag.grounding import NUMBERS
from intent_rag.schemas import IntentTask

N = r'(?:\d{1,2}|[一二两三四五六七八九十]|one|two|three|four|five|six|seven|eight|nine|ten)'
RANGE = re.compile(rf'(?<!\d)({N})\s*(?:天|days?)?\s*(?:[-~–—～至到或]|or|to)\s*({N})[\s-]*(?:天|日游|days?\b)',re.I)
FOOD = re.compile(r'附近.{0,8}好吃的|好吃的|美食|餐饮|餐厅|restaurants?|food|where to eat',re.I)
DISTRICT = re.compile(r'(?:徐汇|黄浦|浦东新|静安|长宁|普陀|虹口|杨浦|闵行|宝山|嘉定|金山|松江|青浦|奉贤|崇明)区|Xuhui\b',re.I)


_RESET = re.compile(
    r'(?:不用管|别再管|不管|忽略|忘掉|忘记|别管|不考虑|抛开|不参考|不要参考|不用考虑)\s*(?:我说的|我们)?(?:刚才|之前|前面|先前|上面|上次|上一轮)'
    r'|换个话题|重新开始|从头来|(?:之前|前面|刚才).*?(?:不用管|不算了|都忘掉)|另一个问题|新问题|start (?:over|fresh)|new (?:topic|question)|'
    r'(?:ignore|forget|disregard) (?:the |our |all )?(?:previous|earlier|above|last|everything)', re.I)
_FOLLOW = re.compile(
    r'刚才|之前|上面|前面|上一个|原来那|那个|那里|那边|这家|那家|这里|这条|这套|上次|还是|照旧|改成|改一下|换成|再加|接着|继续|同样|'
    r'^(?:那|再|附近|周边|改为|如果|换个|还有|顺便|就按)|'
    r'\b(?:there|that|those|same|previous|instead|change it|what about|how about|keep|also|add)\b', re.I)
_ANCHOR = re.compile(
    r'上海|[\u4e00-\u9fff]{2,}(?:区|路|街|广场|公园|博物馆|古镇|地铁站|饭店|酒店|大厦|码头)|外滩|豫园|陆家嘴|东方明珠|迪士尼|'
    r'\b(?:shanghai|the bund|yuyuan|xuhui|pudong|lujiazui|people.s square)\b', re.I)
_REQUEST = re.compile(
    r'推荐|安排|规划|攻略|路线|怎么玩|怎么逛|想去|想在|游玩|在哪|哪一层|第几层|哪层|怎么坐|哪个站|多少钱|几点|怎么走|怎么去|'
    r'\b(?:plan|recommend|suggest|where|when|how|visit|itinerary)\b', re.I)


def starts_topic(query):
    q = query.strip()
    if _RESET.search(q):
        return True
    if _FOLLOW.search(q):
        return False
    return bool(_ANCHOR.search(q) and _REQUEST.search(q))


def scoped_history(query, history):
    """Share one topic boundary across intent, retrieval, audit and writing."""
    if starts_topic(query):
        return []
    for idx in range(len(history)-1, -1, -1):
        msg = history[idx]
        if msg['role'] == 'user' and starts_topic(msg['content']):
            return history[idx:]
    return history


def day_range(query):
    m = RANGE.search(query)
    if not m:
        return None
    lo, hi = [int(n) if n.isdigit() else NUMBERS[n.lower()] for n in m.groups()]
    if 1 <= lo < hi <= 30:
        return lo, hi, m.group()


def refinement(query, history):
    if len(query)>90 or not re.search(r'天左右|天吧|打卡|出名|著名|改成|换成|那就|^\s*\d+\s*天|days?\b|famous|iconic',query,re.I):
        return ''
    if re.search(r'换个话题|重新规划|只要|只看|不用|不要|不吃|不考虑|不需要|取消|instead|only|without|forget|no food',query,re.I):
        return ''
    previous = next((m['content'] for m in reversed(history) if m['role']=='user'), '')
    if not re.search(r'游|玩|景点|景区|行程|trip|visit|sights?',previous,re.I):
        return ''
    if DISTRICT.search(query) or re.search(r'去.{1,8}(?:市|区|玩)|北京|广州|杭州|苏州|南京市',query):
        return ''
    return previous


def reconcile(result, query, previous):
    if result.intent=='invalid' or result.out_of_scope_requests:
        return
    span = day_range(query)
    if span and result.tasks:
        lo, hi, phrase = span
        # The upper bound is the planning horizon, not a fixed commitment.
        result.constraints.duration_days = hi
        result.constraint_evidence['duration_days'] = phrase
        result.constraints.additional['day_range'] = phrase
        result.constraint_evidence.setdefault('additional',phrase)
    if not previous or not any(t.type in ('itinerary','attraction') for t in result.tasks):
        return
    food = FOOD.search(previous)
    district = DISTRICT.search(previous)
    if not district or not food or re.search(r'不吃|不要|不用|无需|不考虑|without|no food',previous,re.I):
        return
    place = district.group()
    label = '徐汇区' if place.lower()=='xuhui' else place
    if any(DISTRICT.search(t.query_zh) and label not in t.query_zh for t in result.tasks):
        return
    if not any(label in t.query_zh for t in result.tasks):
        return
    if not any('dining' in t.categories for t in result.tasks) and len(result.tasks)<6:
        result.tasks.append(IntentTask(type='dining',query_zh=label+'景点周边特色餐厅' if '附近' in previous else label+'特色餐厅',
                                       categories=['dining'],request_evidence=[food.group()]))
        result.intent='multi_mix'



def align_tasks(result, query, history=()):
    """Keep independently requested services and reconcile the label after scope filtering."""
    if result.intent == 'invalid' or not result.tasks:
        return
    # Recover a missing point of reference only when both the user and query
    # contain it verbatim. Never manufacture an entity from a retrieved example.
    if not result.entities:
        match = re.match(r'^(?:我想在|请问|我在|想在|在|去)?([\u4e00-\u9fffA-Za-z0-9·]{2,16}?)(?:附近|周边|一带)',query.strip())
        if match:
            anchor = match[1]
            if anchor not in ('这里','那边','那里','这边','酒店','景点','景区','住处','这家','那家') and any(
                    anchor in task.query_zh for task in result.tasks):
                result.entities = [anchor]
                result.entity_evidence[anchor] = anchor
    quote = result.constraint_evidence.get('start_location','')
    if (result.constraints.start_location and re.search(r'附近|周边|一带|near\b|around\b',query,re.I)
            and not re.search(r'出发|起点|我在|从|start|from|i.m at',query+' '+quote,re.I)):
        result.constraints.start_location = None
        result.constraint_evidence.pop('start_location',None)
    for task in result.tasks:
        if task.type=='dining' and re.search(r'顺便吃|吃个饭|吃顿饭|随便吃',query):
            context = query + ' '.join(m['content'] for m in history if m['role']=='user')
            if not re.search(r'本帮|上海菜|特色菜|当地菜|当地美食|地道|本地菜|上海美食|shanghainese',context,re.I):
                task.query_zh=re.sub(r'(?:上海)?本帮菜|上海菜餐厅','餐厅',task.query_zh).replace('餐厅餐厅','餐厅')
        if task.type in ('itinerary','attraction') and re.search(
                r'怎么逛|怎么玩|附近|周边|走走|漫步|散步|路线|行程|city\s*walk|explore|around|walk',query,re.I):
            task.categories = list(dict.fromkeys(['guides','attractions'] + task.categories))[:5]
        # The heritage dataset holds intangible-heritage items (非遗名录/技艺),
        # not landmark history.  A landmark fact query mislabeled heritage-only
        # would never reach the attractions KB, so route it back unless the
        # task text actually refers to intangible heritage.
        if task.type in ('fact', 'culture') and task.categories == ['heritage'] and not re.search(
                r'非遗|非物质|技艺|项目|名录|传承|手作|工序|民俗|节庆|曲艺|戏曲|杂技|传说|习俗',
                task.query_zh):
            task.categories = ['attractions']
    types = {t.type for t in result.tasks}
    services = types.intersection({'hotel','dining'})
    if services and (len(services)>1 or types.intersection({'itinerary','attraction','fact','culture'})):
        if result.intent!='multi_mix':
            result.reason = '已提取多项独立服务需求，按实际交付分类。'
            result.intent='multi_mix'
    elif (len(result.tasks)==1 and types=={'fact'} and result.intent=='multi_mix'
          and not re.search(r'推荐|安排|规划|帮我找|recommend|suggest|plan\b',query,re.I)):
        result.intent='fact'
        result.reason='同一事实查询可包含多个属性，不拆成独立推荐服务。'
    elif len(result.tasks)==1 and result.intent=='multi_mix' and result.out_of_scope_requests:
        t=result.tasks[0]
        result.intent = 'fact' if t.type in ('fact','culture','transport') else 'doc_guide'
        result.reason = '仅按范围内剩余的一项请求分类。'
