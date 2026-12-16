"""Compare two check_opus JSONL runs (e.g. baseline vs after refactor)."""
import argparse
import json
import statistics
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(path):
    rows = [json.loads(line) for line in Path(path).read_text('utf-8').splitlines() if line.strip()]
    if len({str(r['id']) + str(r.get('session', '')) for r in rows}) != len(rows):
        # duplicate IDs across sessions are not expected in opus probes
        raise ValueError('Duplicate IDs in ' + str(path))
    return {r['id']: r for r in rows}


def med(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return round(statistics.median(values), 2) if values else None


def mean(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return round(statistics.mean(values), 2) if values else None


def summarize(rows):
    values = list(rows.values())
    by_target = {}
    for target in ('answer', 'refuse', 'clarify'):
        subset = [r for r in values if r['target'] == target]
        by_target[target] = {
            'n': len(subset),
            'statuses': dict(Counter(r['status'] for r in subset)),
        }
    answer_target = [r for r in values if r['target'] == 'answer']
    answered = [r for r in values if r['status'] == 'answer']
    wrong_refusal = [r for r in answer_target if r['status'] in ('refuse', 'clarify')]
    answer_success = [r for r in answer_target if r['status'] == 'answer' and not r.get('issues')]
    refusal_expected = [r for r in values if r['target'] in ('refuse', 'clarify')]
    normal_refusal = [r for r in refusal_expected
                      if r['status'] == r['target'] and not r.get('issues')]
    return {
        'n': len(values),
        'status_counts': dict(Counter(r['status'] for r in values)),
        'target_counts': dict(Counter(r['target'] for r in values)),
        'by_target': by_target,
        'issues_count': dict(Counter(str(tuple(r.get('issues') or [])) for r in values)),
        'reason_counts': dict(Counter(str(r.get('reason')) for r in values)),
        'protocol_correct': sum(not r.get('issues') for r in values),
        'status_matches_target': sum(r['status'] == r['target'] for r in values),
        'target_and_protocol_correct': sum(r['status'] == r['target'] and not r.get('issues') for r in values),
        'answer_target_n': len(answer_target),
        'answer_target_success': len(answer_success),
        'answer_target_success_ids': sorted(r['id'] for r in answer_success),
        'wrong_refusal_count': len(wrong_refusal),
        'wrong_refusal_ids': sorted(r['id'] for r in wrong_refusal),
        'wrong_refusal_statuses': {r['id']: r['status'] for r in wrong_refusal},
        'normal_refusal_count': len(normal_refusal),
        'normal_refusal_total': len(refusal_expected),
        'normal_refusal_rate': round(len(normal_refusal) / len(refusal_expected), 4) if refusal_expected else None,
        'interrupted': sum(r['status'] == 'interrupted' for r in values),
        'errors': sum(r['status'] == 'error' for r in values),
        'median_elapsed_all': med(r['elapsed'] for r in values),
        'median_elapsed_answer': med(r['elapsed'] for r in answered),
        'median_first_answer': med(r.get('first') for r in answered),
        'mean_first_answer': mean(r.get('first') for r in answered),
        'avg_calls_all': mean(len(r.get('calls') or []) for r in values),
        'avg_calls_answer': mean(len(r.get('calls') or []) for r in answered),
        'median_first_all': med(r.get('first') for r in values),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('baseline')
    parser.add_argument('after')
    parser.add_argument('--json-out', default=str(ROOT / 'reports' / 'opus_compare.json'))
    args = parser.parse_args()
    base, after = load(args.baseline), load(args.after)
    if set(base) != set(after):
        raise ValueError('ID sets differ: %s' % sorted(set(base) ^ set(after)))
    for key in base:
        if base[key]['query'] != after[key]['query']:
            raise ValueError('Query differs for id %s' % key)
    diff = []
    for key in sorted(base, key=str):
        b, a = base[key], after[key]
        diff.append({
            'id': key, 'query': b['query'], 'target': b['target'],
            'expected_intent': b.get('expected'),
            'baseline_status': b['status'], 'after_status': a['status'],
            'baseline_reason': b.get('reason'), 'after_reason': a.get('reason'),
            'baseline_issues': b.get('issues') or [], 'after_issues': a.get('issues') or [],
            'baseline_elapsed': b.get('elapsed'), 'after_elapsed': a.get('elapsed'),
            'baseline_first': b.get('first'), 'after_first': a.get('first'),
            'baseline_calls': len(b.get('calls') or []), 'after_calls': len(a.get('calls') or []),
            'status_changed': b['status'] != a['status'],
            'baseline_answer_chars': len(b.get('answer') or ''),
            'after_answer_chars': len(a.get('answer') or ''),
            'baseline_issues_changed': (b.get('issues') or []) != (a.get('issues') or []),
        })
    payload = {'baseline_file': str(Path(args.baseline)), 'after_file': str(Path(args.after)),
               'baseline': summarize(base), 'after': summarize(after), 'diff': diff}
    Path(args.json_out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'baseline': payload['baseline'], 'after': payload['after']},
                     ensure_ascii=False, indent=2))
    print('saved', args.json_out)


if __name__ == '__main__':
    main()
