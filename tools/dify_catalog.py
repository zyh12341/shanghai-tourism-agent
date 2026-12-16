"""Read-only local catalog of the Dify index/detail layers.

Dify stores each knowledge base as two documents: an index layer (one short
block per entity) and a detail layer (several blocks per entity, prefixed by
the same G/J/C/T/F entity ID). Dify metadata is empty, so the API cannot link
the layers for us and top_k retrieval often returns index overviews without the
matching detail blocks. This module builds a local snapshot strictly from the
existing read-only download API. It never writes, updates or re-uploads Dify
content, and the cache file lives under .cache/ (gitignored).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from core.config import ROOT, Settings

CACHE_PATH = ROOT / '.cache' / 'dify_catalog.json'
BLOCK_ID = re.compile(r'^(?:索引\d{1,5}｜)?([GJCTF]\d{1,4})｜([^｜\n]*)')
INDEX_HEAD = re.compile(r'^索引\d{1,5}｜')
URL_RE = re.compile(r'(?:来源|Source)\s*[:：]\s*(https?://[^\s<>]+)', re.I)
CATEGORY_LINE = re.compile(r'(?:类别|主题)[：:]\s*([^\n｜；;]+)')

# Generic tourism words are not discriminative when matching entity text.
GENERIC_TERMS = {
    '上海', '上海旅游', '旅游', '游玩', '攻略', '推荐', '路线', '行程', '线路', '景点', '景区', '哪里',
    '什么', '怎么', '怎样', '如何', '可以', '适合', '附近', '周边', '好吃', '美食', '餐厅', '餐馆',
    '饭店', '酒店', '住宿', '宾馆', '一天', '两天', '三天', '四天', '五天', '二日', '三日', '四日',
    '几日', '安排', '规划', '好玩', '值得', '地方', '体验', '交通', '地铁', '公交', '哪些', '有没有',
    '介绍', '信息', '地址', '开放', '时间', '价格', '门票', '特色', '当地', '知名', '经典', '主要',
    '需要', '两日', '三天游', '攻略推荐', '合适', '推荐', '路线', '行程', '游玩', '玩上',
}
STOP_CHARS = set('的了呢吧啊吗呀和与及或在是有我你他她它们想要请帮给能会去来个这那哪怎样如何很都也还就')
_LOADED = {'key': None, 'catalog': None}


def query_terms(query: str) -> set[str]:
    text = (query or '').lower()
    terms = set(re.findall(r'[a-z0-9]{2,}', text))
    for run in re.findall(r'[\u3400-\u9fff]+', text):
        for i in range(len(run) - 1):
            pair = run[i:i + 2]
            if pair not in GENERIC_TERMS:
                terms.add(pair)
    return terms


def block_entity(content: str) -> str:
    first = (content or '').lstrip().split('\n', 1)[0]
    match = BLOCK_ID.match(first)
    return match.group(1) if match else ''


def _category_marker(entity: dict) -> str:
    index = (entity.get('index') or {}).get('text', '')
    lines = [line for line in index.splitlines()[:5] if CATEGORY_LINE.search(line)]
    if not lines:
        blocks = entity.get('blocks') or []
        lines = [blocks[0].get('header', '')] if blocks else []
    return ' '.join(lines)


def matches_category(entity: dict, category: str, dataset_categories: list[str]) -> bool:
    if len(dataset_categories) <= 1 or category not in ('dining', 'hotels'):
        return True
    marker = _category_marker(entity)
    hotel = '酒店' in marker or '住宿' in marker
    dining = '餐饮' in marker or '餐厅' in marker or '美食' in marker
    if category == 'hotels':
        return hotel or not dining
    return dining or not hotel


def build_dataset(dataset_id: str, name: str, categories: list[str], documents: dict, blocks_by_doc: dict) -> dict:
    entities: dict = {}
    for doc_id, blocks in blocks_by_doc.items():
        doc_name = documents.get(doc_id, '')
        for block in blocks:
            first = block.splitlines()[0]
            match = BLOCK_ID.match(first)
            if not match:
                continue
            entity_id, title = match.group(1), match.group(2).strip()
            entity = entities.setdefault(entity_id, {
                'id': entity_id, 'title': title, 'url': '', 'index': None, 'blocks': [],
            })
            if INDEX_HEAD.match(first) or '索引' in doc_name:
                entity['index'] = {'text': block, 'document_id': doc_id, 'header': first}
                if title:
                    entity['title'] = title
            else:
                entity['blocks'].append({
                    'text': block, 'document_id': doc_id, 'header': first,
                    'section': first.split('｜')[-1],
                })
    for entity in entities.values():
        index_text = (entity.get('index') or {}).get('text', '')
        text = index_text + '\n' + '\n'.join(block['text'].split('\n来源')[0] for block in entity['blocks'])
        match = URL_RE.search(text)
        if match:
            entity['url'] = match.group(1).rstrip('。，,；;｜）。')
    return {
        'id': dataset_id, 'name': name, 'categories': categories,
        'documents': documents, 'entities': entities,
    }


async def fetch_catalog(settings: Settings | None = None, timeout: float = 90) -> dict:
    """Download the existing Dify documents through read-only endpoints and parse them."""
    settings = settings or Settings.load()
    if not settings.dify_base_url or not settings.dify_api_key:
        raise ValueError('Dify is not configured')
    base = settings.dify_base_url.rstrip('/')
    parts = urlsplit(base)
    origin = f'{parts.scheme}://{parts.netloc}'
    headers = {'Authorization': 'Bearer ' + settings.dify_api_key}
    dataset_ids = []
    for dataset_id in settings.datasets.values():
        if dataset_id and dataset_id not in dataset_ids:
            dataset_ids.append(dataset_id)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as http:
        names = {}
        try:
            listing = await http.get(base + '/datasets', params={'limit': 100}, headers=headers)
            if listing.status_code < 400:
                for row in listing.json().get('data', []):
                    names[row.get('id')] = row.get('name', '')
        except (httpx.HTTPError, ValueError):
            pass
        catalog = {'version': 1, 'built_at': datetime.now(timezone.utc).isoformat(),
                   'base_url': base, 'datasets': {}, 'stats': {}}
        for dataset_id in dataset_ids:
            categories = [category for category, value in settings.datasets.items() if value == dataset_id]
            response = await http.get(f'{base}/datasets/{dataset_id}/documents', headers=headers)
            response.raise_for_status()
            documents, blocks_by_doc = {}, {}
            for doc in response.json().get('data', []):
                doc_id = doc['id']
                documents[doc_id] = doc.get('name') or ''
                download = await http.get(f'{base}/datasets/{dataset_id}/documents/{doc_id}/download', headers=headers)
                download.raise_for_status()
                link = download.json().get('url', '')
                if not link:
                    continue
                target = (origin + link) if link.startswith('/') else link
                file_response = await http.get(target, headers=headers)
                file_response.raise_for_status()
                text = file_response.text.replace('\r\n', '\n')
                blocks = [block.strip() for block in text.split('\n\n') if block.strip()]
                blocks_by_doc[doc_id] = blocks
            dataset = build_dataset(dataset_id, names.get(dataset_id, ''), categories, documents, blocks_by_doc)
            catalog['datasets'][dataset_id] = dataset
            entities = dataset['entities']
            catalog['stats'][dataset_id] = {
                'categories': categories, 'documents': len(documents),
                'entities': len(entities),
                'index_blocks': sum(1 for e in entities.values() if e.get('index')),
                'detail_blocks': sum(len(e.get('blocks') or []) for e in entities.values()),
            }
    return catalog


def write_catalog(catalog: dict, path: Path | str = CACHE_PATH) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    with temp.open('w', encoding='utf-8', newline='\n') as handle:
        json.dump(catalog, handle, ensure_ascii=False)
    temp.replace(path)
    return path


class DifyCatalog:
    """In-memory view of the local catalog snapshot with index->detail expansion."""

    def __init__(self, data: dict, path: Path | None = None):
        self.data = data or {}
        self.path = path

    @classmethod
    def load(cls, path: Path | str | None = None, ttl_days: float = 14) -> 'DifyCatalog | None':
        target = Path(path) if path else CACHE_PATH
        try:
            stat = target.stat()
        except OSError:
            return None
        key = (str(target.resolve()), stat.st_mtime_ns, stat.st_size)
        if _LOADED['key'] == key:
            return _LOADED['catalog']
        if ttl_days and (time.time() - stat.st_mtime) > ttl_days * 86400:
            return None
        try:
            data = json.loads(target.read_text('utf8'))
        except (OSError, ValueError):
            return None
        catalog = cls(data, target)
        _LOADED['key'] = key
        _LOADED['catalog'] = catalog
        return catalog

    def dataset(self, dataset_id: str) -> dict | None:
        return (self.data.get('datasets') or {}).get(dataset_id)

    def has_dataset(self, dataset_id: str) -> bool:
        return self.dataset(dataset_id) is not None

    def expand(self, query: str, category: str, dataset_id: str, dify_entities: dict | None = None,
               top_entities: int = 4, max_blocks: int = 3, max_block_chars: int = 1800) -> list[dict]:
        """Find entities (index layer) and their matching detail blocks for one task query.

        Entities hit by Dify get a large bonus; local lexical matching adds entities
        whose index metadata or detail blocks match the query even when vector
        retrieval missed them. Lexical terms are document-frequency weighted, and
        the candidate set always contains the strongest Dify hits *and* the
        strongest lexical matches: otherwise topically adjacent Dify hits can crowd
        out the one guide that actually names the requested place. Returned rows are
        raw catalog objects; the retriever converts them into Evidence with explicit
        task bindings.
        """
        dataset = self.dataset(dataset_id)
        if not dataset:
            return []
        terms = query_terms(query)
        lowered = (query or '').lower()
        dify_entities = dify_entities or {}
        dataset_categories = dataset.get('categories') or []
        entities = [(entity_id, entity) for entity_id, entity in (dataset.get('entities') or {}).items()
                    if matches_category(entity, category, dataset_categories)]
        fields, frequency = {}, {term: 0 for term in terms}
        for entity_id, entity in entities:
            index_text = (entity.get('index') or {}).get('text', '')
            blocks = (entity.get('blocks') or [])[:10]
            title = (entity.get('title') or '').strip().lower()
            index_lower = index_text.lower()
            headers = ' '.join((block.get('header') or '').lower() for block in blocks)
            body = ' '.join((block.get('text') or '').lower() for block in blocks)
            fields[entity_id] = (title, index_lower, headers, body)
            for term in terms:
                if term in title or term in index_lower or term in headers or term in body:
                    frequency[term] += 1
        # Corpus-generic bigrams ("意思", "比较") occur in dozens of documents and add
        # noise; rare terms (a place name) keep full weight.
        common = max(12.0, 0.05 * len(entities))
        weights = {term: (1.0 if frequency[term] <= common else 0.15) for term in terms}
        ranked = []
        for entity_id, entity in entities:
            title, index_lower, headers, body = fields[entity_id]
            lexical = 0.0
            if len(title) >= 2 and title in lowered:
                lexical += 20
            for term in terms:
                weight = weights[term]
                lexical += weight * (3 * min(title.count(term), 2) + 1.2 * min(index_lower.count(term), 4)
                                     + 0.5 * min(headers.count(term), 4) + 0.25 * min(body.count(term), 8))
            score = lexical
            if entity_id in dify_entities:
                # Dify rank 0 is strongest; keep the bonus dominant but finite.
                score += 16 + max(0, 10 - 2 * dify_entities[entity_id])
            if score > 0:
                ranked.append((score, lexical, entity_id, entity))
        ranked.sort(key=lambda row: (-row[0], row[2]))
        chosen, seen = [], set()
        for row in ranked[:max(0, top_entities)]:
            chosen.append(row)
            seen.add(row[2])
        lexical_rows = sorted([row for row in ranked if row[1] >= 0.75],
                              key=lambda row: (-row[1], row[0], row[2]))
        for row in lexical_rows[:max(0, top_entities)]:
            if row[2] not in seen:
                chosen.append(row)
                seen.add(row[2])
        chosen.sort(key=lambda row: (-row[0], row[2]))
        rows = []
        for score, lexical, entity_id, entity in chosen[:max(0, top_entities * 2)]:
            index = entity.get('index') or {}
            documents = dataset.get('documents') or {}
            if index.get('text'):
                rows.append(self._row(dataset_id, entity, entity_id, index.get('document_id', ''),
                                      documents.get(index.get('document_id', ''), ''), 'index',
                                      index['text'][:max_block_chars], score))
            blocks = entity.get('blocks') or []
            if not blocks:
                continue

            def weighted_terms(text):
                return sum(weights[term] for term in terms if term in text)

            def block_score(pair):
                position, block = pair
                body = (block.get('text') or '').lower()
                header = (block.get('header') or '').lower()
                value = weighted_terms(body) + 2 * weighted_terms(header)
                if position == 0:
                    value += 1.5
                return value

            scored = sorted(enumerate(blocks), key=lambda pair: (-block_score(pair), pair[0]))
            picked = [pair for pair in scored if block_score(pair) > 0][:max_blocks]
            if not picked:
                picked = list(enumerate(blocks))[:min(2, max_blocks)]
            picked.sort(key=lambda pair: pair[0])
            for position, block in picked:
                doc_id = block.get('document_id', '')
                rows.append(self._row(dataset_id, entity, entity_id, doc_id, documents.get(doc_id, ''),
                                      'detail', (block.get('text') or '')[:max_block_chars], score,
                                      section=block.get('section', '')))
        return rows

    @staticmethod
    def _row(dataset_id, entity, entity_id, document_id, document, layer, text, score, section=''):
        return {
            'dataset_id': dataset_id, 'entity_id': entity_id, 'title': entity.get('title', ''),
            'url': entity.get('url', ''), 'document_id': document_id, 'document': document,
            'layer': layer, 'section': section, 'text': text, 'score': round(float(score), 3),
        }


def stats_text(catalog: dict) -> str:
    lines = []
    for dataset_id, stat in (catalog.get('stats') or {}).items():
        lines.append(f"{dataset_id} {stat['categories']} docs={stat['documents']} "
                     f"entities={stat['entities']} index={stat['index_blocks']} detail={stat['detail_blocks']}")
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description='Build/read the local read-only Dify catalog snapshot')
    sub = parser.add_subparsers(dest='command', required=True)
    build = sub.add_parser('build')
    build.add_argument('--output', default=str(CACHE_PATH))
    build.add_argument('--max-age-days', type=float, default=0)
    search = sub.add_parser('search')
    search.add_argument('query')
    search.add_argument('--category', default='guides')
    search.add_argument('--dataset-key', default='')
    search.add_argument('--path', default=str(CACHE_PATH))
    search.add_argument('--entities', type=int, default=4)
    search.add_argument('--blocks', type=int, default=3)
    args = parser.parse_args()
    if args.command == 'build':
        target = Path(args.output)
        if args.max_age_days and target.exists() and (time.time() - target.stat().st_mtime) < args.max_age_days * 86400:
            print('catalog fresh:', target)
            return
        settings = Settings.load()
        catalog = asyncio.run(fetch_catalog(settings))
        write_catalog(catalog, target)
        print('wrote', target)
        print(stats_text(catalog))
        return
    settings = Settings.load()
    catalog = DifyCatalog.load(args.path)
    if not catalog:
        raise SystemExit('no catalog cache; run build first')
    dataset_id = settings.datasets.get(args.dataset_key or args.category)
    rows = catalog.expand(args.query, args.category, dataset_id, top_entities=args.entities, max_blocks=args.blocks)
    for row in rows:
        first = row['text'].splitlines()[0]
        print(row['layer'], row['entity_id'], row['score'], first[:80], '|', row['text'].splitlines()[1][:80] if len(row['text'].splitlines()) > 1 else '')


if __name__ == '__main__':
    main()
