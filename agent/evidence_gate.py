"""One compact, pre-generation semantic audit, reusing existing scope/source rules."""
import hashlib
import json
from typing import Literal, Optional
from pydantic import Field, model_validator
from core.schemas import StrictModel
from core.answer_schemas import ReasonCode
from core.retrieval_context import task_specs
from tools.route_context import area_links, recommendation_links
from core.llm_client import ServiceError
from core.timing import current_metrics
from .answer_guard import AnswerGuard, GuardOutcome
from .merge_chain import prompt_text


class EvidenceDecision(StrictModel):
    decision: Literal['allow', 'deny', 'clarify']
    reason_code: Optional[ReasonCode] = None
    supported_tasks: dict[str, list[str]] = Field(default_factory=dict)
    rejected_evidence: list[str] = Field(default_factory=list)
    clarification: str = Field(default='', max_length=300)

    @model_validator(mode='after')
    def consistent(self):
        if self.decision == 'allow':
            if self.reason_code or self.clarification or not self.supported_tasks:
                raise ValueError('Contradictory allow')
        elif self.decision == 'deny':
            if not self.reason_code or self.supported_tasks:
                raise ValueError('Deny requires reason and no supported tasks')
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
        if re.search(r'(?:北京|广州|深圳|杭州|南京|Beijing|Guangzhou|Shenzhen|Hangzhou).{0,12}(?:旅游|游玩|行程|trip|travel|visit)', request.query, re.I) and not re.search(r'像|类似|风格|compare|like',request.query,re.I):
            return 'out_of_scope'
        return None

    def candidates(self, plan, sources):
        clean, excluded = self.filter_sources(sources)
        specs = {task.id: task for task in task_specs(plan)}
        merged = {}
        for item in clean:
            if not item.bindings:
                excluded[item.id] = 'missing_task_binding';continue
            datasets = {c.dataset_id for c in item.citations}
            valid = True
            for binding in item.bindings:
                spec = specs.get(binding.task_id)
                if not spec or binding.query_zh != spec.query_zh or binding.category not in spec.categories or binding.dataset_id not in datasets:
                    valid = False;break
            if not valid:
                excluded[item.id] = 'invalid_task_binding';continue
            cities = [c.metadata.get('city') for c in item.citations if c.metadata.get('city')]
            if cities and all(str(city).lower().strip() not in ('上海', '上海市', 'shanghai') for city in cities):
                excluded[item.id] = 'wrong_city';continue
            key = hashlib.sha256(' '.join(item.content.split()).encode()).hexdigest()
            if key not in merged:
                merged[key] = item.model_copy(deep=True)
            else:
                target = merged[key]
                for binding in item.bindings:
                    if binding not in target.bindings:target.bindings.append(binding)
                for citation in item.citations:
                    if citation not in target.citations:target.citations.append(citation)
                excluded[item.id] = 'duplicate_of:' + target.id
        return list(merged.values()), excluded

    async def evaluate(self, request, intent, plan, sources, history, warnings,
                       parsed_intent=None, evidence_origin='dify', pre_retrieval=False):
        metrics = current_metrics.get()
        start = __import__('time').perf_counter()
        reason = self.obvious_scope(request, intent, plan)
        if reason:return GuardOutcome('refuse', reason, debug={'structural_gate': reason})
        if pre_retrieval and intent.needs_clarification and (
                not plan or not plan.tasks or 'intent_parser:grounding_clarification' in warnings):
            # Use the parser clarification directly, including its safe grounding fallback.
            return GuardOutcome('clarify', clarification=plan.clarification if plan else '')
        try:
            clean, excluded = self.candidates(plan, sources) if not pre_retrieval else ([], {})
        except ValueError:
            return GuardOutcome('refuse', 'unsupported_information', debug={'invalid_source_identity': True})
        finally:
            if metrics:metrics.times['evidence_filter_time'] += __import__('time').perf_counter() - start
        specs = task_specs(plan)
        debug = {'excluded_sources': excluded}
        if not pre_retrieval:
            if not specs:return GuardOutcome('refuse', 'intent_conflict', debug=debug)
            if not clean:
                reason = 'retrieval_irrelevant' if excluded else 'insufficient_evidence'
                return GuardOutcome('refuse', reason, debug=debug)
            if any(not any(b.task_id == t.id for source in clean for b in source.bindings) for t in specs):
                return GuardOutcome('refuse', 'insufficient_evidence', debug={**debug, 'task_without_candidate': True})
            if sum(len(s.content) for s in clean) > self.s.answer_max_evidence_chars:
                return GuardOutcome('refuse', 'unsupported_information', debug=debug)
        context = {'original_query': request.query, 'output_language': intent.output_language,
                   'intent': intent.intent, 'entities': plan.entities if plan else [],
                   'constraints': plan.constraints.model_dump(exclude_defaults=True) if plan else {},
                   'tasks': [t.model_dump(exclude_defaults=True) for t in specs],
                   'history': [m for m in history[-4:] if m.get('role') == 'user'],
                   'evidence': [{'id': s.id, 'content': s.content,
                                 'titles': list(dict.fromkeys(c.document for c in s.citations)),
                                 'metadata': [c.metadata for c in s.citations],
                                 'candidate_task_ids': list(dict.fromkeys(b.task_id for b in s.bindings))} for s in clean],
                   'stage': 'pre_retrieval' if pre_retrieval else 'post_retrieval', 'evidence_origin': evidence_origin}
        links = recommendation_links(specs,plan.entities,clean) if plan else {}
        if links:
            context['relationship_hints'] = links
            context['evidence'].sort(key=lambda row: row['id'] not in links)
            debug['relationship_candidates'] = list(links)
        if plan and plan.constraints.duration_days:
            links = area_links(clean)
            if links:
                context['area_links'] = links
        try:
            async def assess():
                return await self.llm.structured('evidence_audit', [
                    {'role': 'system', 'content': prompt_text('evidence_audit_system.md')},
                    {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}], EvidenceDecision)
            decision = await assess()
            hints = context.get('relationship_hints',{})
            if (hints and intent.intent=='doc_guide' and decision.decision=='deny'
                    and decision.reason_code in ('retrieval_irrelevant','insufficient_evidence')
                    and (not metrics or metrics.remaining()>12)):
                debug['first_denial'] = decision.reason_code
                context['evidence'] = [row for row in context['evidence'] if row['id'] in hints]
                context['scope_check'] = '仅核验这些地点关系能否支持原始建议。不能推断路程，若不支持或缺少明确要求仍拒绝。'
                decision = await assess()
                if decision.decision=='allow' and any(not set(ids)<=set(hints) for ids in decision.supported_tasks.values()):
                    return GuardOutcome('refuse','unsupported_information',debug=debug)
        except ServiceError as error:
            if error.code != 'llm_schema_invalid':raise
            return GuardOutcome('refuse', 'unsupported_information', debug={**debug, 'invalid_audit_json': True})
        debug['evidence_decision'] = decision.model_dump()
        ids = {s.id: s for s in clean}
        if not set(decision.rejected_evidence) <= set(ids):return GuardOutcome('refuse', 'unsupported_information', debug=debug)
        if decision.decision == 'clarify':
            return GuardOutcome('clarify', clarification=decision.clarification, debug=debug)
        if decision.decision == 'deny':return GuardOutcome('refuse', decision.reason_code, debug=debug)
        if pre_retrieval:return GuardOutcome('refuse', 'intent_conflict', debug=debug)
        expected = {t.id for t in specs}
        if set(decision.supported_tasks) != expected:return GuardOutcome('refuse', 'insufficient_evidence', debug=debug)
        support = {}
        for task, references in decision.supported_tasks.items():
            if not references or len(references) != len(set(references)) or not set(references) <= set(ids) or set(references) & set(decision.rejected_evidence):
                return GuardOutcome('refuse', 'unsupported_information', debug=debug)
            if any(not any(b.task_id == task for b in ids[sid].bindings) for sid in references):
                return GuardOutcome('refuse', 'unsupported_information', debug=debug)
            support[task] = set(references)
        used = set().union(*support.values())
        return GuardOutcome('proceed', sources=[s for s in clean if s.id in used], support=support, debug=debug)
