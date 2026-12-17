from __future__ import annotations

from typing import Literal, Optional
from pydantic import Field, model_validator
from core.schemas import StrictModel, Category, Citation

ReasonCode = Literal['out_of_scope','intent_conflict','retrieval_irrelevant','insufficient_evidence','conflicting_evidence','unsupported_information']
REFUSALS = {'zh':'抱歉，目前这个问题我们还无法为您解决。',
            'en':"Sorry, we're currently unable to help with this question."}


class TaskSpec(StrictModel):
    id: str
    type: str
    query_zh: str
    categories: list[Category]
    request_evidence: list[str] = Field(default_factory=list)


class EvidenceQuote(StrictModel):
    source_id: str
    quote: str = Field(min_length=1,max_length=4000)


class TaskSupport(StrictModel):
    task_id: str
    supported: bool
    evidence: list[EvidenceQuote] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


class FactAnchor(StrictModel):
    entity: str
    attribute: str
    value: str
    conditions: str = ''
    source_id: str
    quote: str


class GuardAssessment(StrictModel):
    decision: Literal['proceed','refuse','clarify']
    reason_code: Optional[ReasonCode] = None
    scope_ok: bool
    intent_consistent: bool = Field(description='原始问题与标签、实体、约束、任务拆分都一致；漏掉原文明示任务必须false，与证据是否齐全分开')
    tasks_complete: bool = Field(description='检索证据是否覆盖全部既定任务；缺酒店/餐饮证据设false，原因是insufficient_evidence，不代表解析错误')
    evidence_sufficient: bool
    task_support: list[TaskSupport] = Field(default_factory=list)
    irrelevant_source_ids: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    facts: list[FactAnchor] = Field(default_factory=list)
    requires_realtime: bool = False
    clarification: str = ''


class AnswerClaim(StrictModel):
    id: str = Field(pattern=r'^claim_[1-9][0-9]*$')
    text: str = Field(min_length=1,max_length=3000)
    task_ids: list[str] = Field(min_length=1,max_length=6)
    evidence: list[EvidenceQuote] = Field(min_length=1,max_length=20)


class AnswerDraft(StrictModel):
    status: Literal['answer','refuse']
    reason_code: Optional[ReasonCode] = None
    evidence_sufficient: bool
    supported_task_ids: list[str]
    answer_language: Literal['zh','en']
    answer: str = Field(min_length=1,max_length=14000)
    claims: list[AnswerClaim] = Field(default_factory=list,max_length=30)

    @model_validator(mode='after')
    def coherent(self):
        if self.status=='refuse':
            if self.answer!=REFUSALS[self.answer_language] or self.evidence_sufficient or self.claims or self.supported_task_ids or not self.reason_code:
                raise ValueError('Refusal must contain only the canonical refusal, no claims or supported tasks')
        else:
            if self.reason_code is not None or not self.evidence_sufficient or not self.supported_task_ids or not self.claims:
                raise ValueError('An answer needs grounded claims and supported tasks')
            if self.answer!='\n\n'.join(c.text for c in self.claims):
                raise ValueError('answer must equal all claim texts joined with two newlines; no unclaimed text')
            if len({c.id for c in self.claims})!=len(self.claims):raise ValueError('Duplicate claim IDs')
        return self


class ClaimCheck(StrictModel):
    claim_id: str
    entailed: bool
    explanation: str = Field(max_length=500)


class DraftReview(StrictModel):
    approved: bool
    reason_code: Optional[ReasonCode] = None
    scope_ok: bool
    intent_ok: bool
    all_tasks_covered: bool
    evidence_entails_answer: bool
    language_ok: bool
    conflicting_evidence: bool = False
    supported_task_ids: list[str]
    claim_checks: list[ClaimCheck]


class AnswerCitation(StrictModel):
    source_id: str
    task_ids: list[str]
    sources: list[Citation]


class FinalAnswerResult(StrictModel):
    status: Literal['answer','refuse']
    reason_code: Optional[ReasonCode] = None
    evidence_sufficient: bool
    supported_task_ids: list[str]
    answer_language: Literal['zh','en']
    answer: str
    citations: list[AnswerCitation] = Field(default_factory=list)
    partial: bool = False
    missing_information: dict[str, str] = Field(default_factory=dict)
    provenance_mode: str = 'model_referenced_sources'

    @model_validator(mode='after')
    def safe_status(self):
        if self.status=='refuse':
            if self.answer!=REFUSALS[self.answer_language] or self.evidence_sufficient or self.supported_task_ids or self.citations or not self.reason_code:
                raise ValueError('Unsafe refusal')
        elif not self.evidence_sufficient or not self.citations or not self.supported_task_ids or self.reason_code:
            raise ValueError('Answer lacks validated support')
        return self


def refuse(language,reason):
    return FinalAnswerResult(status='refuse',reason_code=reason,evidence_sufficient=False,
                             supported_task_ids=[],answer_language=language,answer=REFUSALS[language],citations=[])
