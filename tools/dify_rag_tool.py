from __future__ import annotations

import asyncio
import hashlib
import re
from urllib.parse import quote
from datetime import datetime, timezone

import httpx

from .web_discovery import WebDiscovery, district, local_records, local_hit
from .route_context import matches_area
from core.llm_client import ServiceError
from core.schemas import Evidence, Citation, EvidenceBinding
from core.retrieval_context import task_specs
from core.diagnostics import trace


def source_url(segment, document):
    metadata = document.get('doc_metadata') or {}
    if isinstance(metadata, dict):
        for key in ('source_url', 'url'):
            if isinstance(metadata.get(key), str) and metadata[key].startswith(('http://', 'https://')):
                return metadata[key]
    match = re.search(r'(?:来源|Source)\s*[:：]\s*(https?://[^\s<>]+)', str(segment.get('content') or ''), re.I)
    return match.group(1) if match else ''


def deduplicate(groups, limit=20, reserve_tasks=()):
    """Round-robin across subqueries; merge identical text while retaining all citations.

    When ``reserve_tasks`` is given, a small per-task quota is filled first so one
    verbose knowledge base (e.g. guides) cannot crowd hotels/dining out of the cap.
    """
    merged, order = {}, []
    for pos in range(max((len(g) for g in groups), default=0)):
        for group in groups:
            if pos >= len(group):
                continue
            item = group[pos]
            key = hashlib.sha256(' '.join(item.content.split()).encode()).hexdigest()
            if key not in merged:
                merged[key] = item.model_copy(deep=True)
                order.append(key)
            else:
                for citation in item.citations:
                    if citation not in merged[key].citations:
                        merged[key].citations.append(citation)
                for binding in item.bindings:
                    if binding not in merged[key].bindings:
                        merged[key].bindings.append(binding)
    tasks = list(dict.fromkeys(reserve_tasks or [
        b.task_id for key in order for b in merged[key].bindings]))
    if not tasks or len(order) <= limit:
        chosen = order[:limit]
    else:
        quota = max(2, min(4, limit // (2 * len(tasks))))
        selected, counts = set(), {task: 0 for task in tasks}
        for key in order:
            if len(selected) >= limit:
                break
            bound = {b.task_id for b in merged[key].bindings}
            if any(counts.get(task, 0) < quota for task in bound & set(tasks)):
                selected.add(key)
                for task in bound:
                    if task in counts:
                        counts[task] += 1
        for key in order:
            if len(selected) >= limit:
                break
            selected.add(key)
        chosen = [key for key in order if key in selected]
    result = [merged[key] for key in chosen]
    for n, item in enumerate(result, 1):
        item.id = 'S' + str(n)
    return result


CATEGORY_HINTS = {
    'guides': '游览路线 景点 行程 攻略',
    'attractions': '景点 地址 开放时间 介绍',
    'dining': '餐厅 特色 美食 地址',
    'hotels': '酒店 住宿 地址 设施',
    'transport': '地铁 公交 线路 站点',
    'heritage': '非物质文化遗产 项目 场馆',
}


class DifyRetriever:
    def __init__(self, settings, transport=None, catalog=None):
        self.s = settings
        self.http = httpx.AsyncClient(timeout=settings.timeout, transport=transport, trust_env=False)
        self.web = WebDiscovery(settings, self.http)
        self.semaphore = None  # Bind to the serving event loop, not module import.
        self._catalog = catalog
        self._catalog_checked = catalog is not None

    async def close(self):
        await self.http.aclose()

    def catalog(self):
        """Local read-only index/detail snapshot; never calls Dify at request time."""
        if not getattr(self.s, 'dify_catalog_expand', True):
            return None
        if not self._catalog_checked:
            self._catalog_checked = True
            try:
                from .dify_catalog import DifyCatalog
                self._catalog = DifyCatalog.load(getattr(self.s, 'dify_catalog_path', None),
                                                 getattr(self.s, 'dify_catalog_ttl_days', 14))
            except Exception:  # Cache is an optimization; pure Dify retrieval still works.
                self._catalog = None
        return self._catalog

    async def one(self, query, dataset, bindings=None, top_k=None, score=None):
        if self.semaphore is None:
            self.semaphore = asyncio.Semaphore(self.s.dify_concurrency)
        top_k = min(20, max(1, int(top_k or self.s.dify_top_k)))
        threshold = max(0.0, min(1.0, self.s.dify_score if score is None else float(score)))
        retrieval = {'search_method': self.s.dify_search_method, 'top_k': top_k,
            'score_threshold_enabled': True, 'score_threshold': threshold,
            'reranking_enable': bool(self.s.dify_rerank_provider and self.s.dify_rerank_model)}
        if retrieval['reranking_enable']:
            retrieval['reranking_model'] = {'reranking_provider_name': self.s.dify_rerank_provider,
                                            'reranking_model_name': self.s.dify_rerank_model}
        async with self.semaphore:
            try:
                r = await self.http.post(self.s.dify_base_url.rstrip('/') + '/datasets/' + quote(dataset, safe='') + '/retrieve',
                    headers={'Authorization': 'Bearer ' + self.s.dify_api_key},
                    json={'query': query, 'retrieval_model': retrieval},
                    timeout=getattr(self.s, 'dify_timeout', 20))
                if r.status_code >= 400:
                    trace('dify_call', query=query[:80], dataset=dataset, top_k=top_k, error='dify_http_' + str(r.status_code))
                    raise ServiceError('dify_http_' + str(r.status_code))
                packet = r.json()
                records = packet['records']
                if not isinstance(records, list):
                    raise ValueError('Invalid records')
                results = []
                for item in records:
                    seg = item.get('segment') or {}
                    doc = seg.get('document') or item.get('document') or {}
                    content = seg.get('content')
                    if not isinstance(content, str) or not content.strip():
                        continue
                    score_value = item.get('score')
                    if isinstance(score_value, (int, float)) and score_value < threshold:
                        continue
                    metadata = doc.get('doc_metadata') if isinstance(doc.get('doc_metadata'), dict) else {}
                    safe_metadata = {k: metadata[k] for k in ('city', 'entity', 'published_at', 'updated_at',
                                    'observed_at', 'valid_until', 'source_url', 'url') if k in metadata}
                    safe_metadata['retrieved_at'] = datetime.now(timezone.utc).isoformat()
                    results.append(Evidence(content=content,
                        bindings=[EvidenceBinding(**b, score=score_value if isinstance(score_value, (int, float)) else None) for b in (bindings or [])],
                        citations=[Citation(dataset_id=dataset,
                            document_id=str(seg.get('document_id') or doc.get('id') or ''),
                            segment_id=str(seg.get('id') or ''),
                            document=str(doc.get('name') or seg.get('document_name') or '未命名文档'),
                            url=source_url(seg, doc),
                            score=score_value if isinstance(score_value, (int, float)) else None,
                            metadata=safe_metadata)]))
                trace('dify_call', query=query[:80], dataset=dataset, top_k=top_k, threshold=threshold, records=len(results))
                return results
            except httpx.TimeoutException as exc:
                trace('dify_call', query=query[:80], dataset=dataset, top_k=top_k, error='dify_timeout')
                raise ServiceError('dify_timeout', 504) from exc
            except httpx.HTTPError as exc:
                trace('dify_call', query=query[:80], dataset=dataset, top_k=top_k, error='dify_connection_failed')
                raise ServiceError('dify_connection_failed') from exc
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise ServiceError('dify_invalid_response') from exc

    @staticmethod
    def _dify_entities(items):
        from .dify_catalog import block_entity
        entities = {}
        for item in items or []:
            entity_id = block_entity(item.content)
            if entity_id and entity_id not in entities:
                entities[entity_id] = len(entities)
        return entities

    @staticmethod
    def _row_evidence(row, binding, retrieved_at, hints=None):
        metadata = {'entity_id': row.get('entity_id', ''), 'layer': row.get('layer', ''),
                    'catalog': True, 'retrieved_at': retrieved_at}
        if hints:
            metadata['discovery_hints'] = hints
        return Evidence(content=row['text'],
            bindings=[EvidenceBinding(task_id=binding['task_id'], query_zh=binding['query_zh'],
                                      category=binding['category'], dataset_id=row['dataset_id'],
                                      score=row.get('score'))],
            citations=[Citation(dataset_id=row['dataset_id'], document_id=row.get('document_id', ''),
                                segment_id='', document=row.get('document') or '未命名文档',
                                url=row.get('url', ''), score=row.get('score'), metadata=metadata)])

    def _area_allows(self, item, area):
        return local_hit(item, area)

    async def retrieve(self, plan):
        if not self.s.dify_base_url or not self.s.dify_api_key:
            raise ServiceError('dify_not_configured', 503)
        specs = task_specs(plan)
        routes, warnings = {}, []
        for spec in specs:
            for category in spec.categories:
                dataset = self.s.datasets.get(category)
                if not dataset:
                    warnings.append('missing_dataset:' + category)
                    continue
                identity = (spec.query_zh, dataset)
                routes.setdefault(identity, []).append({'task_id': spec.id, 'query_zh': spec.query_zh,
                                                        'category': category, 'dataset_id': dataset})
        if not routes:
            raise ServiceError('dify_selected_datasets_missing', 503)
        trace('routing',
              routes=[{'query_zh': query, 'dataset': dataset,
                       'tasks': [{'task_id': b['task_id'], 'category': b['category']} for b in binds]}
                      for (query, dataset), binds in routes.items()],
              missing_datasets=[w for w in warnings if w.startswith('missing_dataset')])
        groups = await asyncio.gather(*(self.one(query, dataset, bindings=binds)
                                        for (query, dataset), binds in routes.items()), return_exceptions=True)
        good, route_results = [], {}
        for ((query, dataset), binds), group in zip(routes.items(), groups):
            if isinstance(group, ServiceError):
                warnings.append(group.code)
                route_results[(query, dataset)] = None
            elif isinstance(group, BaseException):
                raise group
            else:
                good.append(group)
                route_results[(query, dataset)] = group
        # Local exact matches (POI/transit) are cheap and do not hit the network.
        from .literal_search import exact_groups
        good = list(exact_groups(routes)) + good
        # Link index-layer hits to their detail blocks using the read-only local catalog.
        catalog = self.catalog()
        catalog_groups = 0
        if catalog:
            retrieved_at = datetime.now(timezone.utc).isoformat()
            for (query, dataset), binds in routes.items():
                if not catalog.has_dataset(dataset):
                    continue
                dify_entities = self._dify_entities(route_results.get((query, dataset)) or [])
                for binding in binds:
                    rows = catalog.expand(query, binding['category'], dataset, dify_entities=dify_entities,
                                          top_entities=self.s.dify_detail_entities,
                                          max_blocks=self.s.dify_detail_blocks)
                    if not rows:
                        continue
                    by_entity = {}
                    for row in rows:
                        by_entity.setdefault(row['entity_id'], []).append(row)
                    for entity_rows in by_entity.values():
                        catalog_groups += 1
                        good.append([self._row_evidence(row, binding, retrieved_at) for row in entity_rows])
        if not good:
            raise ServiceError('dify_all_retrievals_failed')
        area = district(plan) if any(t.type in ('itinerary', 'attraction', 'dining') for t in specs) else ''
        if area:
            good = [[s for s in g if self._area_allows(s, area)] for g in good]
            local = local_records(area, routes)
            if local:
                good.insert(0, local)
        # A broad dining query can return only one neighbourhood. Look up a few
        # route neighbourhoods in the existing read-only catalog before auditing.
        # This uses the same data, keeps task bindings, and makes no model call.
        if catalog:
            from .route_context import route_focus, areas
            nearby_groups = []
            for spec in specs:
                if 'dining' not in spec.categories:
                    continue
                dataset = self.s.datasets.get('dining')
                if not dataset or not catalog.has_dataset(dataset):
                    continue
                binding = {'task_id':spec.id,'query_zh':spec.query_zh,'category':'dining','dataset_id':dataset}
                explicit = areas(spec.query_zh) if not plan.constraints.duration_days else []
                for stop in (explicit[:2] or route_focus(plan, good)):
                    search = stop+'店 餐厅 地址' if explicit else stop+' '+spec.query_zh
                    rows = catalog.expand(search, 'dining', dataset, top_entities=8 if explicit else 2, max_blocks=1)
                    hits=[self._row_evidence(row,binding,datetime.now(timezone.utc).isoformat()) for row in rows
                          if matches_area(row['text'],stop) and '地址' in row['text']]
                    if area:hits=[s for s in hits if self._area_allows(s,area)]
                    if explicit:
                        hits.sort(key=lambda s: stop not in s.content.splitlines()[0])
                    if hits:nearby_groups.append(hits[:4 if explicit else 2])
            good = nearby_groups + good
        sources = deduplicate(good, limit=self.s.answer_max_sources, reserve_tasks=[t.id for t in specs])
        if sum(len(g) for g in good) > len(sources):
            warnings.append(f'retrieval_deduplicated_or_limited_to_{self.s.answer_max_sources}')
        trace('retrieval', source_count=len(sources), catalog=bool(catalog), catalog_groups=catalog_groups,
              area=area, warnings=sorted(set(warnings)),
              sources=[{'id': s.id, 'chars': len(s.content), 'tasks': sorted({b.task_id for b in s.bindings}),
                        'categories': sorted({b.category for b in s.bindings}),
                        'entities': sorted({c.metadata.get('entity_id', '') for c in s.citations if c.metadata.get('entity_id')}),
                        'layers': sorted({c.metadata.get('layer', 'dify') for c in s.citations}),
                        'documents': sorted({c.document for c in s.citations})[:2],
                        'score': max((c.score or 0) for c in s.citations) if s.citations else None,
                        'preview': s.content[:90]} for s in sources])
        return sources, sorted(set(warnings))

    def _supplement_query(self, spec, category, hints=None):
        hint = ''
        if isinstance(hints, dict):
            value = hints.get(spec.id)
            if isinstance(value, str):
                hint = value.strip()[:80]
        parts = [spec.query_zh, CATEGORY_HINTS.get(category, category), hint]
        return ' '.join(part for part in parts if part).strip()[:250]

    async def supplement(self, plan, sources=(), task_ids=None, hints=None, warnings=None):
        """One bounded targeted retry for tasks whose first-pass evidence was insufficient.

        Uses deterministic query rewriting (original query + category keywords + audit
        missing-information hint), a wider Dify call, catalog expansion, and - only when
        enabled - a time-boxed web discovery that produces *query hints*, never facts.
        Existing source IDs stay stable; new items continue the S numbering.
        """
        warnings = list(warnings or [])
        specs = {spec.id: spec for spec in task_specs(plan)}
        missing = [spec for spec in specs.values() if not task_ids or spec.id in set(task_ids)]
        if not missing:
            return list(sources), 0, warnings
        requests, meta = [], []
        for spec in missing:
            for category in spec.categories:
                dataset = self.s.datasets.get(category)
                if not dataset:
                    continue
                query = self._supplement_query(spec, category, hints)
                binding = {'task_id': spec.id, 'query_zh': spec.query_zh,
                           'category': category, 'dataset_id': dataset}
                requests.append(self.one(query, dataset, bindings=[binding],
                                         top_k=min(20, max(12, self.s.dify_top_k + 6)),
                                         score=max(0.05, self.s.dify_score - 0.12)))
                meta.append((spec, category, dataset, query, binding))
        if not requests:
            return list(sources), 0, warnings
        trace('supplement_start', tasks=sorted(t for t in (task_ids or specs) if t in specs), hints=hints or {})
        results = await asyncio.gather(*requests, return_exceptions=True)
        catalog = self.catalog()
        groups = []
        for (spec, category, dataset, query, binding), result in zip(meta, results):
            items = []
            if isinstance(result, ServiceError):
                warnings.append(result.code)
            elif isinstance(result, BaseException):
                raise result
            else:
                items = result
            if items:
                groups.append(items)
            if catalog and catalog.has_dataset(dataset):
                rows = catalog.expand(query, category, dataset, dify_entities=self._dify_entities(items),
                                      top_entities=self.s.dify_detail_entities + 1,
                                      max_blocks=self.s.dify_detail_blocks)
                by_entity = {}
                for row in rows:
                    by_entity.setdefault(row['entity_id'], []).append(row)
                for entity_rows in by_entity.values():
                    retrieved_at = datetime.now(timezone.utc).isoformat()
                    groups.append([self._row_evidence(row, binding, retrieved_at) for row in entity_rows])
        # On-demand web discovery: names only seeds a local query, facts still come from Dify/local.
        extra_groups, hint_notes = [], []
        area = district(plan) if any(spec.type in ('itinerary', 'attraction', 'dining') for spec in missing) else ''
        if self.s.web_discovery and self.s.mode == 'live' and not self.s.sample_routes:
            try:
                from core.timing import current_metrics
                metrics = current_metrics.get()
                if metrics is None or metrics.remaining() > self.s.web_supplement_timeout + 8:
                    names = await asyncio.wait_for(self.web.search(area), timeout=self.s.web_supplement_timeout)
                    if names:
                        hint_notes = sorted(names)[:8]
                        top_names = ' '.join(list(names)[:5])
                        for spec in missing:
                            for category in spec.categories:
                                if category not in ('guides', 'attractions', 'dining'):
                                    continue
                                dataset = self.s.datasets.get(category)
                                if not dataset:
                                    continue
                                query = ((area + ' ' if area else '上海 ') + top_names)[:250]
                                binding = {'task_id': spec.id, 'query_zh': spec.query_zh,
                                           'category': category, 'dataset_id': dataset}
                                try:
                                    items = await self.one(query, dataset, bindings=[binding],
                                                           top_k=min(20, max(12, self.s.dify_top_k + 6)),
                                                           score=max(0.05, self.s.dify_score - 0.12))
                                except ServiceError as error:
                                    warnings.append(error.code)
                                    continue
                                if catalog and catalog.has_dataset(dataset):
                                    rows = catalog.expand(query, category, dataset,
                                                          dify_entities=self._dify_entities(items),
                                                          top_entities=self.s.dify_detail_entities,
                                                          max_blocks=self.s.dify_detail_blocks)
                                    by_entity = {}
                                    for row in rows:
                                        by_entity.setdefault(row['entity_id'], []).append(row)
                                    for entity_rows in by_entity.values():
                                        retrieved_at = datetime.now(timezone.utc).isoformat()
                                        extra_groups.append([self._row_evidence(row, binding, retrieved_at, hints=names)
                                                             for row in entity_rows])
                                if items:
                                    for item in items:
                                        for citation in item.citations:
                                            citation.metadata['discovery_hints'] = names
                                    extra_groups.append(items)
            except Exception:  # Discovery is optional; never fail the request.
                warnings.append('web_discovery_unavailable')
        groups.extend(extra_groups)
        existing = list(sources)
        seen = {hashlib.sha256(' '.join(item.content.split()).encode()).hexdigest() for item in existing}
        max_id = max([int(item.id[1:]) for item in existing if re.fullmatch(r'S[1-9][0-9]*', item.id)] or [0])
        limit = max(self.s.answer_max_sources + 8, self.s.answer_max_sources)
        added = []
        for pos in range(max((len(group) for group in groups), default=0)):
            for group in groups:
                if len(existing) + len(added) >= limit:
                    break
                if pos >= len(group):
                    continue
                item = group[pos]
                key = hashlib.sha256(' '.join(item.content.split()).encode()).hexdigest()
                if key in seen:
                    continue
                seen.add(key)
                fresh = item.model_copy(deep=True)
                max_id += 1
                fresh.id = 'S' + str(max_id)
                added.append(fresh)
        merged = existing + added
        trace('supplement_done', new_sources=len(added), total=len(merged), web_hints=hint_notes,
              added=[{'id': s.id, 'tasks': sorted({b.task_id for b in s.bindings}),
                      'entities': sorted({c.metadata.get('entity_id', '') for c in s.citations if c.metadata.get('entity_id')})} for s in added])
        return merged, len(added), sorted(set(warnings))
