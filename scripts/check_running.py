"""Read the actual running reader SSE endpoint, retaining delivery times."""
import argparse
import asyncio
import json
import time
import uuid
from pathlib import Path

import httpx


async def run(args):
    started=time.perf_counter()
    events=[]
    kind=None
    async with httpx.AsyncClient(timeout=120,trust_env=False) as client:
        health=(await client.get(args.base+'/api/health')).json()
        endpoint=args.base+'/api/chat/stream'+('' if args.developer else '?reader=true')
        async with client.stream('POST',endpoint,json={
                'query':args.query,'session_id':'live-review-'+uuid.uuid4().hex}) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if line.startswith('event: '):
                    kind=line[7:]
                elif line.startswith('data: '):
                    events.append({'event':kind,'t':round(time.perf_counter()-started,3),
                                   'data':json.loads(line[6:])})
    path=Path(args.out)
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps({'query':args.query,'health':health,'events':events},ensure_ascii=False,indent=2),'utf8')
    first=next((x['t'] for x in events if x['event']=='paragraph'),None)
    done=next((x for x in events if x['event']=='done'),{})
    final=next((x['data'] for x in events if x['event']=='final'),{})
    print('build',health.get('build_id'),'first',first,'done',done.get('t'),'status',done.get('data',{}).get('status'))
    print(final.get('answer',''))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('query')
    p.add_argument('--base',default='http://127.0.0.1:8001')
    p.add_argument('--out',required=True)
    p.add_argument('--developer',action='store_true',help='Retain source and intent events for diagnosis')
    asyncio.run(run(p.parse_args()))
