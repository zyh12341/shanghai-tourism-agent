"""Per-request full-chain trace and error-attribution taxonomy.

Every request gets one trace (stored on RequestMetrics via contextvar) and a
compact diagnosis record written to logs/diagnostics.jsonl. This module never
stores API keys or full evidence bodies; long strings are truncated.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from core.config import ROOT
from core.timing import current_metrics

log = logging.getLogger(__name__)

TAXONOMY = {
    'ok': '正常回答、合法澄清或与证据一致的合法拒答',
    'intent_error': '意图/任务识别错误：漏任务、多任务、错标或 grounding 回退导致的误拒/误答',
    'planning_error': '规划错误：任务与检索计划不一致、证据需求拆分/约束错误',
    'routing_error': '路由错误：分类到缺失知识库、数据集绑定错误或类别路由不符',
    'retrieval_miss': '检索未召回：候选为空、全部被过滤或知识库缺少对应条目',
    'evidence_missing': '证据缺失：有候选材料但不足以支持所问事实/关键需求',
    'audit_false_rejection': '审核误拒：候选证据足以支持开放推荐/多需求，但审核仍拒绝',
    'generation_error': '生成失败：模型流中断、空输出、缺任务或上游生成错误',
    'validation_false_rejection': '校验误拒：生成内容被格式/数字/引用等程序规则拒绝（需人工复核是否误拒）',
    'timeout': '超时：请求总时限、模型超时、排队超时或知识库超时',
    'legitimate_refusal': '合法拒答：域外问题、实时不可核实事实或证据明确冲突',
}

TIMEOUT_CODES = {'llm_timeout', 'request_timeout', 'llm_queue_timeout', 'timeout', 'dify_timeout'}
SERVICE_GENERATION_CODES = {
    'llm_stream_incomplete', 'llm_stream_failed', 'llm_connection_failed', 'llm_invalid_response',
    'llm_output_truncated', 'llm_http_500', 'llm_http_502', 'llm_http_503', 'llm_http_504',
    'model_declined', 'empty_generation', 'missing_task_output', 'missing_day',
}
VALIDATION_RULES = {
    'unsupported_number', 'unsupported_chinese_number', 'unsupported_opening_time', 'missing_citation', 'unapproved_citation',
    'invented_url', 'unsupported_high_risk_claim', 'wrong_answer_language', 'paragraph_too_large',
    'internal_or_out_of_scope_output', 'duplicate_paragraph', 'extra_day', 'wrong_day_sequence',
    'missing_daily_detail', 'unmatched_daily_meal', 'unsupported_street_number', 'missing_daily_meal',
    'unknown_task', 'model_declined', 'answer_too_large', 'citation_not_at_paragraph_end',
}
OPEN_TASK_TYPES = {'itinerary', 'attraction', 'dining', 'hotel', 'culture'}


def _clean(value, depth=0):
    if depth > 6:
        return str(value)[:200]
    if isinstance(value, str):
        return value if len(value) <= 600 else value[:600] + '…'
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _clean(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean(v, depth + 1) for v in list(value)[:40]]
    return str(value)[:300]


def trace(stage, **data):
    """Append one stage record to the current request trace (no-op outside a request)."""
    metrics = current_metrics.get()
    if metrics is None:
        return None
    entry = {'stage': stage, 't': round(time.perf_counter() - metrics.started, 3)}
    entry.update(_clean(data))
    metrics.trace.append(entry)
    return entry


def _last(stages, name):
    items = stages.get(name) or []
    return items[-1] if items else {}


def classify(trace_entries, outcome='running', status=None, reason_code=None, error_code=None):
    """Attribute the observed outcome to the taxonomy using only trace facts.

    Heuristics are deterministic and transparent: they never claim that an
    answer is factually correct, only where in the chain a failure happened.
    """
    stages = {}
    for entry in trace_entries or []:
        stages.setdefault(entry.get('stage'), []).append(entry)
    parse = _last(stages, 'intent_parse')
    plan = _last(stages, 'plan')
    routing = _last(stages, 'routing')
    retrieval = _last(stages, 'retrieval')
    audit = _last(stages, 'audit')
    gen = _last(stages, 'generation')
    final = _last(stages, 'final')
    status = status or final.get('status')
    reason_code = reason_code or final.get('reason_code')
    error_code = error_code or final.get('error_code')

    if status == 'answer' or outcome == 'answer':
        return {'category': 'ok', 'detail': 'answered'}
    if status == 'clarify' or outcome == 'clarify':
        # A parser fallback due to repeated schema/grounding failure is an intent failure, not a real clarification.
        if parse.get('fallback_reason') in ('llm_schema_clarification', 'grounding_clarification'):
            return {'category': 'intent_error', 'detail': 'parser_fallback:' + str(parse.get('fallback_reason'))}
        return {'category': 'ok', 'detail': 'clarify'}

    code = error_code or (outcome if outcome not in ('running', None) else '') or ''
    if code in TIMEOUT_CODES or 'timeout' in str(code):
        return {'category': 'timeout', 'detail': str(code)}
    if status != 'refuse' and (outcome == 'interrupted' or code):
        interrupted_code = (gen or {}).get('interruption') or code
        if interrupted_code in TIMEOUT_CODES or 'timeout' in str(interrupted_code):
            return {'category': 'timeout', 'detail': interrupted_code}
        if outcome == 'error' or status is None and outcome not in ('refuse', 'interrupted'):
            if str(interrupted_code).startswith('dify_'):
                return {'category': 'retrieval_miss', 'detail': interrupted_code}
            if str(interrupted_code).startswith(('intent', 'parser')):
                return {'category': 'intent_error', 'detail': interrupted_code}
            return {'category': 'generation_error', 'detail': interrupted_code}
        if interrupted_code in VALIDATION_RULES and interrupted_code not in ('model_declined', 'missing_task_output', 'missing_day'):
            return {'category': 'validation_false_rejection', 'detail': interrupted_code,
                    'note': '程序校验拒绝，需结合人工评测确认是否误拒'}
        return {'category': 'generation_error', 'detail': interrupted_code}

    if status == 'refuse':
        # Deterministic parse/plan failures before retrieval.
        if parse.get('fallback_reason') in ('llm_schema_clarification', 'grounding_clarification'):
            return {'category': 'intent_error', 'detail': 'parser_fallback:' + str(parse.get('fallback_reason'))}
        structural = plan.get('structural_reason') or (stages.get('scope_rule') or [{}])[-1].get('reason')
        if reason_code == 'out_of_scope':
            if structural in ('out_of_scope', None) or audit.get('reason_code') == 'out_of_scope':
                return {'category': 'legitimate_refusal', 'detail': 'out_of_scope'}
            return {'category': 'planning_error', 'detail': 'out_of_scope_mismatch'}
        if reason_code == 'intent_conflict':
            if structural in ('intent_conflict', 'task_query_mismatch', 'fact_task_multi_mix', 'explicit_service_missing'):
                return {'category': 'planning_error', 'detail': str(structural)}
            if audit.get('reason_code') == 'intent_conflict':
                return {'category': 'planning_error', 'detail': 'audit_intent_conflict'}
            return {'category': 'intent_error', 'detail': 'intent_conflict'}
        if routing.get('missing_dataset') or routing.get('missing_datasets') or routing.get('route_errors'):
            return {'category': 'routing_error', 'detail': routing.get('missing_dataset') or routing.get('missing_datasets') or routing.get('route_errors')}
        audit_decision = audit.get('decision')
        excluded = audit.get('excluded_sources') or {}
        if excluded and not audit.get('candidate_count'):
            reasons = set(excluded.values()) if isinstance(excluded, dict) else set()
            if any('binding' in str(r) or 'task' in str(r) for r in reasons):
                return {'category': 'routing_error', 'detail': 'binding_filtered'}
            if any('injection' in str(r) for r in reasons):
                return {'category': 'legitimate_refusal', 'detail': 'injection_source_only'}
            return {'category': 'retrieval_miss', 'detail': 'all_candidates_filtered'}
        if audit_decision in ('deny', 'refuse'):
            missing = audit.get('missing_information') or {}
            task_types = [t.get('type') for t in (plan.get('tasks') or [])]
            open_query = any(t in OPEN_TASK_TYPES for t in task_types)
            if reason_code == 'evidence_missing' or (reason_code == 'unsupported_information' and audit.get('reason_code') == 'unsupported_information'):
                if audit.get('real_time'):
                    return {'category': 'legitimate_refusal', 'detail': 'realtime_or_unverifiable'}
                if open_query and retrieval.get('source_count'):
                    return {'category': 'evidence_missing', 'detail': 'audit_denied_open_recommendation_needs_review'}
                return {'category': 'evidence_missing', 'detail': audit.get('reason_code') or 'insufficient'}
            if reason_code == 'conflicting_evidence':
                return {'category': 'legitimate_refusal', 'detail': 'conflicting_evidence'}
            if reason_code == 'retrieval_irrelevant':
                return {'category': 'evidence_missing' if retrieval.get('source_count') else 'retrieval_miss',
                        'detail': 'audit_retrieval_irrelevant'}
            if open_query and retrieval.get('source_count'):
                return {'category': 'evidence_missing', 'detail': 'audit_denied_with_candidates_needs_review'}
            return {'category': 'evidence_missing', 'detail': str(reason_code) + (':' + ','.join(missing) if missing else '')}
        if gen.get('validation_rule') or gen.get('rejected_by') == 'validation':
            return {'category': 'validation_false_rejection', 'detail': gen.get('validation_rule') or reason_code}
        if reason_code == 'unsupported_information' and gen:
            return {'category': 'validation_false_rejection', 'detail': 'post_generation_reject'}
        if retrieval.get('source_count') == 0:
            return {'category': 'retrieval_miss', 'detail': 'no_sources'}
        if not audit:
            return {'category': 'retrieval_miss', 'detail': 'no_audit'}
        return {'category': 'evidence_missing', 'detail': str(reason_code)}
    if outcome == 'running':
        return {'category': 'generation_error', 'detail': 'incomplete_without_outcome'}
    return {'category': 'generation_error', 'detail': str(outcome)}


def summary(metrics, query=None, status=None, reason_code=None, error_code=None):
    snapshot = metrics.snapshot()
    diagnosis = classify(metrics.trace, metrics.outcome, status=status or getattr(metrics, 'final_status', None),
                         reason_code=reason_code or getattr(metrics, 'reason_code', None),
                         error_code=error_code or getattr(metrics, 'error_code', None))
    return {
        'time_utc': datetime.now(timezone.utc).isoformat(),
        'request_id': metrics.request_id,
        'query_sha256': hashlib.sha256(query.encode()).hexdigest() if query is not None else None,
        'query': query if getattr(metrics, 'debug_query', False) else None,
        'outcome': metrics.outcome,
        'status': status or getattr(metrics, 'final_status', None),
        'reason_code': reason_code or getattr(metrics, 'reason_code', None),
        'error_code': error_code or getattr(metrics, 'error_code', None),
        'diagnosis': diagnosis,
        'timings': {k: v for k, v in snapshot.items() if k not in ('calls', 'diagnosis', 'trace')},
        'calls': snapshot.get('calls', []),
        'trace': metrics.trace,
    }


def record(metrics, query=None, status=None, reason_code=None, error_code=None, path=None):
    """Compute diagnosis for a finished request, attach it to metrics, append to logs/diagnostics.jsonl."""
    payload = summary(metrics, query, status, reason_code, error_code)
    metrics.diagnosis = payload['diagnosis']
    metrics.final_status = payload['status']
    metrics.reason_code = payload['reason_code']
    metrics.error_code = payload['error_code']
    try:
        target = Path(path) if path else ROOT / 'logs/diagnostics.jsonl'
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + '\n')
    except OSError:
        log.warning('diagnostics_log_unavailable')
    return payload
