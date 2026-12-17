import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from harn.model_proxy import proxy_app


@pytest.mark.asyncio
async def test_proxy_posts_to_configured_responses_endpoint():
    requests = []

    async def upstream(request):
        requests.append((request.path_qs, request.headers["Authorization"], await request.json()))
        if len(requests) == 2:
            return web.Response(status=401, text=request.headers["Authorization"])
        return web.Response(body=b"data: first\n\ndata: second\n\n", content_type="text/event-stream")

    app = web.Application()
    app.router.add_post("/configured/responses", upstream)
    async with TestServer(app) as server:
        proxy = proxy_app(str(server.make_url("/configured/responses")), "upstream-only")
        async with TestClient(TestServer(proxy)) as worker:
            payload = {"model": "test-model", "stream": True}
            reply = await worker.post("/v1/responses?ignored=true", json=payload,
                                      headers={"Authorization": "Bearer worker-supplied"})
            assert reply.status == 200
            assert reply.content_type == "text/event-stream"
            assert await reply.read() == b"data: first\n\ndata: second\n\n"
            assert requests == [("/configured/responses", "Bearer upstream-only", payload)]
            rejected = await worker.post("/v1/responses", json=payload)
            assert rejected.status == 502 and "upstream-only" not in await rejected.text()
            assert (await worker.post("/other", json=payload)).status == 404
            assert len(requests) == 2
