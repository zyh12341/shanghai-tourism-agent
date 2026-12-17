"""Opt-in real HTTPS/SSE smoke test. Uses the configured live models and Dify."""
import asyncio
import json
from pathlib import Path
import time
import uuid

import httpx

ROOT = Path(__file__).resolve().parents[1]


async def main():
    base = (ROOT/'.cache/public/url.txt').read_text('utf-8').strip()
    result = {'base': base, 'checks': {}, 'requests': []}
    async with httpx.AsyncClient(base_url=base, timeout=150, trust_env=False,
                                limits=httpx.Limits(max_keepalive_connections=0)) as client:
        r = await client.get('/')
        result['checks']['home'] = r.status_code
        assert r.status_code == 200 and '上海漫游' in r.text
        for path in ('/static/app.js', '/static/app.css', '/api/health', '/docs', '/openapi.json', '/api/chat', '/.env'):
            r = await client.get(path)
            result['checks'][path] = r.status_code
            assert r.status_code == (200 if path in ('/static/app.js', '/static/app.css', '/api/health') else 404)
            if path == '/api/health':
                assert r.json()['mode'] == 'live' and 'models' not in r.json()
        session = uuid.uuid4().hex
        for query, expected in [
            ('东方明珠附近该怎么逛？', 'answer'),
            ('那附近有什么出名的本帮菜餐厅？', 'answer'),
            ('Where is Yu Garden?', 'answer'),
            ('帮我写一个股票预测程序', 'refuse'),
        ]:
            start = time.perf_counter()
            record = {'query': query, 'expected': expected, 'events': []}
            kind = ''
            async with client.stream('POST', '/api/chat/stream', json={
                    'query': query, 'session_id': session}) as response:
                response.raise_for_status()
                record['content_type'] = response.headers.get('content-type')
                async for line in response.aiter_lines():
                    if line.startswith('event: '):
                        kind = line[7:]
                    elif line.startswith('data: '):
                        data = json.loads(line[6:])
                        assert not any(k in data for k in ('metrics', 'sources', 'plan', 'intent'))
                        record['events'].append({'event': kind, 't': round(time.perf_counter()-start, 3), 'data': data})
            record['elapsed'] = round(time.perf_counter()-start, 3)
            done = next((e['data'] for e in record['events'] if e['event'] == 'done'), {})
            record['status'] = done.get('status')
            record['matches_expected'] = record['status'] == expected
            record['first_paragraph'] = next((e['t'] for e in record['events'] if e['event'] == 'paragraph'), None)
            result['requests'].append(record)
            out = ROOT/'reports/PUBLIC_WEBSITE_SMOKE.json'
            out.parent.mkdir(exist_ok=True)
            out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps({k:v for k,v in record.items() if k != 'events'}, ensure_ascii=False), flush=True)
            print(next((e['data']['answer'] for e in record['events'] if e['event']=='final'), 'NO FINAL'), flush=True)
        print('All expected statuses:', all(r['matches_expected'] for r in result['requests']), flush=True)


if __name__ == '__main__':
    asyncio.run(main())
