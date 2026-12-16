"""Run one real query through the full HTTP/SSE chain and persist its trace.

Read-only with respect to Dify and user data. Uses the configured live services
through the same /api/chat/stream endpoint the frontend calls, then collects the
per-request trace from logs/diagnostics.jsonl.

Usage:
    python -m scripts.diagnose_query "我想带我的孩子和家里的老人在上海玩上2-3天，你有推荐的合适的路线吗？" \
        --label target --out reports/diagnosis_target.json
"""
import argparse
import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from core.config import ROOT, Settings
from main import create_app


def parse_sse(text):
    events, kind = [], None
    for line in text.splitlines():
        if line.startswith('event: '):
            kind = line[7:].strip()
        elif line.startswith('data: '):
            try:
                events.append({'event': kind, 'data': json.loads(line[6:])})
            except json.JSONDecodeError:
                continue
    return events


def find_diagnosis(request_id):
    path = ROOT / 'logs/diagnostics.jsonl'
    if not request_id or not path.exists():
        return None
    for line in reversed(path.read_text(encoding='utf-8').splitlines()):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get('request_id') == request_id:
            return row
    return None


async def run(args):
    settings = Settings.load()
    if args.reader:
        settings.answer_debug_content = False
    app = create_app(settings)
    payload = {'query': args.query}
    if args.session:
        payload['session_id'] = args.session
    if args.output_language:
        payload['output_language'] = args.output_language
    endpoint = '/api/chat/stream' + ('?reader=true' if args.reader else '')
    started = time.perf_counter()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://localhost',
                                     timeout=None) as client:
            response = await client.post(endpoint, json=payload)
    elapsed = round(time.perf_counter() - started, 3)
    events = parse_sse(response.text)
    summary = {'http_status': response.status_code, 'elapsed_wall_seconds': elapsed, 'events': {}}
    paragraphs, sources_seen = [], []
    for item in events:
        event, data = item['event'], item['data']
        if event == 'paragraph':
            paragraphs.append({'id': data.get('id'), 'task_ids': data.get('task_ids'),
                               'source_ids': data.get('source_ids'), 'chars': len(data.get('text', '')),
                               'text': data.get('text')})
        elif event == 'source':
            sources_seen.append({'id': data.get('id'), 'chars': len(data.get('content', '')), 'preview': data.get('content', '')[:120],
                                 'categories': sorted({b.get('category') for b in data.get('bindings', [])})})
        elif event in ('intent', 'plan', 'final', 'done', 'error', 'interrupted', 'clarify'):
            summary['events'][event] = data
    final = summary['events'].get('final') or {}
    error = summary['events'].get('error') or {}
    interrupted = summary['events'].get('interrupted') or {}
    request_id = ((final.get('metrics') or error.get('metrics') or interrupted.get('metrics') or {}).get('request_id'))
    diagnosis = find_diagnosis(request_id)
    report = {
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'label': args.label,
        'query': args.query,
        'endpoint': endpoint,
        'elapsed_wall_seconds': elapsed,
        'http_status': response.status_code,
        'intent': summary['events'].get('intent'),
        'plan': summary['events'].get('plan'),
        'paragraphs': paragraphs,
        'sources_seen': sources_seen,
        'final': final,
        'interrupted': interrupted,
        'error': error,
        'diagnosis_record': diagnosis,
    }
    target = Path(args.out) if args.out else ROOT / 'reports' / f'diagnosis_{args.label}.json'
    if not target.is_absolute():
        target = ROOT / target
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('w', encoding='utf-8', newline='\n') as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    print('saved', target)
    print('http', response.status_code, 'elapsed', elapsed)
    print('intent', (summary['events'].get('intent') or {}).get('intent'),
          'output_language', (summary['events'].get('intent') or {}).get('output_language'))
    print('tasks', [(t.get('id'), t.get('type'), t.get('categories'), t.get('query_zh'))
                    for t in ((summary['events'].get('plan') or {}).get('tasks') or [])])
    print('paragraphs', [(p['id'], p['task_ids'], p['source_ids'], p['chars']) for p in paragraphs])
    print('status', ((final.get('answer_result') or {}).get('status')),
          'reason', ((final.get('answer_result') or {}).get('reason_code') or interrupted.get('reason_code')
                     or (error.get('error') or {}).get('code')))
    if diagnosis:
        print('diagnosis', diagnosis.get('diagnosis'))
        print('timings', {k: diagnosis.get('timings', {}).get(k) for k in
                          ('total_time', 'first_visible_time', 'generation_ttft', 'dify_time',
                           'evidence_llm_time', 'generation_time', 'llm_call_count', 'output_tokens')})
        print('trace stages', [(e.get('stage'), e.get('phase') or e.get('rule') or e.get('decision') or '')
                               for e in diagnosis.get('trace', [])])
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('query')
    parser.add_argument('--label', default='query')
    parser.add_argument('--out', default=None)
    parser.add_argument('--session', default=None)
    parser.add_argument('--output-language', default=None, dest='output_language')
    parser.add_argument('--reader', action='store_true')
    asyncio.run(run(parser.parse_args()))
