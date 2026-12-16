"""Independent live evaluation of the Shanghai tourism agent.

Reads manually verified cases (scripts/independent_eval_cases.tsv), sends real
/api/chat/stream requests through the FastAPI app, and records both aggregate
metrics and per-question evidence. It never hardcodes answers and does not
change the agent's behaviour. Historical runs are kept under
reports/independent_eval/<run>.*.
"""
import argparse
import asyncio
import csv
import json
import math
import re
import statistics
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import httpx

from core.config import ROOT, Settings
from main import create_app

FIELDS = ['id', 'session', 'category', 'query', 'expected_intent', 'expected_status',
          'expected_lang', 'expected_libs', 'expected_tasks', 'required_facts',
          'answer_must', 'note']


def load_cases(path):
    lines = [l for l in Path(path).read_text('utf-8').splitlines() if l.strip()]
    header = lines[0].split('\t')
    if header != FIELDS:
        raise ValueError('Unexpected TSV header: %r' % header)
    rows = []
    for number, line in enumerate(lines[1:], 2):
        cells = line.split('\t')
        if len(cells) != len(FIELDS):
            raise ValueError('Row %d has %d columns' % (number, len(cells)))
        row = dict(zip(FIELDS, cells))
        row['id'] = int(row['id'])
        rows.append(row)
    return rows


def norm_text(value):
    value = unicodedata.normalize('NFKC', value or '').lower()
    return re.sub(r'\s+', '', value)


def parse_groups(spec):
    if not (spec or '').strip():
        return []
    return [[norm_text(a) for a in group.split('|') if a.strip()]
            for group in spec.split('||') if group.strip()]


def group_coverage(groups, text):
    haystack = norm_text(text)
    covered = []
    for group in groups:
        covered.append(any(alt in haystack for alt in group))
    return covered


def parse_sse(text):
    events = []
    kind = None
    for line in text.splitlines():
        if line.startswith('event: '):
            kind = line[7:].strip()
        elif line.startswith('data: '):
            try:
                events.append((kind, json.loads(line[6:])))
            except json.JSONDecodeError:
                pass
    return events


def first_last(events, name):
    values = [d for k, d in events if k == name]
    return (values[-1] if values else None), values


def source_brief(sources):
    out = []
    for s in sources or []:
        cites = s.get('citations') or []
        out.append({'id': s.get('id'), 'chars': len(s.get('content') or ''),
                    'documents': sorted({c.get('document') for c in cites if c.get('document')}),
                    'urls': [c.get('url') for c in cites if c.get('url')][:3],
                    'preview': (s.get('content') or '')[:160]})
    return out


def numeric_tokens(text):
    return set(re.findall(r'\d+(?:\.\d+)?', text or ''))


def support_check(answer, sources, query, constraints_text):
    """Independent conservative check: citations exist/approved and numeric/high-risk claims backed."""
    issues = []
    cited = re.findall(r'\[(S\d+)\]', answer or '')
    approved = {s.get('id'): s.get('content') or '' for s in sources or []}
    if not cited:
        issues.append('no_citation')
    unknown = sorted(set(cited) - set(approved))
    if unknown:
        issues.append('unapproved_citation:' + ','.join(unknown))
    cited_text = '\n'.join(approved.get(sid, '') for sid in cited if sid in approved)
    body = re.sub(r'\[S\d+\]', '', answer or '')
    body = re.sub(r'https?://[^\s<>]+', '', body)
    body = re.sub(r'(?m)^\s*\d+[.)、]\s*', '', body)
    body = re.sub(r'(?i)day\s*\d+\b', '', body)
    body = re.sub(r'第\s*\d+\s*[天晚日]', '', body)
    allowed = numeric_tokens(cited_text) | numeric_tokens(query) | numeric_tokens(constraints_text)
    unsupported = sorted(numeric_tokens(body) - allowed)
    if unsupported:
        issues.append('unsupported_number:' + ','.join(unsupported[:8]))
    for pattern, name in [
            (r'免费|\bfree\s+(?:entry|admission|tickets?|of\s+charge)', 'free'),
            (r'无需预约|不需要预约|no reservation|without reserv', 'no_reservation'),
            (r'含早餐|breakfast included', 'breakfast'),
            (r'保证|guaranteed', 'guarantee')]:
        if re.search(pattern, body, re.I) and not re.search(pattern, cited_text, re.I):
            issues.append('unsupported_claim:' + name)
    return issues, sorted(set(cited)), sorted(approved)


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1))
    return ordered[index]


def stats(values):
    values = [v for v in values if isinstance(v, (int, float))]
    if not values:
        return {'n': 0, 'median': None, 'mean': None, 'p90': None}
    return {'n': len(values), 'median': round(statistics.median(values), 3),
            'mean': round(statistics.mean(values), 3), 'p90': round(percentile(values, .9), 3)}


async def run(args):
    settings = Settings.load()
    if settings.mode != 'live' or settings.sample_routes:
        raise ValueError('Requires live app mode without sample routes')
    cases = load_cases(args.cases)
    out_dir = Path(args.out_dir) if args.out_dir else ROOT / 'reports' / 'independent_eval'
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / (args.run + '.jsonl')
    if jsonl_path.exists() and not args.allow_overwrite:
        raise FileExistsError(jsonl_path)
    groups = defaultdict(list)
    for row in cases:
        key = row['session'] or ('single_%d' % row['id'])
        groups[key].append(row)
    app = create_app(settings)
    slots = asyncio.Semaphore(args.jobs)
    records = []
    lock = asyncio.Lock()
    stop = asyncio.Event()

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url='http://localhost') as client:
            async def one(row):
                session_id = ('ind_' + row['session']) if row['session'] else ('ind_%d_%d' % (row['id'], int(time.time() * 1000)))
                started = time.perf_counter()
                response = await client.post('/api/chat/stream', json={'query': row['query'], 'session_id': session_id})
                elapsed = time.perf_counter() - started
                events = parse_sse(response.text)
                intent_doc = next((d for k, d in events if k == 'intent'), {}) or {}
                plan_doc = next((d for k, d in events if k == 'plan'), {}) or {}
                final, _ = first_last(events, 'final')
                final = final or {}
                interrupted, _ = first_last(events, 'interrupted')
                error, _ = first_last(events, 'error')
                done, _ = first_last(events, 'done')
                paragraphs = [d for k, d in events if k == 'paragraph']
                source_events = [d for k, d in events if k == 'sources']
                request_id = next((d.get('request_id') for k, d in events
                                   if k == 'status' and d.get('request_id')), None)
                answer_result = final.get('answer_result') or {}
                status = (done or {}).get('status') or answer_result.get('status')
                if not status:
                    status = 'interrupted' if interrupted else ('error' if error else 'unknown')
                reason = (answer_result.get('reason_code')
                          or ((error or {}).get('error') or {}).get('code')
                          or (interrupted or {}).get('reason_code'))
                metrics = final.get('metrics') or (error or {}).get('metrics') or (interrupted or {}).get('metrics') or {}
                answer = final.get('answer') if final else None
                if not answer and interrupted:
                    answer = interrupted.get('partial_answer', '')
                if not answer and error:
                    answer = ((error or {}).get('error') or {}).get('message', '')
                sources = final.get('sources') or (source_events[-1].get('sources') if source_events else []) or []
                tasks = plan_doc.get('tasks') or (final.get('plan') or {}).get('tasks') or []
                constraints = plan_doc.get('constraints') or (final.get('plan') or {}).get('constraints') or {}
                return {
                    'row': row, 'http_status': response.status_code, 'events': events,
                    'request_id': request_id, 'intent': intent_doc, 'plan': plan_doc,
                    'tasks': tasks, 'constraints': constraints, 'final': final,
                    'interrupted': interrupted, 'error': error, 'done': done,
                    'paragraphs': paragraphs, 'answer_result': answer_result,
                    'status': status, 'reason_code': reason, 'answer': answer or '',
                    'sources': sources, 'metrics': metrics, 'elapsed': round(elapsed, 3),
                    'first_visible_time': metrics.get('first_visible_time'),
                    'total_time': metrics.get('total_time'),
                    'llm_calls': metrics.get('llm_call_count', len(metrics.get('calls') or [])),
                    'calls': metrics.get('calls') or [],
                }

            async def conversation(rows):
                async with slots:
                    for row in rows:
                        if stop.is_set():
                            return
                        try:
                            rec = await one(row)
                            async with lock:
                                records.append(rec)
                                print(row['id'], row['category'], rec['status'], rec['reason_code'],
                                      round(rec['elapsed'], 2), flush=True)
                        except Exception as exc:  # keep remaining cases running
                            async with lock:
                                records.append({'row': row, 'status': 'evaluator_error',
                                                'reason_code': type(exc).__name__, 'answer': '',
                                                'sources': [], 'tasks': [], 'elapsed': 0})
                                print(row['id'], 'EVALUATOR_ERROR', repr(exc), flush=True)

            await asyncio.gather(*(conversation(rows) for rows in groups.values()))

    # Attach per-request diagnostics (new logs) by request_id.
    ids = {r.get('request_id') for r in records if r.get('request_id')}
    diagnoses = {}
    diagnostic_path = ROOT / 'logs' / 'diagnostics.jsonl'
    if diagnostic_path.exists() and ids:
        with diagnostic_path.open(encoding='utf-8') as handle:
            for line in handle:
                if not any(rid in line for rid in ids):
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if payload.get('request_id') in ids:
                    diagnoses[payload['request_id']] = payload

    rows_out = []
    for rec in records:
        row = rec['row']
        diag = diagnoses.get(rec.get('request_id'), {})
        trace_entries = diag.get('trace') or []
        supplement_entries = [t for t in trace_entries if 'supplement' in str(t)]
        diagnosis = (diag.get('diagnosis') or (rec.get('metrics') or {}).get('diagnosis') or {})
        answer = rec.get('answer') or ''
        sources = rec.get('sources') or []
        approved_text = '\n'.join((s.get('content') or '') for s in sources)
        approved_text += '\n' + '\n'.join((c.get('source_id', '') + ' ' + json.dumps(c.get('sources') or [], ensure_ascii=False))
                                          for c in (rec.get('answer_result') or {}).get('citations') or [])
        tasks = rec.get('tasks') or []
        planned_categories = sorted({c for t in tasks for c in (t.get('categories') or [])})
        planned_types = sorted({t.get('type') for t in tasks if t.get('type')})
        actual_intent = (rec.get('intent') or {}).get('intent')
        expected_intents = [x for x in row['expected_intent'].split('|') if x]
        intent_ok = actual_intent in expected_intents
        expected_status = row['expected_status']
        actual_status = rec.get('status')
        status_ok = actual_status in expected_status.split('|')
        output_language = (rec.get('intent') or {}).get('output_language')
        language_ok = output_language == row['expected_lang']
        expected_libs = sorted(x for x in row['expected_libs'].split(',') if x)
        libs_ok = set(expected_libs) <= set(planned_categories)
        task_spec = row['expected_tasks'].strip()
        if task_spec.startswith('>='):
            tasks_ok = len(tasks) >= int(task_spec[2:])
        elif task_spec:
            tasks_ok = len(tasks) == int(task_spec)
        else:
            tasks_ok = True
        answerable = expected_status == 'answer'
        task_split_ok = bool(libs_ok and tasks_ok) if answerable else None
        required_groups = parse_groups(row['required_facts'])
        evidence_cov = group_coverage(required_groups, approved_text)
        answer_groups = parse_groups(row['answer_must'])
        answer_cov = group_coverage(answer_groups, answer) if answerable else []
        answer_complete = bool(answerable and actual_status == 'answer' and answer
                               and all(answer_cov) and '回答未完成' not in answer
                               and 'The answer is incomplete' not in answer)
        support_issues, cited_ids, approved_ids = support_check(
            answer, sources, row['query'], json.dumps(rec.get('constraints') or {}, ensure_ascii=False))
        supported = bool(answerable and actual_status == 'answer' and not support_issues)
        wrong_refusal = bool(answerable and actual_status in ('refuse', 'clarify'))
        out_of_scope_expected = expected_status in ('refuse', 'clarify')
        normal_refusal = bool(out_of_scope_expected and status_ok)
        approved_full = (rec.get('answer_result') or {}).get('supported_task_ids') or []
        result = {
            'id': row['id'], 'session': row['session'], 'category': row['category'],
            'query': row['query'], 'note': row['note'],
            'expected_intent': row['expected_intent'], 'actual_intent': actual_intent,
            'intent_ok': intent_ok, 'output_language': output_language,
            'expected_lang': row['expected_lang'], 'language_ok': language_ok,
            'expected_status': expected_status, 'actual_status': actual_status,
            'status_ok': status_ok, 'reason_code': rec.get('reason_code'),
            'diagnosis': diagnosis, 'interrupted': rec.get('interrupted'),
            'error': rec.get('error'),
            'warnings': (rec.get('final') or {}).get('warnings') or [],
            'plan_tasks': [{'id': t.get('id'), 'type': t.get('type'), 'categories': t.get('categories'),
                            'query_zh': t.get('query_zh')} for t in tasks],
            'constraints': rec.get('constraints'), 'planned_categories': planned_categories,
            'planned_types': planned_types, 'expected_libs': expected_libs, 'libs_ok': libs_ok,
            'expected_tasks': task_spec, 'task_count': len(tasks), 'tasks_ok': tasks_ok,
            'task_split_ok': task_split_ok,
            'required_facts': row['required_facts'],
            'required_group_total': len(required_groups),
            'required_group_covered': sum(1 for x in evidence_cov if x),
            'evidence_coverage': round(sum(1 for x in evidence_cov if x) / len(required_groups), 3) if required_groups else None,
            'answer_must': row['answer_must'],
            'answer_group_total': len(answer_groups),
            'answer_group_covered': sum(1 for x in answer_cov if x),
            'answer_complete': answer_complete, 'wrong_refusal': wrong_refusal,
            'normal_refusal': normal_refusal,
            'fact_supported': supported, 'support_issues': support_issues,
            'cited_ids': cited_ids, 'approved_ids': approved_ids,
            'answer': answer, 'answer_chars': len(answer),
            'paragraphs': rec.get('paragraphs') or [],
            'source_ids': [s.get('id') for s in sources],
            'source_count': len(sources), 'sources': source_brief(sources),
            'elapsed': rec.get('elapsed'), 'first_visible_time': rec.get('first_visible_time'),
            'total_time': rec.get('total_time'), 'llm_calls': rec.get('llm_calls'),
            'metrics': {k: v for k, v in (rec.get('metrics') or {}).items() if k != 'calls'},
            'calls': rec.get('calls') or [],
            'request_id': rec.get('request_id'),
            'diagnosis_category': diagnosis.get('category') if isinstance(diagnosis, dict) else None,
            'supplement_triggered': bool(supplement_entries),
            'supplement_added': any(isinstance(t, dict) and t.get('added') for t in supplement_entries),
            'supplement_trace': [t for t in supplement_entries if isinstance(t, dict)][:4],
            'answer_result_status': (rec.get('answer_result') or {}).get('status'),
            'supported_task_ids': approved_full,
        }
        rows_out.append(result)

    # ---------- aggregate metrics ----------
    answerable_rows = [r for r in rows_out if r['expected_status'] == 'answer']
    answered_answerable = [r for r in answerable_rows if r['actual_status'] == 'answer']
    refusal_expected = [r for r in rows_out if r['expected_status'] in ('refuse', 'clarify')]
    intent_correct = sum(r['intent_ok'] for r in rows_out)
    task_complete = sum(r['task_split_ok'] for r in answerable_rows)
    total_groups = sum(r['required_group_total'] for r in answerable_rows)
    covered_groups = sum(r['required_group_covered'] for r in answerable_rows)
    all_groups_questions = sum(1 for r in answerable_rows
                               if r['required_group_total'] and r['required_group_covered'] == r['required_group_total'])
    wrong_refusals = [r for r in answerable_rows if r['wrong_refusal']]
    answered_for_complete = sum(1 for r in answerable_rows if r['actual_status'] == 'answer')
    complete_count = sum(r['answer_complete'] for r in answerable_rows)
    support_count = sum(r['fact_supported'] for r in answered_answerable)
    normal_refusal_matched = sum(r['normal_refusal'] for r in refusal_expected)
    answer_latencies = [r['first_visible_time'] for r in answered_answerable if r['first_visible_time'] is not None]
    all_total = [r['elapsed'] for r in rows_out]
    answer_total = [r['elapsed'] for r in answered_answerable]
    calls_answer = [r['llm_calls'] for r in answered_answerable if isinstance(r['llm_calls'], (int, float))]
    calls_all = [r['llm_calls'] for r in rows_out if isinstance(r['llm_calls'], (int, float))]
    summary = {
        'run': args.run, 'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'cases_file': str(Path(args.cases)), 'jobs': args.jobs,
        'sample_count': len(rows_out), 'answerable_count': len(answerable_rows),
        'refusal_or_clarify_expected_count': len(refusal_expected),
        'status_counts': dict(Counter(r['actual_status'] for r in rows_out)),
        'diagnosis_counts': dict(Counter(str(r['diagnosis_category']) for r in rows_out)),
        'intent_accuracy': {'correct': intent_correct, 'total': len(rows_out),
                            'rate': round(intent_correct / len(rows_out), 4) if rows_out else None},
        'task_split_completeness': {'complete': task_complete, 'total': len(answerable_rows),
                                    'rate': round(task_complete / len(answerable_rows), 4) if answerable_rows else None},
        'valid_evidence_recall': {'covered_groups': covered_groups, 'total_groups': total_groups,
                                  'rate': round(covered_groups / total_groups, 4) if total_groups else None,
                                  'questions_all_groups': all_groups_questions,
                                  'questions_total': len(answerable_rows),
                                  'question_rate': round(all_groups_questions / len(answerable_rows), 4) if answerable_rows else None},
        'audit_false_rejection_rate': {'wrong_refusals': len(wrong_refusals), 'answerable_total': len(answerable_rows),
                                       'rate': round(len(wrong_refusals) / len(answerable_rows), 4) if answerable_rows else None,
                                       'wrong_refusal_ids': [r['id'] for r in wrong_refusals]},
        'answer_completeness': {'complete': complete_count, 'total': len(answerable_rows),
                                'rate': round(complete_count / len(answerable_rows), 4) if answerable_rows else None,
                                'answered': answered_for_complete},
        'fact_support_rate': {'supported': support_count, 'answered_total': len(answered_answerable),
                              'rate': round(support_count / len(answered_answerable), 4) if answered_answerable else None,
                              'support_issue_rows': [r['id'] for r in answered_answerable if not r['fact_supported']]},
        'legitimate_refusal_rate': {'matched': normal_refusal_matched, 'total': len(refusal_expected),
                                    'rate': round(normal_refusal_matched / len(refusal_expected), 4) if refusal_expected else None,
                                    'wrong_refusal_rate_among_answerable': round(len(wrong_refusals) / len(answerable_rows), 4) if answerable_rows else None},
        'language_accuracy': {'correct': sum(r['language_ok'] for r in rows_out), 'total': len(rows_out)},
        'first_paragraph_latency_seconds': stats(answer_latencies),
        'total_latency_seconds': stats(all_total),
        'answer_total_latency_seconds': stats(answer_total),
        'avg_llm_calls_all': round(statistics.mean(calls_all), 2) if calls_all else None,
        'avg_llm_calls_answer': round(statistics.mean(calls_answer), 2) if calls_answer else None,
        'avg_sources_answer': round(statistics.mean([r['source_count'] for r in answered_answerable]), 2) if answered_answerable else None,
        'supplement_cases': [{'id': r['id'], 'triggered': r['supplement_triggered'],
                              'added': r['supplement_added']} for r in rows_out if r['supplement_triggered']],
        'category_breakdown': {},
    }
    for category in sorted({r['category'] for r in rows_out}):
        subset = [r for r in rows_out if r['category'] == category]
        summary['category_breakdown'][category] = {
            'n': len(subset), 'intent_ok': sum(r['intent_ok'] for r in subset),
            'statuses': dict(Counter(r['actual_status'] for r in subset)),
            'complete': sum(bool(r['answer_complete']) for r in subset),
            'supported': sum(bool(r['fact_supported']) for r in subset),
            'wrong_refusals': sum(bool(r['wrong_refusal']) for r in subset),
            'legit_refusal_matched': sum(bool(r['normal_refusal']) for r in subset),
        }

    # ---------- write outputs ----------
    with jsonl_path.open('w', encoding='utf-8') as handle:
        for row in rows_out:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')
    summary_path = out_dir / (args.run + '_summary.json')
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    csv_path = out_dir / (args.run + '_per_question.csv')
    columns = ['id', 'session', 'category', 'query', 'expected_intent', 'actual_intent', 'intent_ok',
               'expected_status', 'actual_status', 'status_ok', 'expected_lang', 'output_language', 'language_ok',
               'plan_tasks', 'planned_categories', 'expected_libs', 'libs_ok', 'expected_tasks', 'task_count',
               'tasks_ok', 'task_split_ok', 'required_group_total', 'required_group_covered', 'evidence_coverage',
               'answer_group_total', 'answer_group_covered', 'answer_complete', 'wrong_refusal',
               'normal_refusal', 'fact_supported', 'support_issues', 'reason_code', 'diagnosis_category', 'warnings',
               'supplement_triggered', 'supplement_added', 'elapsed', 'first_visible_time', 'total_time',
               'llm_calls', 'source_count', 'cited_ids', 'answer_chars', 'answer']
    with csv_path.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        for row in rows_out:
            flat = dict(row)
            for key in ('plan_tasks', 'planned_categories', 'expected_libs', 'support_issues', 'cited_ids', 'warnings'):
                flat[key] = json.dumps(flat.get(key), ensure_ascii=False)
            for key in ('query', 'answer'):
                if isinstance(flat.get(key), str) and flat[key].lstrip().startswith(('=', '@', '+', '-')):
                    flat[key] = "'" + flat[key]
            writer.writerow(flat)
    print('saved', jsonl_path)
    print('saved', summary_path)
    print('saved', csv_path)
    print(json.dumps({k: summary[k] for k in (
        'sample_count', 'status_counts', 'intent_accuracy', 'task_split_completeness',
        'valid_evidence_recall', 'audit_false_rejection_rate', 'answer_completeness',
        'fact_support_rate', 'legitimate_refusal_rate', 'first_paragraph_latency_seconds',
        'total_latency_seconds', 'avg_llm_calls_answer', 'supplement_cases')}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('run', help='Run name, e.g. after01')
    parser.add_argument('--cases', default=str(Path(__file__).with_name('independent_eval_cases.tsv')))
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--out-dir', default=None)
    parser.add_argument('--allow-overwrite', action='store_true')
    asyncio.run(run(parser.parse_args()))
