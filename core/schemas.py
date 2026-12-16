from __future__ import annotations

import re
from typing import Literal, Optional
from pydantic import BaseModel, Field, ConfigDict, field_validator

Category = Literal['attractions', 'guides', 'hotels', 'dining', 'transport', 'heritage']
Intent = Literal['fact', 'doc_guide', 'multi_mix', 'invalid']


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Message(StrictModel):
    role: Literal['user', 'assistant']
    content: str = Field(min_length=1, max_length=5000)


class ChatRequest(StrictModel):
    query: str = Field(min_length=1, max_length=2000)
    user_id: str = Field(default='local', min_length=1, max_length=100)
    session_id: str = Field(default='', max_length=100)
    output_language: Optional[Literal['zh', 'en']] = None
    history: list[Message] = Field(default_factory=list, max_length=12)

    @field_validator('query')
    @classmethod
    def clean_query(cls, value):
        if not value.strip(): raise ValueError('Query is empty')
        return value.strip()


class IntentResult(StrictModel):
    model_config = ConfigDict(extra='forbid',protected_namespaces=())
    intent: Intent
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=300)
    input_language: Literal['zh', 'en', 'mixed']
    output_language: Literal['zh', 'en']
    needs_clarification: bool = False
    classification_mode: Literal['llm_only', 'rag_enhanced', 'mock', 'local','program_rule'] = 'llm_only'
    probabilities: Optional[dict[str,float]] = None
    model_version: Optional[str] = None
    intent_uncertain: bool = False


class Constraints(StrictModel):
    duration_days: Optional[int] = Field(default=None, ge=1, le=365)
    budget: Optional[str] = None
    pace: Optional[str] = None
    companions: list[str] = Field(default_factory=list, max_length=10)
    preferences: list[str] = Field(default_factory=list, max_length=10)
    duration_hours: Optional[float] = Field(default=None, gt=0, le=8760)
    start_location: Optional[str] = None
    travel_time: Optional[str] = None
    transport_mode: Optional[str] = None
    additional: dict[str, str] = Field(default_factory=dict)

    @field_validator('companions','preferences','additional',mode='before')
    @classmethod
    def empty_collections(cls,value,info):
        # Null optional collections from the gateway carry no semantic information.
        return ({} if info.field_name=='additional' else []) if value is None else value


class RetrievalQuery(StrictModel):
    query_zh: str = Field(min_length=1, max_length=250)
    categories: list[Category] = Field(min_length=1, max_length=5)

    @field_validator('query_zh')
    @classmethod
    def chinese_only_expression(cls, value):
        if not re.search(r'[\u3400-\u9fff]', value):
            raise ValueError('Retrieval expression must be Chinese')
        return value


class RetrievalTask(RetrievalQuery):
    type: Literal['fact', 'itinerary', 'attraction', 'hotel', 'dining', 'transport', 'heritage', 'culture']
    request_evidence: list[str] = Field(min_length=1, max_length=6)

    @field_validator('type',mode='before')
    @classmethod
    def type_aliases(cls,value):
        return {'guide':'itinerary','route':'itinerary','planning':'itinerary','accommodation':'hotel',
                'hotels':'hotel','restaurant':'dining','food':'dining','activity':'attraction',
                'recommendation':'attraction','attractions':'attraction','factual':'fact','information':'fact'}.get(value,value)


class QueryPlan(StrictModel):
    entities: list[str] = Field(default_factory=list, max_length=20)
    constraints: Constraints
    retrieval_queries: list[RetrievalQuery] = Field(max_length=6)
    needs_clarification: bool = False
    clarification: str = Field(default='', max_length=500)
    tasks: list[RetrievalTask] = Field(default_factory=list, max_length=6)
    out_of_scope_requests: list[str] = Field(default_factory=list, max_length=6)
    task_ids: list[str] = Field(default_factory=list,max_length=6)


class Citation(StrictModel):
    dataset_id: str
    document_id: str = ''
    segment_id: str = ''
    document: str
    url: str = ''
    score: Optional[float] = None
    metadata: dict = Field(default_factory=dict)


class EvidenceBinding(StrictModel):
    task_id: str
    query_zh: str
    category: Category
    dataset_id: str
    score: Optional[float] = None


class Evidence(StrictModel):
    id: str = ''
    content: str
    citations: list[Citation]
    bindings: list[EvidenceBinding] = Field(default_factory=list)


class EvidenceNote(StrictModel):
    source_ids: list[str] = Field(min_length=1)
    note_zh: str


class EvidenceSynthesis(StrictModel):
    notes: list[EvidenceNote]
    conflicts_or_gaps_zh: list[str] = Field(default_factory=list)


class ChatResult(StrictModel):
    answer: str
    original_query: str
    intent: IntentResult
    plan: Optional[QueryPlan] = None
    sources: list[Evidence] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    mode: Literal['live', 'mock']
    answer_result: Optional[dict] = None
    metrics: Optional[dict] = None
