"""Native streamed prose; only complete, traceable paragraphs leave the service.

Validation is intentionally light: the pre-generation evidence audit decides what
may be answered, and paragraph checks only keep source verification and a few
factual safeguards.  Task markers are no longer required from the model: tasks
are derived from the approved evidence-ID -> task mapping.
"""
import json
import re
from types import SimpleNamespace
from core.answer_schemas import AnswerCitation, FinalAnswerResult, REFUSALS
from tools.route_context import area_links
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
    if not numeric:
        return None
    try:
        return (_cn_number(numeric.group(1)), _UNIT_ALIASES.get(numeric.group(2), numeric.group(2)))
    except Exception:
        return None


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
                                         'sources': [{'title': c.document, 'url': c.url} for c in s.citations]}
                                        for s in outcome.sources],
                   'user_context': [m['content'] for m in history[-4:] if m.get('role') == 'user'],
                   'evidence_origin': self.origin}
        if plan.constraints.duration_days:
            links = area_links(outcome.sources)
            if links:
                context['area_links'] = links
        instructions = prompt_text('final_answer_stream_system.md')
        return [{'role': 'system', 'content': instructions},
                {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}]

    @staticmethod
    def normalize_paragraph(raw, approved_ids=None):
        """Deterministic format repair: optional task markers, full-width/grouped citations, trailing citation."""
        text = (raw or '').strip()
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

    @staticmethod
    def _is_short_closing(raw):
        text = (raw or '').strip()
        if not text or len(text) > 120:
            return False
        return not re.search(r'\[(?:S\d+|task_\d+)\]|https?://|\d', text)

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
        if not ids:
            raise UnsafeParagraph('missing_citation')
        if not ids <= approved:
            raise UnsafeParagraph('unapproved_citation')
        # Authoritative task attribution: approved evidence ID -> task mapping.
        tasks = {task for task in outcome.support if ids & outcome.support[task]}
        if not tasks:
            raise UnsafeParagraph('unapproved_citation')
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
        unsupported_facts = sorted(chinese_fact_tokens(check_body) - allowed_facts)
        if unsupported_facts:
            trace('generation', phase='unsupported_number',
                  facts=[f'{value:g}{unit}' for value, unit in unsupported_facts[:10]])
            raise UnsafeParagraph('unsupported_number')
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
        if outcome.decision != 'proceed' and retriever is not None and hasattr(retriever, 'supplement') \
                and outcome.reason_code in ('insufficient_evidence', 'retrieval_irrelevant'):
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
            try:
                text, tasks, ids = self.check_paragraph(raw, intent, plan, outcome, request.query)
            except UnsafeParagraph as error:
                # A short closing/connective sentence without facts or citation is a
                # recoverable format issue: drop it deterministically (it is never
                # emitted) instead of interrupting the whole answer. Substantive
                # uncited paragraphs still fail verification below.
                if str(error) == 'missing_citation' and self._is_short_closing(raw):
                    trace('generation', phase='dropped_uncited_paragraph', chars=len(raw.strip()))
                    return None
                # The stream ended with an extra uncited tail after every approved
                # task was already covered: dropping the unverified tail keeps the
                # complete sourced answer instead of reporting it as unfinished.
                if str(error) == 'missing_citation' and final and paragraphs \
                        and set(outcome.support) <= covered:
                    trace('generation', phase='dropped_uncited_tail', chars=len(raw.strip()),
                          tasks=sorted(covered))
                    return None
                raise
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
                        if head.strip() and re.search(r'\[S\d+\]', head):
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
                if not paragraphs:
                    raise UnsafeParagraph('empty_generation')
            finally:
                await stream.aclose()

        repaired, continued = False, False
        try:
            while True:
                try:
                    async for paragraph in produce():
                        yield 'paragraph', paragraph
                    remaining = set(outcome.support) - covered
                    if remaining:
                        raise UnsafeParagraph('missing_task_output')
                    break
                except UnsafeParagraph as error:
                    code = str(error)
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
                    if paragraphs and not continued and code in ('missing_task_output', 'empty_generation'):
                        continued = True
                        debug['resume_reason'] = code
                        trace('generation', phase='continue', remaining=sorted(remaining))
                        messages.append({'role': 'user', 'content': json.dumps({
                            'already_sent': paragraphs,
                            'remaining': {k: sorted(outcome.support[k]) for k in sorted(remaining)},
                            'instruction': '只续写尚未覆盖的需求，不重复已发内容。每段自然成段，以获批的[S编号]标注引用，不要输出任务标记。'
                        }, ensure_ascii=False)})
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
        trace('generation', phase='complete', paragraphs=len(paragraphs), tasks=sorted(covered))
        byid = {s.id: s for s in outcome.sources}
        result = FinalAnswerResult(status='answer', evidence_sufficient=True,
                                   supported_task_ids=sorted(covered), answer_language=intent.output_language,
                                   answer='\n\n'.join(paragraphs),
                                   citations=[AnswerCitation(source_id=sid, task_ids=sorted(tasks), sources=byid[sid].citations)
                                              for sid, tasks in used.items()])
        self.audit(request, intent, plan, sources, result, debug)
        yield 'complete', (result, [s for s in outcome.sources if s.id in used], debug)
