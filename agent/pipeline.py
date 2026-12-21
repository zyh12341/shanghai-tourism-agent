from __future__ import annotations

import json
import logging
import re
import hashlib
import time
from pathlib import Path
from core.schemas import ChatResult,QueryPlan,Constraints,IntentResult
from core.config import ROOT
from core.timing import current_metrics,RequestMetrics
from core.diagnostics import trace,classify
from core.retrieval_context import task_specs
from core.answer_schemas import REFUSALS
from core.llm_client import LLMClient, ServiceError
from .intent_router import LLMIntentClassifier, RAGEnhancedLLMClassifier
from .rag_classifier import RAGClassifier
from .query_parser import QueryParser
from .final_answer import FinalAnswerService
from .streaming_answer import StreamingAnswerService
from tools.dify_rag_tool import DifyRetriever

log=logging.getLogger(__name__)


def fallback_language(request):
    # Only used before a validated LLM language result (e.g. API errors).
    if request.output_language: return request.output_language
    if re.search(r'(用英文|英语回答|in English|answer in English)', request.query,re.I): return 'en'
    if re.search(r'(用中文|汉语回答|in Chinese|answer in Chinese)', request.query,re.I): return 'zh'
    return 'zh' if re.search(r'[\u3400-\u9fff]',request.query) else 'en'


def localized(kind,lang):
    values={
        'invalid':(REFUSALS['zh'],REFUSALS['en']),
        'clarify':('请补充你想游览的地点或具体需求。','Please clarify the places or travel needs you have in mind.'),
        'empty':(REFUSALS['zh'],REFUSALS['en']),
        'configuration':('服务配置不完整，请检查模型和所选 Dify 知识库的配置。','The service configuration is incomplete. Please check the model and selected Dify knowledge bases.'),
        'error':('上游服务调用失败，暂时无法完成有依据的回答。','An upstream service failed; a supported answer is currently unavailable.'),
    }
    return values[kind][lang=='en']


class TourismAgent:
    def __init__(self,settings,llm=None,classifier=None,parser=None,retriever=None,answer_service=None):
        self.s=settings
        self.index=None
        self.unified=None
        if settings.mode=='mock' and llm is None:
            from .mock_services import MockLLM,MockClassifier,MockParser,MockRetriever
            self.llm=MockLLM(); self.classifier=MockClassifier(); self.parser=MockParser(); self.retriever=MockRetriever()
        else:
            self.llm=llm or LLMClient(settings)
            if classifier is None and parser is None and settings.classifier_mode in ('llm','rag_llm'):
                from .rag_intent_parser import RAGIntentParser
                self.unified=RAGIntentParser(settings,self.llm)
                self.index=self.unified.index
                self.classifier=None
            else:
                self.index=RAGClassifier(settings) if settings.classifier_mode=='hybrid' else None
                self.classifier=classifier or (RAGEnhancedLLMClassifier(LLMIntentClassifier(self.llm),self.index) if self.index else LLMIntentClassifier(self.llm))
            if classifier is None and settings.classifier_mode in ('local','hybrid'):
                from .local_classifier import LocalModelClassifier,HybridClassifier
                local=LocalModelClassifier(settings)
                self.classifier=local if settings.classifier_mode=='local' else HybridClassifier(local,self.classifier)
            self.parser=parser or QueryParser(self.llm)
            if settings.sample_routes and retriever is None:
                from .sample import SampleRetriever
                retriever = SampleRetriever()
            self.retriever=retriever or DifyRetriever(settings)
        self.answer_service=answer_service or (FinalAnswerService(settings,self.llm) if settings.answer_mode=='strict' else StreamingAnswerService(settings,self.llm))

    async def start(self):
        if self.unified: await self.unified.start()
        elif self.index: await self.index.build_index()
        elif self.s.mode=='mock': log.info('MOCK mode: no real model or knowledge retrieval')

    async def close(self):
        await self.llm.close(); await self.retriever.close()

    async def events(self,request,history):
        own=current_metrics.get() is None
        metrics=current_metrics.get() or RequestMetrics(self.s.request_timeout)
        token=current_metrics.set(metrics) if own else None
        try:
            async for event,data in self._events(request,history):
                if event=='final':
                    ar=data.get('answer_result') or {}
                    metrics.outcome=ar.get('status','clarify')
                    metrics.final_status=metrics.outcome
                    metrics.reason_code=ar.get('reason_code')
                    trace('final',status=metrics.final_status,reason_code=metrics.reason_code,
                          answer_language=ar.get('answer_language'))
                    data['metrics']=metrics.snapshot()
                elif event=='interrupted':
                    metrics.outcome='interrupted';metrics.final_status='interrupted'
                    metrics.reason_code=data.get('reason_code')
                    trace('final',status='interrupted',reason_code=metrics.reason_code,
                          error_code=data.get('reason_code'))
                elif event=='error':
                    metrics.error_code=data.get('error',{}).get('code')
                yield event,data
        finally:
            metrics.diagnosis=classify(metrics.trace,metrics.outcome,status=metrics.final_status,
                                       reason_code=metrics.reason_code,error_code=metrics.error_code)
            record={'query_sha256':hashlib.sha256(request.query.encode()).hexdigest(),**metrics.snapshot()}
            try:
                path=ROOT/'logs/performance.jsonl';path.parent.mkdir(parents=True,exist_ok=True)
                with path.open('a',encoding='utf-8') as f:f.write(json.dumps(record,ensure_ascii=False)+'\n')
            except OSError:log.warning('performance_log_unavailable')
            if own:current_metrics.reset(token)

    async def _events(self,request,history):
        from agent.travel_context import scoped_history
        history=scoped_history(request.query,history)
        yield 'status',{'stage':'classify','mode':self.s.mode,'request_id':current_metrics.get().request_id if current_metrics.get() else None}
        plan=None;parse_debug=None;parse_warnings=[];parsed_context=None
        if getattr(self.answer_service,'native_stream',False):
            early=self.answer_service.guard.obvious_scope(request,None,None)
            if early=='out_of_scope':
                trace('scope_rule',reason=early,rule='explicit_scope_rule')
                trace('plan',phase='scope_rule',structural_reason=early,tasks=[])
                lang=fallback_language(request)
                input_lang='mixed' if re.search(r'[\u3400-\u9fff]',request.query) and re.search('[A-Za-z]',request.query) else lang
                intent=IntentResult(intent='invalid',confidence=1,reason='Explicit service-scope rule',input_language=input_lang,output_language=lang,classification_mode='program_rule')
                final=self.answer_service.reject(request,intent,None,early)
                yield 'intent',intent.model_dump();yield 'sources',{'sources':[],'warnings':[]}
                yield 'delta',{'text':final.answer}
                yield 'final',ChatResult(answer=final.answer,original_query=request.query,intent=intent,mode=self.s.mode,answer_result=final.model_dump()).model_dump();return
        if self.unified:
            parsed,parse_debug=await self.unified.parse_with_debug(request.query,history,request.output_language)
            parsed_context=parsed.model_dump()
            if current_metrics.get():current_metrics.get().times['embedding_time']=parse_debug.get('retrieval_ms',0)/1000
            intent,plan=parsed.legacy(parse_debug['classification_mode'])
            raw_tasks=parsed_context.get('tasks') if isinstance(parsed_context,dict) else None
            trace('intent_parse',mode=parse_debug.get('classification_mode'),intent=intent.intent,
                  output_language=intent.output_language,needs_clarification=intent.needs_clarification,
                  fallback_reason=parse_debug.get('fallback_reason'),examples_used=parse_debug.get('examples_used'),
                  retrieval_ms=parse_debug.get('retrieval_ms'),
                  structured_attempts=parse_debug.get('structured_attempts'),
                  grounding_errors=parse_debug.get('grounding_errors'),
                  tasks=[{'type':t.get('type'),'categories':t.get('categories'),'query_zh':t.get('query_zh')}
                         for t in (raw_tasks or []) if isinstance(t,dict)],
                  out_of_scope_requests=getattr(parsed,'out_of_scope_requests',None))
            if parse_debug.get('fallback_reason') not in (None,'examples_disabled','grounding_sanitized'):
                parse_warnings.append('intent_parser:'+parse_debug['fallback_reason'])
            if parsed.out_of_scope_requests:parse_warnings.append('out_of_scope_requests_not_retrieved')
        else:intent=await self.classifier.classify(request.query,history)
        if request.output_language: intent.output_language=request.output_language
        yield 'intent',intent.model_dump()
        if plan is None and intent.intent!='invalid' and not intent.needs_clarification:
            yield 'status',{'stage':'parse_and_translate'}
            plan=await self.parser.parse(request.query,history,intent)
        if plan:plan.task_ids=[t.id for t in task_specs(plan)]
        structural_reason=self.answer_service.guard.structural_reason(intent,plan,request)
        trace('plan',tasks=[{'id':t.id,'type':t.type,'categories':t.categories,'query_zh':t.query_zh} for t in task_specs(plan)] if plan else [],
              constraints=plan.constraints.model_dump(exclude_defaults=True) if plan else {},
              structural_reason=structural_reason,needs_clarification=bool((plan and plan.needs_clarification) or intent.needs_clarification))
        if structural_reason or intent.intent=='invalid' or intent.needs_clarification or (plan and (plan.needs_clarification or plan.out_of_scope_requests)):
            outcome=await self.answer_service.precheck(request,intent,plan,history,parse_warnings,parsed_context)
            if outcome.decision=='clarify':
                if plan is None:plan=QueryPlan(constraints=Constraints(),retrieval_queries=[])
                plan.needs_clarification=True
                plan.clarification=outcome.clarification or localized('clarify',intent.output_language)
                result=ChatResult(answer=plan.clarification,original_query=request.query,intent=intent,plan=plan,warnings=parse_warnings,mode=self.s.mode)
            else:
                final=self.answer_service.reject(request,intent,plan,outcome.reason_code or 'intent_conflict',debug=outcome.debug)
                result=ChatResult(answer=final.answer,original_query=request.query,intent=intent,plan=plan,mode=self.s.mode,answer_result=final.model_dump())
            if plan:yield 'plan',{'original_query':request.query,'output_language':intent.output_language,**plan.model_dump()}
            yield 'sources',{'sources':[],'warnings':[]}
            yield 'delta',{'text':result.answer};yield 'final',result.model_dump();return
        yield 'plan',{'original_query':request.query,'output_language':intent.output_language,**plan.model_dump(),
                     'tasks':[t.model_dump() for t in task_specs(plan)],
                     **({'intent_parser':{k:parse_debug[k] for k in ['examples_used','selected_ids','retrieval_ms','total_ms','fallback_reason']}} if parse_debug else {})}
        yield 'status',{'stage':'retrieve_chinese_queries'}
        dify_start=time.perf_counter()
        try:sources,warnings=await self.retriever.retrieve(plan)
        finally:
            if current_metrics.get():current_metrics.get().times['dify_time']+=time.perf_counter()-dify_start
        metrics=current_metrics.get()
        if metrics is not None and not any(entry.get('stage')=='retrieval' for entry in metrics.trace):
            trace('retrieval',source_count=len(sources),warnings=list(warnings or []))
        warnings=parse_warnings+warnings
        if getattr(self.answer_service,'native_stream',False):
            yield 'status',{'stage':'evidence_audit','output_language':intent.output_language}
            all_sources={s.id:s for s in sources};displayed={}
            async for event,data in self.answer_service.answer_events(request,intent,plan,sources,history,warnings,parsed_context,retriever=self.retriever):
                if event=='retrieval_update':
                    sources,warnings=data
                    all_sources={s.id:s for s in sources}
                    if displayed:
                        yield 'sources',{'sources':[s.model_dump() for s in displayed.values()],'warnings':warnings}
                elif event=='paragraph':
                    for sid in data['source_ids']:
                        if sid in all_sources and sid not in displayed:
                            displayed[sid]=all_sources[sid]
                            yield 'source',all_sources[sid].model_dump()
                    yield 'sources',{'sources':[s.model_dump() for s in displayed.values()],'warnings':warnings}
                    yield 'paragraph',data
                    yield 'delta',{'text':data['text'],'paragraph_id':data['id'],'alias_of':'paragraph'}
                elif event=='complete':
                    final,approved,debug=data
                    if final.status=='refuse':
                        yield 'sources',{'sources':[],'warnings':warnings}
                        yield 'delta',{'text':final.answer}
                    result=ChatResult(answer=final.answer,original_query=request.query,intent=intent,plan=plan,sources=approved,warnings=warnings,mode=self.s.mode,
                                      answer_result={**final.model_dump(),'validation_mode':'pre_audit_answer_context'})
                    yield 'final',result.model_dump()
                elif event=='clarify':
                    plan.needs_clarification=True;plan.clarification=data
                    yield 'delta',{'text':data}
                    yield 'final',ChatResult(answer=data,original_query=request.query,intent=intent,plan=plan,mode=self.s.mode).model_dump()
                else:yield event,data
            return
        yield 'status',{'stage':'validate_and_generate','output_language':intent.output_language,'delivery':'buffered_after_validation'}
        final,approved_sources,debug=await self.answer_service.generate(request,intent,plan,sources,history,warnings,parsed_context)
        yield 'sources',{'sources':[s.model_dump() for s in approved_sources],'warnings':warnings}
        # This is validated buffered SSE, never an upstream token stream.
        for offset in range(0,len(final.answer),80):yield 'delta',{'text':final.answer[offset:offset+80]}
        result=ChatResult(answer=final.answer,original_query=request.query,intent=intent,plan=plan,sources=approved_sources,warnings=warnings,
                          mode=self.s.mode,answer_result=final.model_dump())
        yield 'final',result.model_dump()
