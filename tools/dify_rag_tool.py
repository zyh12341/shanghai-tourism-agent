from __future__ import annotations

import asyncio
import hashlib
import re
from urllib.parse import quote
import httpx
from .web_discovery import WebDiscovery, district, boost, local_records, local_hit
from .route_context import route_focus, matches_area
from core.llm_client import ServiceError
from core.schemas import Evidence, Citation, EvidenceBinding
from core.retrieval_context import task_specs
from datetime import datetime,timezone


def source_url(segment, document):
    metadata = document.get('doc_metadata') or {}
    if isinstance(metadata, dict):
        for key in ('source_url', 'url'):
            if isinstance(metadata.get(key), str) and metadata[key].startswith(('http://','https://')):
                return metadata[key]
    match = re.search(r'(?:来源|Source)\s*[:：]\s*(https?://[^\s<>]+)', str(segment.get('content') or ''), re.I)
    return match.group(1) if match else ''


def deduplicate(groups, limit=20):
    """Round-robin across subqueries; merge identical text while retaining all citations."""
    merged, order = {}, []
    for pos in range(max((len(g) for g in groups), default=0)):
        for group in groups:
            if pos >= len(group): continue
            item=group[pos]
            key=hashlib.sha256(' '.join(item.content.split()).encode()).hexdigest()
            if key not in merged:
                if len(order)>=limit: continue
                merged[key]=item.model_copy(deep=True); order.append(key)
            else:
                for citation in item.citations:
                    if citation not in merged[key].citations: merged[key].citations.append(citation)
                for binding in item.bindings:
                    if binding not in merged[key].bindings: merged[key].bindings.append(binding)
    result=[merged[k] for k in order]
    for n,item in enumerate(result,1): item.id='S'+str(n)
    return result


class DifyRetriever:
    def __init__(self, settings, transport=None):
        self.s=settings
        self.http=httpx.AsyncClient(timeout=settings.timeout,transport=transport,trust_env=False)
        self.web = WebDiscovery(settings,self.http)
        self.semaphore=None  # Bind to the serving event loop, not module import.

    async def close(self): await self.http.aclose()

    async def one(self, query, dataset, bindings=None):
        if self.semaphore is None: self.semaphore=asyncio.Semaphore(self.s.dify_concurrency)
        retrieval={'search_method':self.s.dify_search_method,'top_k':self.s.dify_top_k,
            'score_threshold_enabled':True,'score_threshold':self.s.dify_score,
            'reranking_enable':bool(self.s.dify_rerank_provider and self.s.dify_rerank_model)}
        if retrieval['reranking_enable']:
            retrieval['reranking_model']={'reranking_provider_name':self.s.dify_rerank_provider,'reranking_model_name':self.s.dify_rerank_model}
        async with self.semaphore:
            try:
                r=await self.http.post(self.s.dify_base_url.rstrip('/')+'/datasets/'+quote(dataset,safe='')+'/retrieve',
                    headers={'Authorization':'Bearer '+self.s.dify_api_key},json={'query':query,'retrieval_model':retrieval})
                if r.status_code>=400: raise ServiceError('dify_http_'+str(r.status_code))
                packet=r.json()
                records=packet['records']
                if not isinstance(records,list): raise ValueError('Invalid records')
                results=[]
                for item in records:
                    seg=item.get('segment') or {}; doc=seg.get('document') or item.get('document') or {}
                    content=seg.get('content')
                    if not isinstance(content,str) or not content.strip(): continue
                    score=item.get('score')
                    if isinstance(score,(int,float)) and score<self.s.dify_score: continue
                    metadata=doc.get('doc_metadata') if isinstance(doc.get('doc_metadata'),dict) else {}
                    safe_metadata={k:metadata[k] for k in ('city','entity','published_at','updated_at','observed_at','valid_until','source_url','url') if k in metadata}
                    safe_metadata['retrieved_at']=datetime.now(timezone.utc).isoformat()
                    results.append(Evidence(content=content,bindings=[EvidenceBinding(**b,score=score if isinstance(score,(int,float)) else None) for b in (bindings or [])],citations=[Citation(dataset_id=dataset,
                        document_id=str(seg.get('document_id') or doc.get('id') or ''),segment_id=str(seg.get('id') or ''),
                        document=str(doc.get('name') or seg.get('document_name') or '未命名文档'),url=source_url(seg,doc),
                        score=score if isinstance(score,(int,float)) else None,metadata=safe_metadata)]))
                return results
            except httpx.TimeoutException as exc: raise ServiceError('dify_timeout',504) from exc
            except httpx.HTTPError as exc: raise ServiceError('dify_connection_failed') from exc
            except (ValueError,KeyError,TypeError,AttributeError) as exc: raise ServiceError('dify_invalid_response') from exc

    async def retrieve(self, plan):
        if not self.s.dify_base_url or not self.s.dify_api_key:
            raise ServiceError('dify_not_configured',503)
        tasks=[]; warnings=[]; routes={}
        for spec in task_specs(plan):
            query=spec
            for category in query.categories:
                dataset=self.s.datasets.get(category)
                if not dataset:
                    warnings.append('missing_dataset:'+category); continue
                identity=(query.query_zh,dataset)
                routes.setdefault(identity,[]).append({'task_id':spec.id,'query_zh':query.query_zh,'category':category,'dataset_id':dataset})
        for identity,bindings in routes.items():tasks.append(self.one(*identity,bindings=bindings))
        if not tasks: raise ServiceError('dify_selected_datasets_missing',503)
        area = district(plan) if any(t.type in ('itinerary','attraction','dining') for t in plan.tasks) else ''
        discover = self.s.web_discovery and any(t.type in ('itinerary','attraction','dining') for t in plan.tasks)
        if discover:
            tasks.append(asyncio.wait_for(self.web.search(area),timeout=32))
        groups=await asyncio.gather(*tasks,return_exceptions=True)
        names = {}
        if discover:
            result = groups.pop()
            names = result if isinstance(result,dict) else {}
            if not names:
                warnings.append('web_discovery_unavailable')
        good=[]
        for g in groups:
            if isinstance(g,ServiceError): warnings.append(g.code)
            elif isinstance(g,BaseException): raise g
            else: good.append(g)
        if not good: raise ServiceError('dify_all_retrievals_failed')
        # Preserve original task bindings. A place match is a candidate, not proof of distance.
        if area:
            # Retrieve concrete attractions even when guide overviews only give a route count.
            extras = []
            for (_,dataset), original in routes.items():
                for b in original:
                    key = b['category']
                    if key not in ('attractions','guides','dining'):
                        continue
                    topic = {'guides':'经典景点路线 主要景点 每日行程',
                             'attractions':'著名景点 地标 景点介绍',
                             'dining':'特色美食 老字号 餐厅 地址'}[key]
                    extras.append(self.one('上海'+area+('新区' if area=='浦东' else '区')+topic,dataset,[b]))
                    if names and key in ('attractions','guides'):
                        extras.append(self.one(area+' '+' '.join(list(names)[:5]),dataset,[b]))
            for items in await asyncio.gather(*extras,return_exceptions=True):
                if isinstance(items,list):
                    good.append(items)
            good = [[s for s in g if local_hit(s,area)] for g in good]
            good.insert(0,local_records(area,routes))
        focus = route_focus(plan, good)
        dining = self.s.datasets.get('dining')
        bindings = [b for group in routes.values() for b in group if b['category']=='dining']
        if focus and dining and len(bindings)==1:
            local_groups = []
            nearby = await asyncio.gather(*(self.one(
                f'上海 {stop} 附近餐厅 美食 地址', dining, bindings) for stop in focus),
                return_exceptions=True)
            for name, group in zip(focus, nearby):
                if isinstance(group, ServiceError):
                    warnings.append('nearby_dining_unavailable')
                elif isinstance(group, BaseException):
                    raise group
                else:
                    hits = [s for s in group if '地址' in s.content and
                            re.search('餐厅|餐饮|菜系|人均', s.content)]
                    if hits:
                        linked = [s for s in hits if matches_area(s.content,name)]
                        if linked:
                            local_groups.append(linked[:2])
            if not area and len(local_groups) >= plan.constraints.duration_days:
                # Keep the original free-text results for constrained searches.
                if not (plan.constraints.budget or plan.constraints.preferences or plan.constraints.additional):
                    good = [g for g in good if not g or not g[0].bindings or
                            any(b.category != 'dining' for b in g[0].bindings)]
            good.extend([[s for s in g if not area or local_hit(s,area)] for g in local_groups])
        if names:
            for group in good:
                boost(group,names)
        from .literal_search import exact_groups
        good = list(exact_groups(routes)) + good
        sources=deduplicate(good)
        if sum(len(g) for g in good)>len(sources): warnings.append('retrieval_deduplicated_or_limited_to_20')
        return sources, sorted(set(warnings))
