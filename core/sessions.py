from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from time import monotonic
from .llm_client import ServiceError


class SessionStore:
    """Local demonstration only: bounded in-memory turns, 30-minute TTL."""
    def __init__(self,limit=100,ttl=1800): self.items={}; self.limit=limit; self.ttl=ttl

    @asynccontextmanager
    async def conversation(self,user,session):
        if not session:
            yield {'turns':[]}; return
        key=(user,session); now=monotonic()
        for k,value in list(self.items.items()):
            if not value['lock'].locked() and now-value['touched']>self.ttl: del self.items[k]
        if key not in self.items:
            if len(self.items)>=self.limit:
                free=[(v['touched'],k) for k,v in self.items.items() if not v['lock'].locked()]
                if not free: raise ServiceError('sessions_busy',503)
                del self.items[min(free)[1]]
            self.items[key]={'lock':asyncio.Lock(),'turns':[],'touched':now}
        item=self.items[key]
        async with item['lock']:
            try: yield item
            finally: item['touched']=monotonic()

    @staticmethod
    def remember(item,question,answer):
        item['turns']=(item['turns']+[{'role':'user','content':question},{'role':'assistant','content':answer[:5000]}])[-12:]
