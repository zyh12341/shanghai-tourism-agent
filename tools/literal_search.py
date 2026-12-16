"""Supplement dense retrieval with source-linked exact POI and transit matches."""
import json
import re
from functools import lru_cache

from core.config import ROOT
from core.schemas import Citation, Evidence, EvidenceBinding


@lru_cache(maxsize=1)
def transit():
    path = ROOT/'.cache/transit.json'
    return json.loads(path.read_text('utf8')) if path.exists() else {'buses':{}, 'metro':[]}


def matches(query, category):
    if category == 'transport':
        data = transit()
        for route in re.findall(r'(?<!\d)\d+路',query):
            for block,url in data['buses'].get(route,[]):
                if 'CPTOND-2025' not in block:
                    block = 'Wang 等 CPTOND-2025（CC BY 4.0）2025年6月历史站序，非实时，出行请核对运营公告。\n'+block
                yield block.splitlines()[1], url, block
        for stops,block,url in data['metro']:
            hits = [query.index(s) for s in stops if len(s)>1 and s in query]
            if len(hits)>=2 and hits==sorted(hits):
                yield block.splitlines()[0],url,block
    for aliases,categories,title,url,body in json.loads((ROOT/'data/place_evidence.json').read_text('utf8')):
        if category in categories and any(name in query.replace('北外滩','') for name in aliases):
            yield title,url,body


def exact_groups(routes):
    for bindings in routes.values():
        for binding in bindings:
            items=[]
            for title,url,body in matches(binding['query_zh'],binding['category']):
                items.append(Evidence(content=body,
                    bindings=[EvidenceBinding(**dict(binding,dataset_id='local_reference'))],
                    citations=[Citation(dataset_id='local_reference',document=title,url=url)]))
            if items:
                yield items[:5]
