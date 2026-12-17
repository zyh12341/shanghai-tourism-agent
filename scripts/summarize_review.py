"""Summarize complete paired runs without choosing the best retry per case."""
import argparse
import csv
import json
import statistics
from collections import Counter
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
REPORTS=ROOT/'reports'


def load(name):
    return [json.loads(line) for line in (REPORTS/name).read_text('utf8').splitlines()]


def summary(rows):
    positive=[r for r in rows if r['target']=='answer']
    negative=[r for r in rows if r['target']!='answer']
    completed=[r for r in positive if r['status']=='answer']
    def med(values):
        values=[v for v in values if isinstance(v,(float,int))]
        return round(statistics.median(values),3) if values else None
    return {'n':len(rows),'status':dict(Counter(r['status'] for r in rows)),
            'answer_target':len(positive),'answered':len(completed),
            'refused_or_clarified_positive_ids':[r['id'] for r in positive if r['status'] in ('refuse','clarify')],
            'incomplete_ids':[r['id'] for r in rows if r['status'] in ('interrupted','error')],
            'correct_negative':sum(r['status']==r['target'] for r in negative),'negative_n':len(negative),
            'all_protocol_checks':sum(not r['issues'] for r in rows),
            'all_seconds_median':med([r['elapsed'] for r in rows]),
            'answer_seconds_median':med([r['elapsed'] for r in completed]),
            'first_seconds_median':med([r['first'] for r in completed]),
            'mean_llm_calls':round(statistics.mean(len(r['calls']) for r in rows),3),
            'llm_calls':sum(len(r['calls']) for r in rows),
            'gateway_tokens':sum(c.get('total_tokens') or 0 for r in rows for c in r['calls'])}


def main(before_name='opus_review_before.jsonl',after_name='opus_review_frozen.jsonl'):
    before=load(before_name);after=load(after_name)
    assert len(before)==len(after)==78
    a={r['id']:r for r in before};b={r['id']:r for r in after}
    assert a.keys()==b.keys() and all(a[k]['query']==b[k]['query'] for k in a)
    payload={'before78':summary(before),'after78':summary(after),
             'before72':summary([r for r in before if r['id']<=72]),
             'after72':summary([r for r in after if r['id']<=72])}
    (REPORTS/'REVIEW_COMPARISON.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2),'utf8')
    with (REPORTS/'REVIEW_COMPARISON.csv').open('w',encoding='utf-8-sig',newline='') as f:
        fields=['id','query','target','before','before_reason','after','after_reason','issues','seconds','answer']
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
        for n in sorted(a):
            x,y=a[n],b[n]
            writer.writerow(dict(id=n,query=y['query'],target=y['target'],before=x['status'],before_reason=x['reason'],
                                 after=y['status'],after_reason=y['reason'],issues=', '.join(y['issues']),
                                 seconds=y['elapsed'],answer=y['answer']))
    print(json.dumps(payload,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--before',default='opus_review_before.jsonl')
    parser.add_argument('--after',default='opus_review_frozen.jsonl')
    args=parser.parse_args()
    main(args.before,args.after)
