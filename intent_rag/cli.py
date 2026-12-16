"""python -m intent_rag.cli build|retrieve|parse|review"""
import argparse
import asyncio
import html
import json
from pathlib import Path
from core.config import ROOT, Settings
from core.llm_client import LLMClient, ServiceError
from intent_rag.index import LocalCaseIndex
from agent.rag_intent_parser import RAGIntentParser


async def main(args):
    settings=Settings.load()
    if args.device:settings.intent_embedding_device=args.device
    if args.command=='build':
        idx=LocalCaseIndex(settings)
        ok=await idx.build_index(args.force)
        print(json.dumps({'ready':ok,'cases':len(idx.cases),'dimension':384,'signature':idx.signature,'error':idx.last_error},ensure_ascii=False))
        return 0 if ok else 1
    if args.command=='retrieve':
        result=await LocalCaseIndex(settings).retrieve_debug(args.query)
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0
    if args.command=='review':
        records=[]
        for path in [Path(settings.intent_case_path),ROOT/'intent_rag/data/pending_review.jsonl']:
            if path.exists():records.extend(json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip())
        rows=[]
        for row in sorted(records,key=lambda r:(not bool(r.get('risk_flags') or r.get('reason')),r['id'])):
            cells=[row.get('id'),row.get('query'),row.get('intent'),row.get('language'),row.get('review_status','pending_human'),json.dumps(row.get('risk_flags') or row.get('reason',''),ensure_ascii=False),json.dumps(row.get('tasks',[]),ensure_ascii=False)]
            rows.append('<tr>'+''.join('<td>'+html.escape(str(c))+'</td>' for c in cells)+'</tr>')
        target=ROOT/'reports/INTENT_RAG_REVIEW.html';target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text('<!doctype html><meta charset="utf-8"><title>意图案例集中审核</title><style>body{font-family:system-ui;padding:20px}td,th{border:1px solid #ccc;padding:8px;vertical-align:top}table{border-collapse:collapse}input{width:80%;padding:8px}</style><h1>意图案例集中审核</h1><p>机器标注不是人工金标准。高风险/待定优先；此表不会自动批准。</p><input id="q" placeholder="按地点、标签、ID、风险检索"><table><thead><tr><th>ID</th><th>问题</th><th>意图</th><th>语言</th><th>审核状态</th><th>风险</th><th>任务及中文查询</th></tr></thead><tbody>'+''.join(rows)+'</tbody></table><script>document.querySelector("#q").oninput=e=>document.querySelectorAll("tbody tr").forEach(r=>r.hidden=!r.textContent.toLowerCase().includes(e.target.value.toLowerCase()))</script>',encoding='utf-8')
        print(str(target));return 0
    llm=LLMClient(settings)
    try:
        parser=RAGIntentParser(settings,llm,use_examples=not args.no_examples)
        result,debug=await parser.parse_with_debug(args.query,[],args.output_language)
        print(json.dumps({'result':result.model_dump(),'debug':debug},ensure_ascii=False,indent=2));return 0
    except ServiceError as exc:
        print(json.dumps({'error':exc.code,'actual_api_succeeded':False}));return 1
    finally:await llm.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('command',choices=['build','retrieve','parse','review'])
    parser.add_argument('--query',default='');parser.add_argument('--force',action='store_true')
    parser.add_argument('--device',choices=['cpu','cuda']);parser.add_argument('--no-examples',action='store_true')
    parser.add_argument('--output-language',choices=['zh','en'])
    raise SystemExit(asyncio.run(main(parser.parse_args())))
