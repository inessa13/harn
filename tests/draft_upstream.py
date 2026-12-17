"""Local Responses API fixture used by the Docker contract test."""

import json

from aiohttp import web


async def responses(request):
    if request.headers.get("Authorization") != "Bearer upstream-test-key":
        raise web.HTTPUnauthorized()
    body = await request.json()
    inputs = json.dumps(body["input"])
    if "Read two projects" not in inputs:
        raise web.HTTPBadRequest()
    result = {"questions": ["Which branch?"]}
    if "Use the release branch" in inputs:
        result = {"summary": "Drafted for release"}
    item = {"type": "message", "role": "assistant", "id": "msg_test", "status": "completed",
            "content": [{"type": "output_text", "text": json.dumps(result)}]}
    response = {"id": "resp_test", "object": "response", "status": "completed", "output": [item]}
    events = [
        {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": response},
    ]
    data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return web.Response(text=data, content_type="text/event-stream")


app = web.Application(client_max_size=32 * 1024**2)
app.router.add_post("/v1/responses", responses)
web.run_app(app, port=8080)
