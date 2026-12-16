"""Build an auditable report from saved records; never calls APIs or approves data."""
import csv
import hashlib
import json
import statistics
import xml.etree.ElementTree as ET
from pathlib import Path
from core.config import ROOT,Settings

FOLDER=ROOT/'reports/performance'


def read(name):
    return [json.loads(line) for line in (FOLDER/name).read_text(encoding='utf-8').splitlines()]


def quantile(values,p):
    values=sorted(values);index=(len(values)-1)*p;low=int(index);high=min(low+1,len(values)-1)
    return values[low]+(values[high]-values[low])*(index-low)


def stats(rows):
    values=[row['client_total_time'] for row in rows]
    first=[row['client_first_visible_time'] for row in rows]
    return {'n':len(rows),'mean_calls':statistics.mean(row['metrics']['llm_call_count'] for row in rows),
            'first_mean':statistics.mean(first),'first_p50':quantile(first,.5),'first_p95':quantile(first,.95),
            'total_mean':statistics.mean(values),'total_p50':quantile(values,.5),'total_p95':quantile(values,.95)}


def main():
    blocks={p.stem.removeprefix('LIVE_BENCHMARK_'):read(p.name) for p in FOLDER.glob('LIVE_BENCHMARK_*.jsonl')}
    current=blocks['chatanywhere_v1'];groups=blocks['chatanywhere_concurrency_v2']
    normal=[r for r in current+groups if r['mode']=='fast' and r['cohort']=='single' and r['status']=='answer']
    summary=stats(normal)
    metrics=[r['metrics'] for r in normal]
    phase_fields=['embedding_time','intent_llm_time','dify_time','evidence_filter_time','evidence_llm_time','llm_queue_time','generation_ttft','first_visible_time','generation_time','total_time','llm_call_count','prompt_tokens','output_tokens']
    request_logs=ROOT/'logs/request_timings.jsonl'
    end_records={}
    if request_logs.exists():
        end_records={row['request_id']:row for row in [json.loads(line) for line in request_logs.read_text(encoding='utf-8').splitlines()] if row.get('request_id')}
    columns=['version','id','mode','cohort','actual_participants','complete','status','matches_design','client_first_visible_time','client_total_time']+phase_fields+['outcome']
    with (FOLDER/'STAGE_TIMINGS.csv').open('w',encoding='utf-8-sig',newline='') as handle:
        writer=csv.DictWriter(handle,fieldnames=columns);writer.writeheader()
        for version,rows in blocks.items():
            for row in rows:
                m=row.get('metrics') or end_records.get(row.get('request_id'),{})
                participants=row.get('concurrency_group_size')
                if participants is None:participants=sum(r['cohort']==row['cohort'] and r['mode']==row['mode'] for r in rows) if row['cohort'].startswith('concurrent') else 1
                entry={key:row.get(key) for key in columns if key in row};entry.update(version=version,actual_participants=participants)
                entry.update({key:m.get(key) for key in phase_fields});entry['outcome']=m.get('outcome')
                writer.writerow(entry)
    s=Settings.load()
    config={'base_url':s.llm_base_url,'api_key_present':bool(s.llm_api_key),'answer_mode':s.answer_mode,
            'models':{name:getattr(s,name+'_model') for name in ['classify','parser','generation','evidence_audit','answer_guard','answer_review']},
            'thinking_mode':s.thinking_mode,'reasoning_effort':s.reasoning_effort,'concurrency':s.llm_max_concurrency,
            'start_interval':s.llm_min_interval,'queue_timeout':s.llm_queue_timeout,'request_timeout':s.request_timeout,
            'dify_configured':bool(s.dify_base_url and s.dify_api_key),'datasets_configured':{key:bool(value) for key,value in s.datasets.items()}}
    (FOLDER/'ACTUAL_CONFIG_REDACTED.json').write_text(json.dumps(config,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (FOLDER/'SUMMARY.json').write_text(json.dumps({'current_successful_normal':summary,
        'normal_ids':[r['id'] for r in normal],'current_provider_single_attempts':len([r for r in current+groups if r['mode']=='fast' and r['cohort']=='single']),
        'all_version_sizes':{key:len(rows) for key,rows in blocks.items()}},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    junit=ET.parse(FOLDER/'UNIT_TESTS.xml').getroot().find('testsuite')
    tests=junit.attrib['tests'];failures=junit.attrib['failures'];errors=junit.attrib['errors']
    lines=['# 上海文旅Agent：性能重构、检索语义审核与原生流式实测报告','',
    '日期：2026-12-12（上海）。本轮实际完成代码、接口、Prompt、并发和时间预算改造，并按后续用户指令更换全部活动LLM。未训练模型、未更改Embedding/案例/索引/分片/Dify知识库。','',
    '## 结果与统计口径','',
    f'当前默认为 **ChatAnywhere / deepseek-v4.1-flash / fast**。当前入口的5条成功普通问题（独立固定资料功能题，含中英文、口语与混合表达）平均实际调用 **{summary["mean_calls"]:.2f}次**，首段平均 **{summary["first_mean"]:.2f}秒**，总耗时平均 **{summary["total_mean"]:.2f}秒**；总耗时P50 **{summary["total_p50"]:.2f}秒**、P95 **{summary["total_p95"]:.2f}秒**。这是小样本开发统计，不能视为生产SLA或正式语义准确率。','',
    '普通无修复路径严格为意图解析、一次检索语义审核、一次原生生成共3次。混合问题T18发生一次原解析器的语义修复，实际4次，因此不能宣称所有请求都硬性3次。失败、拒答、主动取消和错误标记的早期测试均单独保留，没有用零耗时补齐，也没有混入成功均值。','',
    f'最终离线验证：**{tests}项，失败{failures}、错误{errors}**，记录`performance/UNIT_TESTS.xml`。只执行`tests/`，未运行训练目录的冻结数据测试。单元oracle用于程序/协议验证，不是真实LLM语义成绩。','',
    '**真实Dify仍未配置。** 全链计时为真实本地SentenceTransformer案例检索＋真实新API＋固定虚构知识资料，经过真实localhost TCP/FastAPI/SSE。Embedding启动预热不计入请求，Dify替身时间也明确列出；没有将固定资料冒充真实知识库联调。前端测试另外隔离了解析器，见后文。','',
    '## 当前模型接入','',
    '`https://api.chatanywhere.tech/v1/chat/completions`，密钥只在本地`.env`，按用户提供的两个本地文件读取。意图解析、兼容解析角色、精简审核、生成、严格Guard/Review全部请求`deepseek-v4.1-flash`；旧预留模型字段也统一填Flash，不自动调用。两个新入口的连通性均HTTP200且返回调用名正确，最初选OpenLux，随后实际同题对照中ChatAnywhere更快，最终切为ChatAnywhere，无自动轮转。','',
    '参数：分类温度0、生成0.1；解析max_tokens=2400，精简审核650，生成2500。最终生成保留原输出预算，靠去掉重复全文/长引语而非截断答案减时。ChatAnywhere关闭思考参数已实际验证；OpenLux的reasoning_effort=none已验证，另一种参数探针未获得预期内容，未用于最终配置。官方参数参考：[DeepSeek Thinking Mode](https://api-docs.deepseek.com/guides/thinking_mode/)，网关兼容性以本地实测记录为准。Token数来自网关usage，部分OpenLux响应声明估算，未独立校准。','',
    '配置与证据：`performance/NEW_PROVIDER_CHECK.json`、`REASONING_COMPATIBILITY.json`、`NEW_PROVIDER_STREAM_PROBE.json`、`ACTUAL_CONFIG_REDACTED.json`。不包含密钥。历史报告的deepseek-chat/交大记录保留为历史，不代表当前运行配置。','',
    '## 已检查的旧代码与原实习项目','',
    '检查了当前Agent主链、RAGIntentParser、DifyRetriever、AnswerGuard、FinalAnswerService、LLMClient、HTTP/SSE和前端，并保留`performance/baseline/`快照。原实习ZIP真实位置在NLP的`archive/source_packages/`。只读检查intent_router、rag_classifier、llm_client、chat_api；**ZIP内不存在agent/context_filter.py**，不能假称已读该文件。方法调用摘要见`performance/ARCHIVE_REVIEW.json`。','',
    '原项目可借鉴的是分类一次、案例检索注入、连接池、步骤事件回调及将生成与分类分开的组织。其API的SSE主要推送路由阶段事件，不足以证明原生Token生成；路由/生成使用同步invoke及Redis、外部Embedding、公司数据服务，本轮不恢复这些依赖、密钥或数据。用户提及约30秒作为体验目标，未重新运行无法接通的原公司工程来制造对照分数。','',
    '## 调用链与语义审核','',
    '旧：本地案例→意图LLM→Dify→完整Guard LLM→JSON双份答案生成LLM→整答Review LLM→完整缓冲后SSE。正常4次。','',
    '新：本地案例→①统一解析→程序范围检查→Dify→来源/绑定/重复/城市/候选检查→②紧凑语义审核→③原生正文生成→逐段程序校验→SSE。默认完全没有生成后LLM复核。`ANSWER_MODE=strict`可回滚旧回答链，新API仍生效。','',
    'EvidenceGate复用原规则，验证ID唯一、来源存在、绑定任务/查询/类别/数据集有效，过滤已知注入、过期及明确错误城市，合并重复片段保留多任务来源。任何关键任务无候选时无需审核模型。其余属性/实体/条件相关性必须经过精简LLM审核，不能仅看分数或“上海”关键词。输入保留原问题、实体约束、子任务类别及真实片段/标题/ID。输出只含allow/deny/clarify、原因码、任务→证据ID；Pydantic与程序再检查引用有效、拒绝/批准不矛盾及全任务覆盖，不输出长引语或答案。','',
    '明确域外可0调用；知识库空、任务无证据可1调用后结束。审核deny绝不调用generation；当前ChatAnywhere价格资料不足和冲突题实际roles均仅含intent_parse/evidence_audit（其中一题解析修复多一次）。完整回归也覆盖高分错主题、缺价格、三任务缺证据、注入、英语实时空房和混合域外。','',
    '## 原生流式、程序校验与错误语义','',
    '修改正式链前已真实验证交大原生流式，切换新接口后也实际验证并在真实TCP链路记录增量。最终请求stream=true，读取content delta，缓存到完整段落立即校验/外发，不等待整个答案结束。紧凑Prompt只含原问题、语言、约束、批准任务和证据，删除重复answer/claims全文、Few-shot、被拒资料和审核长解释。段落的task标记剥除，保留实际来源标记。','',
    '轻量检查涵盖任务ID/批准来源、URL、阿拉伯及部分中文数值、高风险无依据表述、语言/长度/范围指令、最终任务覆盖；没有额外LLM。**这些检查不构成逐事实语义证明**，不能保证所有非数值事实都正确。可疑段落不发送；首段前可统一拒答，首段后失败发interrupted并保留已有部分，不发送成功final/done，不追加自相矛盾的完整拒答。同步HTTP收集同一条流，中断返回错误及partial，不多调用一次模型。','',
    '保留原事件并新增paragraph/source/done/interrupted。delta为paragraph兼容别名，新前端避免双重追加；来源卡片按ID去重。SSE响应设置no-cache、X-Accel-Buffering:no；本机直连已验证，未知部署反向代理仍需单独验收。短单段回答可能接近生成结束才可显示，多段提前输出有真实证据，不伪称每题都显著提前。','',
    '## 当前入口的逐题与分段实测','',
    '| 问题 | 实际调用 | 首段秒 | 完成秒 | 说明 |','|---|---:|---:|---:|---|']
    for r in normal:
        lines.append(f'| {r["id"]} | {r["metrics"]["llm_call_count"]} | {r["client_first_visible_time"]:.2f} | {r["client_total_time"]:.2f} | '+('解析语义修复1次' if r['metrics']['llm_call_count']>3 else '无修复正常路径')+' |')
    lines+=['','T1事实、T2两日攻略、T3英文＋中文证据、T4路线/住宿/餐饮三任务、T18中英混合口语。全部为虚构场馆/酒店/餐厅资料，不能作为旅游事实使用。','',
    '| 阶段（5条成功普通问题） | 平均秒 |','|---|---:|']
    for key in phase_fields[:10]:
        values=[m[key] for m in metrics if m.get(key) is not None]
        lines.append(f'| {key} | {statistics.mean(values):.4f} |')
    lines+=['',f'首段P50/P95={summary["first_p50"]:.2f}/{summary["first_p95"]:.2f}秒；总耗时P50/P95={summary["total_p50"]:.2f}/{summary["total_p95"]:.2f}秒，n=5。原始阶段、失败和所有版本见`performance/STAGE_TIMINGS.csv`与各`LIVE_BENCHMARK_*.jsonl`。','',
    '## 同模型对照与残余长尾','',
    '| 同入口同题 | 严格模式秒/调用 | 快速模式秒/调用 | 解释 |','|---|---|---|---|']
    for version,name in [('chatanywhere_v1','T1'),('v3','T1'),('v3','T4')]:
        rows=blocks[version];old=next(r for r in rows if r['id']==name and r['mode']=='strict' and r['cohort']=='single')
        new=next(r for r in rows if r['id']==name and r['mode']=='fast' and r['cohort']=='single')
        lines.append(f'| {version}/{name} | {old["client_total_time"]:.2f}/{old["metrics"]["llm_call_count"]} | {new["client_total_time"]:.2f}/{new["metrics"]["llm_call_count"]} | '+('新模式解析接口43.1秒，不能声称每题都更快' if version=='v3' and name=='T4' else '单题开发对照，非总体加速定论')+' |')
    lines+=['',
    'ChatAnywhere严格T4发生过度拒答，不能把其4.83秒与正确完整回答比较来宣称加速。旧交大固定资料的回答后三步为34.5–129.4秒，而本轮当前入口完整链路多数小于10秒；但供应商、参数、Prompt及链路都变化，不能将全部差异归因于移除一次复核。','',
    '所有异常保留：v1初次夹具origin未传正确且旧思考输出出现截断，排除有效性能比较；v2有两次连接失败，另严格T4观察到1230.94秒异常停滞，超过90秒预算，缺少当时心跳证据，未臆断具体OS/网络原因。新增单调时钟恢复复查、整体超时和事件循环lag记录，并测试阻塞恢复后不放行过期答案。系统/进程暂停时异步定时器无法实时执行，不能承诺墙钟硬SLA。v3一次50.78秒请求中解析接口43.12秒、本地检索0.06秒、事件循环最大lag约0.029秒，说明该次长尾主要位于解析API等待，不是检索CPU或生成后复核。','',
    '## 有界并发与取消','',
    '共享AsyncClient连接池；Semaphore默认2，短锁仅串行起始调度（2秒间隔），不持有网络执行锁。Dify并发3，Embedding仍在to_thread并预热。排队25秒上限，整体90秒包括会话锁、排队和全部步骤；429明确失败并有冷却，不无限重试。','',
    '| 实际人数 | 每用户完成秒 | 每用户调用 |','|---|---|---|']
    for count in (2,3):
        rows=[r for r in groups if r['cohort']=='concurrent_'+str(count)]
        lines.append(f'| {count} | '+', '.join(f'{r["client_total_time"]:.2f}' for r in rows)+' | '+', '.join(str(r['metrics']['llm_call_count']) for r in rows)+' |')
    lines+=['',
    '这些批次实际同时发起2/3个用户请求，全部正确完成、无429。早期--only筛选曾使cohort名称为concurrent_3但实际仅2人，旧记录保留，**不用于三人结论**；最终`chatanywhere_concurrency_v2`逐条写明group_size并补做完整人数。单元传输测试证明最大并发2和取消/排队超时后的permit释放。真实TCP首段后断开也验证all_llm_permits_released=true，未把部分会话当成功保存。额度为每进程配置，不代表供应商最大配额。','',
    '## 前端验证','',
    '独立headless Chrome使用任务专属临时配置，不使用用户现有Chrome配置。第一次完整解析把任务漏掉，门禁按规则拒答，记录`FRONTEND_STREAM_CHECK_initial.json`保留；不能把这次拒答当作增量回答验证。随后固定解析计划隔离上游波动，仅前端测试用：审核和生成是真实新API，知识资料仍虚构，**不作为真实意图解析或完整Agent性能**。','',
    '正例真实DOM在Completed前已增长，最后3个来源卡片、无内部task标记/兼容delta重复；记录`FRONTEND_STREAM_CHECK.json`、`UI_RENDER_EVENTS.jsonl`，截图[正常前端](performance/FRONTEND_STREAMING.png)。首段后点击Stop，保留已有部分并显示Incomplete，记录`FRONTEND_STREAM_CHECK_INTERRUPTED.json`与[中断前端](performance/FRONTEND_STREAMING_INTERRUPTED.png)。','',
    '## 文件保留、剩余问题与使用','',
    '`performance/PRESERVATION_CHECK.json`核验原意图模块、案例/索引、旧训练源码、权重及原ZIP。`.env`是按后续用户明确授权更换API/key/model的预期修改，不能再声称它字节未变；不在报告保存密钥。`SECRET_SCAN.json`检查当前及两个提供商密钥未出现在交付源码/日志/报告中（.env除外）。本轮没有读取冻结题、没有上传Dify或修改知识库。','',
    '剩余：Dify地址、Dataset API Key和五类Dataset ID仍待配置，真实知识资料的覆盖/来源时效和完整端到端尚未验收；解析仍会遗漏任务或触发修复，门禁将拒答而非补需求，案例不是人工金标准。前置语义审核和段落规则都可能误判或过度拒答，已移除生成后复核，不能承诺零幻觉。小样本速度达到了接近/优于30秒的目标，但网关和环境长尾尚不能保证生产P95/SLA。','',
    '重启服务加载新.env：`training/intent_classifier/.venv/Scripts/python.exe -m uvicorn main:app --host 127.0.0.1 --port 8001`。当前开发文档：[PERFORMANCE_AND_STREAMING.md](../docs/PERFORMANCE_AND_STREAMING.md)。显式设置ANSWER_MODE=strict可回滚回答链；模型接口仍使用新Flash，不恢复旧公司服务或旧密钥。']
    (ROOT/'reports/PERFORMANCE_OPTIMIZATION_REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(json.dumps({'current_normal':summary,'tests':tests,'report_written':True},ensure_ascii=False))


if __name__=='__main__':main()
