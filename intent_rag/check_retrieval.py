"""Real local similarity distributions, without classifying or opening test data."""
import json
import time
from collections import Counter
import numpy as np
from core.config import Settings,ROOT
from intent_rag.index import LocalCaseIndex
from intent_rag.check_live import PROBES


def main():
    settings=Settings.load();idx=LocalCaseIndex(settings)
    start=time.perf_counter();idx.build();build_ms=(time.perf_counter()-start)*1000
    start=time.perf_counter();idx.embedder.load();warmup_ms=(time.perf_counter()-start)*1000
    controls=['qzxv blorp krtz 918273','~~~~~~','Describe the isotope fractionation in a hydrothermal vent.','请解释纺锤体检查点的蛋白质调控机制。']
    rows=[]
    for id,query,kind in [(p['id'],p['query'],'independent_functional_probe') for p in PROBES]+[(f'C{i}',q,'unrelated_or_nonsensical_control') for i,q in enumerate(controls)]:
        start=time.perf_counter();result=idx.search(query)
        rows.append({'id':id,'query':query,'kind':kind,'top1':result['candidates'][0]['score'] if result['candidates'] else None,
                     'selected_count':len(result['examples']),'selected_intents':dict(Counter(r['intent'] for r in result['examples'])),
                     'latency_ms':(time.perf_counter()-start)*1000,'trace':result})
    scores=[r['top1'] for r in rows if r['kind']=='independent_functional_probe']
    report={'case_count':len(idx.cases),'dimension':384,'device':settings.intent_embedding_device,
            'build_or_load_ms':build_ms,'model_warmup_ms':warmup_ms,'configured_floor':settings.intent_min_score,'index_signature':idx.signature,
            'functional_top1_quantiles':dict(zip(['min','p25','median','p75','max'],np.quantile(scores,[0,.25,.5,.75,1]).tolist())),
            'coverage_by_floor':{str(t):sum(s>=t for s in scores) for t in [.2,.25,.3,.35,.4,.5,.6]},
            'threshold_interpretation':'provisional relevance floor; no class labels used to optimize it; not inherited from BGE',
            'tests_opened':False,'rows':rows}
    target=ROOT/'reports/intent_rag/RETRIEVAL_DIAGNOSTICS.json';target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='rows'},ensure_ascii=False))


if __name__=='__main__':main()
