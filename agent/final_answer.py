from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import datetime,timezone
from pathlib import Path
from core.answer_schemas import AnswerDraft,DraftReview,AnswerCitation,FinalAnswerResult,refuse
from core.retrieval_context import task_specs
from core.llm_client import ServiceError
from .answer_guard import AnswerGuard,quoted
from .merge_chain import answer_messages,answer_context,prompt_text

log=logging.getLogger(__name__)


def number_tokens(text):
    return {str(float(value)) for value in re.findall(r'\d+(?:\.\d+)?',text)}


class FinalAnswerService:
    def __init__(self,settings,llm,evidence_origin=None):
        self.s=settings;self.llm=llm;self.guard=AnswerGuard(settings,llm)
        self.origin=evidence_origin or ('mock' if settings.mode=='mock' else 'local_sample' if settings.sample_routes else 'dify')

    def audit(self,request,intent,plan,sources,result,debug):
        record={'time_utc':datetime.now(timezone.utc).isoformat(),'query_sha256':hashlib.sha256(request.query.encode()).hexdigest(),
                'intent':intent.intent,'task_types':[t.type for t in task_specs(plan)],'status':result.status,'reason_code':result.reason_code,'answer_language':result.answer_language,
                'task_ids':[t.id for t in task_specs(plan)],'source_provenance':[{'id':s.id,'content_sha256':hashlib.sha256(s.content.encode()).hexdigest(),
                    'bindings':[b.model_dump() for b in s.bindings],'citations':[c.model_dump() for c in s.citations]} for s in sources],
                'mode':self.s.mode,'evidence_origin':self.origin,
                'validation_flags':{k:v for k,v in debug.items() if k not in ('guard_assessment','candidate','review')}}
        if self.s.answer_debug_content:record.update(original_query=request.query,plan=plan.model_dump() if plan else None,evidence=[s.model_dump() for s in sources],debug=debug)
        try:
            path=Path(self.s.answer_audit_path);path.parent.mkdir(parents=True,exist_ok=True)
            with path.open('a',encoding='utf-8') as f:f.write(json.dumps(record,ensure_ascii=False)+'\n')
        except OSError:log.warning('final_answer_audit_unavailable')

    def reject(self,request,intent,plan,reason,sources=None,debug=None):
        result=refuse(intent.output_language,reason)
        self.audit(request,intent,plan,sources or [],result,debug or {})
        return result

    async def precheck(self,request,intent,plan,history,warnings,parsed_intent=None):
        return await self.guard.evaluate(request,intent,plan,[],history,warnings,parsed_intent,self.origin,pre_retrieval=True)

    def validate_draft(self,draft,request,intent,plan,outcome):
        if draft.answer_language!=intent.output_language:raise ValueError('draft_language_mismatch')
        if draft.status=='refuse':return
        tasks={t.id for t in task_specs(plan)}
        if set(draft.supported_task_ids)!=tasks or len(draft.supported_task_ids)!=len(tasks):raise ValueError('draft_missing_tasks')
        sources={s.id:s for s in outcome.sources};covered=set()
        for claim in draft.claims:
            if not set(claim.task_ids)<=tasks:raise ValueError('unknown_task_reference')
            covered.update(claim.task_ids)
            ids={r.source_id for r in claim.evidence}
            allowed=set().union(*(outcome.support[t] for t in claim.task_ids))
            if not ids<=allowed:raise ValueError('claim_task_source_mismatch')
            if any(not (ids&outcome.support[t]) for t in claim.task_ids):raise ValueError('claim_task_has_no_evidence')
            for ref in claim.evidence:
                if ref.source_id not in sources or not quoted(ref.quote,sources[ref.source_id].content):raise ValueError('invalid_claim_quote')
            if not set(re.findall(r'\[(S\d+)\]',claim.text))<=ids:raise ValueError('unknown_inline_citation')
            urls=re.findall(r'https?://[^\s<>]+',claim.text)
            actual_urls={c.url for sid in ids for c in sources[sid].citations if c.url}
            if any(url.rstrip(').,，。') not in actual_urls for url in urls):raise ValueError('invented_url')
            text=re.sub(r'\[S\d+\]','',claim.text)
            # Enumerated headings are organization, not unsupported prices/times.
            text=re.sub(r'(?m)^\s*\d+[.)、]\s*','',text)
            days=plan.constraints.duration_days
            if days:
                for day in range(1,days+1):text=re.sub(r'(?i)(?:day\s*'+str(day)+r'\b|第\s*'+str(day)+r'\s*天)','',text)
            if not number_tokens(text)<=number_tokens(' '.join(r.quote for r in claim.evidence)):
                raise ValueError('unsupported_numeric_claim')
        if covered!=tasks:raise ValueError('claims_do_not_cover_all_tasks')

    async def generate(self,request,intent,plan,sources,history,warnings,parsed_intent=None):
        start=time.perf_counter();debug={}
        outcome=await self.guard.evaluate(request,intent,plan,sources,history,warnings,parsed_intent,self.origin)
        debug.update(outcome.debug)
        if outcome.decision!='proceed':
            return self.reject(request,intent,plan,outcome.reason_code or 'insufficient_evidence',sources,debug),[],debug
        try:
            draft=await self.llm.structured('generation',answer_messages(request,intent,plan,outcome.sources,outcome.assessment,history,warnings,parsed_intent,self.origin),AnswerDraft)
        except ServiceError as exc:
            if exc.code!='llm_schema_invalid':raise
            debug['invalid_draft_json']=True
            return self.reject(request,intent,plan,'unsupported_information',sources,debug),[],debug
        debug['candidate']=draft.model_dump()
        try:self.validate_draft(draft,request,intent,plan,outcome)
        except ValueError as exc:
            debug['draft_program_check']=str(exc)
            return self.reject(request,intent,plan,'unsupported_information',sources,debug),[],debug
        if draft.status=='refuse':return self.reject(request,intent,plan,draft.reason_code,sources,debug),[],debug
        review_context=answer_context(request,intent,plan,outcome.sources,history,warnings,parsed_intent,self.origin)
        review_context['guard_assessment']=outcome.assessment.model_dump();review_context['candidate']=draft.model_dump()
        try:
            review=await self.llm.structured('answer_review',[{'role':'system','content':prompt_text('answer_review_system.md')},
                {'role':'user','content':json.dumps(review_context,ensure_ascii=False)}],DraftReview)
        except ServiceError as exc:
            if exc.code!='llm_schema_invalid':raise
            debug['invalid_review_json']=True
            return self.reject(request,intent,plan,'unsupported_information',sources,debug),[],debug
        debug['review']=review.model_dump();expected={t.id for t in task_specs(plan)}
        reason=None
        if not review.scope_ok:reason='out_of_scope'
        elif not review.intent_ok:reason='intent_conflict'
        elif review.conflicting_evidence:reason='conflicting_evidence'
        elif not review.all_tasks_covered or set(review.supported_task_ids)!=expected:reason='insufficient_evidence'
        elif not (review.approved and review.evidence_entails_answer and review.language_ok) or review.reason_code is not None:reason=review.reason_code or 'unsupported_information'
        elif len(review.claim_checks)!=len(draft.claims) or {c.claim_id for c in review.claim_checks}!={c.id for c in draft.claims} or not all(c.entailed for c in review.claim_checks):reason='unsupported_information'
        if reason:return self.reject(request,intent,plan,reason,sources,debug),[],debug
        paragraphs=[];used={};byid={s.id:s for s in outcome.sources}
        for claim in draft.claims:
            ids=list(dict.fromkeys(r.source_id for r in claim.evidence))
            text=re.sub(r'\[S\d+\]','',claim.text).strip()
            paragraphs.append(text+' '+''.join('['+sid+']' for sid in ids))
            for sid in ids:used.setdefault(sid,set()).update(claim.task_ids)
        answer='\n\n'.join(paragraphs)
        cjk=len(re.findall(r'[\u3400-\u9fff]',answer));latin=len(re.findall(r'[A-Za-z]',re.sub(r'\[S\d+\]','',answer)))
        if (intent.output_language=='en' and cjk>10 and cjk>latin*.35) or (intent.output_language=='zh' and not cjk and latin>10):
            return self.reject(request,intent,plan,'unsupported_information',sources,{'answer_language_check_failed':True}),[],debug
        result=FinalAnswerResult(status='answer',reason_code=None,evidence_sufficient=True,supported_task_ids=sorted(expected),
                                 answer_language=intent.output_language,answer=answer,
                                 citations=[AnswerCitation(source_id=sid,task_ids=sorted(task_ids),sources=byid[sid].citations) for sid,task_ids in used.items()])
        debug['elapsed_ms']=(time.perf_counter()-start)*1000
        self.audit(request,intent,plan,sources,result,debug)
        return result,[s for s in outcome.sources if s.id in used],debug
