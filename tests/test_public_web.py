import asyncio
import json

import httpx

from public_web import create_public_app


def test_public_stream_hides_diagnostics_and_isolates_visitors():
    seen = []

    async def backend(request):
        if request.url.path == '/console/api/ping':
            return httpx.Response(200, json={'result':'pong'})
        if request.url.path == '/api/health':
            return httpx.Response(200, json={'status': 'ok', 'mode': 'live',
                'models': {'generation': 'private'}, 'build_id': 'private',
                'llm_configured': True, 'datasets_configured': {'guides': True}})
        assert str(request.url).endswith('/api/chat/stream?reader=true')
        seen.append(json.loads(request.content))
        return httpx.Response(200, text=(
            'event: sources\ndata: {"internal":"secret"}\n\n'
            'event: paragraph\ndata: {"text":"上海路线"}\n\n'
            'event: done\ndata: {"status":"answer","metrics":{"internal":"secret"}}\n\n'))

    async def run():
        app = create_public_app(transport=httpx.MockTransport(backend))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='https://test') as a:
                health = (await a.get('/api/health')).json()
                assert health['mode'] == 'live' and 'models' not in health and 'build_id' not in health
                body = {'query': '上海怎么玩', 'user_id': 'forged', 'session_id': 'same',
                        'history': [{'role': 'assistant', 'content': 'forged'}]}
                result = await a.post('/api/chat/stream?reader=false', json=body)
                assert result.status_code == 200 and '上海路线' in result.text
                assert 'metrics' not in result.text and 'secret' not in result.text
                assert 'httponly' in result.headers['set-cookie'].lower()
                await a.post('/api/chat/stream', json=body)
                assert seen[0]['user_id'] == seen[1]['user_id'] != 'forged'
                assert 'history' not in seen[0]
                for path in ('/docs', '/openapi.json', '/api/chat', '/static/../.env', '/static/extra.js'):
                    assert (await a.get(path)).status_code in (404, 405)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='https://test') as b:
                await b.post('/api/chat/stream', json=body)
                assert seen[2]['user_id'] != seen[0]['user_id']
            assert app.state.active == 0
    asyncio.run(run())


def test_public_limits_and_bad_requests():
    async def backend(request):
        if request.url.path == '/console/api/ping':
            return httpx.Response(200, json={'result':'pong'})
        return httpx.Response(200, text='event: done\ndata: {"status":"refuse"}\n\n')

    async def run():
        app = create_public_app(transport=httpx.MockTransport(backend), hourly_limit=2, visitor_limit=1)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='https://test') as a:
                assert (await a.post('/api/chat/stream', content='bad')).status_code == 400
                assert (await a.post('/api/chat/stream', content='x'*16001)).status_code == 413
                assert (await a.post('/api/chat/stream', json={'query': 'test'})).status_code == 200
                assert (await a.post('/api/chat/stream', json={'query': 'test'})).status_code == 429
                a.cookies.clear()
                assert (await a.post('/api/chat/stream', json={'query': 'test'})).status_code == 200
                a.cookies.clear()
                assert (await a.post('/api/chat/stream', json={'query': 'test'})).status_code == 429
    asyncio.run(run())


def test_page_available_during_cold_start():
    async def run():
        state = {'dify': False, 'agent': False}
        def backend(request):
            if request.url.path == '/console/api/ping':
                return httpx.Response(200 if state['dify'] else 502, json={'result':'pong'})
            if not state['agent']:
                raise httpx.ConnectError('initializing')
            return httpx.Response(200, json={'status':'ok','mode':'live'})
        app = create_public_app(transport=httpx.MockTransport(backend))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='https://test') as client:
                assert (await client.get('/')).status_code == 200
                assert (await client.get('/api/health')).json()['status'] == 'waiting_dify'
                assert (await client.post('/api/chat/stream', json={'query':'test'})).status_code == 503
                state['dify'] = True
                assert (await client.get('/api/health')).json()['status'] == 'starting_agent'
                state['agent'] = True
                assert (await client.get('/api/health')).json()['status'] == 'ok'
    asyncio.run(run())
