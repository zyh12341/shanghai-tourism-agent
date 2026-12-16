"""Fictional material only; bindings reflect the runtime query, not a real Dify call."""
from scripts.final_answer_fixtures import case
from core.schemas import EvidenceBinding


def fixed_case(name):
    request,intent,plan,sources,history=case(name if name not in ('T18','T19') else 'T2')
    if name=='T18':
        request.query='帮我规划一条relaxed上海两日路线，别太赶。';intent.input_language='mixed'
    elif name=='T19':request.query='不想太赶，给我排个上海两天逛逛的路线呗。'
    for source in sources:
        for binding in source.bindings:
            index=int(binding.task_id.split('_')[1])-1
            binding.query_zh=plan.retrieval_queries[index].query_zh
    return request,intent,plan,sources,history


class FixedKnowledgeRetriever:
    """Keep source IDs/content; bind actual parsed tasks by fixture category/type.

    The classifier and local embedding remain real in live benchmarks.
    """
    async def retrieve(self,plan):
        from core.timing import current_metrics
        name=getattr(current_metrics.get(),'fixture_name','T1')
        _,_,_,sources,_=fixed_case(name)
        for source in sources:
            categories={binding.category for binding in source.bindings}
            source.bindings=[]
            for index,task in enumerate(plan.retrieval_queries,1):
                for category in categories & set(task.categories):
                    dataset=next(c.dataset_id for c in source.citations)
                    source.bindings.append(EvidenceBinding(task_id=f'task_{index}',query_zh=task.query_zh,category=category,dataset_id=dataset,score=.99))
        return sources,[]

    async def close(self):pass
