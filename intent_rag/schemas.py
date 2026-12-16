from __future__ import annotations

import re
from typing import Literal
from pydantic import Field, model_validator, field_validator
from core.schemas import StrictModel, Constraints, RetrievalQuery, RetrievalTask, IntentResult, QueryPlan, Intent


IntentTask = RetrievalTask


class ParsedIntent(StrictModel):
    intent: Intent
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=300)
    input_language: Literal['zh', 'en', 'mixed']
    output_language: Literal['zh', 'en']
    entities: list[str] = Field(default_factory=list, max_length=20)
    entity_evidence: dict[str, str] = Field(default_factory=dict)
    constraints: Constraints = Field(default_factory=Constraints)
    constraint_evidence: dict[str, str] = Field(default_factory=dict)
    tasks: list[IntentTask] = Field(default_factory=list, max_length=6)
    out_of_scope_requests: list[str] = Field(default_factory=list, max_length=6)
    intent_uncertain: bool = False
    needs_clarification: bool = False
    clarification: str = Field(default='', max_length=500)

    @field_validator('entities','entity_evidence','constraint_evidence','tasks','out_of_scope_requests',mode='before')
    @classmethod
    def empty_collections(cls,value,info):
        return ({} if info.field_name.endswith('evidence') else []) if value is None else value

    @model_validator(mode='after')
    def coherent(self):
        for task in self.tasks:
            if re.search(r'[A-Za-z]+(?:\s+[A-Za-z]+){2,}', task.query_zh):
                raise ValueError('Retrieval query must be expressed in Chinese')
        return self

    def legacy(self, mode):
        intent = IntentResult(intent=self.intent, confidence=self.confidence, reason=self.reason,
                              input_language=self.input_language, output_language=self.output_language,
                              needs_clarification=self.needs_clarification, classification_mode=mode,intent_uncertain=self.intent_uncertain,
                              model_version='intent-parser-v1')
        plan = QueryPlan(entities=self.entities, constraints=self.constraints,
                         retrieval_queries=[RetrievalQuery(query_zh=t.query_zh, categories=t.categories) for t in self.tasks],
                         needs_clarification=self.needs_clarification, clarification=self.clarification,tasks=self.tasks,
                         out_of_scope_requests=self.out_of_scope_requests)
        return intent, plan


class IntentCase(StrictModel):
    id: str
    query: str = Field(min_length=1, max_length=2000)
    language: Literal['zh', 'en', 'mixed']
    intent: Intent
    entities: list[str]
    constraints: Constraints
    tasks: list[IntentTask] = Field(max_length=6)
    retrieval_queries_zh: list[str]
    semantic_group_id: str
    source: dict
    review_status: Literal['machine_verified', 'pending_human', 'human_approved', 'rejected']
    risk_flags: list[str] = Field(default_factory=list)
    contrast_group_id: str = ''

    @model_validator(mode='after')
    def task_alignment(self):
        if self.retrieval_queries_zh != [t.query_zh for t in self.tasks]:
            raise ValueError('Tasks and retrieval queries disagree')
        if self.intent == 'invalid' and self.tasks:
            raise ValueError('Out-of-domain example must not retrieve tourism knowledge')
        if self.review_status == 'human_approved' and not self.source.get('human_review'):
            raise ValueError('Actual signed human review required')
        for task in self.tasks:
            if any(not s.strip() or s not in self.query for s in task.request_evidence):
                raise ValueError('Case request evidence must quote its original query')
        return self
