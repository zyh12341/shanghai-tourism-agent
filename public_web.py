"""Small public gateway. The Agent and Dify stay on loopback addresses."""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

ROOT = Path(__file__).resolve().parent
COOKIE = 'shanghai_visitor'


def public_event(kind, data):
    """Only reader-facing fields cross the public connection."""
    fields = {
        'status': ('stage',), 'paragraph': ('text',), 'delta': ('text',),
        'final': ('answer',), 'done': ('status',), 'interrupted': ('message',),
    }
    if kind == 'error':
        error = data.get('error', {})
        return {'error': {k: error[k] for k in ('code', 'message') if k in error}}
    if kind not in fields:
        return None
    return {k: data[k] for k in fields[kind] if k in data}


def create_public_app(backend='http://127.0.0.1:8001', *, transport=None,
                      hourly_limit=200, visitor_limit=30, max_active=4):
    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(base_url=backend, transport=transport,
                                     timeout=120, trust_env=False) as client:
            app.state.client = client
            yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.hits = deque()
    app.state.visitors = defaultdict(deque)
    app.state.active = 0

    @app.middleware('http')
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        return response

    @app.get('/')
    async def home():
        return FileResponse(ROOT/'static/index.html')

    @app.get('/static/{name}')
    async def asset(name: str):
        if name not in ('app.js', 'app.css'):
            return JSONResponse({'error': 'not_found'}, status_code=404)
        return FileResponse(ROOT/'static'/name)

    @app.get('/api/gateway-ready')
    async def gateway_ready():
        return {'gateway': 'shanghai-reader', 'mode': 'live'}

    async def dependencies_ready():
        try:
            r = await app.state.client.get('http://localhost/console/api/ping', timeout=3)
            return r.status_code == 200 and r.json().get('result') == 'pong'
        except (httpx.HTTPError, ValueError):
            return False

    @app.get('/api/health')
    async def health():
        try:
            if not await dependencies_ready():
                return JSONResponse({'status': 'waiting_dify'}, status_code=503)
            upstream = await app.state.client.get('/api/health', timeout=3)
            upstream.raise_for_status()
            source = upstream.json()
            keys = ('status', 'mode', 'llm_configured', 'sample_routes',
                    'dify_configured', 'datasets_configured')
            return {k: source[k] for k in keys if k in source}
        except (httpx.HTTPError, ValueError):
            return JSONResponse({'status': 'starting_agent'}, status_code=503)

    @app.post('/api/chat/stream')
    async def chat(request: Request):
        if not await dependencies_ready():
            return JSONResponse({'status': 'waiting_dify'}, status_code=503)
        # Avoid unbounded JSON bodies and ignore visitor-supplied user/history.
        content = bytearray()
        async for part in request.stream():
            content.extend(part)
            if len(content) > 16000:
                return JSONResponse({'error': 'request_too_large'}, status_code=413)
        try:
            body = json.loads(content)
            if not isinstance(body, dict):
                raise ValueError()
        except (ValueError, UnicodeError):
            return JSONResponse({'error': 'invalid_request'}, status_code=400)
        visitor = request.cookies.get(COOKIE, '')
        if len(visitor) != 48 or any(c not in '0123456789abcdef' for c in visitor):
            visitor = secrets.token_hex(24)
        identity = hashlib.sha256(visitor.encode()).hexdigest()
        now = monotonic()
        for identity_key, hits in list(app.state.visitors.items()):
            while hits and now-hits[0] >= 3600:
                hits.popleft()
            if not hits:
                del app.state.visitors[identity_key]
        while app.state.hits and now-app.state.hits[0] >= 3600:
            app.state.hits.popleft()
        if (len(app.state.hits) >= hourly_limit or
                len(app.state.visitors[identity]) >= visitor_limit):
            return JSONResponse({'error': 'rate_limited'}, status_code=429,
                                headers={'Retry-After': '120'})
        if app.state.active >= max_active:
            return JSONResponse({'error': 'service_busy'}, status_code=429,
                                headers={'Retry-After': '20'})
        app.state.hits.append(now)
        app.state.visitors[identity].append(now)
        app.state.active += 1
        payload = {k: body[k] for k in ('query', 'session_id', 'output_language') if k in body}
        payload['user_id'] = identity

        async def stream():
            try:
                async with app.state.client.stream('POST', '/api/chat/stream?reader=true',
                                                   json=payload) as upstream:
                    upstream.raise_for_status()
                    kind = ''
                    lines = upstream.aiter_lines().__aiter__()
                    pending = asyncio.create_task(lines.__anext__())
                    try:
                        while True:
                            ready, _ = await asyncio.wait({pending}, timeout=10)
                            if not ready:
                                yield ': keep-alive\n\n'
                                continue
                            try:
                                line = pending.result()
                            except StopAsyncIteration:
                                break
                            pending = asyncio.create_task(lines.__anext__())
                            if line.startswith('event: '):
                                kind = line[7:]
                            elif line.startswith('data: '):
                                safe = public_event(kind, json.loads(line[6:]))
                                if safe is not None:
                                    yield 'event: '+kind+'\ndata: '+json.dumps(safe, ensure_ascii=False)+'\n\n'
                    finally:
                        if not pending.done():
                            pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)
            except (httpx.HTTPError, ValueError):
                yield 'event: error\ndata: '+json.dumps({'error': {
                    'code': 'upstream_unavailable',
                    'message': '服务暂时不可用，请稍后重试。 / Service unavailable. Please retry.'}}, ensure_ascii=False)+'\n\n'
            finally:
                app.state.active -= 1

        response = StreamingResponse(stream(), media_type='text/event-stream',
                                     headers={'X-Accel-Buffering': 'no'})
        response.set_cookie(COOKIE, visitor, httponly=True, samesite='lax',
                            secure=request.headers.get('x-forwarded-proto') == 'https',
                            max_age=86400, path='/api')
        return response

    return app


app = create_public_app()
