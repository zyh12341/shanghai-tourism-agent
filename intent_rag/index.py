from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import uuid
from datetime import datetime,timezone
from pathlib import Path
import numpy as np
from intent_rag.schemas import IntentCase
from intent_rag.embedding import LocalEmbedding, EmbeddingUnavailable


class LocalCaseIndex:
    def __init__(self, settings, embedder=None):
        self.s=settings
        self.case_path=Path(settings.intent_case_path)
        self.cache=Path(settings.intent_index_path)
        self.embedder=embedder or LocalEmbedding(settings.intent_embedding_path,settings.intent_embedding_device)
        self.cases=[];self.vectors=None;self.signature='';self.lock=threading.RLock()
        self.ready=False;self.last_error='';self.build_count=0

    def build(self, force=False):
        with self.lock:
            self.ready=False
            raw=self.case_path.read_bytes()
            fingerprint=hashlib.sha256(raw).hexdigest()
            model=self.embedder.fingerprint()
            signature=hashlib.sha256((fingerprint+model).encode()).hexdigest()
            cases=[IntentCase.model_validate(json.loads(line)) for line in raw.decode('utf-8-sig').splitlines() if line.strip()]
            cases=[c for c in cases if c.review_status in ('machine_verified','human_approved')]
            if not cases or len({c.id for c in cases})!=len(cases):raise ValueError('Empty cases or duplicate IDs')
            if not force and signature==self.signature and self.vectors is not None:
                self.ready=True;return False
            try:
                meta=json.loads((self.cache/'meta.json').read_text(encoding='utf-8'))
                matrix=np.load(self.cache/'vectors.npy',allow_pickle=False)
                if force or meta['signature']!=signature or meta['ids']!=[c.id for c in cases]:raise ValueError('Stale index')
                if matrix.dtype!=np.float32 or matrix.shape!=(len(cases),384) or not np.isfinite(matrix).all() or not np.allclose(np.linalg.norm(matrix,axis=1),1,atol=1e-4):raise ValueError('Invalid index')
                if hashlib.sha256(matrix.tobytes()).hexdigest()!=meta['vectors_sha256']:raise ValueError('Corrupt index')
            except (OSError,ValueError,KeyError,TypeError):
                matrix=self.embedder.encode([c.query for c in cases])
                self.cache.mkdir(parents=True,exist_ok=True)
                meta={'signature':signature,'data_sha256':fingerprint,'model_fingerprint':model,
                      'model_id':self.embedder.model_id,'revision':self.embedder.revision,'dimension':384,
                      'created_at_utc':datetime.now(timezone.utc).isoformat(),'device':self.s.intent_embedding_device,
                      'normalization':'L2','ids':[c.id for c in cases],
                      'vectors_sha256':hashlib.sha256(matrix.tobytes()).hexdigest()}
                token=uuid.uuid4().hex
                vector_tmp=self.cache/(token+'.npy.tmp');meta_tmp=self.cache/(token+'.json.tmp')
                try:
                    with vector_tmp.open('wb') as f:np.save(f,matrix,allow_pickle=False)
                    meta_tmp.write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
                    vector_tmp.replace(self.cache/'vectors.npy');meta_tmp.replace(self.cache/'meta.json')
                finally:
                    vector_tmp.unlink(missing_ok=True);meta_tmp.unlink(missing_ok=True)
                self.build_count+=1
            self.cases=cases;self.vectors=matrix;self.signature=signature;self.ready=True;self.last_error=''
            return True

    async def build_index(self, force=False):
        try:
            await asyncio.to_thread(self.build,force)
            if hasattr(self.embedder,'load'):await asyncio.to_thread(self.embedder.load)
            return True
        except (EmbeddingUnavailable,OSError,ValueError,RuntimeError):
            self.ready=False;self.last_error='local_case_index_unavailable'
            return False

    def search(self, query):
        with self.lock:
            if not re.search(r'[A-Za-z\u3400-\u9fff]',query):
                return {'query':query,'candidates':[],'examples':[],'fallback_reason':'query_has_no_language_signal'}
            self.build()  # detects edits, deletes, model changes, and corrupt persisted vectors
            q=self.embedder.encode([query])[0]
            scores=self.vectors@q
            ranked=np.argsort(-scores)[:self.s.intent_recall_k].tolist()
            eligible=[i for i in ranked if float(scores[i])>=self.s.intent_min_score]
            chosen=[];reasons={};seen=set()
            while eligible and len(chosen)<self.s.intent_example_k:
                pool=[i for i in eligible if self.cases[i].semantic_group_id not in seen and not any(self.cases[i].intent==self.cases[j].intent and float(self.vectors[i]@self.vectors[j])>=.985 for j in chosen)]
                if not pool:break
                def mmr(i):return self.s.intent_mmr_lambda*float(scores[i])-(1-self.s.intent_mmr_lambda)*max([float(self.vectors[i]@self.vectors[j]) for j in chosen] or [0])
                pick=max(pool,key=mmr)
                chosen.append(pick);seen.add(self.cases[pick].semantic_group_id)
                reasons[pick]='relevance' if len(chosen)==1 else 'mmr_diversity'
                eligible.remove(pick)
            # Only add a relevant boundary contrast, never an arbitrary minority label.
            if chosen and len(chosen)>=2 and len({self.cases[i].intent for i in chosen})==1:
                contrast=next((i for i in ranked if self.cases[i].intent!=self.cases[chosen[0]].intent
                               and float(scores[i])>=max(self.s.intent_min_score,float(scores[chosen[0]])-.15)),None)
                if contrast is not None:
                    removed=chosen.pop();reasons.pop(removed,None);chosen.append(contrast);reasons[contrast]='relevant_boundary_contrast'
            budget=0;final=[]
            for i in chosen:
                size=len(self.cases[i].model_dump_json())
                if budget+size<=self.s.intent_example_max_chars:final.append(i);budget+=size
            return {'query':query,'index_signature':self.signature,'min_score':self.s.intent_min_score,
                    'candidates':[{'id':self.cases[i].id,'query':self.cases[i].query,'language':self.cases[i].language,
                                   'intent':self.cases[i].intent,'score':float(scores[i]),'selected':i in final,
                                   'selection_reason':reasons.get(i,'not_selected_or_below_threshold')} for i in ranked],
                    'examples':[self.cases[i].model_dump() for i in final],
                    'fallback_reason':None if final else 'no_relevant_examples'}

    async def retrieve_debug(self, query):
        try:return await asyncio.to_thread(self.search,query)
        except (EmbeddingUnavailable,OSError,ValueError,RuntimeError):
            self.ready=False;self.last_error='local_embedding_or_index_unavailable'
            return {'query':query,'candidates':[],'examples':[],'fallback_reason':self.last_error}
