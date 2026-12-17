"""One compact, pre-generation semantic audit, reusing existing scope/source rules."""
import hashlib
import json
import time
from typing import Annotated, Literal, Optional
from pydantic import Field, model_validator
from core.schemas import StrictModel
from core.answer_schemas import ReasonCode
from core.retrieval_context import task_specs
from tools.route_context import area_links, recommendation_links
from core.llm_client import ServiceError
from core.timing import current_metrics
from core.diagnostics import trace
from .answer_guard import AnswerGuard, GuardOutcome
from .merge_chain import prompt_text


TaskID = Literal['task_1','task_2','task_3','task_4','task_5','task_6']
EvidenceID = Annotated[str, Field(pattern=r'^S[1-9][0-9]*$')]


class EvidenceDecision(StrictModel):
    decision: Literal['allow', 'partial', 'deny', 'clarify']
    reason_code: Optional[ReasonCode] = None
    supported_tasks: dict[TaskID, list[EvidenceID]] = Field(default_factory=dict, description='任务ID映射到来源ID数组，例如task_1对应S1和S3，绝不填写事实句子或引文')
    missing_information: dict[TaskID, str] = Field(default_factory=dict, description='键仍是任务ID，仅原文明示且无法确认的必要事实，用output_language各写一句短句，不含来源编号、没问的服务或对推荐的额外要求')
    rejected_evidence: list[EvidenceID] = Field(default_factory=list)
    clarification: str = Field(default='', max_length=300)

    @model_validator(mode='after')
    def consistent(self):
        if self.decision == 'allow':
            if self.reason_code or self.clarification or not self.supported_tasks:
                raise ValueError('Contradictory allow')
        elif self.decision == 'partial':
            if not self.supported_tasks or not self.missing_information or self.clarification:
                raise ValueError('Partial requires support and an explicit evidence limitation')
        elif self.decision == 'deny':
            if not self.reason_code or self.clarification:
                raise ValueError('Deny requires reason and no clarification')
            if self.reason_code == 'out_of_scope' and self.supported_tasks:
                raise ValueError('Out-of-scope denial cannot carry supported tasks')
        elif not self.clarification or self.supported_tasks:
            raise ValueError('Clarify requires question and no supported tasks')
        return self


class EvidenceGate(AnswerGuard):
    def obvious_scope(self, request, intent, plan):
        reason = self.structural_reason(intent, plan, request)
        if reason:
            return reason
        import re
        # Narrow explicit product exclusions, never a replacement for semantic scope.
        if re.search(r'(?:股票|股市).{0,12}(?:行情|涨|跌|走势|投资)|stock (?:market|price)|写.{0,8}(?:程序|算法)|办理.{0,12}读者证.{0,8}(?:材料|流程|文件)', request.query, re.I):
            return 'out_of_scope'
        # City scope is resolved by the unified parser. Substring matching here
        # incorrectly treats Nanjing Road in Shanghai as travel to Nanjing.
        return None

    def candidates(self, plan, sources):
        clean, excluded = self.filter_sources(sources)
        specs = {task.id: task for task in task_specs(plan)}
        merged = {}
        for item in clean:
            if not item.bindings:
                excluded[item.id] = 'missing_task_binding'; continue
            datasets = {c.dataset_id for c in item.citations}
            valid = True
            for binding in item.bindings:
                spec = specs.get(binding.task_id)
                if not spec or binding.query_zh != spec.query_zh or binding.category not in spec.categories or binding.dataset_id not in datasets:
                    valid = False; break
            if not valid:
                excluded[item.id] = 'invalid_task_binding'; continue
            cities = [c.metadata.get('city') for c in item.citations if c.metadata.get('city')]
            if cities and all(str(city).lower().strip() not in ('上海', '上海市', 'shanghai') for city in cities):
                excluded[item.id] = 'wrong_city'; continue
            key = hashlib.sha256(' '.join(item.content.split()).encode()).hexdigest()
            if key not in merged:
                merged[key] = item.model_copy(deep=True)
            else:
                target = merged[key]
                for binding in item.bindings:
                    if binding not in target.bindings: target.bindings.append(binding)
                for citation in item.citations:
                    if citation not in target.citations: target.citations.append(citation)
                excluded[item.id] = 'duplicate_of:' + target.id
        return list(merged.values()), excluded

    def _audit_context(self, request, intent, plan, clean, history, parsed_intent, evidence_origin, pre_retrieval, specs):
        context = {'original_query': request.query, 'output_language': intent.output_language,
                   'intent': intent.intent, 'entities': plan.entities if plan else [],
                   'constraints': plan.constraints.model_dump(exclude_defaults=True) if plan else {},
                   'tasks': [t.model_dump(exclude_defaults=True) for t in specs],
                   'history': [m['content'] for m in history[-4:] if m.get('role') == 'user'],
                   'stage': 'pre_retrieval' if pre_retrieval else 'post_retrieval',
                   'evidence_origin': evidence_origin}
        if not pre_retrieval:
            context['evidence'] = [{'id': s.id, 'content': s.content,
                                    'sources': [{'title': c.document, 'url': c.url,
                                                 'metadata': {k: v for k, v in c.metadata.items()
                                                              if k in ('published_at','updated_at','observed_at','valid_until','entity_id')}}
                                                for c in s.citations],
                                    'candidate_task_ids': list(dict.fromkeys(b.task_id for b in s.bindings))}
                                   for s in clean]
        return context

    async def evaluate(self, request, intent, plan, sources, history, warnings,
                       parsed_intent=None, evidence_origin='dify', pre_retrieval=False):
        metrics = current_metrics.get()
        start = time.perf_counter()
        reason = self.obvious_scope(request, intent, plan)
        if reason:
            trace('audit', phase='program', decision='refuse', reason_code=reason, candidates=0, source_count=len(sources or []))
            return GuardOutcome('refuse', reason, debug={'structural_gate': reason})
        if pre_retrieval and intent.needs_clarification and (
                not plan or not plan.tasks or 'intent_parser:grounding_clarification' in warnings):
            # Use the parser clarification directly, including its safe grounding fallback.
            trace('audit', phase='program', decision='clarify', reason_code='clarification', candidates=0,
                  source_count=len(sources or []))
            return GuardOutcome('clarify', clarification=plan.clarification if plan else '')
        try:
            clean, excluded = self.candidates(plan, sources) if not pre_retrieval else ([], {})
        except ValueError:
            trace('audit', phase='program', decision='refuse', reason_code='unsupported_information',
                  detail='invalid_source_identity', source_count=len(sources or []))
            return GuardOutcome('refuse', 'unsupported_information', debug={'invalid_source_identity': True})
        finally:
            if metrics: metrics.times['evidence_filter_time'] += time.perf_counter() - start
        specs = task_specs(plan)
        expected = [t.id for t in specs]
        debug = {'excluded_sources': excluded}
        if not pre_retrieval:
            if not specs:
                return GuardOutcome('refuse', 'intent_conflict', debug=debug)
            if not clean:
                reason = 'retrieval_irrelevant' if excluded else 'insufficient_evidence'
                trace('audit', phase='program', decision='refuse', reason_code=reason, candidates=0,
                      excluded_sources=excluded, source_count=len(sources or []))
                return GuardOutcome('refuse', reason, debug=debug)
            missing = [t.id for t in specs if not any(b.task_id == t.id for source in clean for b in source.bindings)]
            if missing and len(missing) == len(specs):
                trace('audit', phase='program', decision='refuse', reason_code='insufficient_evidence',
                      candidates=len(clean), missing_tasks=missing, source_count=len(sources or []))
                return GuardOutcome('refuse', 'insufficient_evidence',
                                    debug={**debug, 'task_without_candidate': True, 'missing_tasks': missing})
            if sum(len(s.content) for s in clean) > self.s.answer_max_evidence_chars:
                trace('audit', phase='program', decision='refuse', reason_code='unsupported_information',
                      detail='evidence_context_too_large', candidates=len(clean), source_count=len(sources or []))
                return GuardOutcome('refuse', 'unsupported_information',
                                    debug={**debug, 'evidence_context_too_large': True})
        context = self._audit_context(request, intent, plan, clean, history, parsed_intent, evidence_origin, pre_retrieval, specs)
        if not pre_retrieval:
            links = recommendation_links(specs, plan.entities, clean) if plan else {}
            if links:
                context['relationship_hints'] = links
                context['evidence'].sort(key=lambda row: row['id'] not in links)
                debug['relationship_candidates'] = list(links)
            if plan and plan.constraints.duration_days:
                links = area_links(clean)
                if links:
                    context['area_links'] = links
        started = time.perf_counter()
        try:
            decision = await self.llm.structured('evidence_audit', [
                {'role': 'system', 'content': prompt_text('evidence_audit_system.md')},
                {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}], EvidenceDecision)
        except ServiceError as error:
            if error.code != 'llm_schema_invalid':
                raise
            trace('audit', phase='llm', decision='error', reason_code='invalid_audit_json',
                  duration=round(time.perf_counter() - started, 3))
            return GuardOutcome('refuse', 'unsupported_information', debug={**debug, 'invalid_audit_json': True})
        ids = {s.id: s for s in clean}
        # Rejected evidence is advisory bookkeeping: an ID that is not even a
        # candidate (typo, already-filtered source, or hallucinated reference)
        # must not veto an otherwise approved answer. Valid rejections still
        # exclude evidence from support exactly as before.
        rejected = [sid for sid in decision.rejected_evidence if sid in ids]
        dropped_rejected = [sid for sid in decision.rejected_evidence if sid not in ids]
        if dropped_rejected:
            trace('audit', phase='sanitize_rejected', dropped=dropped_rejected)
        # Validate any partial support claims so they can inform a targeted supplement safely.
        partial = {}
        for task, references in (decision.supported_tasks or {}).items():
            if task in expected and isinstance(references, list):
                partial[task] = sorted({sid for sid in references if sid in ids and sid not in set(rejected)
                                        and any(b.task_id == task for b in ids[sid].bindings)})
        debug.update(evidence_decision=decision.model_dump(), supported_tasks=partial,
                     missing_information=decision.missing_information,
                     rejected_evidence=rejected, candidate_count=len(clean))
        if dropped_rejected:
            debug['dropped_rejected_evidence'] = dropped_rejected
        trace('audit', phase='llm', decision=decision.decision, reason_code=decision.reason_code,
              supported_tasks=partial, missing_information=decision.missing_information,
              rejected_evidence=rejected, candidates=len(clean), prompt_chars=len(json.dumps(context, ensure_ascii=False)),
              duration=round(time.perf_counter() - started, 3),
              evidence_preview=[{'id': row['id'], 'tasks': row.get('candidate_task_ids')} for row in context.get('evidence', [])])
        if decision.decision == 'clarify':
            if pre_retrieval:
                return GuardOutcome('clarify', clarification=decision.clarification, debug=debug)
            # Post-retrieval clarification without missing user info is not a valid way to hide a retrieval failure.
            return GuardOutcome('clarify', clarification=decision.clarification, debug=debug)
        if decision.decision == 'deny' and (not any(partial.values()) or not decision.missing_information
                                          or decision.reason_code in ('out_of_scope', 'intent_conflict')):
            if pre_retrieval and decision.reason_code == 'out_of_scope':
                return GuardOutcome('refuse', 'intent_conflict' if intent.intent == 'invalid' else 'out_of_scope', debug=debug)
            debug['missing_tasks'] = [task for task in expected if not partial.get(task)]
            return GuardOutcome('refuse', decision.reason_code, debug=debug)
        if pre_retrieval:
            return GuardOutcome('refuse', 'intent_conflict', debug=debug)
        # Sanitise the auditor's support mapping deterministically instead of
        # failing the whole answer on one stray reference: an audit may list an
        # evidence ID that is bound to another task, unknown, or rejected.  Only
        # references bound to the task in question can approve evidence.
        rejected_set = set(rejected)
        support, dropped = {}, {}
        for task in expected:
            valid = []
            for sid in (decision.supported_tasks.get(task) or []):
                if (sid in ids and sid not in rejected_set
                        and any(b.task_id == task for b in ids[sid].bindings)):
                    if sid not in valid:
                        valid.append(sid)
                else:
                    dropped.setdefault(task, []).append(sid)
            if valid:
                support[task] = set(valid)
        missing = [task for task in expected if task not in support]
        limitations = {k: v for k, v in decision.missing_information.items() if k in expected}
        limitations.update({k: limitations.get(k, '该项需求尚缺可核验证据') for k in missing})
        if missing and not support:
            debug['missing_tasks'] = missing
            debug['dropped_support_references'] = dropped
            trace('audit', phase='sanitize', decision='deny', reason_code='insufficient_evidence',
                  dropped=dropped, missing_tasks=missing)
            return GuardOutcome('refuse', 'insufficient_evidence', debug=debug)
        if dropped:
            debug['dropped_support_references'] = dropped
            trace('audit', phase='sanitize', decision='allow', dropped=dropped)
        # Partial support is still an answer, with missing requirements exposed
        # to generation and the API. It never approves an unverified source.
        import re
        if limitations and re.search(r'缺一不可|必须全部满足|only if all|must satisfy all', request.query, re.I):
            return GuardOutcome('refuse', 'insufficient_evidence', debug=debug)
        debug['missing_tasks'] = missing
        debug['partial'] = bool(limitations)
        used = set().union(*support.values())
        return GuardOutcome('proceed', sources=[s for s in clean if s.id in used], support=support,
                            missing=limitations, debug=debug)
