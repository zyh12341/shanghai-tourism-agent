import httpx

from scripts.auto_share import dify_ready
from scripts.share_site import ngrok_environment


def test_only_ngrok_child_drops_inherited_proxy(monkeypatch):
    monkeypatch.setenv('HTTP_PROXY', 'http://local-proxy.invalid')
    monkeypatch.setenv('https_proxy', 'http://local-proxy.invalid')
    monkeypatch.setenv('ALL_PROXY', 'http://local-proxy.invalid')
    monkeypatch.setenv('NGROK_TEST_PRESERVE', 'keep')
    child_env = ngrok_environment()
    assert not any(key.lower() in ('http_proxy', 'https_proxy', 'all_proxy') for key in child_env)
    assert child_env['NGROK_TEST_PRESERVE'] == 'keep'
    import os
    assert os.environ['HTTP_PROXY'] == 'http://local-proxy.invalid'


def test_wait_until_real_dify_api_is_ready():
    replies = [httpx.Response(502, text='Bad Gateway'),
               httpx.Response(200, text='<html>Starting</html>'),
               httpx.Response(200, json={'result': 'pong'})]
    with httpx.Client(transport=httpx.MockTransport(lambda request: replies.pop(0))) as client:
        assert not dify_ready(client)
        assert not dify_ready(client)
        assert dify_ready(client)


def test_wait_when_docker_is_offline():
    def offline(request):
        raise httpx.ConnectError('offline')
    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        assert not dify_ready(client)
