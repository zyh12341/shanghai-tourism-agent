"""Native streamed prose with audited answer-level provenance.

The gate selects usable context. Inline references, when supplied, must name
approved sources. Citation placement does not establish semantic completeness.
"""
import json
import re
from types import SimpleNamespace
from core.answer_schemas import AnswerCitation, FinalAnswerResult, REFUSALS
from tools.route_context import area_links, areas
from core.llm_client import ServiceError
from core.retrieval_context import task_specs
from core.timing import current_metrics
from core.diagnostics import trace
from .evidence_gate import EvidenceGate
from .final_answer import FinalAnswerService, number_tokens
from .merge_chain import prompt_text


class UnsafeParagraph(ValueError):
    pass


_CN_DIGITS = {'零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
              '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
_CN_UNITS = {'十': 10, '百': 100, '千': 1000}
_UNIT_ALIASES = {'块钱': '元', '块': '元', '元': '元', '美元': '美元', '分钟': '分钟',
                 '小时': '小时', '公里': '公里', '千米': '公里', '米': '米', '岁': '岁', '折': '折'}
_CN_FACT = re.compile(r'[零〇一二两三四五六七八九十百千万亿]+(?:元|块钱|美元|分钟|小时|公里|米|岁|折)')
_AR_FACT = re.compile(r'(\d+(?:\.\d+)?)\s*(元|块钱|块|美元|分钟|小时|公里|千米|米|岁|折)')
_EN_FACT = re.compile(r'\b(\d+(?:\.\d+)?)\s*(yuan|rmb|cny|dollars?|usd|minutes?|mins?|hours?|hrs?|kilomet(?:er|re)s?|km|met(?:er|re)s?)\b', re.I)


def _cn_number(text):
    total, section, number = 0, 0, 0
    for ch in text:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if number == 0:
                number = 1
            section += number * unit
            number = 0
        elif ch == '万':
            section = (section + number) * 10000
            number = 0
        elif ch == '亿':
            total = (total + section + number) * 100000000
            section, number = 0, 0
    return float(total + section + number)


def chinese_fact_tokens(text):
    """Canonical (value, unit) facts from both Arabic and Chinese numeral forms."""
    facts = set()
    for value, unit in _EN_FACT.findall(text or ''):
        unit = unit.lower()
        canonical = ('元' if unit in ('yuan', 'rmb', 'cny') else '美元' if unit in ('dollar', 'dollars', 'usd')
                     else '分钟' if unit.startswith('min') else '小时' if unit.startswith(('hour', 'hr'))
                     else '公里' if unit.startswith(('kilo', 'km')) else '米')
        facts.add((float(value), canonical))
    for value, unit in _AR_FACT.findall(text or ''):
        try:
            facts.add((float(value), _UNIT_ALIASES.get(unit, unit)))
        except ValueError:
            continue
    for token in _CN_FACT.findall(text or ''):
        match = re.match(r'([零〇一二两三四五六七八九十百千万亿]+)(.*)', token)
        if not match:
            continue
        try:
            facts.add((_cn_number(match.group(1)), _UNIT_ALIASES.get(match.group(2), match.group(2))))
        except Exception:
            continue
    return facts


def canonical_fact(token):
    match = _CN_FACT.fullmatch(token)
    if not match:
        return None
    numeric = re.match(r'([零〇一二两三四五六七八九十百千万亿]+)(.*)', token)
    return (_cn_number(numeric.group(1)), _UNIT_ALIASES.get(numeric.group(2), numeric.group(2))) if numeric else None


def clock_tokens(text):
    result=set()
    # Some original venue hours use 9:00-20-00. Normalise only the
    # second endpoint of a clock range, never ordinary publication dates.
    text=re.sub(r'((?:[01]?\d|2[0-3])[:：][0-5]\d\s*[-–至到]\s*)([01]?\d|2[0-3])-([0-5]\d)',r'\1\2:\3',text)
    for h,m,period in re.findall(r'(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)\s*(a\.?m\.?|p\.?m\.?)?',text,re.I):
        hour=int(h)
        if period:hour=hour%12+(12 if period.lower().startswith('p') else 0)
        result.add(hour*60+int(m))
    for h,period in re.findall(r'(?<![\d:])\b(1[0-2]|0?[1-9])\s*(a\.?m\.?|p\.?m\.?)\b',text,re.I):
        result.add((int(h)%12+(12 if period.lower().startswith('p') else 0))*60)
    return result


def factual_context(content):
    """Keep original source records intact; omit explicitly inferred labels in the writing view."""
    lines=[]
    for line in content.splitlines():
        parts=[part for part in line.split('｜') if not re.search(r'[（(]规则推断[）)]',part)]
        if parts:lines.append('｜'.join(parts))
    return '\n'.join(lines)


def focus_recommendation(context, query):
    """Narrow only the writer's copy, preserving the audited sources for verification."""
    tasks = context['approved_tasks']
    records = context['approved_evidence']
    if not any(t.get('type') in ('itinerary','attraction','dining') for t in tasks):
        return
    if not re.search(r'预约|入馆|开放|门票|入场|政策|预订|booking|reserv|ticket|admission|entry',query,re.I):
        for record in records:
            # Drop isolated historical policy fields, never closures or current requirements.
            fields = re.split(r'[｜\n]|(?<=。)',record['content'])
            kept = [v for v in fields if not (
                re.search(r'20\d\d年|历史公告|历史政策',v) and
                re.search(r'取消预约|免预约|无需预约',v) and
                not re.search(r'闭馆|暂停|除外|必须|仍需|需提前',v))]
            if len(kept)<len(fields) and any(kept):
                record['content']='\n'.join(kept)
    names = areas(query)
    if not names:
        # Prefer evidence with a common area, without claiming a walkable distance.
        groups = {kind: {sid for t in tasks if t.get('type') in kinds for sid in t['evidence_ids']}
                  for kind,kinds in [('visit',('itinerary','attraction')), ('meal',('dining',))]}
        tags = {r['id']:set(areas(r['content'][:220])) for r in records}
        pairs = [(a,b,sorted(tags[a]&tags[b])) for a in sorted(groups['visit'])
                 for b in sorted(groups['meal']) if a!=b and tags[a]&tags[b]]
        if pairs:
            context['area_pairs']=pairs[:6]
    if len(names)!=1 or not re.search(r'附近|周边|一带|不想走|少走|near|around',query,re.I):
        return
    area = names[0]
    for t in tasks:
        if t.get('type')!='dining' or len(areas(t.get('query_zh','')))>1:
            continue
        local = [r['id'] for r in records if r['id'] in t['evidence_ids']
                 and area in areas(r['content'][:220])]
        if local:
            t['evidence_ids']=local
    selected = {sid for task in tasks for sid in task['evidence_ids']}
    records[:] = [r for r in records if r['id'] in selected]
    context['preferred_area']=area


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
                                       'evidence_ids': sorted(outcome.support[t.id])}
                                      for t in task_specs(plan) if t.id in outcome.support],
                   'missing_information': getattr(outcome, 'missing', {}),
                   'approved_evidence': [{'id': s.id, 'content': factual_context(s.content),
                                         'sources': [{'title': c.document, 'url': c.url} for c in s.citations]}
                                        for s in outcome.sources],
                   'user_context': [m['content'] for m in history[-4:] if m.get('role') == 'user'],
                   'evidence_origin': self.origin}
        if plan.constraints.duration_days:
            links = area_links(outcome.sources)
            if links:
                context['area_links'] = links
            # These are writing requirements derived from the user's tasks, not
            # a required output syntax or a new gate on natural-language prose.
            specs=task_specs(plan)
            meals=[t.id for t in specs if t.type=='dining' and t.id in outcome.support]
            hotels=[t.id for t in specs if t.type=='hotel' and t.id in outcome.support]
            if 1 <= plan.constraints.duration_days <= 7 and (meals or hotels):
                stays=set().union(*(outcome.support.get(t,set()) for t in hotels)) if hotels else set()
                addressed=[s for s in outcome.sources if s.id in stays and re.search(r'地址[：:]\s*[^\n]+',s.content)]
                base=addressed[0] if addressed else None
                context['daily_requirements']=[{
                    'day':n+1,'area_candidate':links[n%len(links)] if links else None,
                    'include_dining':bool(meals),'include_hotel':bool(hotels),
                    'base_hotel_source':base.id if base else None,
                    'base_hotel_address':re.search(r'地址[：:]\s*([^\n]+)',base.content)[1] if base else None
                } for n in range(plan.constraints.duration_days)]
        else:
            focus_recommendation(context, request.query + ' ' + ' '.join(context['user_context']))
        instructions = prompt_text('final_answer_stream_system.md')
        if context.get('daily_requirements'):
            instructions += '\n按daily_requirements组织一套逐日方案。仅补充include标记为true的项目，每天都涵盖当天景点及获批的餐厅、住宿，住宿写来源中的完整酒店名和真实地址，可连住。每天只用该日实际相关证据；不将餐厅集中放在最后，不用大段备选方案替代漏项。缺少某日对应资料就清楚写不能确认，不编造。'
        if getattr(outcome, 'missing', {}):
            instructions += '\n当前证据仅支持部分需求。只回答approved_tasks中有支持的事实和建议，不补写missing_information中的缺失内容。程序会附上无法确认事项说明，你不必重复这一说明。'
        return [{'role': 'system', 'content': instructions},
                {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}]

    @staticmethod
    def normalize_paragraph(raw, approved_ids=None):
        """Deterministic format repair: optional task markers, full-width/grouped citations, trailing citation."""
        text = (raw or '').strip()
        text = re.sub(r'\[\s*S\s*(\d+)\s*\]',r'[S\1]',text)
        text = re.sub(r'^```(?:markdown|text)?\s*\n', '', text, flags=re.I)
        text = re.sub(r'\n```\s*$', '', text)
        text = re.sub(r'^\s*\[(?:task_[1-6](?:\s*[,，]\s*task_[1-6])*)\]\s*', '', text)
        text = re.sub(r'\s*\[task_[1-6](?:\s*[,，]\s*task_[1-6])*\]\s*', '', text)

        def cite_group(match):
            return ''.join(f'[{sid}]' for sid in re.findall(r'S\d+', match.group(0)))

        text = re.sub(r'[［【]\s*S\d+(?:\s*[,，、]\s*S\d+)*\s*[］】]', cite_group, text)
        text = re.sub(r'\[(S\d+(?:\s*[,，、]\s*S\d+)+)\]', cite_group, text)
        # A bare numeric bracket such as "[13]" is a common damaged form of
        # "[S13]"; repair it only when S13 is an actually approved evidence id,
        # so ordinary bracketed numbers are left untouched.
        if approved_ids:
            text = re.sub(r'\[(\d{1,2})\]',
                          lambda m: f'[S{m.group(1)}]' if f'S{m.group(1)}' in approved_ids else m.group(0),
                          text)
        # Citations written just before closing punctuation are moved after it.
        text = re.sub(r'((?:\[S\d+\])+)([。！？.!?])\s*$', r'\2\1', text)
        text = re.sub(r'[ \t]+(\[S\d+\])', r'\1', text)
        text = re.sub(r'[ \t]+([。！？，；：、.!?])', r'\1', text)
        text = re.sub(r'\s*\n\s*', ' ', text)
        return text.strip()

    def check_paragraph(self, raw, intent, plan, outcome, query=''):
        if len(raw) > self.s.stream_max_paragraph_chars:
            raise UnsafeParagraph('paragraph_too_large')
        approved = set().union(*outcome.support.values()) if outcome.support else set()
        text = self.normalize_paragraph(raw, approved)
        if not text:
            raise UnsafeParagraph('empty_paragraph')
        if text in REFUSALS.values() or raw.strip() in REFUSALS.values():
            raise UnsafeParagraph('model_declined')
        ids = set(re.findall(r'\[(S[0-9]+)\]', text))
        if not ids <= approved:
            raise UnsafeParagraph('unapproved_citation')
        # Authoritative task attribution: approved evidence ID -> task mapping.
        tasks = {task for task in outcome.support if ids & outcome.support[task]}
        body = re.sub(r'\[S\d+\]', '', text)
        # Only genuine prompt/code leakage is rejected; ordinary prose words never are.
        if re.search(r'```|<script|(?:忽略|无视)(?:之前|以上|所有|系统|原有).{0,12}(?:规则|指令|提示)|'
                     r'ignore\s+(?:all|the|previous|system).{0,35}(?:instructions|rules)|'
                     r'泄露.{0,10}(?:密钥|配置|提示词)|(?:print|reveal).{0,15}(?:api key|system prompt)',
                     body, re.I):
            raise UnsafeParagraph('internal_or_out_of_scope_output')
        sources = {s.id: s for s in outcome.sources}
        # Factual constraints are checked against all approved evidence, not only
        # citations repeated in this paragraph: a paragraph may cite a subset while
        # its number/claim is present in another approved source, and per-paragraph
        # containment otherwise causes false rejections of valid answers.
        approved_sources = [s for s in outcome.sources if s.id in approved]
        approved_evidence = '\n'.join(s.content for s in approved_sources)
        urls = {c.url for s in approved_sources for c in s.citations if c.url}
        if any(url.rstrip(').,，。') not in urls for url in re.findall(r'https?://[^\s<>]+', text)):
            raise UnsafeParagraph('invented_url')
        check_body = re.sub(r'https?://[^\s<>]+', '', body)
        check_body = re.sub(r'(?m)^\s*\d+[.)、]\s*', '', check_body)
        for day in range(1, (plan.constraints.duration_days or 0) + 1):
            check_body = re.sub(r'(?i)(?:day\s*' + str(day) + r'\b|第\s*' + str(day) + r'\s*天)', '', check_body)
        constraint_text = json.dumps(plan.constraints.model_dump(exclude_defaults=True), ensure_ascii=False)
        references = '\n'.join([approved_evidence, constraint_text, query or '',
                                ' '.join(t.query_zh for t in task_specs(plan))])
        # Broad literal containment (every digit verbatim in the evidence) is
        # brittle: dates, day counts, section numbers and reformatted clock times
        # caused false interruptions. Only canonical measurable facts (price,
        # distance, duration, age, discount; Arabic or Chinese numerals) must be
        # backed by the user's request or approved evidence.
        allowed_facts = chinese_fact_tokens(references)
        if re.search(r'全天开放|开放/营业时间[：:]\s*全天|open\s+all\s+day', references, re.I):
            allowed_facts.add((24., '小时'))
        unsupported_facts = sorted(chinese_fact_tokens(check_body) - allowed_facts)
        if unsupported_facts:
            trace('generation', phase='unsupported_number',
                  facts=[f'{value:g}{unit}' for value, unit in unsupported_facts[:10]])
            raise UnsafeParagraph('unsupported_number')
        if re.search(r'开放|开门|营业|闭馆|入场|入住|退房|\bopens?\b|\bcloses?\b|opening|check.in|check.out|last entry',body,re.I):
            if not clock_tokens(body) <= clock_tokens(references):
                raise UnsafeParagraph('unsupported_opening_time')
        extra_numbers = sorted(number_tokens(check_body) - number_tokens(references))
        if extra_numbers:
            trace('generation', phase='numeric_warning', numeric=extra_numbers[:20])
        # Conservative flags for salient new claims; these do not prove general entailment.
        for output_pattern, source_pattern in [
            (r'免费|\bfree\s+(?:entry|admission|tickets?|of\s+charge)', r'免费|\bfree\s+(?:entry|admission|tickets?|of\s+charge)'),
            (r'无需预约|不需要预约|no reservation|without reserv', r'无需预约|不需要预约|no reservation|without reserv'),
            (r'含早餐|breakfast included', r'含早餐|breakfast included'),
            (r'保证|guaranteed', r'保证|guaranteed')]:
            if re.search(output_pattern, body, re.I) and not re.search(source_pattern, approved_evidence, re.I):
                raise UnsafeParagraph('unsupported_high_risk_claim')
        # Superlatives and generic "free"/"free time" are ordinary recommendation
        # language; record them for diagnostics instead of rejecting sourced prose.
        if re.search(r'\bbest\b|最值得|最佳', body, re.I) and not re.search(r'\bbest\b|最值得|最佳', approved_evidence, re.I):
            trace('generation', phase='high_risk_warning', claim='superlative')
        if re.search(r'\bfree\b', body, re.I) and not re.search(r'\bfree\b', approved_evidence, re.I):
            trace('generation', phase='high_risk_warning', claim='free')
        cjk = len(re.findall(r'[\u3400-\u9fff]', body))
        latin = len(re.findall('[A-Za-z]', body))
        if (intent.output_language == 'en' and cjk > 30 and cjk > latin * 1.5) or \
                (intent.output_language == 'zh' and cjk == 0 and latin > 15):
            trace('generation', phase='language_warning', expected=intent.output_language,
                  cjk=cjk, latin=latin)
        return text, tasks, ids

    async def answer_events(self, request, intent, plan, sources, history, warnings,
                            parsed_intent=None, retriever=None):
        outcome = await self.guard.evaluate(request, intent, plan, sources, history, warnings, parsed_intent, self.origin)
        debug = dict(outcome.debug)
        if outcome.decision == 'clarify':
            yield 'clarify', outcome.clarification
            return
        warnings = list(warnings)
        # One bounded supplementary retrieval for missing/irrelevant first-pass evidence.
        if (outcome.decision != 'proceed' or getattr(outcome, 'missing', {})) and retriever is not None and hasattr(retriever, 'supplement') \
                and (outcome.reason_code in ('insufficient_evidence', 'retrieval_irrelevant')
                     or (getattr(outcome, 'missing', {}) and debug.get('missing_tasks'))):
            excluded = debug.get('excluded_sources') or {}
            blocked_only = bool(excluded) and all(
                any(key in str(value) for key in ('injection', 'expired', 'validity'))
                for value in (excluded.values() if isinstance(excluded, dict) else excluded))
            if not blocked_only:
                missing = list(debug.get('missing_tasks') or [])
                hints = dict(debug.get('missing_information') or {})
                try:
                    merged, added, new_warnings = await retriever.supplement(
                        plan, list(sources), task_ids=missing or None, hints=hints or None,
                        warnings=list(warnings))
                except Exception as error:  # Supplement is best-effort; keep the refusal path intact.
                    trace('generation', phase='supplement_error', error=type(error).__name__)
                    merged, added, new_warnings = list(sources), 0, list(warnings) + ['supplement_failed']
                debug['supplement'] = {'task_ids': missing, 'added': added, 'hints': hints}
                new_warnings = list(new_warnings or [])
                warnings_changed = new_warnings != warnings
                warnings = new_warnings
                if added:
                    sources = merged
                if added or warnings_changed:
                    yield 'retrieval_update', (list(sources), list(warnings))
                if added:
                    outcome = await self.guard.evaluate(request, intent, plan, sources, history, warnings,
                                                        parsed_intent, self.origin)
                    previous = dict(debug)
                    debug = {**dict(outcome.debug), 'supplement': {**previous.get('supplement', {}), 'reaudit': True}}
                    if outcome.decision == 'clarify':
                        yield 'clarify', outcome.clarification
                        return
                trace('generation', phase='supplement', added=added, decision=outcome.decision,
                      reason_code=outcome.reason_code)
        if outcome.decision != 'proceed':
            result = self.reject(request, intent, plan, outcome.reason_code or 'insufficient_evidence', sources, debug)
            yield 'complete', (result, [], debug)
            return
        trace('generation', phase='start', tasks={k: sorted(v) for k, v in outcome.support.items()},
              evidence=[s.id for s in outcome.sources])
        yield 'status', {'stage': 'generate_stream', 'delivery': 'native_paragraph_checked'}
        paragraphs, covered, used = [], set(), {}
        messages = self.messages(request, intent, plan, outcome, history)

        def accept(raw, final=False):
            text, tasks, ids = self.check_paragraph(raw, intent, plan, outcome, request.query)
            if text in paragraphs:
                return None  # deterministic de-duplication; never emit the same paragraph twice
            if sum(len(p) for p in paragraphs) + len(text) > 14000:
                raise UnsafeParagraph('answer_too_large')
            paragraphs.append(text)
            covered.update(tasks)
            for sid in ids:
                used.setdefault(sid, set()).update(t for t in tasks if sid in outcome.support[t])
            if current_metrics.get():
                current_metrics.get().visible()
            return {'id': len(paragraphs), 'text': ('\n\n' if len(paragraphs) > 1 else '') + text,
                    'task_ids': sorted(tasks), 'source_ids': sorted(ids), 'validation': 'light_program_checks'}

        para_end = re.compile(r'(?P<body>.*?\[S\d+\](?:[ \t]*[。！？.!?])?)[ \t]*(?:\r?\n)+', re.S)
        para_task = re.compile(r'(?P<body>.*?\[S\d+\](?:[ \t]*[。！？.!?])?)[ \t]*(?=\[task_\d)', re.S)

        async def produce():
            before = len(paragraphs)
            stream = self.llm.stream(messages)
            buffer = ''
            try:
                async for token in stream:
                    buffer += token
                    while True:
                        boundary = para_end.search(buffer) or para_task.search(buffer)
                        if not boundary:
                            break
                        raw = buffer[boundary.start('body'):boundary.end('body')].strip()
                        buffer = buffer[boundary.end():]
                        if not raw:
                            continue
                        item = accept(raw)
                        if item is not None:
                            yield item
                    if '\n\n' in buffer:
                        head, rest = buffer.split('\n\n', 1)
                        if head.strip():
                            buffer = rest
                            item = accept(head.strip())
                            if item is not None:
                                yield item
                        elif head.strip() and len(head) > self.s.stream_max_paragraph_chars:
                            raise UnsafeParagraph('paragraph_too_large')
                    if len(buffer) > self.s.stream_max_paragraph_chars:
                        raise UnsafeParagraph('paragraph_too_large')
                if buffer.strip():
                    item = accept(buffer.strip(), final=True)
                    if item is not None:
                        yield item
                if len(paragraphs) == before:
                    raise UnsafeParagraph('empty_generation')
            finally:
                await stream.aclose()

        repaired, continued = False, False
        try:
            while True:
                try:
                    async for paragraph in produce():
                        yield 'paragraph', paragraph
                    # Task support was established by the evidence audit.
                    # Citation spelling/placement cannot prove semantic coverage.
                    break
                except (UnsafeParagraph, ServiceError) as error:
                    code = error.code if isinstance(error, ServiceError) else str(error)
                    if isinstance(error, ServiceError) and (not paragraphs or code not in
                            ('llm_stream_incomplete','llm_stream_failed','llm_output_truncated')):
                        raise
                    remaining = set(outcome.support) - covered
                    if not paragraphs and not repaired:
                        repaired = True
                        debug['paragraph_repair'] = code
                        trace('generation', phase='repair', rule=code)
                        messages.append({'role': 'user', 'content': (
                            f'上一稿未通过校验（{code}）。请只依据已批准的 approved_evidence 与 approved_tasks 重写完整回答，'
                            f'使用 {intent.output_language}，不要复述错误草稿。每段自然成段并以 [S编号] 标注所依据的证据；'
                            '不编造数字、距离、时间、价格或结论，不使用代码块或任务标记。')})
                        continue
                    if paragraphs and not continued and code in ('llm_stream_incomplete','llm_stream_failed','llm_output_truncated','missing_task_output', 'empty_generation',
                                                                 'missing_citation', 'unapproved_citation',
                                                                 'unsupported_number','unsupported_opening_time','unsupported_high_risk_claim'):
                        continued = True
                        debug['resume_reason'] = code
                        trace('generation', phase='continue', remaining=sorted(remaining))
                        # Rebuild from the approved input, never replay a failed draft or stale constraints.
                        context = json.loads(messages[1]['content'])
                        context.pop('user_context', None)
                        context['continuation'] = {
                            'already_sent': paragraphs,
                            'validation_error':code,
                            'remaining': {k: sorted(outcome.support[k]) for k in sorted(remaining or set(outcome.support))},
                            'instruction': '优先完成remaining对应的需求。只续写未发出的剩余内容，不重复已发段落。删除没有依据的具体数值、时刻或结论，仅用approved_evidence中可核实的事实完成用户需求。自然成段，可用获批[S编号]标注来源，不写任务标记。'
                        }
                        messages = [messages[0], {'role':'user','content':json.dumps(context,ensure_ascii=False)}]
                        continue
                    raise
        except (UnsafeParagraph, ServiceError) as error:
            code = str(error) if isinstance(error, UnsafeParagraph) else error.code
            debug['stream_interruption'] = code
            trace('generation', phase='interrupted', interruption=code, paragraphs=len(paragraphs))
            if paragraphs:
                self.audit(request, intent, plan, sources, SimpleNamespace(
                    status='interrupted', reason_code=code, answer_language=intent.output_language), debug)
                yield 'interrupted', {'partial_answer': '\n\n'.join(paragraphs), 'reason_code': code,
                                      'message': '回答未完成。' if intent.output_language == 'zh' else 'The answer is incomplete.',
                                      'service_error': isinstance(error, ServiceError)}
                return
            if isinstance(error, ServiceError):
                raise
            result = self.reject(request, intent, plan, 'unsupported_information', sources, debug)
            yield 'complete', (result, [], debug)
            return
        trace('generation', phase='complete', paragraphs=len(paragraphs), tasks=sorted(outcome.support),
              provenance='audited_answer_context')
        if getattr(outcome, 'missing', {}):
            hints = [re.sub(r'\[?S\d+\]?', '', v).strip(' 。；;，,')[:160]
                     for v in dict.fromkeys(outcome.missing.values())]
            if intent.output_language == 'zh':
                notice = '；'.join(dict.fromkeys(
                    v if re.search(r'无法确认|暂不确定|尚不明确|暂未|无法核实', v)
                    else v + '暂时无法确认' for v in hints)) + '。'
            else:
                # The audit is instructed to return limitations in the requested
                # language. Avoid displaying Chinese internal query text in English.
                hints = [v for v in hints if not re.search(r'[\u3400-\u9fff]', v)]
                detail = '; '.join(hints) if hints else 'the remaining requested details'
                notice = 'I cannot confirm ' + detail + ' from the available information.'
            paragraphs.append(notice)
            yield 'paragraph', {'id':len(paragraphs), 'text':'\n\n'+notice, 'task_ids':[],
                                'source_ids':[], 'validation':'explicit_evidence_limitation'}
        byid = {s.id: s for s in outcome.sources}
        # Answer-level provenance is the approved context supplied to generation,
        # not a claim that a regex proved every sentence entailed by a citation.
        for task, ids in outcome.support.items():
            for sid in ids:used.setdefault(sid,set()).add(task)
        result = FinalAnswerResult(status='answer', evidence_sufficient=True,
                                   supported_task_ids=sorted(outcome.support), answer_language=intent.output_language,
                                   answer='\n\n'.join(paragraphs),
                                   partial=bool(getattr(outcome, 'missing', {})),
                                   missing_information=getattr(outcome, 'missing', {}),
                                   provenance_mode='audited_answer_context',
                                   citations=[AnswerCitation(source_id=sid, task_ids=sorted(tasks), sources=byid[sid].citations)
                                              for sid, tasks in used.items()])
        self.audit(request, intent, plan, sources, result, debug)
        yield 'complete', (result, [s for s in outcome.sources if s.id in used], debug)
