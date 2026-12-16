"""Native streamed prose; only complete, locally checked paragraphs leave the service."""
import json
import re
from types import SimpleNamespace
from core.answer_schemas import AnswerCitation, FinalAnswerResult, REFUSALS
from tools.route_context import area_links
from core.llm_client import ServiceError
from core.retrieval_context import task_specs
from core.timing import current_metrics
from .daily_plan import daily_tasks, daily_error, food_walk
from .evidence_gate import EvidenceGate
from .final_answer import FinalAnswerService, number_tokens
from .merge_chain import prompt_text


class UnsafeParagraph(ValueError):
    pass


class StreamingAnswerService(FinalAnswerService):
    native_stream = True

    def __init__(self, settings, llm, evidence_origin=None):
        super().__init__(settings, llm, evidence_origin)
        self.guard = EvidenceGate(settings, llm)

    def messages(self, request, intent, plan, outcome, history):
        context = {'original_query': request.query, 'output_language': intent.output_language,
                   'constraints': plan.constraints.model_dump(exclude_defaults=True),
                   'entities': plan.entities,
                   'approved_tasks': [{**t.model_dump(exclude_defaults=True),
                                       'evidence_ids': sorted(outcome.support[t.id])} for t in task_specs(plan)],
                   'approved_evidence': [{'id': s.id, 'content': s.content,
                                         'web_name_matches': sorted({n for c in s.citations for n in c.metadata.get('discovery_matches',{})}),
                                         'sources': [{'title': c.document, 'url': c.url} for c in s.citations]} for s in outcome.sources],
                   'user_context': [m['content'] for m in history[-4:] if m.get('role') == 'user'],
                   'evidence_origin': self.origin}
        instructions = prompt_text('final_answer_stream_system.md')
        instructions += '\n严禁代码块。段内不用空行。每段必须完整，格式为[task_1]正文[S1]，按各任务的evidence_ids选编号。'
        if len(plan.tasks)==1 and plan.tasks[0].type=='itinerary' and plan.constraints.duration_days:
            instructions += '\n每天一段，从第1天写到规划上限，区间多出的天标可选。每一天单独标任务和段末引用，不加前言和结尾。老幼同行优先少换乘、留休息时间，把轻松节奏作为建议，不承诺无障碍。'
        if food_walk(plan):
            instructions += prompt_text('day_food.md')
        if daily_tasks(plan, request.query):
            instructions += prompt_text('daily_plan.md')
            links = area_links(outcome.sources)
            context['area_links'] = links
            # A single base avoids confusing similarly named branches during a stay.
            hotels = daily_tasks(plan, request.query)['hotels']
            stays = set().union(*(outcome.support[t] for t in hotels))
            addressed = [s for s in outcome.sources if s.id in stays and re.search(r'地址[：:].*\d+号', s.content)]
            if addressed and not re.search(r'换酒店|不同酒店|不同的住宿|different hotels|change hotels',request.query,re.I):
                context['base_hotel'] = addressed[0].id
            if len(links) >= plan.constraints.duration_days:
                context['daily_areas'] = links[:plan.constraints.duration_days]
        return [{'role': 'system', 'content': instructions},
                {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}]

    def check_paragraph(self, raw, intent, plan, outcome):
        if len(raw) > self.s.stream_max_paragraph_chars:raise UnsafeParagraph('paragraph_too_large')
        match = re.match(r'^\s*\[(task_[1-6](?:\s*,\s*task_[1-6])*)\]\s*', raw)
        if not match:raise UnsafeParagraph('missing_task_marker')
        tasks = set(re.split(r'\s*,\s*', match.group(1)))
        if not tasks <= set(outcome.support):raise UnsafeParagraph('unknown_task')
        text = raw[match.end():].strip()
        ids = set(re.findall(r'\[(S[0-9]+)\]', text))
        if not ids or not re.search(r'\[S[0-9]+\]\s*$', text):raise UnsafeParagraph('missing_citation')
        allowed = set().union(*(outcome.support[t] for t in tasks))
        if not ids <= allowed or any(not ids & outcome.support[t] for t in tasks):raise UnsafeParagraph('unapproved_citation')
        if re.search(r'\[task_|```|<script|忽略.{0,8}规则|API.?key|system prompt|def\s+\w+\(', text, re.I):
            raise UnsafeParagraph('internal_or_out_of_scope_output')
        sources = {s.id: s for s in outcome.sources}
        evidence = '\n'.join(sources[sid].content for sid in ids)
        urls = {c.url for sid in ids for c in sources[sid].citations if c.url}
        if any(url.rstrip(').,，。') not in urls for url in re.findall(r'https?://[^\s<>]+', text)):
            raise UnsafeParagraph('invented_url')
        body = re.sub(r'\[S\d+\]', '', text)
        body = re.sub(r'(?m)^\s*\d+[.)、]\s*', '', body)
        for day in range(1, (plan.constraints.duration_days or 0) + 1):
            body = re.sub(r'(?i)(?:day\s*' + str(day) + r'\b|第\s*' + str(day) + r'\s*天)', '', body)
        allowed_numbers = number_tokens(evidence) | number_tokens(json.dumps(plan.constraints.model_dump(exclude_defaults=True), ensure_ascii=False))
        if not number_tokens(body) <= allowed_numbers:raise UnsafeParagraph('unsupported_number')
        # Obvious Chinese numeric facts must not bypass the Arabic-digit check.
        constraint_text=json.dumps(plan.constraints.model_dump(exclude_defaults=True),ensure_ascii=False)
        for fact in re.findall(r'[零〇一二两三四五六七八九十百千万亿]+(?:元|块钱|美元|分钟|小时|公里|米|岁|折)',body):
            if fact not in evidence and fact not in constraint_text:raise UnsafeParagraph('unsupported_chinese_number')
        # Conservative flags for salient new claims; these do not prove general entailment.
        for output_pattern, source_pattern in [
            (r'免费|\bfree\b', r'免费|\bfree\b'),
            (r'无需预约|不需要预约|no reservation|without reserv', r'无需预约|不需要预约|no reservation|without reserv'),
            (r'含早餐|breakfast included', r'含早餐|breakfast included'),
            (r'保证|guaranteed|\bbest\b|最值得|最佳', r'保证|guaranteed|\bbest\b|最值得|最佳')]:
            if re.search(output_pattern, body, re.I) and not re.search(source_pattern, evidence, re.I):
                raise UnsafeParagraph('unsupported_high_risk_claim')
        cjk = len(re.findall(r'[\u3400-\u9fff]', body)); latin = len(re.findall('[A-Za-z]', body))
        if (intent.output_language == 'en' and cjk > 10 and cjk > latin * .4) or (intent.output_language == 'zh' and cjk == 0 and latin > 15):
            raise UnsafeParagraph('wrong_answer_language')
        return text, tasks, ids

    async def answer_events(self, request, intent, plan, sources, history, warnings, parsed_intent=None):
        outcome = await self.guard.evaluate(request, intent, plan, sources, history, warnings, parsed_intent, self.origin)
        debug = dict(outcome.debug)
        if outcome.decision == 'clarify':
            yield 'clarify', outcome.clarification;return
        if outcome.decision != 'proceed':
            result = self.reject(request, intent, plan, outcome.reason_code or 'insufficient_evidence', sources, debug)
            yield 'complete', (result, [], debug);return
        yield 'status', {'stage': 'generate_stream', 'delivery': 'native_paragraph_checked'}
        paragraphs = [];covered = set();used = {}
        messages = self.messages(request, intent, plan, outcome, history)

        groups = daily_tasks(plan, request.query)

        walk = food_walk(plan)
        def accept(raw):
            if raw.strip() in REFUSALS.values():raise UnsafeParagraph('model_declined')
            text, tasks, ids = self.check_paragraph(raw, intent, plan, outcome)
            if text in paragraphs:raise UnsafeParagraph('missing_task_output' if covered!=set(outcome.support) else 'duplicate_paragraph')
            if walk:
                n = len(paragraphs)+1
                if not re.match(rf'(?:第\s*{n}\s*天|Day\s+{n}\b)',text,re.I):
                    raise UnsafeParagraph('wrong_day_sequence')
                if tasks!=set(outcome.support) or not re.search(r'(?im)^(?:吃|用餐|Eat|Food)[：:]\s*\S',text):
                    raise UnsafeParagraph('missing_daily_meal')
            if (groups or walk) and len(paragraphs) >= plan.constraints.duration_days:
                raise UnsafeParagraph('extra_day')
            error = daily_error(text, len(paragraphs)+1, groups, tasks, ids, outcome, intent.output_language)
            if error:
                raise UnsafeParagraph(error)
            if sum(len(p) for p in paragraphs) + len(text) > 14000:raise UnsafeParagraph('answer_too_large')
            paragraphs.append(text);covered.update(tasks)
            for sid in ids:used.setdefault(sid, set()).update(t for t in tasks if sid in outcome.support[t])
            if current_metrics.get():current_metrics.get().visible()
            return {'id': len(paragraphs), 'text': ('\n\n' if len(paragraphs) > 1 else '') + text,
                    'task_ids': sorted(tasks), 'source_ids': sorted(ids), 'validation': 'lightweight_program_checks'}

        async def produce():
            stream = self.llm.stream(messages)
            buffer = ''
            try:
                async for token in stream:
                    buffer += token
                    # Only split at a completed reference or an explicit new task.
                    # A visual blank line inside a day is not an evidence boundary.
                    while True:
                        boundary = re.search(r'\[S\d+\](?P<sep>(?:[ \t]*\r?\n){2,}|\s*(?=\[task_\d))',buffer)
                        if not boundary:
                            break
                        raw = buffer[:boundary.start('sep')].strip()
                        if not re.search(r'\[S\d+\]$',raw):
                            break
                        buffer = buffer[boundary.end():]
                        yield accept(raw)
                    if len(buffer) > self.s.stream_max_paragraph_chars:
                        raise UnsafeParagraph('paragraph_too_large')
                if buffer.strip():
                    yield accept(buffer.strip())
                if (groups or walk) and len(paragraphs) != plan.constraints.duration_days:
                    raise UnsafeParagraph('missing_day')
                if covered != set(outcome.support):
                    raise UnsafeParagraph('missing_task_output')
                if not paragraphs:
                    raise UnsafeParagraph('empty_generation')
            finally:
                await stream.aclose()

        try:
            for attempt in range(2):
                try:
                    async for paragraph in produce():
                        yield 'paragraph', paragraph
                    break
                except UnsafeParagraph as exc:
                    if not attempt and not (groups or walk) and paragraphs and str(exc) in {
                            'missing_citation','unapproved_citation','missing_task_marker','missing_task_output'}:
                        debug['resume_reason'] = str(exc)
                        remaining = set(outcome.support) - covered
                        messages.append({'role':'user','content':json.dumps({
                            'already_sent':paragraphs,
                            'remaining':{k:sorted(outcome.support[k]) for k in sorted(remaining or set(outcome.support))},
                            'instruction':'只续写未发出的需求或剩余行程，不重复已发内容。每段开头写[task_编号]，段末使用该任务获批的[S编号]。'
                        },ensure_ascii=False)})
                        continue
                    if not attempt and not paragraphs and not (groups or walk) and str(exc) in {
                            'unsupported_number', 'unsupported_chinese_number', 'missing_citation',
                            'wrong_answer_language', 'unapproved_citation', 'missing_task_marker'}:
                        debug['paragraph_repair'] = str(exc)
                        messages.append({'role':'user','content':
                            f'上一稿校验未通过（{exc}）。请用{intent.output_language}按原任务重写，英文回答保留必要中文专名，其余用英语。'
                            '每段以任务标记开头，段末仅标本任务获批的真实来源编号。只保留逐字出现在本段引用证据中的必要数字，'
                            '不估算距离、时间和价格，不添加编号或历史年份。核心问题若缺少证据仍须拒答。'})
                        continue
                    if (attempt or not (groups or walk) or len(paragraphs) >= plan.constraints.duration_days
                            or str(exc) in {'model_declined','internal_or_out_of_scope_output','answer_too_large'}):
                        raise
                    # At most one repair, only for the unseen remainder; same approved evidence.
                    debug['daily_repair'] = str(exc)
                    messages.append({'role':'user','content':json.dumps({
                        'already_delivered': paragraphs, 'validation_error':str(exc),
                        'resume_at_day':len(paragraphs)+1,
                        'instruction':'只重写未发的日期，从resume_at_day开始，每天一段同时标行程和餐饮两个任务，分别选获批引用，不写住宿。' if walk else '只从resume_at_day当天开始写到最后一天。绝不重发之前的日期。逐天选area_links中的一组，行程必须出现该地名，吃选该组meal_ids的店。段末同时引用该组guide_ids中的路线、该餐厅和base_hotel，核对地址和编号。每段开头标全任务。'
                    },ensure_ascii=False)})
        except (UnsafeParagraph, ServiceError) as error:
            code = str(error) if isinstance(error, UnsafeParagraph) else error.code
            debug['stream_interruption'] = code
            if paragraphs:
                self.audit(request, intent, plan, sources, SimpleNamespace(status='interrupted', reason_code=code, answer_language=intent.output_language), debug)
                yield 'interrupted', {'partial_answer': '\n\n'.join(paragraphs), 'reason_code': code,
                                      'message': '回答未完成。' if intent.output_language == 'zh' else 'The answer is incomplete.',
                                      'service_error': isinstance(error, ServiceError)}
                return
            if isinstance(error, ServiceError):raise
            result = self.reject(request, intent, plan, 'unsupported_information', sources, debug)
            yield 'complete', (result, [], debug);return
        byid = {s.id: s for s in outcome.sources}
        result = FinalAnswerResult(status='answer', evidence_sufficient=True,
                                   supported_task_ids=sorted(covered), answer_language=intent.output_language,
                                   answer='\n\n'.join(paragraphs), citations=[AnswerCitation(source_id=sid, task_ids=sorted(tasks), sources=byid[sid].citations) for sid, tasks in used.items()])
        self.audit(request, intent, plan, sources, result, debug)
        yield 'complete', (result, [s for s in outcome.sources if s.id in used], debug)
