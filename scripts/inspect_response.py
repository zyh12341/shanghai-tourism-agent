"""Safe structural probe: no credentials or full upstream bodies printed."""
import asyncio,json,argparse
import httpx
from core.config import Settings
from core.llm_client import LLMClient
from core.schemas import IntentResult
from agent.intent_router import PROMPT
from agent.query_parser import PROMPT as PARSER_PROMPT
from core.schemas import QueryPlan


async def main(role):
    s=Settings.load();c=LLMClient(s)
    messages=[{'role':'system','content':(PROMPT if role=='classify' else PARSER_PROMPT)+'\n只输出一个JSON对象，符合此schema：'+json.dumps((IntentResult if role=='classify' else QueryPlan).model_json_schema(),ensure_ascii=False)},
              {'role':'user','content':'Where is the Bund? output_language=en'}]
    try:
        r=await c.http.post(s.llm_base_url+'/chat/completions',headers=c.headers(),json=c.payload(role,messages))
        info={'http_status':r.status_code,'content_type':r.headers.get('content-type'),'role':role}
        try:
            packet=r.json();info['top_keys']=list(packet)[:20] if isinstance(packet,dict) else str(type(packet))
            if isinstance(packet,dict) and packet.get('choices'):
                choice=packet['choices'][0];message=choice.get('message') or {}
                info.update(choice_keys=list(choice),message_keys=list(message),finish_reason=choice.get('finish_reason'),
                    content_type_name=type(message.get('content')).__name__,content_chars=len(message.get('content') or ''),
                    reasoning_chars=len(message.get('reasoning_content') or ''),usage=packet.get('usage'))
            if isinstance(packet,dict) and packet.get('error'): info['error_present']=True
        except ValueError: info['json_valid']=False
        print(json.dumps(info,ensure_ascii=True),flush=True)
    finally: await c.close()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--role',choices=['classify','parser'],default='classify')
    asyncio.run(main(p.parse_args().role))
