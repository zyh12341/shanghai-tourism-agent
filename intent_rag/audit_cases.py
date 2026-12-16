"""Deterministic provenance, slot and task checks on machine cases. No test data read."""
import json
import re
from collections import Counter
from core.config import ROOT
from intent_rag.schemas import IntentCase
from intent_rag.grounding import preserve_time_precision
from core.schemas import Constraints


def main():
    folder=ROOT/'intent_rag/data'
    cases=[json.loads(s) for s in (folder/'cases.jsonl').read_text(encoding='utf-8').splitlines()]
    pending=[json.loads(s) for s in (folder/'pending_review.jsonl').read_text(encoding='utf-8').splitlines()]
    training={r['id']:r for r in [json.loads(s) for s in (ROOT/'training/intent_classifier/data/final/v4/train_weak.jsonl').read_text(encoding='utf-8').splitlines()]}
    focus=[json.loads(s) for s in (ROOT/'training/intent_classifier/reports/diagnostics/initial_v4_20261210_01/training_label_review.jsonl').read_text(encoding='utf-8').splitlines()]
    blocked={training[r['id']]['leakage_group_id'] for r in focus}
    # Field evidence occasionally arrives indexed by each list item rather than the
    # enclosing field. Canonicalize only when every item already has an exact quote.
    rescued=[];still_pending=[]
    for r in pending:
        flags=r.get('risk_flags',[])
        if flags and all(f.startswith('unsupported_constraint:') for f in flags) and 'tasks' in r:
            evidence=r['source'].get('constraint_evidence',{});ok=True
            for flag in flags:
                field=flag.split(':',1)[1];value=r['constraints'].get(field)
                items=list(value.values()) if isinstance(value,dict) else (value if isinstance(value,list) else [])
                if not items or not all(isinstance(v,str) and ((v in r['query']) or (evidence.get(v) and evidence[v] in r['query'])) for v in items):ok=False;break
                evidence[field]=r['query']
            if ok:
                r['source']['constraint_evidence']=evidence;r['source']['evidence_key_normalization']='all_items_had_original_quotes'
                r['risk_flags']=[];r['review_status']='machine_verified';rescued.append(r);continue
        still_pending.append(r)
    pending=still_pending;cases+=rescued
    kept=[];changes=[];seen=set()
    for r in cases:
        query=r['query'];flags=[]
        source_id=r['source'].get('record_id')
        if source_id:
            original=training[source_id]
            assert query==original['text']
            assert original['record_role']=='training_candidate' and original['review_status']=='machine_verified'
            if original['leakage_group_id'] in blocked:flags.append('diagnostic_boundary_family_excluded')
        elif r['source']['dataset']!='user_requested_minimal_contrast':raise ValueError('Unapproved source')
        if query in seen:flags.append('duplicate_query')
        seen.add(query)
        if r['id']=='v4:5223c64a5654bfc14152':flags.append('multiple_objective_attributes_incorrect_multi_label')
        if r['id']=='v4:2d52fb29136caadbbfc9':flags.append('booking_execution_and_quantity_not_safely_represented')
        if r['id']=='v4:1bd465fc60e0a097f6af':
            r['entities']=[s.replace('上海博物馆','博物馆') for s in r['entities']]
            for task in r['tasks']:task['query_zh']=task['query_zh'].replace('上海博物馆','博物馆')
            changes.append({'id':r['id'],'field':'entities_and_query','reason':'generic_museum_is_not_named_Shanghai_Museum'})
        # Default Shanghai scope is not an explicitly extracted user entity.
        if '上海' in r['entities'] and not re.search(r'上海|Shanghai',query,re.I):
            r['entities'].remove('上海');changes.append({'id':r['id'],'field':'entities','reason':'remove_implicit_default_scope_entity'})
        for task in r['tasks']:
            if re.search(r'酒店|旅馆|宾馆|hotel',query,re.I) and re.search(r'退房|checkout|check.out|住宿政策',task['query_zh'],re.I) and task['categories']!=['hotels']:
                task['categories']=['hotels'];changes.append({'id':r['id'],'field':'categories','reason':'hotel_policy_targets_hotels_not_guides'})
            if re.search(r'老人|老年',task['query_zh']) and not re.search(r'老人|老年|elderly|senior',query,re.I):flags.append('inferred_age')
            if re.search(r'附近|周边',task['query_zh']) and not re.search(r'附近|周边|near|around|close to',query,re.I):flags.append('unrequested_nearby')
            if re.search(r'交通便利|位置便利|交通方便',task['query_zh']) and not re.search(r'便利|方便|便捷|easy to reach|easy access|convenient',query,re.I):flags.append('unrequested_access_preference')
            if re.search(r'是否开放|是否开门|开放时间|几点开',task['query_zh']) and not re.search(r'开门|开放|几点|营业|opening|open|hours|last admission',query,re.I):flags.append('unrequested_opening_fact')
        if flags:
            r['risk_flags']=list(set(r.get('risk_flags',[])+flags));r['review_status']='pending_human';pending.append(r)
        else:
            r['retrieval_queries_zh']=[t['query_zh'] for t in r['tasks']]
            constraints=Constraints.model_validate(r['constraints'])
            evidence=r['source'].setdefault('constraint_evidence',{})
            time_changes=preserve_time_precision(constraints,evidence,r['query'])
            r['constraints']=constraints.model_dump()
            changes.extend({'id':r['id'],'field':'constraints','reason':reason} for reason in time_changes)
            r['source']['rule_audit']='provenance_quotes_scope_and_task_categories_v1'
            priorities=[]
            if r['intent']=='multi_mix':priorities.append('review_priority_independent_services')
            if r['language']=='mixed':priorities.append('review_priority_language_mix')
            if re.search(r'图书馆|library',query,re.I):priorities.append('review_priority_institution_scope')
            r['risk_flags']=list(dict.fromkeys(r.get('risk_flags',[])+priorities))
            kept.append(IntentCase.model_validate(r).model_dump())
    # Preserve pending inputs once each, preferring the more detailed final review.
    pending=list({r['id']:r for r in pending}.values())
    old_changes=[json.loads(s) for s in (folder/'rule_corrections.jsonl').read_text(encoding='utf-8').splitlines()] if (folder/'rule_corrections.jsonl').exists() else []
    changes=list({(r['id'],r['field'],r['reason']):r for r in old_changes+changes}.values())
    for name,rows in [('cases.jsonl',kept),('pending_review.jsonl',pending),('rule_corrections.jsonl',changes)]:
        (folder/name).write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows),encoding='utf-8')
    stats={'active_cases':len(kept),'pending':len(pending),'human_approved':sum(r['review_status']=='human_approved' for r in kept),
           'labels':dict(Counter(r['intent'] for r in kept)),'languages':dict(Counter(r['language'] for r in kept)),
           'semantic_groups':len({r['semantic_group_id'] for r in kept}),'rule_corrections':len(changes),
           'frozen_test_or_dev_files_read':False,'source_ids_checked_against_training_only':True}
    (folder/'AUDIT_REPORT.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(stats))


if __name__=='__main__':main()
