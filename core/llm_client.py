from __future__ import annotations

import json
import re
import asyncio
import time
from contextlib import asynccontextmanager
import httpx
from pydantic import ValidationError
from .timing import current_metrics


class ServiceError(Exception):
    def __init__(self, code, status=502):
        self.code = code
        self.status = status
        super().__init__(code)  # Never include upstream body, headers or keys.


def json_object(text):
    text = text.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.I)
        text = re.sub(r'\s*```$', '', text)
    data = json.loads(text)
    if not isinstance(data, dict): raise ValueError('Expected JSON object')
    return data


class LLMClient:
    def __init__(self, settings, transport=None):
        self.s = settings
        self.http = httpx.AsyncClient(timeout=settings.timeout, transport=transport, trust_env=False,
            limits=httpx.Limits(max_connections=settings.llm_max_concurrency,max_keepalive_connections=settings.llm_max_concurrency))
        self.lock = None
        self.semaphore = None
        self.next_request = 0
        self.cooldown_until = 0

    async def close(self):
        await self.http.aclose()

    def payload(self, role, messages, stream=False):
        if not self.s.llm_api_key or not self.s.llm_base_url:
            raise ServiceError('llm_not_configured', 503)
        if role not in ('classify', 'parser', 'generation', 'intent_parse','answer_guard','answer_review','evidence_audit'): raise ValueError('Unknown LLM role')
        data = {'model': self.s.classify_model if role=='intent_parse' else getattr(self.s, role + '_model'), 'messages': messages, 'stream': stream}
        opus = data['model'].startswith('claude-opus-5')
        if self.s.send_temperature and not opus:
            data['temperature'] = self.s.classify_temperature if role in ('classify','intent_parse') else (0 if role == 'parser' else getattr(self.s,role+'_temperature'))
        if self.s.send_max_tokens: data['max_tokens'] = getattr(self.s, role + '_max_tokens')
        if stream and self.s.stream_include_usage:data['stream_options']={'include_usage':True}
        if self.s.reasoning_effort and not opus:data['reasoning_effort']=self.s.reasoning_effort
        if self.s.thinking_mode and not opus:data['thinking']={'type':self.s.thinking_mode}
        return data

    def headers(self):
        return {'Authorization': 'Bearer ' + self.s.llm_api_key}

    @asynccontextmanager
    async def slot(self):
        if self.lock is None:
            self.lock=asyncio.Lock();self.semaphore=asyncio.Semaphore(self.s.llm_max_concurrency)
        metrics=current_metrics.get();start=time.perf_counter();acquired=False;queued=False
        try:
            timeout=min(self.s.llm_queue_timeout,metrics.remaining()) if metrics else self.s.llm_queue_timeout
            try:await asyncio.wait_for(self.semaphore.acquire(),timeout=timeout)
            except asyncio.TimeoutError as exc:raise ServiceError('llm_queue_timeout',503) from exc
            acquired=True
            # Only the start scheduler is serialized. Queue budget covers both waits.
            async def start_slot():
                async with self.lock:
                    if metrics and metrics.expired():raise ServiceError('request_timeout',504)
                    if time.monotonic()<self.cooldown_until:raise ServiceError('llm_rate_limited',429)
                    await asyncio.sleep(max(0,self.next_request-time.monotonic()))
                    if time.monotonic()<self.cooldown_until:raise ServiceError('llm_rate_limited',429)
                    self.next_request=time.monotonic()+self.s.llm_min_interval
            left=max(.001,timeout-(time.perf_counter()-start))
            try:await asyncio.wait_for(start_slot(),timeout=left)
            except asyncio.TimeoutError as exc:raise ServiceError('llm_queue_timeout',503) from exc
            if metrics:metrics.times['llm_queue_time']+=time.perf_counter()-start
            queued=True
            yield
        finally:
            if metrics and not queued:metrics.times['llm_queue_time']+=time.perf_counter()-start
            if acquired:self.semaphore.release()

    def begin_call(self,role,messages):
        metrics=current_metrics.get()
        call={'role':role,'started_at':time.perf_counter()-metrics.started if metrics else None,
              'input_chars':sum(len(m['content']) for m in messages),'prompt_tokens':None,'completion_tokens':None}
        if metrics:metrics.calls.append(call)
        return call,time.perf_counter()

    def end_call(self,role,call,start,usage=None,error=None):
        elapsed=time.perf_counter()-start;call['time']=elapsed
        if usage:
            for field in ('prompt_tokens','completion_tokens','total_tokens'):
                if isinstance(usage.get(field),int):call[field]=usage[field]
            call['reasoning_tokens']=(usage.get('completion_tokens_details') or {}).get('reasoning_tokens')
            call['usage_source']='gateway_reported'
            call['usage_estimated']=bool((usage.get('billing_usage') or {}).get('estimated'))
        if error:call['error']=error
        metrics=current_metrics.get()
        if metrics:
            field='intent_llm_time' if role in ('classify','parser','intent_parse') else ('evidence_llm_time' if role in ('answer_guard','evidence_audit','answer_review') else 'generation_time')
            metrics.times[field]+=elapsed

    def check(self, response):
        if response.status_code==429:
            try: cooldown=float(response.headers.get('Retry-After','60'))
            except ValueError: cooldown=60
            self.cooldown_until=time.monotonic()+max(1,cooldown)
            raise ServiceError('llm_http_429',429)
        if response.status_code >= 400:
            raise ServiceError('llm_http_' + str(response.status_code))

    async def complete(self, role, messages, max_tokens=None):
        for attempt in range(2):
            try:
                return await self._complete_once(role,messages,max_tokens)
            except ServiceError as error:
                if attempt or error.code!='llm_connection_failed':raise
                await asyncio.sleep(.3)

    async def _complete_once(self, role, messages, max_tokens=None):
        data = self.payload(role, messages)
        if max_tokens is not None and self.s.send_max_tokens:
            data['max_tokens'] = max_tokens
        native = role == 'evidence_audit' and data['model'].startswith('claude-opus-5')
        if native:
            data = {'model':data['model'],'max_tokens':data.get('max_tokens',2048),
                    'system':'\n'.join(m['content'] for m in messages if m['role']=='system'),
                    'messages':[m for m in messages if m['role']!='system'],
                    'thinking':{'type':'adaptive'},'output_config':{'effort':'low'}}
        call=None;usage=None;error=None
        try:
            async with self.slot():
                call,start=self.begin_call(role,messages)
                headers = {'x-api-key':self.s.llm_api_key,'anthropic-version':'2023-06-01'} if native else self.headers()
                r = await self.http.post(self.s.llm_base_url.rstrip('/') + ('/messages' if native else '/chat/completions'), headers=headers, json=data,
                                         timeout=getattr(self.s,role+'_timeout',self.s.timeout))
                self.check(r)
            packet=r.json();call['response_model']=packet.get('model');usage=packet.get('usage')
            if native:
                usage = {'prompt_tokens':sum((usage or {}).get(k,0) for k in ('input_tokens','cache_read_input_tokens','cache_creation_input_tokens')),
                         'completion_tokens':(usage or {}).get('output_tokens',0)}
                usage['total_tokens']=usage['prompt_tokens']+usage['completion_tokens']
                if packet.get('stop_reason')=='max_tokens':raise ServiceError('llm_output_truncated')
                # Reasoning blocks are never used as JSON or exposed to readers.
                text='\n'.join(b.get('text','') for b in packet.get('content',[]) if b.get('type')=='text')
                if not text.strip():raise ValueError('Empty text output')
                return text.strip()
            choice = packet['choices'][0]
            text = choice['message']['content']
            if choice.get('finish_reason') == 'length': raise ServiceError('llm_output_truncated')
            if not isinstance(text, str) or not text.strip(): raise ValueError('Empty content')
            return text.strip()
        except asyncio.CancelledError:
            error='cancelled';raise
        except httpx.TimeoutException as exc:
            error='llm_timeout';raise ServiceError('llm_timeout', 504) from exc
        except ServiceError as exc:
            error=exc.code;raise
        except httpx.HTTPError as exc:
            error='llm_connection_failed'
            raise ServiceError(error) from exc
        except (KeyError, IndexError, ValueError, TypeError) as exc: raise ServiceError('llm_invalid_response') from exc
        finally:
            if call is not None:self.end_call(role,call,start,usage,error)

    async def structured(self, role, messages, schema):
        if current_metrics.get():
            counts=current_metrics.get().structured_invocations;counts[role]=counts.get(role,0)+1
        schema_prompt = '只输出一个 JSON 对象，严格遵守此 JSON Schema；不输出推理或 Markdown：\n' + json.dumps(schema.model_json_schema(), ensure_ascii=False)
        # Keep system instructions before conversation; the SJTU gateway can return
        # null content / one completion token when the final message is system.
        prompt = [{'role':'system','content':schema_prompt+'\n'+ '\n'.join(m['content'] for m in messages if m['role']=='system')}]
        prompt += [dict(m) for m in messages if m['role']!='system']
        retry_tokens = None
        for attempt in range(2):
            try:
                raw = await self.complete(role, prompt) if retry_tokens is None else await self.complete(role, prompt, max_tokens=retry_tokens)
            except ServiceError as error:
                if attempt or error.code != 'llm_output_truncated':
                    raise
                retry_tokens = min(8192, max(2048, 2 * getattr(self.s, role + '_max_tokens')))
                prompt += [{'role':'user','content':'上次结构化输出被截断，请紧凑输出完整JSON，仅保留必要支持编号和缺失信息，不写解释或重复全文。'}]
                continue
            try: return schema.model_validate(json_object(raw))
            except (ValueError, ValidationError) as error:
                if attempt: raise ServiceError('llm_schema_invalid')
                if current_metrics.get():current_metrics.get().schema_repair_count+=1
                prompt += [{'role':'assistant','content':raw}, {'role':'user','content':'输出未符合 schema。请按具体字段错误修正完整JSON，不增加字段：'+str(error)[:1800]}]

    async def stream(self, messages):
        for attempt in range(2):
            emitted=False
            upstream=self._stream_once(messages)
            try:
                async for token in upstream:
                    emitted=True
                    yield token
                return
            except ServiceError as error:
                if attempt or emitted or error.code!='llm_connection_failed':raise
                await asyncio.sleep(.3)
            finally:
                await upstream.aclose()

    async def _stream_once(self, messages):
        data = self.payload('generation', messages, True)
        native = data['model'].startswith('claude-opus-5')
        if native:
            data = {'model':data['model'],'max_tokens':data.get('max_tokens',5000),'stream':True,
                    'system':'\n'.join(m['content'] for m in messages if m['role']=='system'),
                    'messages':[m for m in messages if m['role']!='system'],
                    'thinking':{'type':'adaptive'},'output_config':{'effort':'low'}}
        finished = False
        call=None;usage=None;error=None;first=True
        try:
            async with self.slot():
              call,start=self.begin_call('generation',messages)
              headers = {'x-api-key':self.s.llm_api_key,'anthropic-version':'2023-06-01'} if native else self.headers()
              native_usage = {}
              async with self.http.stream('POST', self.s.llm_base_url.rstrip('/') + ('/messages' if native else '/chat/completions'), headers=headers, json=data,timeout=self.s.generation_timeout) as r:
                self.check(r)
                async for line in r.aiter_lines():
                    if not line.startswith('data:'): continue
                    raw = line[5:].strip()
                    if raw == '[DONE]': finished = True; break
                    if not raw: continue
                    packet = json.loads(raw)
                    if native:
                        kind=packet.get('type')
                        if kind=='error':raise ServiceError('llm_stream_failed')
                        if kind=='message_start':
                            message=packet.get('message',{})
                            call['response_model']=message.get('model')
                            native_usage.update(message.get('usage') or {})
                        if packet.get('usage'):native_usage.update(packet['usage'])
                        if native_usage:
                            usage={'prompt_tokens':sum(native_usage.get(k,0) for k in ('input_tokens','cache_read_input_tokens','cache_creation_input_tokens')),
                                   'completion_tokens':native_usage.get('output_tokens',0)}
                            usage['total_tokens']=usage['prompt_tokens']+usage['completion_tokens']
                        if kind=='message_delta' and packet.get('delta',{}).get('stop_reason')=='max_tokens':
                            raise ServiceError('llm_output_truncated')
                        if kind=='message_stop':finished=True;break
                        delta=packet.get('delta') or {}
                        if kind=='content_block_delta' and delta.get('type')=='text_delta':
                            text=delta.get('text','')
                            if text:
                                if first:
                                    first=False
                                    if current_metrics.get():current_metrics.get().generation_ttft=time.perf_counter()-start
                                yield text
                        continue
                    if packet.get('model'):call['response_model']=packet['model']
                    if packet.get('usage'):usage=packet['usage']
                    if packet.get('error'): raise ServiceError('llm_stream_failed')
                    choices = packet.get('choices') or []
                    if not choices: continue
                    choice = choices[0]
                    if choice.get('finish_reason') == 'length': raise ServiceError('llm_output_truncated')
                    if choice.get('finish_reason') == 'stop': finished = True
                    text = (choice.get('delta') or {}).get('content')
                    if isinstance(text, str) and text:
                        if first:
                            first=False
                            if current_metrics.get():current_metrics.get().generation_ttft=time.perf_counter()-start
                        yield text
            if not finished: raise ServiceError('llm_stream_incomplete')
        except asyncio.CancelledError:
            error='cancelled';raise
        except httpx.TimeoutException as exc:
            error='llm_timeout';raise ServiceError('llm_timeout', 504) from exc
        except ServiceError as exc:
            error=exc.code;raise
        except httpx.HTTPError as exc:
            error='llm_connection_failed'
            raise ServiceError(error) from exc
        except (ValueError, TypeError, AttributeError) as exc: raise ServiceError('llm_invalid_response') from exc
        finally:
            if call is not None:self.end_call('generation',call,start,usage,error)
            if current_metrics.get():current_metrics.get().generation_finished_at=time.perf_counter()-current_metrics.get().started
