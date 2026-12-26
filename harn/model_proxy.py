"""Forward internal Responses API calls and account for terminal provider results."""

import asyncio
import json
import os
from pathlib import Path

from aiohttp import ClientError, ClientSession, ClientTimeout, web

from . import usage
from .sentry import init_sentry


def parse_json(data: bytes) -> dict:
    try:
        result = json.loads(data)
        return result if isinstance(result, dict) else {}
    except (ValueError, RecursionError):
        return {}


class Events:
    """Keep only the unfinished SSE event across arbitrary transport chunks."""

    def __init__(self):
        self.pending = b""
        self.data = []

    def feed(self, chunk: bytes) -> dict | None:
        lines = (self.pending + chunk).split(b"\n")
        self.pending = lines.pop()
        for line in lines:
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                self.data.append(line[5:].lstrip(b" "))
            elif not line and self.data:
                event = parse_json(b"\n".join(self.data))
                self.data.clear()
                if event.get("type") in ("response.completed", "response.incomplete", "response.failed"):
                    if isinstance(event.get("response"), dict):
                        return event["response"]
        return None


def task_number(value: str) -> int | None:
    if len(value) <= 19 and value.isascii() and value.isdecimal() and 0 < int(value) < 2**63:
        return int(value)
    return None


def proxy_app(upstream: str, api_key: str, database: Path = Path("data/usage.db")) -> web.Application:
    async def connection(app):
        await asyncio.to_thread(usage.initialize, database)
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=30, sock_read=300)) as session:
            app[client] = session
            yield

    async def responses(request):
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                   "Accept": request.headers.get("Accept", "text/event-stream")}
        body = await request.read()
        task_id = task_number(request.headers.get("X-Harn-Task-Id", ""))
        request_id = await asyncio.to_thread(usage.begin, database, task_id)
        try:
            async with request.app[client].post(upstream, data=body, headers=headers, allow_redirects=False) as reply:
                if reply.status >= 300:
                    raise web.HTTPBadGateway(text=f"Model upstream returned HTTP {reply.status}.")
                forwarded = {"Content-Type": reply.headers.get("Content-Type", "application/json")}
                if reply.content_type != "text/event-stream":
                    data = await reply.read()
                    await asyncio.to_thread(usage.record, database, request_id, parse_json(data))
                    return web.Response(status=reply.status, headers=forwarded, body=data)

                stream = web.StreamResponse(status=reply.status, headers=forwarded)
                await stream.prepare(request)
                events = Events()
                async for chunk in reply.content.iter_any():
                    if events is not None:
                        result = events.feed(chunk)
                        if result is not None:
                            await asyncio.to_thread(usage.record, database, request_id, result)
                            events = None
                    await stream.write(chunk)
                if events is not None:
                    result = events.feed(b"\n\n")
                    if result is not None:
                        await asyncio.to_thread(usage.record, database, request_id, result)
                return stream
        except (ClientError, TimeoutError):
            raise web.HTTPBadGateway(text="Model upstream unavailable.") from None

    async def totals(request):
        value = request.query.get("task_id")
        task_id = task_number(value) if value is not None else None
        if value is not None and task_id is None:
            raise web.HTTPBadRequest()
        return web.Response(text=await asyncio.to_thread(usage.report, database, task_id))

    app = web.Application(client_max_size=32 * 1024**2)
    client = web.AppKey("client", ClientSession)
    app.cleanup_ctx.append(connection)
    app.router.add_post("/v1/responses", responses)
    app.router.add_get("/usage", totals)
    return app


if __name__ == "__main__":
    init_sentry("model-proxy")
    web.run_app(proxy_app(os.environ.get("MODEL_RESPONSES_URL", "https://api.openai.com/v1/responses"),
                          os.environ["OPENAI_API_KEY"], Path(os.getenv("MODEL_USAGE_PATH", "data/usage.db"))),
                port=8080, access_log=None)
