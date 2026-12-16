"""Verify the new gateway accepts DeepSeek's non-thinking switch before enabling it."""
import asyncio,json,time
import httpx
from dotenv import set_key
from core.config import ROOT,Settings


async def main():
    s=Settings.load();start=time.perf_counter()
    row={'base_url':s.llm_base_url,'model':s.generation_model,'thinking_requested':'disabled'}
    async with httpx.AsyncClient(timeout=45,trust_env=False) as client:
        response=await client.post(s.llm_base_url+'/chat/completions',headers={'Authorization':'Bearer '+s.llm_api_key},
            json={'model':s.generation_model,'thinking':{'type':'disabled'},'messages':[{'role':'user','content':'Reply exactly: NON_THINKING_OK'}],'max_tokens':64,'temperature':0})
        row['http_status']=response.status_code
        if response.status_code==200:
            packet=response.json();choice=packet.get('choices',[{}])[0].get('message',{});usage=packet.get('usage',{})
            row.update(passed=choice.get('content','').strip()=='NON_THINKING_OK' and not choice.get('reasoning_content'),
                       reasoning_tokens=usage.get('completion_tokens_details',{}).get('reasoning_tokens'),usage=usage)
        else:row['passed']=False
    row['elapsed_ms']=(time.perf_counter()-start)*1000
    if row.get('passed'):
        set_key(str(ROOT/'.env'),'LLM_THINKING_MODE','disabled',quote_mode='never')
        # Conservative start spacing remains in force alongside a two-request semaphore.
        set_key(str(ROOT/'.env'),'LLM_MIN_INTERVAL_SECONDS','2',quote_mode='never')
    (ROOT/'reports/performance/NON_THINKING_PROBE.json').write_text(json.dumps(row,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(row,ensure_ascii=False),flush=True)


if __name__=='__main__':asyncio.run(main())
