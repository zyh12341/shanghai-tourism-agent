"""Summarize existing runs locally. No API calls, no selection of best outcomes."""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from statistics import median

REPORTS = Path(__file__).resolve().parents[1] / 'reports'


def summarize(runs):
    fields = ['run', 'id', 'query', 'expected', 'intent', 'target', 'status', 'issues',
              'reason', 'elapsed', 'first', 'source_count', 'warnings', 'retrieval', 'answer']
    latest = {}
    output = []
    for run in runs:
        rows = sorted((json.loads(line) for line in
                       (REPORTS / ('opus_' + run + '.jsonl')).read_text('utf8').splitlines()),
                      key=lambda row: row['id'])
        if len({row['id'] for row in rows}) != len(rows):
            raise ValueError('Duplicate ID in run ' + run)
        for row in rows:
            old = latest.get(row['id'])
            if old and any(old[k] != row[k] for k in ['query', 'expected', 'target']):
                raise ValueError('Different test cases with same ID')
            latest[row['id']] = row
            output.append(dict(row, run=run, issues=', '.join(row['issues']),
                               warnings=', '.join(row['warnings']),
                               retrieval=' | '.join(t['query_zh'] for t in row['tasks'])))
        print(run, len(rows), Counter(row['status'] for row in rows))
    with (REPORTS / 'OPUS_EVALUATION.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        for row in output:
            for field in fields:
                if isinstance(row[field], str) and row[field].lstrip().startswith(('=', '@', '+', '-')):
                    row[field] = "'" + row[field]
            writer.writerow(row)
    print('Last observation per question (not a fresh full run)')
    for target in ['answer', 'refuse', 'clarify']:
        print(target, Counter(r['status'] for r in latest.values() if r['target'] == target))
    print('All checks passed', sum(not r['issues'] for r in latest.values()), '/', len(latest))
    print('Median seconds', median(row['elapsed'] for row in latest.values()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('runs', nargs='+', help='Run names in chronological order')
    summarize(parser.parse_args().runs)
