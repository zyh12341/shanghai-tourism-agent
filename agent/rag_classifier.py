"""Independent optional embeddings; no chat endpoint substitutes or old caches."""
from __future__ import annotations

import hashlib
import json
import logging
import math
from pathlib import Path
import httpx
from core.config import ROOT
from core.schemas import IntentResult

log = logging.getLogger(__name__)


def unit(vector):
    if not isinstance(vector, list) or not vector or any(isinstance(x, bool) or not isinstance(x,(int,float)) or not math.isfinite(x) for x in vector):
        raise ValueError('Invalid embedding vector')
    norm = math.sqrt(sum(x*x for x in vector))
    if norm == 0: raise ValueError('Zero embedding vector')
    return [x/norm for x in vector]


class RAGClassifier:
    def __init__(self, settings, sample_file=None, cache_dir=None, transport=None):
        self.s = settings
        self.sample_file = Path(sample_file or ROOT/'data/intent_samples.json')
        self.cache = Path(cache_dir or ROOT/'.cache')/'shanghai_intent_index.json'
        self.samples, self.vectors = [], []
        self.ready = False
        self.transport = transport
        self.fingerprint = ''

    async def embed(self, texts):
        async with httpx.AsyncClient(timeout=self.s.timeout, transport=self.transport, trust_env=False) as client:
            r = await client.post(self.s.embedding_base_url.rstrip('/')+'/embeddings',
                headers={'Authorization':'Bearer '+self.s.embedding_api_key}, json={'model':self.s.embedding_model,'input':texts})
            if r.status_code != 200: raise ValueError('Embedding HTTP failure')
            data = sorted(r.json()['data'], key=lambda x:x['index'])
            if [x['index'] for x in data] != list(range(len(texts))): raise ValueError('Embedding index mismatch')
            vectors = [unit(x['embedding']) for x in data]
            if len({len(v) for v in vectors}) != 1: raise ValueError('Embedding dimension mismatch')
            return vectors

    async def build_index(self):
        self.ready = False
        if not self.s.embedding_enabled or not all([self.s.embedding_base_url,self.s.embedding_api_key,self.s.embedding_model]):
            log.info('Classifier: LLM-only (embedding disabled or incomplete)')
            return False
        try:
            self.samples = json.loads(self.sample_file.read_text(encoding='utf-8'))
            if not self.samples: raise ValueError('Empty classification samples')
            for s in self.samples:
                if not isinstance(s.get('query'), str) or s.get('intent') not in ('fact','doc_guide','multi_mix','invalid'):
                    raise ValueError('Invalid classification sample')
            digest = json.dumps({'samples':self.samples,'model':self.s.embedding_model,'base':self.s.embedding_base_url},ensure_ascii=False,sort_keys=True)
            self.fingerprint = hashlib.sha256(digest.encode()).hexdigest()
            if self.cache.exists():
                try:
                    cached=json.loads(self.cache.read_text(encoding='utf-8'))
                    vectors=[unit(v) for v in cached['vectors']]
                    if cached['fingerprint']==self.fingerprint and len(vectors)==len(self.samples) and len({len(v) for v in vectors})==1:
                        self.vectors=vectors; self.ready=True; return True
                except (ValueError,KeyError,TypeError): pass
            self.vectors=await self.embed([x['query'] for x in self.samples])
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            tmp=self.cache.with_suffix('.tmp')
            tmp.write_text(json.dumps({'fingerprint':self.fingerprint,'vectors':self.vectors}),encoding='utf-8'); tmp.replace(self.cache)
            self.ready=True
            return True
        except (httpx.HTTPError,ValueError,KeyError,TypeError,OSError):
            log.warning('Classifier: LLM-only (embedding index unavailable)')
            return False

    async def retrieve(self, query):
        if not self.ready: return []
        try:
            vector=(await self.embed([query]))[0]
            if len(vector)!=len(self.vectors[0]):
                self.cache.unlink(missing_ok=True)
                if not await self.build_index(): return []
                if len(vector)!=len(self.vectors[0]): self.ready=False; return []
            scores=[sum(a*b for a,b in zip(vector,v)) for v in self.vectors]
            ranked=sorted(enumerate(scores),key=lambda x:x[1],reverse=True)[:self.s.rag_top_k]
            return [{'query':self.samples[i]['query'],'intent':self.samples[i]['intent'],'score':score} for i,score in ranked if score>=self.s.rag_min_score]
        except (httpx.HTTPError,ValueError,KeyError,TypeError,IndexError):
            log.warning('Classifier: LLM-only for current request (embedding retrieval unavailable)')
            return []
