"""Opt-in local diagnostic for a truncated structured response. Makes real calls."""
import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from core.llm_client import LLMClient

original=LLMClient.__init__


def instrument(self,*args,**kwargs):
    original(self,*args,**kwargs)
    async def capture(response):
        if not response.request.url.path.endswith('/chat/completions'):
            return
        request=json.loads(response.request.content)
        if request.get('stream'):
            return
        await response.aread()
        if response.status_code!=200:
            return
        packet=response.json()
        choice=(packet.get('choices') or [{}])[0]
        if choice.get('finish_reason')=='length':
            path=Path('reports/truncated_structured.jsonl')
            with path.open('a',encoding='utf8') as f:
                f.write(json.dumps({'max_tokens':request.get('max_tokens'),'choice':choice,
                                    'usage':packet.get('usage')},ensure_ascii=False)+'\n')
    self.http.event_hooks['response']=[capture]


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('query')
    args=p.parse_args()
    LLMClient.__init__=instrument
    from scripts.diagnose_query import run
    asyncio.run(run(SimpleNamespace(query=args.query,reader=False,session=None,output_language=None,
                                   label='truncation',out='reports/review_truncation.json')))
