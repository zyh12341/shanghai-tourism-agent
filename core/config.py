from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def base_url(value: str) -> str:
    value = value.strip().rstrip('/')
    if value and not value.startswith(('http://', 'https://')):
        raise ValueError('API base URL must start with http:// or https://')
    if value.endswith('/v1/v1'):
        raise ValueError('API base URL contains duplicate /v1')
    return value


@dataclass
class Settings:
    mode: str = 'live'
    sample_routes: bool = False
    web_discovery: bool = False
    web_model: str = 'claude-opus-5-5'
    llm_base_url: str = 'https://api.openlux.ai/v1'
    llm_api_key: str = field(default='', repr=False)
    classify_model: str = 'claude-opus-5-5'
    parser_model: str = 'claude-opus-5-5'
    generation_model: str = 'claude-opus-5-5'
    reasoner_model: str = 'claude-opus-5-5'  # Legacy names, never automatic fallbacks.
    qwen_model: str = 'claude-opus-5-5'
    classify_temperature: float = 0
    classify_max_tokens: int = 512
    parser_max_tokens: int = 1800
    generation_max_tokens: int = 5000
    generation_temperature: float = 0.1
    generation_timeout: float = 90
    answer_guard_model: str = 'claude-opus-5-5'
    answer_review_model: str = 'claude-opus-5-5'
    answer_guard_max_tokens: int = 3000
    answer_review_max_tokens: int = 1800
    answer_guard_temperature: float = 0
    answer_review_temperature: float = 0
    answer_guard_timeout: float = 90
    answer_review_timeout: float = 90
    answer_max_evidence_chars: int = 60000
    answer_debug_content: bool = False
    answer_audit_path: str = str(ROOT/'logs/final_answer_audit.jsonl')
    answer_mode: str = 'fast'
    evidence_audit_model: str = 'claude-opus-5-5'
    evidence_audit_temperature: float = 0
    evidence_audit_max_tokens: int = 1200
    evidence_audit_timeout: float = 45
    llm_max_concurrency: int = 2
    llm_queue_timeout: float = 25
    request_timeout: float = 90
    stream_include_usage: bool = True
    stream_max_paragraph_chars: int = 1800
    dify_concurrency: int = 3
    dify_timeout: float = 20
    answer_max_sources: int = 24
    dify_catalog_expand: bool = True
    dify_catalog_path: str = str(ROOT/'.cache/dify_catalog.json')
    dify_catalog_ttl_days: int = 14
    dify_detail_entities: int = 4
    dify_detail_blocks: int = 3
    web_supplement_timeout: float = 8
    reasoning_effort: str = ''
    thinking_mode: str = ''
    send_temperature: bool = True
    send_max_tokens: bool = True
    timeout: float = 90
    llm_min_interval: float = 0
    dify_base_url: str = ''
    dify_api_key: str = field(default='', repr=False)
    datasets: dict = field(default_factory=dict)
    dify_top_k: int = 8
    dify_score: float = 0.3
    dify_search_method: str = 'hybrid_search'
    dify_rerank_model: str = ''
    dify_rerank_provider: str = ''
    embedding_enabled: bool = False
    embedding_base_url: str = ''
    embedding_api_key: str = field(default='', repr=False)
    embedding_model: str = ''
    rag_top_k: int = 5
    rag_min_score: float = 0.6
    classifier_mode: str = 'rag_llm'
    local_classifier_path: str = ''
    local_classifier_device: str = 'cpu'
    intent_case_path: str = str(ROOT/'intent_rag/data/cases.jsonl')
    intent_index_path: str = str(ROOT/'intent_rag/index')
    intent_embedding_path: str = str(ROOT/'training/intent_classifier/models/pretrained_minilm')
    intent_embedding_device: str = 'cpu'
    intent_recall_k: int = 15
    intent_example_k: int = 5
    intent_min_score: float = 0.25
    intent_mmr_lambda: float = 0.75
    intent_example_max_chars: int = 9000
    intent_parse_max_tokens: int = 4096

    @classmethod
    def load(cls):
        values = {**dotenv_values(ROOT / '.env'), **os.environ}
        def get(name, default=''): return str(values.get(name) or default).strip()
        def flag(name, default=False): return get(name, str(default)).lower() == 'true'
        s = cls(
            web_discovery=flag('WEB_DISCOVERY'), web_model=get('WEB_MODEL',cls.web_model),
            sample_routes=flag('SAMPLE_ROUTES'), mode=get('APP_MODE', 'demo'), llm_base_url=base_url(get('LLM_BASE_URL', cls.llm_base_url)),
            llm_api_key=get('LLM_API_KEY'), classify_model=get('LLM_CLASSIFY_MODEL', cls.classify_model),
            parser_model=get('LLM_PARSER_MODEL', cls.parser_model), generation_model=get('LLM_GENERATION_MODEL', cls.generation_model),
            reasoner_model=get('LLM_REASONER_MODEL', cls.reasoner_model), qwen_model=get('LLM_QWEN_MODEL', cls.qwen_model),
            classify_temperature=float(get('LLM_CLASSIFY_TEMPERATURE', '0')),
            classify_max_tokens=int(get('LLM_CLASSIFY_MAX_TOKENS', '512')),
            parser_max_tokens=int(get('LLM_PARSER_MAX_TOKENS', '1800')),
            generation_max_tokens=int(get('LLM_GENERATION_MAX_TOKENS', '5000')),
            generation_temperature=float(get('LLM_GENERATION_TEMPERATURE','0.1')),generation_timeout=float(get('LLM_GENERATION_TIMEOUT_SECONDS','90')),
            answer_guard_model=get('ANSWER_GUARD_MODEL',cls.answer_guard_model),answer_review_model=get('ANSWER_REVIEW_MODEL',cls.answer_review_model),
            answer_guard_max_tokens=int(get('ANSWER_GUARD_MAX_TOKENS','3000')),answer_review_max_tokens=int(get('ANSWER_REVIEW_MAX_TOKENS','1800')),
            answer_guard_temperature=float(get('ANSWER_GUARD_TEMPERATURE','0')),answer_review_temperature=float(get('ANSWER_REVIEW_TEMPERATURE','0')),
            answer_guard_timeout=float(get('ANSWER_GUARD_TIMEOUT_SECONDS','90')),answer_review_timeout=float(get('ANSWER_REVIEW_TIMEOUT_SECONDS','90')),
            answer_max_evidence_chars=int(get('ANSWER_MAX_EVIDENCE_CHARS','60000')),answer_debug_content=flag('ANSWER_DEBUG_CONTENT'),
            answer_audit_path=get('ANSWER_AUDIT_PATH',cls.answer_audit_path),
            answer_mode=get('ANSWER_MODE','fast'),
            evidence_audit_model=get('EVIDENCE_AUDIT_MODEL',cls.evidence_audit_model),
            evidence_audit_temperature=float(get('EVIDENCE_AUDIT_TEMPERATURE','0')),
            evidence_audit_max_tokens=int(get('EVIDENCE_AUDIT_MAX_TOKENS','1200')),
            evidence_audit_timeout=float(get('EVIDENCE_AUDIT_TIMEOUT_SECONDS','45')),
            llm_max_concurrency=int(get('LLM_MAX_CONCURRENCY','2')),
            llm_queue_timeout=float(get('LLM_QUEUE_TIMEOUT_SECONDS','25')),
            request_timeout=float(get('REQUEST_TIMEOUT_SECONDS','90')),
            stream_include_usage=flag('LLM_STREAM_INCLUDE_USAGE',True),
            stream_max_paragraph_chars=int(get('STREAM_MAX_PARAGRAPH_CHARS','1800')),
            dify_concurrency=int(get('DIFY_CONCURRENCY','3')),
            dify_timeout=float(get('DIFY_TIMEOUT_SECONDS','20')),
            answer_max_sources=int(get('ANSWER_MAX_SOURCES','24')),
            dify_catalog_expand=flag('DIFY_CATALOG_EXPAND',True),
            dify_catalog_path=get('DIFY_CATALOG_PATH',cls.dify_catalog_path),
            dify_catalog_ttl_days=int(get('DIFY_CATALOG_TTL_DAYS','14')),
            dify_detail_entities=int(get('DIFY_DETAIL_ENTITIES','4')),
            dify_detail_blocks=int(get('DIFY_DETAIL_BLOCKS','3')),
            web_supplement_timeout=float(get('WEB_SUPPLEMENT_TIMEOUT_SECONDS','8')),
            reasoning_effort=get('LLM_REASONING_EFFORT'),thinking_mode=get('LLM_THINKING_MODE'),
            send_temperature=flag('LLM_SEND_TEMPERATURE', True), send_max_tokens=flag('LLM_SEND_MAX_TOKENS', True),
            timeout=float(get('UPSTREAM_TIMEOUT_SECONDS', '90')),
            llm_min_interval=float(get('LLM_MIN_INTERVAL_SECONDS', '2')),
            dify_base_url=base_url(get('DIFY_BASE_URL')), dify_api_key=get('DIFY_DATASET_API_KEY'),
            datasets={k: get('DIFY_DATASET_' + k.upper()) for k in ['attractions', 'guides', 'hotels', 'dining', 'transport', 'heritage']},
            dify_top_k=int(get('DIFY_TOP_K', '8')), dify_score=float(get('DIFY_SCORE_THRESHOLD', '0.3')),
            dify_search_method=get('DIFY_SEARCH_METHOD', 'hybrid_search'),
            dify_rerank_model=get('DIFY_RERANK_MODEL'), dify_rerank_provider=get('DIFY_RERANK_PROVIDER'),
            embedding_enabled=flag('EMBEDDING_ENABLED'), embedding_base_url=base_url(get('EMBEDDING_BASE_URL')),
            embedding_api_key=get('EMBEDDING_API_KEY'), embedding_model=get('EMBEDDING_MODEL'),
            rag_top_k=int(get('RAG_TOP_K', '5')), rag_min_score=float(get('RAG_MIN_SCORE', '0.6')),
            classifier_mode=get('INTENT_CLASSIFIER_MODE','rag_llm'),local_classifier_path=get('LOCAL_INTENT_MODEL_PATH'),local_classifier_device=get('LOCAL_INTENT_DEVICE','cpu'),
            intent_case_path=get('INTENT_RAG_CASES',cls.intent_case_path),intent_index_path=get('INTENT_RAG_INDEX',cls.intent_index_path),
            intent_embedding_path=get('INTENT_EMBEDDING_PATH',cls.intent_embedding_path),intent_embedding_device=get('INTENT_EMBEDDING_DEVICE','cpu'),
            intent_recall_k=int(get('INTENT_RAG_RECALL_K','15')),intent_example_k=int(get('INTENT_RAG_EXAMPLE_K','5')),
            intent_min_score=float(get('INTENT_RAG_MIN_SCORE','0.25')),intent_mmr_lambda=float(get('INTENT_RAG_MMR_LAMBDA','0.75')),
            intent_example_max_chars=int(get('INTENT_RAG_EXAMPLE_MAX_CHARS','9000')),intent_parse_max_tokens=int(get('INTENT_PARSE_MAX_TOKENS','4096')),
        )
        if s.mode not in ('live', 'mock', 'demo') or not 1 <= s.dify_top_k <= 20 or not 0 <= s.dify_score <= 1:
            raise ValueError('Invalid mode or retrieval parameters')
        if s.timeout <= 0 or s.llm_min_interval<0 or not 1 <= s.rag_top_k <= 20 or not 0 <= s.rag_min_score <= 1:
            raise ValueError('Invalid timeout or classifier retrieval parameters')
        if s.classifier_mode not in ('llm','rag_llm','local','hybrid'):raise ValueError('Invalid intent classifier mode')
        if s.answer_mode not in ('fast','strict') or not 1<=s.llm_max_concurrency<=8 or not 1<=s.dify_concurrency<=8:
            raise ValueError('Invalid answer mode or concurrency')
        if min(s.llm_queue_timeout,s.request_timeout,s.evidence_audit_timeout,s.evidence_audit_max_tokens,s.stream_max_paragraph_chars,s.answer_max_sources,s.dify_detail_entities,s.dify_detail_blocks,s.web_supplement_timeout)<=0:
            raise ValueError('Invalid answer budget')
        if not 6<=s.answer_max_sources<=60:
            raise ValueError('Invalid answer_max_sources')
        if min(s.generation_timeout,s.answer_guard_timeout,s.answer_review_timeout)<=0 or not 0<=s.generation_temperature<=2 or s.answer_max_evidence_chars<=0:
            raise ValueError('Invalid final answer parameters')
        if not 1<=s.intent_example_k<=6 or not s.intent_example_k<=s.intent_recall_k<=50 or not -1<=s.intent_min_score<=1 or not 0<=s.intent_mmr_lambda<=1:
            raise ValueError('Invalid local case retrieval parameters')
        return s
