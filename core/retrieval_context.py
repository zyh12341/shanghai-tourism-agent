"""Stable runtime task identities; no changes to intent parsing or embedding data."""
from core.answer_schemas import TaskSpec
import re


def explicit_service_requests(query):
    """Conservative checks for explicit *additional* service requests, not an intent classifier.

    Avoid treating existing hotels, amenities, or a hotel used as a route landmark as
    a fresh hotel recommendation. General semantic completeness remains an LLM check.
    """
    found={}
    prefix=r'(?:再|另外|还要|同时|并|顺便|分别|单独)(?:单独|分别|帮我|给我|再)?(?:推荐|挑选|选择|挑|找|安排|预订)(?:一家|一间|几家|几个|两家|附近的|附近)?'
    objects={'hotels':r'(?:酒店|住宿|住处|旅馆|宾馆)(?!附近|周边|旁边|周围|的餐厅|的交通)',
             'dining':r'(?:晚饭餐厅|晚餐餐厅|餐厅|餐馆|餐饮)(?!的酒店)'}
    for category,obj in objects.items():
        for match in re.finditer(prefix+obj,query):
            before=re.split(r'[，,。；;]',query[max(0,match.start()-8):match.start()])[-1]
            if re.search(r'不用|不必|无需|不要|别|自己',before):continue
            found.setdefault(category,[]).append(match.group())
            if category=='hotels':
                tail=re.match(r'(?:和|以及|、|及)\s*(?:晚饭|晚餐)?(?:餐厅|餐馆)',query[match.end():])
                if tail:found.setdefault('dining',[]).append(tail.group())
    english=r'\b(?:and|then|also|separately|additionally)\s+(?:separately\s+)?(?:recommend|suggest|find|choose|book)\s+(?:(?:a|an|some|nearby|quiet|budget)\s+){0,3}'
    for category,obj in {'hotels':r'(?:hotels?|hostels?|accommodations?|somewhere to stay)\b',
                         'dining':r'(?:restaurants?|dinner places|places to eat)\b'}.items():
        for match in re.finditer(english+obj,query,re.I):
            if not re.search(r"don't|do not|no need",query[max(0,match.start()-12):match.start()],re.I):found.setdefault(category,[]).append(match.group())
    return found


def explicit_code_request(query):
    return bool(re.search(r'(?:^|[，,。；;]|再|另外|同时|并|\band\s+|\bthen\s+)(?:\s*帮我|\s*请|\s*please|\s*)?(?:写|编写|实现|write|implement).{0,15}(?:Python|代码|程序|算法|function|code)',query,re.I))


def task_specs(plan):
    if plan is None:return []
    result=[]
    for i,query in enumerate(plan.retrieval_queries,1):
        task=plan.tasks[i-1] if len(plan.tasks)==len(plan.retrieval_queries) else None
        result.append(TaskSpec(id=f'task_{i}',type=task.type if task else 'retrieval',query_zh=query.query_zh,
                               categories=query.categories,request_evidence=task.request_evidence if task else []))
    return result
