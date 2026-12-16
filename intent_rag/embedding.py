"""SentenceTransformer with original local pretrained weights, never a classifier checkpoint."""
from __future__ import annotations

import hashlib
import json
import importlib.metadata
from pathlib import Path
import numpy as np


class EmbeddingUnavailable(RuntimeError):
    pass


class LocalEmbedding:
    dimension = 384
    model_id = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
    revision = 'e8f8c211226b894fcb81acc59f3b34ba3efd5f42'

    def __init__(self, path, device='cpu'):
        self.path = Path(path).resolve()
        self.device = device
        self.model = None
        self._file_state = None
        self._fingerprint = None

    def fingerprint(self):
        if (self.path/'classifier.pt').exists() or (self.path.parent/'classifier.pt').exists():
            raise EmbeddingUnavailable('Classifier checkpoints cannot serve as pretrained embeddings')
        required = ['model.safetensors','config.json','tokenizer.json','tokenizer_config.json']
        required += [name for name in ['special_tokens_map.json','sentencepiece.bpe.model'] if (self.path/name).exists()]
        try:
            state = [(name,(self.path/name).stat().st_size,(self.path/name).stat().st_mtime_ns) for name in required]
            if state != self._file_state:
                hashes = {name:hashlib.sha256((self.path/name).read_bytes()).hexdigest() for name in required}
                cfg=json.loads((self.path/'config.json').read_text(encoding='utf-8'))
                if cfg.get('hidden_size')!=384 or cfg.get('num_hidden_layers')!=12:
                    raise EmbeddingUnavailable('Expected original 384-dimensional multilingual MiniLM-L12')
                spec={'model_id':self.model_id,'revision':self.revision,'files':hashes,
                      'pooling':'attention_mask_mean','max_seq_length':128,'normalize':True,'implementation':1,
                      'libraries':{name:importlib.metadata.version(name) for name in ['sentence-transformers','transformers','torch']}}
                self._fingerprint=hashlib.sha256(json.dumps(spec,sort_keys=True).encode()).hexdigest()
                self._file_state=state
                self.model=None
            return self._fingerprint
        except OSError as exc:
            raise EmbeddingUnavailable('Original local pretrained model is unavailable') from exc

    def load(self):
        self.fingerprint()
        if self.model is not None:return
        try:
            import torch
            from sentence_transformers import SentenceTransformer, models
            torch.set_num_threads(4)
            # Existing cache contains the exact original Transformer, but not ST's tiny
            # modules.json/1_Pooling files. Reconstruct the model-card mean pooling.
            transformer=models.Transformer(str(self.path),max_seq_length=128,
                                           model_args={'local_files_only':True},tokenizer_args={'local_files_only':True})
            pooling=models.Pooling(384,pooling_mode_mean_tokens=True,pooling_mode_cls_token=False,
                                   pooling_mode_max_tokens=False,pooling_mode_mean_sqrt_len_tokens=False)
            self.model=SentenceTransformer(modules=[transformer,pooling],device=self.device)
            self.model.eval()
        except (ImportError,OSError,RuntimeError,ValueError) as exc:
            raise EmbeddingUnavailable('Local SentenceTransformer could not be loaded') from exc

    def encode(self, texts):
        if not texts:return np.zeros((0,384),dtype=np.float32)
        self.load()
        vectors=np.asarray(self.model.encode(texts,batch_size=32,show_progress_bar=False,
                                            convert_to_numpy=True,normalize_embeddings=True),dtype=np.float32)
        if vectors.shape!=(len(texts),384) or not np.isfinite(vectors).all():
            raise EmbeddingUnavailable('Invalid local embedding dimensions or values')
        norms=np.linalg.norm(vectors,axis=1,keepdims=True)
        if np.any(norms<1e-8):raise EmbeddingUnavailable('Zero embedding vector')
        return vectors/norms
