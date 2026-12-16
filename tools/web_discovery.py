"""Public place discovery only. No search-generated prose is used as travel evidence."""
import asyncio
import re
from time import monotonic
from urllib.parse import urlsplit

import httpx

DISTRICTS = ('黄浦','徐汇','静安','长宁','普陀','虹口','杨浦','浦东','闵行','宝山','嘉定','金山','松江','青浦','奉贤','崇明')


def district(plan):
    text = ' '.join(plan.entities + [q.query_zh for q in plan.retrieval_queries])
    names = [d for d in DISTRICTS if d+'区' in text or (d=='浦东' and '浦东' in text)]
    return names[0] if len(names)==1 else ''


def search_terms(packet):
    output = packet.get('output') or []
    if not any(x.get('type')=='web_search_call' and x.get('status')=='completed' for x in output):
        return {}
    names = {}
    for item in output:
        if item.get('type')!='message':
            continue
        for part in item.get('content',[]):
            body = part.get('text','')
            # Some gateways return inline links instead of annotation objects.
            # Treat them only as query hints, never fetch them or assert facts.
            for name, domain in re.findall(r'「([^」\n]{2,45})」\s*https://([a-zA-Z0-9.-]+)/', body):
                if not domain.endswith(('.gov.cn','.sh.cn')):
                    continue
                title = re.split(r'及|（|、|\(', name)[0]
                if re.fullmatch(r'[\u4e00-\u9fff·]{2,18}',title):
                    names[title] = domain
            # Unlinked names can seed a local query, never count as corroboration.
            for name in re.findall(r'「([\u4e00-\u9fff·]{2,18})」',body):
                names.setdefault(name, '')
            for ref in part.get('annotations',[]):
                url = ref.get('url','')
                if ref.get('type')!='url_citation' or not url.startswith('https://') or not urlsplit(url).hostname:
                    continue
                start = ref.get('start_index')
                if not isinstance(start,int) or not 0 < start <= len(body):
                    continue
                # Only accept a short quoted name on the cited line.
                line = body[:start].split('\n')[-1]
                match = re.search(r'「([\u4e00-\u9fff·]{2,18})」',line)
                if match:
                    names[match[1]] = urlsplit(url).hostname
    return dict(list(sorted(names.items(),key=lambda pair: not pair[1]))[:12])


def claude_terms(packet, model):
    """Only consider text whose citations refer to actual server tool hits."""
    blocks = packet.get('content', [])
    if packet.get('model') != model or packet.get('stop_reason') != 'end_turn':
        return {}
    urls = {hit.get('url') for block in blocks if block.get('type')=='web_search_tool_result'
            and isinstance(block.get('content'),list) for hit in block['content']
            if hit.get('type')=='web_search_result' and str(hit.get('url','')).startswith('https://')}
    names = {}
    for block in blocks:
        if block.get('type') != 'text':
            continue
        for citation in block.get('citations') or []:
            link = citation.get('url')
            if link not in urls:
                continue
            host = urlsplit(link).hostname
            if not host:
                continue
            for name in re.findall(r'\u300c([\u4e00-\u9fffA-Za-z0-9\u00b7]{2,24})\u300d',block.get('text','')):
                names.setdefault(name,host)
    return dict(list(names.items())[:12])


class WebDiscovery:
    def __init__(self, settings, http):
        self.settings, self.http = settings, http
        self.cache = {}
        self.lock = None

    async def search(self, area):
        s = self.settings
        if not s.web_discovery or not s.llm_api_key or s.mode!='live' or s.sample_routes:
            return {}
        if area and area not in DISTRICTS:
            return {}
        if self.lock is None:
            self.lock = asyncio.Lock()
        async with self.lock:
            expires, result = self.cache.get(area,(0,{}))
            if expires > monotonic():
                return result
            # No free-form input, user identifiers, history or Dify snippets leave via this tool.
            place = '上海'+area
            prompt = (f'请实际联网检索{place}有代表性的6个景点及4家当地知名特色餐厅或老字号。'
                      '优先政府文化旅游网站及权威指南。每行写一个名称，必须用中文书名引号「」包住简短专名，每行用「名称」加网页引用，优先政府页面。'
                      '不要表格、描述、序号或汇总引用。无来源则省略。')
            try:
                if s.web_model.startswith('claude-'):
                    r = await self.http.post(s.llm_base_url.rstrip('/')+'/messages',
                        headers={'x-api-key':s.llm_api_key,'anthropic-version':'2023-06-01'},
                        json={'model':s.web_model,'max_tokens':1800,
                              'tools':[{'type':'web_search_20250305','name':'web_search','max_uses':1}],
                              'messages':[{'role':'user','content':prompt}]},timeout=30)
                    r.raise_for_status()
                    result = claude_terms(r.json(),s.web_model)
                else:
                    r = await self.http.post(s.llm_base_url.rstrip('/')+'/responses',
                        headers={'Authorization':'Bearer '+s.llm_api_key},
                        json={'model':s.web_model,'input':prompt,'store':False,'tool_choice':'required',
                              'tools':[{'type':'web_search_preview','search_context_size':'low'}]},timeout=14)
                    r.raise_for_status()
                    result = search_terms(r.json())
            except (httpx.HTTPError,ValueError,AttributeError,TypeError):
                result = {}
            self.cache[area] = (monotonic()+(3600 if result else 60),result)
            return result


def boost(group, names):
    """Annotate exact name overlaps and keep original vector order for ties."""
    for item in group:
        hits = [name for name in names if names[name] and name in item.content.split('来源：')[0]]
        if hits:
            for citation in item.citations:
                citation.metadata['discovery_matches'] = {n:names[n] for n in hits}
    group.sort(key=lambda item: not any(c.metadata.get('discovery_matches') for c in item.citations))



def local_records(area, routes):
    import json
    from core.config import ROOT
    from core.schemas import Citation, Evidence, EvidenceBinding
    rows = json.loads((ROOT/'data/district_sources.json').read_text('utf8'))
    result = []
    for district_name, category, title, url, content in rows:
        if district_name != area:
            continue
        bindings = [EvidenceBinding(**{**b,'dataset_id':'municipal_digest'})
                    for group in routes.values() for b in group if b['category']==category]
        if bindings:
            result.append(Evidence(content=content, bindings=bindings,
                citations=[Citation(dataset_id='municipal_digest',document=title,url=url)]))
    return result


def local_hit(item, area):
    text = item.content.split('来源：')[0]
    categories = {b.category for b in item.bindings}
    if 'dining' in categories and re.search(r'类别：酒店|主题：酒店',text):
        return False
    if not categories.intersection({'attractions','dining','guides'}):
        return True
    if area not in text:
        return False
    if '路线总览' in text and '→' not in text and '本线路共' in text:
        return False
    return True
