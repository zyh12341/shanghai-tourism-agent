"""Real final-answer LLM through HTTP/SSE, with explicitly fictional upstream fixtures.

This is not a real intent-parser/Dify end-to-end evaluation. No knowledge base is changed.
"""
import argparse
import hashlib
import json
import time

from fastapi.testclient import TestClient

from agent.final_answer import FinalAnswerService
from agent.pipeline import TourismAgent
from core.answer_schemas import REFUSALS
from core.config import ROOT, Settings
from main import create_app
from scripts.check_final_answer_live import CountingClient
from scripts.final_answer_fixtures import case


def check(name, endpoint, version='v2'):
    request, intent, plan, sources, history = case(name)
    settings = Settings.load()
    settings.mode = 'live'
    settings.answer_debug_content = True
    settings.answer_audit_path = str(ROOT / ('reports/final_answer/HTTP_AUDIT_' + version + '.jsonl'))
    llm = CountingClient(settings)

    class FixedClassifier:
        async def classify(self, query, turns):
            return intent.model_copy(deep=True)

    class FixedParser:
        async def parse(self, query, turns, parsed_intent):
            return plan.model_copy(deep=True)

    class FixedRetriever:
        async def retrieve(self, parsed_plan):
            return [s.model_copy(deep=True) for s in sources], []

        async def close(self):
            pass

    agent = TourismAgent(settings, llm=llm, classifier=FixedClassifier(),
                         parser=FixedParser(), retriever=FixedRetriever(),
                         answer_service=FinalAnswerService(settings, llm, evidence_origin='fixture'))
    payload = request.model_dump()
    payload['history'] = history
    started = time.perf_counter()
    with TestClient(create_app(settings, agent)) as client:
        response = client.post(endpoint, json=payload)
    record = {
        'id': name, 'endpoint': endpoint, 'actual_deepseek': llm.sent > 0,
        'actual_dify': False, 'upstream': 'fixed_fictional_fixture',
        'http_status': response.status_code, 'llm_http_requests': llm.sent, 'roles': llm.roles,
        'elapsed_ms': (time.perf_counter() - started) * 1000,
        'prompt_hashes': {name: hashlib.sha256((ROOT / 'prompts' / name).read_bytes()).hexdigest()
                          for name in ['answer_guard_system.md', 'final_answer_system.md', 'answer_review_system.md']},
    }
    final = None
    if endpoint.endswith('/stream'):
        events = []
        for block in response.text.split('\n\n'):
            lines = block.splitlines()
            kind = next((line[7:] for line in lines if line.startswith('event: ')), None)
            data = next((json.loads(line[6:]) for line in lines if line.startswith('data: ')), None)
            if kind:
                events.append((kind, data))
        record['event_order'] = [event for event, _ in events]
        finals = [data for event, data in events if event == 'final']
        final = finals[-1] if finals else None
        record['deltas_match_validated_final'] = bool(final) and ''.join(data['text'] for event, data in events if event == 'delta') == final['answer']
        record['errors'] = [data for event, data in events if event == 'error']
    else:
        packet = response.json()
        final = packet.get('data')
        if not final:
            record['error'] = packet
    record['final'] = final
    expected = 'answer' if name == 'T3' else 'refuse'
    result = final.get('answer_result', {}) if final else {}
    record['matches_design'] = result.get('status') == expected
    if expected == 'refuse':
        record['canonical_refusal'] = bool(final) and final['answer'] == REFUSALS[intent.output_language]
        record['no_rejected_sources'] = bool(final) and final['sources'] == []
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--version', default='v2')
    args = parser.parse_args()
    path = ROOT / ('reports/final_answer/HTTP_FIXED_UPSTREAM_' + args.version + '.jsonl')
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []
    hashes = {name: hashlib.sha256((ROOT / 'prompts' / name).read_bytes()).hexdigest()
              for name in ['answer_guard_system.md', 'final_answer_system.md', 'answer_review_system.md']}
    if any(row['prompt_hashes'] != hashes for row in previous):
        raise ValueError('Use a fresh --version after changing prompts; preserve previous results')
    for name, endpoint in [('T3', '/api/chat'), ('T7', '/api/chat/stream')]:
        if any(row['id'] == name and row['endpoint'] == endpoint for row in previous):
            continue
        record = check(name, endpoint, args.version)
        with path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + '\n')
        print(json.dumps({key: record[key] for key in ['id', 'endpoint', 'http_status', 'llm_http_requests', 'elapsed_ms', 'matches_design']}, ensure_ascii=False), flush=True)
