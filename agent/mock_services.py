"""Explicit offline demo; synthetic outputs never represent model validation."""
from core.schemas import IntentResult, QueryPlan, Constraints, RetrievalQuery, Evidence, Citation, EvidenceSynthesis


class MockClassifier:
    async def classify(self,query,history):
        english=not any('\u3400'<=c<='\u9fff' for c in query)
        return IntentResult(intent='doc_guide',confidence=0,reason='Mock fixture, not a semantic classification',
            input_language='en' if english else 'zh',output_language='en' if english else 'zh',classification_mode='mock')


class MockParser:
    async def parse(self,query,history,intent):
        return QueryPlan(constraints=Constraints(),retrieval_queries=[RetrievalQuery(query_zh='上海游览攻略（模拟查询）',categories=['guides'])])


class MockRetriever:
    async def retrieve(self,plan):
        from core.retrieval_context import task_specs
        from core.schemas import EvidenceBinding
        return [Evidence(id='S1',content='模拟证据：此内容只用于测试连接，不包含真实旅游事实。',citations=[Citation(dataset_id='mock',document='MOCK fixture')],
                         bindings=[EvidenceBinding(task_id=t.id,query_zh=t.query_zh,category=c,dataset_id='mock') for t in task_specs(plan) for c in t.categories])],['mock_data_not_travel_advice']
    async def close(self): pass


class MockLLM:
    async def close(self): pass
    async def structured(self,role,messages,schema):
        from core.answer_schemas import GuardAssessment,AnswerDraft,DraftReview
        import json
        data=json.loads(messages[-1]['content'])
        from agent.evidence_gate import EvidenceDecision
        if schema is EvidenceDecision:
            if data.get('stage')=='pre_retrieval':
                return EvidenceDecision(decision='deny',reason_code='out_of_scope')
            return EvidenceDecision(decision='allow',supported_tasks={t['id']:[s['id'] for s in data['evidence'] if t['id'] in s['candidate_task_ids']] for t in data['tasks']})
        if schema is GuardAssessment:
            pre=data.get('stage')=='pre_retrieval';plan=data.get('plan') or {};intent=data.get('intent') or {}
            if pre and (plan.get('needs_clarification') or intent.get('needs_clarification')):
                return GuardAssessment(decision='clarify',scope_ok=True,intent_consistent=True,tasks_complete=True,evidence_sufficient=False,
                                       clarification=plan.get('clarification') or ('Please clarify the place.' if data['output_language']=='en' else '请说明具体地点。'))
            if pre and intent.get('intent')=='invalid':
                return GuardAssessment(decision='refuse',reason_code='out_of_scope',scope_ok=False,intent_consistent=True,tasks_complete=True,evidence_sufficient=False)
            return GuardAssessment(decision='proceed',scope_ok=True,intent_consistent=True,tasks_complete=True,evidence_sufficient=True,
                                   task_support=[{'task_id':t['id'],'supported':True,'evidence':[{'source_id':s['id'],'quote':s['content']} for s in data['evidence']]} for t in data['tasks']])
        if schema is AnswerDraft:
            text='Mock demonstration only; no real retrieval or travel facts.' if data['output_language']=='en' else '这是 Mock 演示，未进行真实检索，不提供真实旅游事实。'
            tids=[t['id'] for t in data['tasks']]
            return AnswerDraft(status='answer',evidence_sufficient=True,supported_task_ids=tids,answer_language=data['output_language'],answer=text,
                               claims=[{'id':'claim_1','text':text,'task_ids':tids,'evidence':[{'source_id':s['id'],'quote':s['content']} for s in data['evidence']]}])
        if schema is DraftReview:
            return DraftReview(approved=True,scope_ok=True,intent_ok=True,all_tasks_covered=True,evidence_entails_answer=True,language_ok=True,
                               supported_task_ids=[t['id'] for t in data['tasks']],claim_checks=[{'claim_id':c['id'],'entailed':True,'explanation':'MOCK protocol fixture only'} for c in data['candidate']['claims']])
        return EvidenceSynthesis(notes=[])
    async def stream(self,messages):
        import json
        data=json.loads(messages[-1]['content'])
        if 'approved_tasks' in data:
            for task in data['approved_tasks']:
                text='Mock demonstration only; no real retrieval or travel facts.' if data['output_language']=='en' else '这是 Mock 演示，未进行真实检索，不提供真实旅游事实。'
                yield '['+task['id']+']'+text+' '+''.join('['+sid+']' for sid in task['evidence_ids'])+'\n\n'
            return
        yield 'Mock demonstration only; no real retrieval or travel facts. [S1]' if data['output_language']=='en' else '这是 Mock 演示，未进行真实检索，不提供真实旅游事实。[S1]'
