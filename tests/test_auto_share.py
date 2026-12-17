import httpx

from scripts.auto_share import dify_ready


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
