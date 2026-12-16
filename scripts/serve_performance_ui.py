"""Local-only browser verification: real LLM/Embedding, clearly fictional knowledge."""
import json
from fastapi import Request
from fastapi.responses import HTMLResponse
from core.config import ROOT,Settings
from core.llm_client import LLMClient
from core.timing import current_metrics
from agent.pipeline import TourismAgent
from main import create_app
from scripts.performance_fixtures import FixedKnowledgeRetriever,fixed_case
from intent_rag.schemas import ParsedIntent


class FixedUIParser:
    """Isolate browser rendering from model parsing variability; not an intent evaluation."""
    async def start(self):return True
    async def parse_with_debug(self,query,history,output_language=None):
        _,intent,plan,_,_=fixed_case('T4')
        parsed=ParsedIntent(intent=intent.intent,confidence=0,reason='Fixed UI parser fixture, not a model result',input_language='zh',output_language=output_language or 'zh',
                            constraints=plan.constraints,constraint_evidence={'duration_days':query,'pace':query},tasks=plan.tasks)
        return parsed,{'classification_mode':'llm_only','fallback_reason':'examples_disabled','examples_used':0,'selected_ids':[],
                       'retrieval_ms':0,'total_ms':0}


class UIAgent(TourismAgent):
    async def _events(self,request,history):
        if current_metrics.get():current_metrics.get().fixture_name='T4'
        async for event,data in super()._events(request,history):yield event,data


def build():
    settings=Settings.load()
    settings.mode="live"
    settings.sample_routes=True
    settings.answer_audit_path=str(ROOT/'reports/performance/UI_MODEL_AUDIT.jsonl')
    agent=UIAgent(settings,llm=LLMClient(settings),retriever=FixedKnowledgeRetriever())
    agent.answer_service.origin='fixture'
    agent.unified=FixedUIParser();agent.index=None
    app=create_app(settings,agent)
    app.router.routes[:]=[route for route in app.router.routes if getattr(route,'path',None)!='/']

    @app.get('/')
    async def fixture_page():
        text=(ROOT/'static/index.html').read_text(encoding='utf-8')
        text=text.replace('<h1>','<p>TEST FIXTURES ONLY：固定解析计划与虚构知识资料；审核和生成真实调用新模型。仅验证前端，未连接Dify。</p><h1>',1)
        script='''<script>
document.getElementById('query').value=QUERY;
let uiStarted=null;
document.getElementById('send').addEventListener('click',()=>{uiStarted=performance.now();});
new MutationObserver(()=>{
 if(uiStarted===null)return;
 const record={at:(performance.now()-uiStarted)/1000,
  answer_length:document.getElementById('answer')?.textContent.length,
  progress:document.getElementById('progress')?.textContent,
  completion:document.getElementById('completion')?.textContent,
  source_count:document.getElementById('sources')?.children.length};
 fetch('/test-ui-render',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(record)});
}).observe(document.body,{childList:true,subtree:true,characterData:true});
</script>'''.replace('QUERY',json.dumps(fixed_case('T4')[0].query,ensure_ascii=False))
        return HTMLResponse(text.replace('</html>',script+'</html>'))

    @app.post('/test-ui-render')
    async def ui_event(request:Request):
        row=await request.json()
        row={key:row.get(key) for key in ['at','answer_length','progress','completion','source_count']}
        with (ROOT/'reports/performance/UI_RENDER_EVENTS.jsonl').open('a',encoding='utf-8') as handle:
            handle.write(json.dumps(row,ensure_ascii=False)+'\n')
        return {'saved':True}

    return app


if __name__=='__main__':
    import uvicorn
    uvicorn.run(build(),host='127.0.0.1',port=8017,log_level='warning')
