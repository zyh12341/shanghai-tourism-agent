"""Optional real Dify-only check after user configures credentials. No uploads."""
import argparse
import asyncio
import json
from core.config import Settings
from core.schemas import QueryPlan,Constraints,RetrievalQuery
from core.llm_client import ServiceError
from tools.dify_rag_tool import DifyRetriever


async def main(category):
    s=Settings.load()
    missing=[]
    if not s.dify_base_url: missing.append('DIFY_BASE_URL')
    if not s.dify_api_key: missing.append('DIFY_DATASET_API_KEY')
    if not s.datasets.get(category): missing.append('DIFY_DATASET_'+category.upper())
    if missing:
        print(json.dumps({'status':'not_run','missing':missing,'dify_tested':False}));return
    c=DifyRetriever(s)
    try:
        sources,warnings=await c.retrieve(QueryPlan(constraints=Constraints(),retrieval_queries=[RetrievalQuery(query_zh='上海绒绣' if category=='heritage' else '上海旅游相关资料',categories=[category])]))
        print(json.dumps({'status':'passed','matched_chunks':len(sources),'warnings':warnings,'empty':not sources}))
    except ServiceError as e: print(json.dumps({'status':'failed','code':e.code}))
    finally: await c.close()


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--category',choices=['attractions','guides','hotels','dining','transport','heritage'],default='guides')
    asyncio.run(main(p.parse_args().category))
