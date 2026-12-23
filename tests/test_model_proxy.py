import json
import sqlite3

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from harn.model_proxy import Events, proxy_app


@pytest.mark.asyncio
async def test_proxy_posts_to_configured_responses_endpoint(tmp_path):
    requests = []

    async def upstream(request):
        requests.append((request.path_qs, request.headers["Authorization"], await request.json()))
        if len(requests) == 2:
            return web.Response(status=401, text=request.headers["Authorization"])
        return web.Response(body=b"data: first\n\ndata: second\n\n", content_type="text/event-stream")

    app = web.Application()
    app.router.add_post("/configured/responses", upstream)
    async with TestServer(app) as server:
        proxy = proxy_app(str(server.make_url("/configured/responses")), "upstream-only", tmp_path / "usage.db")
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


@pytest.mark.asyncio
async def test_json_and_stream_accounting_across_restarts(tmp_path):
    path = tmp_path / "proxy.db"
    metrics = {"input_tokens": 123, "output_tokens": 4, "input_tokens_details": {"cached_tokens": 12}}
    result = {"id": "resp_1", "model": "gpt-5.4", "service_tier": "default", "status": "completed",
              "usage": metrics}
    incomplete = dict(result, id="resp_2", status="incomplete", service_tier="priority")
    terminal = json.dumps({"type": "response.incomplete", "response": incomplete}).encode()
    stream = b'data: {"type":"response.created"}\n\nevent: response.incomplete\r\ndata: ' + terminal + b"\r\n\r\n"

    async def upstream(request):
        assert "X-Harn-Task-Id" not in request.headers
        mode = (await request.json())["mode"]
        if mode == "json":
            return web.json_response(result)
        if mode == "missing":
            return web.json_response(dict(result, id="resp_3", usage=None))
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        for chunk in (stream[:65], stream[65:123], stream[123:] if mode == "stream" else b""):
            await response.write(chunk)
        return response

    app = web.Application()
    app.router.add_post("/model", upstream)
    async with TestServer(app) as server:
        for modes in (["json", "stream"], ["json", "stream", "missing", "cut"]):
            proxy = proxy_app(str(server.make_url("/model")), "secret", path)
            async with TestClient(TestServer(proxy)) as client:
                for mode in modes:
                    headers = {} if mode == "missing" else {"X-Harn-Task-Id": "7"}
                    reply = await client.post("/v1/responses", json={"mode": mode}, headers=headers)
                    data = await reply.read()
                    assert reply.status == 200
                    if mode == "stream":
                        assert data == stream
    with sqlite3.connect(path) as db:
        assert db.execute("""SELECT task_id,response_id,model,tier,input_tokens,cached_tokens,output_tokens
                             FROM responses ORDER BY id""").fetchall() == [
            (7, "resp_1", "gpt-5.4", "default", 123, 12, 4),
            (7, "resp_2", "gpt-5.4", "priority", 123, 12, 4),
            (None, "resp_3", "gpt-5.4", "default", None, None, None),
            (7, None, None, None, None, None, None),
        ]

def test_completed_event_split_inside_utf8_and_across_lines():
    response = {"id": "resp_test", "model": "gpt-5.5", "output": ["🌍"], "usage": {"output_tokens": 1}}
    wire = ('data: {"type":"response.completed",\r\ndata: "response":' +
            json.dumps(response, ensure_ascii=False) + '}\r\n\r\n').encode()
    events = Events()
    for byte in wire[:-1]:
        assert events.feed(bytes([byte])) is None
    assert events.feed(wire[-1:]) == response
