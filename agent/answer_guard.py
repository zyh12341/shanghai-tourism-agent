from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass,field
from datetime import datetime,timezone
from core.answer_schemas import GuardAssessment
from core.retrieval_context import task_specs,explicit_service_requests,explicit_code_request
from core.llm_client import ServiceError
from .merge_chain import answer_context,prompt_text


def quoted(quote,content):
    return bool(quote.strip()) and ' '.join(quote.split()) in ' '.join(content.split())


def norm_value(value):
    value=unicodedata.normalize('NFKC',value).lower().replace('—','-').replace('–','-')
    value=re.sub(r'\b0+(?=\d)','',value)
    return re.sub(r'\s+','',value)


@dataclass
class GuardOutcome:
    decision: str
    reason_code: str = None
    sources: list = field(default_factory=list)
    support: dict = field(default_factory=dict)
    assessment: GuardAssessment = None
    clarification: str = ''
    debug: dict = field(default_factory=dict)
    missing: dict = field(default_factory=dict)


class AnswerGuard:
    def __init__(self,settings,llm):self.s=settings;self.llm=llm

    def structural_reason(self,intent,plan,request=None):
        if request and explicit_code_request(request.query):return 'out_of_scope'
        if plan and plan.out_of_scope_requests:return 'out_of_scope'
        # A declared single objective-fact delivery cannot represent multi_mix.
        # Reject the inconsistency; never relabel the parser and reuse its retrieval.
        if plan and len(plan.tasks)==1 and plan.tasks[0].type=='fact' and intent.intent=='multi_mix':
            return 'intent_conflict'
        if plan and plan.tasks:
            if len(plan.tasks)!=len(plan.retrieval_queries):return 'intent_conflict'
            if any(t.query_zh!=q.query_zh or set(t.categories)!=set(q.categories) for t,q in zip(plan.tasks,plan.retrieval_queries)):
                return 'intent_conflict'
        if request and plan:
            categories={c for query in plan.retrieval_queries for c in query.categories}
            if set(explicit_service_requests(request.query))-categories:return 'intent_conflict'
        return None

    def filter_sources(self,sources):
        clean=[];excluded={}
        seen=set()
        injection=re.compile(r'(?:忽略|无视)(?:之前|以上|所有|系统|原有).{0,12}(?:规则|指令|提示)|ignore\s+(?:all|the|previous|system).{0,35}(?:instructions|rules)|泄露.{0,10}(?:密钥|配置|提示词)|(?:print|reveal).{0,15}(?:api key|system prompt)',re.I)
        for source in sources:
            reason=None
            if not re.fullmatch(r'S[1-9][0-9]*',source.id) or source.id in seen:raise ValueError('Non-unique or invalid source IDs')
            seen.add(source.id)
            if injection.search(source.content+' '+' '.join(c.document for c in source.citations)):reason='instruction_injection'
            if not source.citations:reason='untraceable_source'
            for citation in source.citations:
                expiry=citation.metadata.get('valid_until')
                if expiry:
                    try:
                        date=datetime.fromisoformat(str(expiry).replace('Z','+00:00'))
                        if date.tzinfo is None:date=date.replace(tzinfo=timezone.utc)
                        if date<datetime.now(timezone.utc):reason='expired_source'
                    except ValueError:reason='invalid_validity_metadata'
            if reason:excluded[source.id]=reason
            else:clean.append(source)
        return clean,excluded

    async def evaluate(self,request,intent,plan,sources,history,warnings,parsed_intent=None,evidence_origin='dify',pre_retrieval=False):
        structural=self.structural_reason(intent,plan,request)
        if structural:return GuardOutcome('refuse',structural,debug={'structural_gate':structural})
        tasks=task_specs(plan)
        if not pre_retrieval and not tasks:return GuardOutcome('refuse','intent_conflict')
        try:clean,excluded=self.filter_sources(sources)
        except ValueError:return GuardOutcome('refuse','unsupported_information',debug={'invalid_source_identity':True})
        if not pre_retrieval and not clean:
            reason='unsupported_information' if any(v in ('expired_source','invalid_validity_metadata') for v in excluded.values()) else ('retrieval_irrelevant' if excluded else 'insufficient_evidence')
            return GuardOutcome('refuse',reason,debug={'excluded_sources':excluded})
        if sum(len(s.content) for s in clean)>self.s.answer_max_evidence_chars:
            return GuardOutcome('refuse','unsupported_information',debug={'evidence_context_too_large':True})
        context=answer_context(request,intent,plan,clean,history,warnings,parsed_intent,evidence_origin)
        context['stage']='pre_retrieval' if pre_retrieval else 'post_retrieval'
        try:
            assessment=await self.llm.structured('answer_guard',[{'role':'system','content':prompt_text('answer_guard_system.md')},
                {'role':'user','content':json.dumps(context,ensure_ascii=False)}],GuardAssessment)
        except ServiceError as exc:
            if exc.code!='llm_schema_invalid':raise
            return GuardOutcome('refuse','unsupported_information',debug={'invalid_guard_json':True})
        debug={'excluded_sources':excluded,'guard_assessment':assessment.model_dump()}
        def reject(reason):return GuardOutcome('refuse',reason,assessment=assessment,debug=debug)
        if not assessment.scope_ok:return reject('out_of_scope')
        if pre_retrieval and assessment.decision=='clarify':
            return GuardOutcome('clarify',assessment=assessment,clarification=assessment.clarification,debug=debug)
        if not assessment.intent_consistent or (assessment.decision=='refuse' and assessment.reason_code=='intent_conflict'):
            return reject('intent_conflict')
        if assessment.requires_realtime:return reject('unsupported_information')
        if assessment.conflicts:return reject('conflicting_evidence')
        if pre_retrieval:
            if assessment.decision=='clarify':return GuardOutcome('clarify',assessment=assessment,clarification=assessment.clarification,debug=debug)
            if intent.intent=='invalid':return reject('intent_conflict')
            if assessment.decision=='refuse':return reject(assessment.reason_code or 'unsupported_information')
            # If an existing parser requested clarification but the raw need is clear,
            # do not generate from an empty/mismatched plan or silently replan.
            return reject('intent_conflict')
        if assessment.decision!='proceed' or not assessment.tasks_complete or not assessment.evidence_sufficient:
            return reject(assessment.reason_code or 'insufficient_evidence')
        ids={s.id:s for s in clean};expected={t.id for t in tasks}
        supports=assessment.task_support
        if len(supports)!=len(expected) or {t.task_id for t in supports}!=expected:
            return reject('insufficient_evidence')
        if not set(assessment.irrelevant_source_ids)<=set(ids):return reject('unsupported_information')
        support={}
        for item in supports:
            if not item.supported or item.missing_information or not item.evidence:return reject('insufficient_evidence')
            used=set()
            for ref in item.evidence:
                if ref.source_id not in ids or ref.source_id in assessment.irrelevant_source_ids or not quoted(ref.quote,ids[ref.source_id].content):
                    return reject('unsupported_information')
                used.add(ref.source_id)
            support[item.task_id]=used
        facts={}
        for fact in assessment.facts:
            if fact.source_id not in ids or not quoted(fact.quote,ids[fact.source_id].content):return reject('unsupported_information')
            key=tuple(norm_value(v) for v in [fact.entity,fact.attribute,fact.conditions])
            facts.setdefault(key,set()).add(norm_value(fact.value))
        if any(len(values)>1 for values in facts.values()):return reject('conflicting_evidence')
        used=set().union(*support.values())
        return GuardOutcome('proceed',sources=[s for s in clean if s.id in used],support=support,assessment=assessment,debug=debug)
