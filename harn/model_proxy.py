"""Stream the worker's Responses API request to the configured upstream."""

import os

from aiohttp import ClientError, ClientSession, ClientTimeout, web


def proxy_app(upstream: str, api_key: str) -> web.Application:
    async def connection(app):
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=30, sock_read=300),
                                 auto_decompress=False) as session:
            app[client] = session
            yield

    async def responses(request):
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                   "Accept": request.headers.get("Accept", "text/event-stream")}
        try:
            async with request.app[client].post(upstream, data=await request.read(), headers=headers,
                                                allow_redirects=False) as reply:
                if reply.status >= 300:
                    raise web.HTTPBadGateway(text=f"Model upstream returned HTTP {reply.status}.")
                forwarded = {k: reply.headers[k] for k in ("Content-Type", "Content-Encoding")
                             if k in reply.headers}
                stream = web.StreamResponse(status=reply.status, headers=forwarded)
                await stream.prepare(request)
                async for chunk in reply.content.iter_any():
                    await stream.write(chunk)
                return stream
        except (ClientError, TimeoutError):
            raise web.HTTPBadGateway(text="Model upstream unavailable.") from None

    app = web.Application(client_max_size=32 * 1024**2)
    client = web.AppKey("client", ClientSession)
    app.cleanup_ctx.append(connection)
    app.router.add_post("/v1/responses", responses)
    return app


if __name__ == "__main__":
    web.run_app(proxy_app(os.environ.get("MODEL_RESPONSES_URL", "https://api.openai.com/v1/responses"),
                          os.environ["OPENAI_API_KEY"]), port=8080, access_log=None)
