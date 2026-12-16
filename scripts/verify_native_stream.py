"""One real, bounded SJTU stream capability probe, before changing the serving chain."""
import asyncio
import json
import time
from core.config import ROOT, Settings
from core.llm_client import LLMClient, ServiceError
from core.timing import current_metrics,RequestMetrics


async def main():
    folder = ROOT / 'reports/performance'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'NEW_PROVIDER_STREAM_PROBE.json'
    settings = Settings.load()
    settings.generation_max_tokens = 256
    client = LLMClient(settings)
    packets = []
    start = time.perf_counter()
    metrics=RequestMetrics();token=current_metrics.set(metrics)
    result = {'actual_deepseek': True, 'actual_dify': False, 'purpose': 'native_stream_capability_only', 'base_url':settings.llm_base_url,'model':settings.generation_model}
    try:
        async for text in client.stream([
            {'role': 'system', 'content': 'This is a transport test, not tourism advice. Output eight short numbered lines, each saying: Native streaming test. No other content.'},
            {'role': 'user', 'content': 'Start the eight test lines now.'},
        ]):
            packets.append({'at_ms': (time.perf_counter() - start) * 1000, 'text': text})
        result.update(completed=True, chunks=packets, total_ms=(time.perf_counter() - start) * 1000,
                      first_chunk_ms=packets[0]['at_ms'] if packets else None,
                      incremental=len(packets) > 1 and packets[0]['at_ms'] < (time.perf_counter() - start) * 1000)
    except ServiceError as error:
        result.update(completed=False, error=error.code, chunks=packets)
    finally:
        await client.close()
        result['metrics']=metrics.snapshot();current_metrics.reset(token)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key != 'chunks'}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    asyncio.run(main())
