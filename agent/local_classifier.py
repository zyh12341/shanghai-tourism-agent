"""Optional inference adapter, loaded only when explicitly configured."""
import asyncio
import json
from pathlib import Path
from core.schemas import IntentResult
from core.llm_client import ServiceError
from agent.pipeline import fallback_language

class LocalModelClassifier:
    def __init__(self,settings):
        self.s=settings;self.predictor=None

    def load(self):
        if self.predictor:return
        if not self.s.local_classifier_path:raise ServiceError('local_classifier_not_configured',503)
        try:
            from training.intent_classifier.predict import Predictor
            self.predictor=Predictor(self.s.local_classifier_path,self.s.local_classifier_device)
        except (ImportError,ValueError,OSError,RuntimeError) as e:
            raise ServiceError('local_classifier_unvalidated_or_unavailable',503) from e

    async def classify(self,query,history):
        await asyncio.to_thread(self.load)
        output=await asyncio.to_thread(self.predictor.predict,query)
        from core.schemas import ChatRequest
        import re
        lang='mixed' if re.search(r'[\u3400-\u9fff]',query) and re.search('[A-Za-z]',query) else ('zh' if re.search(r'[\u3400-\u9fff]',query) else 'en')
        return IntentResult(intent=output['intent'],confidence=output['confidence'],reason='Local classifier; softmax confidence is not a calibrated probability',
            input_language=lang,output_language=fallback_language(ChatRequest(query=query)),classification_mode='local',
            probabilities=output['probabilities'],model_version=output['model_version'])

class HybridClassifier:
    def __init__(self,local,llm):self.local=local;self.llm=llm
    async def classify(self,query,history):
        try:result=await self.local.classify(query,history)
        except ServiceError:return await self.llm.classify(query,history)
        threshold=self.local.predictor.meta.get('hybrid_threshold')
        if threshold is None:raise ServiceError('hybrid_threshold_not_validated',503)
        if history or result.confidence<threshold:return await self.llm.classify(query,history)
        return result
